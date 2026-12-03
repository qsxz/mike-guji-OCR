"""Crash-isolated PP-OCRv6 worker processes for the interactive 8082 service.

Paddle's native CPU runtime can occasionally stall or terminate the hosting Python
process.  The HTTP server must therefore never own Predictor instances directly.
This module keeps Fast and Medium inference in separate spawned child processes,
restarts a failed worker, and retries one request after recovery.
"""
from __future__ import annotations

import atexit
import ctypes
import io
import multiprocessing
import os
import struct
import threading
import time
import traceback
from dataclasses import dataclass
from multiprocessing.connection import Connection
from typing import Any

from PIL import Image


class PPOCRWorkerError(RuntimeError):
    """Base class for isolated worker failures."""


class PPOCRWorkerTimeout(PPOCRWorkerError):
    """The native Paddle worker exceeded an inactivity or absolute deadline."""

    def __init__(self, message: str, *, reason: str = "timeout", retryable: bool = False):
        super().__init__(message)
        self.reason = reason
        self.retryable = bool(retryable)


class PPOCRWorkerCancelled(PPOCRWorkerError):
    """The request was superseded by a newer interactive OCR operation."""


class PPOCRWorkerUnavailable(PPOCRWorkerError):
    """The worker exited, disconnected, or could not be restarted."""

    def __init__(
        self,
        message: str,
        *,
        error_type: str = "",
        remote_traceback: str = "",
    ):
        super().__init__(message)
        self.error_type = str(error_type or "")
        self.remote_traceback = str(remote_traceback or "").strip()


class PPOCRWorkerRemoteError(PPOCRWorkerError):
    """Python-level exception reported by a live worker."""

    def __init__(self, message: str, *, error_type: str = "", payload: dict | None = None):
        super().__init__(message)
        self.error_type = error_type
        self.payload = payload or {}


def _safe_exception_payload(exc: BaseException) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    to_payload = getattr(exc, "to_payload", None)
    if callable(to_payload):
        try:
            candidate = to_payload()
            if isinstance(candidate, dict):
                payload = candidate
        except Exception:
            pass
    return payload


def _windows_performance_cpu_indices() -> list[int]:
    """Return logical CPUs in the highest Windows EfficiencyClass, if hybrid."""
    if os.name != "nt" or os.environ.get("MIKE_OCR_DISABLE_PCORE_AFFINITY", "").strip() == "1":
        return []
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        required = ctypes.c_ulong(0)
        getter = kernel32.GetSystemCpuSetInformation
        getter(None, 0, ctypes.byref(required), None, 0)
        if required.value <= 0:
            return []
        buffer = ctypes.create_string_buffer(required.value)
        if not getter(buffer, required.value, ctypes.byref(required), None, 0):
            return []
        rows: list[tuple[int, int]] = []
        offset = 0
        raw = buffer.raw
        while offset + 20 <= required.value:
            size, info_type = struct.unpack_from("<II", raw, offset)
            if size <= 0 or offset + size > required.value:
                break
            if info_type == 0 and size >= 20:
                logical_index = int(raw[offset + 14])
                efficiency_class = int(raw[offset + 18])
                rows.append((logical_index, efficiency_class))
            offset += size
        if not rows:
            return []
        classes = {efficiency for _, efficiency in rows}
        if len(classes) <= 1:
            return []
        best = max(classes)
        return sorted(index for index, efficiency in rows if efficiency == best)
    except Exception:
        return []


def _apply_worker_cpu_affinity() -> list[int]:
    """Pin this Paddle worker to Windows performance cores on hybrid CPUs."""
    indices = _windows_performance_cpu_indices()
    if not indices:
        return []
    # SetProcessAffinityMask is sufficient for this app's <=64 logical CPU target.
    if max(indices) >= ctypes.sizeof(ctypes.c_size_t) * 8:
        return []
    mask = 0
    for index in indices:
        mask |= 1 << index
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        kernel32.SetProcessAffinityMask.restype = ctypes.c_int
        process_handle = kernel32.GetCurrentProcess()
        if not kernel32.SetProcessAffinityMask(process_handle, ctypes.c_size_t(mask)):
            return []
        return indices
    except Exception:
        return []


def _worker_main(connection: Connection, role: str, cpu_threads: int) -> None:
    """Child process entry point. Never imported into the HTTP server's runtime."""
    # Paddle's Predictor thread setting alone does not constrain every native
    # backend. Configure the native libraries before importing Paddle. Balanced
    # and Accurate intentionally use different native budgets because real-page
    # regressions show that one shared policy is unstable across both profiles.
    cpu_threads = max(1, min(4, int(cpu_threads or 1)))
    predictor_thread_value = str(cpu_threads)
    # Balanced and Accurate need different native thread policies. V3.5.9 forced
    # every Medium process to native=1 to stabilize Balanced, but the user's exact
    # 656x1640 / 414826-byte page had already proven that Accurate with Paddle=4 +
    # native=4 finishes in 17.655s. Restore that proven Accurate path without
    # changing Balanced's native=1 stabilization.
    if role == "accurate":
        native_threads = _positive_int(
            os.environ.get("MIKE_OCR_ACCURATE_NATIVE_CPU_THREADS"),
            4,
        )
    else:
        native_threads = _positive_int(
            os.environ.get("MIKE_OCR_NATIVE_CPU_THREADS"),
            1,
        )
    native_thread_value = str(max(1, min(4, native_threads)))
    os.environ["PPOCR_V6_CPU_THREADS"] = predictor_thread_value
    for variable in (
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[variable] = native_thread_value
    # PaddleOCR already receives cpu_threads explicitly. Setting the undocumented
    # FLAGS_paddle_num_threads global flag before Paddle import causes Windows
    # initialization to fail with [WinError 1] when its value is greater than 1.
    os.environ.pop("FLAGS_paddle_num_threads", None)
    os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
    os.environ.setdefault("KMP_BLOCKTIME", "0")
    if role in {"medium", "accurate"}:
        # Keep both Medium-model processes strictly Medium-only. Loading the Small
        # refinement predictor in either process reintroduces process-global Paddle
        # CPU state switching; tiny glyphs are delegated to the isolated Fast worker.
        os.environ["PPOCR_V6_USE_SMALL_PAIR_MODEL"] = "0"
    cpu_affinity = _apply_worker_cpu_affinity()
    pid = os.getpid()
    if cpu_affinity:
        print(
            f"[PP-OCRv6-WORKER {role} pid={pid}] pinned to Windows performance CPUs "
            f"{cpu_affinity}",
            flush=True,
        )
    try:
        forced_role = os.environ.get(
            "MIKE_OCR_TEST_FORCE_WORKER_STARTUP_FAILURE_ROLE", ""
        ).strip().lower()
        forced_threads = os.environ.get(
            "MIKE_OCR_TEST_FORCE_WORKER_STARTUP_FAILURE_THREADS", ""
        ).strip()
        if forced_role in {"all", role} and forced_threads == str(cpu_threads):
            raise OSError(
                f"[MikeOCR test] forced {role} startup failure at "
                f"{cpu_threads} CPU thread(s)"
            )

        from batch_ocr.ocr_master.engines.ppocr_v6_engine import (
            predict_ppocr_v6_local_items,
            recognize_ppocr_v6_local_with_meta,
            warmup_ppocr_v6_local,
        )

        warmups: dict[str, Any] = {}
        if role == "fast":
            print(
                f"[PP-OCRv6-WORKER fast pid={pid}] Warming Small with {cpu_threads} CPU thread(s)...",
                flush=True,
            )
            warmups["fast"] = warmup_ppocr_v6_local("fast")
        else:
            warmup_profile = "accurate" if role == "accurate" else "balanced"
            role_label = "Accurate" if role == "accurate" else "Balanced"
            print(
                f"[PP-OCRv6-WORKER {role} pid={pid}] Warming {role_label} "
                f"Medium-only runtime with {cpu_threads} CPU thread(s)...",
                flush=True,
            )
            warmups[warmup_profile] = warmup_ppocr_v6_local(warmup_profile)

        connection.send({
            "kind": "ready",
            "role": role,
            "pid": pid,
            "cpu_threads": cpu_threads,
            "native_threads": int(native_thread_value),
            "cpu_affinity": cpu_affinity,
            "warmups": warmups,
        })

        while True:
            try:
                message = connection.recv()
            except EOFError:
                return
            if not isinstance(message, dict):
                continue
            operation = message.get("op")
            if operation == "shutdown":
                return

            request_id = str(message.get("request_id") or "")
            if operation == "predict_crop":
                raw = message.get("raw")
                options = message.get("options")
                started = time.perf_counter()
                try:
                    if role != "fast":
                        raise RuntimeError("crop prediction is only available in the Small worker")
                    if not isinstance(raw, (bytes, bytearray)):
                        raise TypeError("crop image payload must be bytes")
                    if options is not None and not isinstance(options, dict):
                        raise TypeError("crop prediction options must be a dict")
                    items = predict_ppocr_v6_local_items(
                        bytes(raw),
                        profile="fast",
                        predict_options=options or {},
                    )
                    connection.send({
                        "kind": "crop_result",
                        "request_id": request_id,
                        "role": role,
                        "pid": pid,
                        "elapsed": round(time.perf_counter() - started, 3),
                        "items": items,
                    })
                except BaseException as exc:
                    connection.send({
                        "kind": "crop_error",
                        "request_id": request_id,
                        "role": role,
                        "pid": pid,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "traceback": traceback.format_exc(limit=8),
                    })
                continue

            if operation != "recognize":
                continue

            profile = str(message.get("profile") or ("fast" if role == "fast" else "balanced"))
            interlinear_refine = message.get("interlinear_refine")
            if interlinear_refine is not None:
                interlinear_refine = bool(interlinear_refine)
            raw = message.get("raw")
            started = time.perf_counter()
            try:
                if not isinstance(raw, (bytes, bytearray)):
                    raise TypeError("worker image payload must be bytes")
                raw_bytes = bytes(raw)
                image_size = None
                try:
                    with Image.open(io.BytesIO(raw_bytes)) as image:
                        image_size = tuple(int(v) for v in image.size)
                except Exception:
                    pass
                size_label = (
                    f"{image_size[0]}x{image_size[1]}"
                    if image_size
                    else "unknown"
                )
                print(
                    f"[PP-OCRv6-WORKER {role} pid={pid}] request {request_id} start "
                    f"profile={profile} image={size_label} bytes={len(raw_bytes)}",
                    flush=True,
                )

                pair_predictor = None
                if role in {"medium", "accurate"}:
                    subrequest_counter = 0

                    def pair_predictor(image, options):
                        nonlocal subrequest_counter
                        subrequest_counter += 1
                        subrequest_id = f"{request_id}:glyph:{subrequest_counter}"
                        buffer = io.BytesIO()
                        image.save(buffer, format="PNG", optimize=False)
                        connection.send({
                            "kind": "small_predict",
                            "request_id": request_id,
                            "subrequest_id": subrequest_id,
                            "raw": buffer.getvalue(),
                            "options": dict(options or {}),
                        })
                        reply = connection.recv()
                        if not isinstance(reply, dict):
                            raise RuntimeError("Small glyph worker returned an invalid response")
                        if str(reply.get("request_id") or "") != request_id:
                            raise RuntimeError("Small glyph worker response id mismatch")
                        if str(reply.get("subrequest_id") or "") != subrequest_id:
                            raise RuntimeError("Small glyph worker subrequest id mismatch")
                        if reply.get("kind") == "small_predict_error":
                            raise RuntimeError(str(reply.get("error") or "Small glyph worker failed"))
                        if reply.get("kind") != "small_predict_result":
                            raise RuntimeError("Small glyph worker returned an unknown response")
                        items = reply.get("items")
                        if not isinstance(items, list):
                            raise RuntimeError("Small glyph worker returned no OCR items")
                        return items

                meta = recognize_ppocr_v6_local_with_meta(
                    raw_bytes,
                    profile=profile,
                    pair_predictor=pair_predictor,
                    interlinear_refine=interlinear_refine,
                )
                finished_elapsed = time.perf_counter() - started
                print(
                    f"[PP-OCRv6-WORKER {role} pid={pid}] request {request_id} finish "
                    f"elapsed={finished_elapsed:.3f}s inference_image="
                    f"{meta.get('inference_image_size')} resized={meta.get('input_resized')}",
                    flush=True,
                )
                connection.send({
                    "kind": "result",
                    "request_id": request_id,
                    "role": role,
                    "pid": pid,
                    "elapsed": round(time.perf_counter() - started, 3),
                    "meta": meta,
                })
            except BaseException as exc:
                connection.send({
                    "kind": "error",
                    "request_id": request_id,
                    "role": role,
                    "pid": pid,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "payload": _safe_exception_payload(exc),
                    "traceback": traceback.format_exc(limit=12),
                })
    except BaseException as exc:
        try:
            connection.send({
                "kind": "fatal",
                "role": role,
                "pid": pid,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(limit=20),
            })
        except Exception:
            pass
        # The parent process owns startup diagnostics. Re-raising here makes
        # multiprocessing print a second, uncontrolled "Process ... Traceback"
        # even when one-thread safe-mode recovery succeeds.
        return
    finally:
        try:
            connection.close()
        except Exception:
            pass


def _positive_float(value: str | None, default: float) -> float:
    try:
        parsed = float(value or "")
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _positive_int(value: str | None, default: int) -> int:
    try:
        parsed = int(value or "")
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


class _WindowsFileTime(ctypes.Structure):
    _fields_ = (("low", ctypes.c_ulong), ("high", ctypes.c_ulong))


def _process_cpu_seconds(pid: int) -> float | None:
    """Read child CPU time without adding a psutil runtime dependency."""
    if os.environ.get("MIKE_OCR_TEST_FORCE_CPU_IDLE", "").strip() == "1":
        return 0.0
    if os.name != "nt" or pid <= 0:
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetProcessTimes.argtypes = (
            ctypes.c_void_p,
            ctypes.POINTER(_WindowsFileTime),
            ctypes.POINTER(_WindowsFileTime),
            ctypes.POINTER(_WindowsFileTime),
            ctypes.POINTER(_WindowsFileTime),
        )
        kernel32.GetProcessTimes.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_int

        handle = kernel32.OpenProcess(0x1000, 0, int(pid))
        if not handle:
            return None
        creation = _WindowsFileTime()
        exit_time = _WindowsFileTime()
        kernel = _WindowsFileTime()
        user = _WindowsFileTime()
        try:
            if not kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
        finally:
            kernel32.CloseHandle(handle)
        kernel_ticks = (int(kernel.high) << 32) | int(kernel.low)
        user_ticks = (int(user.high) << 32) | int(user.low)
        return float(kernel_ticks + user_ticks) / 10_000_000.0
    except Exception:
        return None


@dataclass
class WorkerResult:
    meta: dict[str, Any]
    role: str
    pid: int
    generation: int
    restarted: bool
    retried: bool
    worker_elapsed: float
    soft_timeout_extended: bool = False
    soft_timeout_seconds: float = 0.0
    hard_timeout_seconds: float = 0.0
    cpu_threads: int = 0
    native_threads: int = 1
    safe_mode: bool = False


class _IsolatedWorker:
    def __init__(
        self,
        role: str,
        context: multiprocessing.context.BaseContext,
        cpu_threads: int,
    ):
        self.role = role
        self.context = context
        self.cpu_threads = max(1, min(4, int(cpu_threads or 1)))
        # One thread may be the profile's normal configuration (Accurate), not a
        # recovery state. Only switch_to_safe_mode() marks a worker as degraded.
        self.safe_mode = False
        self.lock = threading.RLock()
        self.process: multiprocessing.Process | None = None
        self.connection: Connection | None = None
        self.generation = 0
        self.ready_info: dict[str, Any] = {}
        # Read by a newer HTTP thread without taking self.lock so it can terminate a
        # superseded native inference immediately instead of waiting behind it.
        self.active_request_id = ""

    @property
    def pid(self) -> int:
        process = self.process
        return int(process.pid or 0) if process is not None else 0

    def is_alive(self) -> bool:
        return bool(self.process is not None and self.process.is_alive())

    def start(self, timeout: float = 75.0) -> dict[str, Any]:
        with self.lock:
            if self.is_alive() and self.connection is not None:
                return dict(self.ready_info)
            self._stop_unlocked(graceful=False)
            parent_connection, child_connection = self.context.Pipe(duplex=True)
            process = self.context.Process(
                target=_worker_main,
                args=(child_connection, self.role, self.cpu_threads),
                name=f"MikeOCR-PP-OCRv6-{self.role}",
                daemon=True,
            )
            process.start()
            child_connection.close()
            self.process = process
            self.connection = parent_connection
            self.generation += 1

            try:
                if not parent_connection.poll(timeout):
                    self._stop_unlocked(graceful=False)
                    raise PPOCRWorkerUnavailable(
                        f"{self.role} worker startup timed out after {timeout:.0f}s"
                    )
                ready = parent_connection.recv()
            except (EOFError, OSError) as exc:
                exit_code = process.exitcode
                self._stop_unlocked(graceful=False)
                raise PPOCRWorkerUnavailable(
                    f"{self.role} worker exited during startup (exit={exit_code}): {exc}"
                ) from exc

            if not isinstance(ready, dict) or ready.get("kind") != "ready":
                self._stop_unlocked(graceful=False)
                if isinstance(ready, dict):
                    detail = str(ready.get("error") or "unknown startup failure")
                    error_type = str(ready.get("error_type") or "")
                    remote_traceback = str(ready.get("traceback") or "").strip()
                else:
                    detail = repr(ready)
                    error_type = ""
                    remote_traceback = ""
                raise PPOCRWorkerUnavailable(
                    f"{self.role} worker failed to initialize: {detail}",
                    error_type=error_type,
                    remote_traceback=remote_traceback,
                )

            self.ready_info = ready
            print(
                f"[PP-OCRv6-WORKER] {self.role} ready pid={self.pid} "
                f"generation={self.generation} cpu_threads={self.cpu_threads} "
                f"native_threads={int(ready.get('native_threads') or 1)} "
                f"affinity={ready.get('cpu_affinity') or 'all'} "
                f"safe_mode={self.safe_mode}",
                flush=True,
            )
            return dict(ready)

    def stop(self) -> None:
        with self.lock:
            self._stop_unlocked(graceful=True)

    def interrupt_request(self, request_id: str) -> bool:
        """Terminate a superseded native inference without waiting for self.lock.

        ``recognize_once`` intentionally holds ``self.lock`` while polling Paddle. A
        normal ``stop()`` would therefore queue behind the old request and defeat UI
        cancellation. Here we only terminate the captured child process; the owner
        thread observes EOF/exit, performs normal connection cleanup, and releases
        the lock before the replacement request starts.
        """
        request_id = str(request_id or "")
        if not request_id or self.active_request_id != request_id:
            return False
        process = self.process
        if process is None or not process.is_alive():
            return False
        try:
            print(
                f"[PP-OCRv6-WORKER] superseding request {request_id}; "
                f"terminating {self.role} pid={int(process.pid or 0)}",
                flush=True,
            )
            process.terminate()
            return True
        except (OSError, ValueError):
            return False

    def _stop_unlocked(self, graceful: bool) -> None:
        connection = self.connection
        process = self.process
        self.connection = None
        self.process = None
        self.ready_info = {}
        self.active_request_id = ""

        if connection is not None:
            if graceful and process is not None and process.is_alive():
                try:
                    connection.send({"op": "shutdown"})
                except (BrokenPipeError, EOFError, OSError):
                    pass
            try:
                connection.close()
            except OSError:
                pass

        if process is not None:
            if graceful and process.is_alive():
                process.join(timeout=3.0)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5.0)
            if process.is_alive() and hasattr(process, "kill"):
                process.kill()
                process.join(timeout=3.0)

    def restart(
        self,
        cpu_threads: int | None = None,
        *,
        announce: bool = True,
        safe_mode: bool | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            old_pid = self.pid
            self._stop_unlocked(graceful=False)
            if cpu_threads is not None:
                self.cpu_threads = max(1, min(4, int(cpu_threads or 1)))
            if safe_mode is not None:
                self.safe_mode = bool(safe_mode)
            if announce:
                print(
                    f"[PP-OCRv6-WORKER] restarting {self.role}; old_pid={old_pid} "
                    f"cpu_threads={self.cpu_threads} safe_mode={self.safe_mode}",
                    flush=True,
                )
            return self.start()

    def switch_to_safe_mode(self, *, announce: bool = True) -> dict[str, Any]:
        """Replace the current worker with a one-thread native-runtime fallback."""
        return self.restart(cpu_threads=1, announce=announce, safe_mode=True)

    def predict_crop_once(
        self,
        raw: bytes,
        options: dict[str, Any],
        request_id: str,
        timeout: float,
    ) -> list[dict[str, Any]]:
        """Run one Small-model crop request without exposing its Predictor elsewhere."""
        with self.lock:
            if not self.is_alive() or self.connection is None:
                self.start()
            connection = self.connection
            process = self.process
            assert connection is not None and process is not None
            pid = self.pid

            try:
                connection.send({
                    "op": "predict_crop",
                    "request_id": request_id,
                    "raw": raw,
                    "options": dict(options or {}),
                })
            except (BrokenPipeError, EOFError, OSError) as exc:
                exit_code = process.exitcode
                self.restart()
                raise PPOCRWorkerUnavailable(
                    f"{self.role} crop worker disconnected before inference "
                    f"(pid={pid}, exit={exit_code}); worker has been restarted"
                ) from exc

            if not connection.poll(timeout):
                print(
                    f"[PP-OCRv6-WORKER] {self.role} crop request {request_id} timed out "
                    f"after {timeout:.1f}s; terminating pid={pid}",
                    flush=True,
                )
                self.restart()
                raise PPOCRWorkerTimeout(
                    f"{self.role} crop worker timed out after {timeout:.0f}s; "
                    "worker has been restarted"
                )

            try:
                response = connection.recv()
            except (EOFError, OSError) as exc:
                exit_code = process.exitcode
                self.restart()
                raise PPOCRWorkerUnavailable(
                    f"{self.role} crop worker exited during inference "
                    f"(pid={pid}, exit={exit_code}); worker has been restarted"
                ) from exc

            if not isinstance(response, dict):
                self.restart()
                raise PPOCRWorkerUnavailable(
                    f"{self.role} crop worker returned an invalid response and was restarted"
                )
            if str(response.get("request_id") or "") != request_id:
                self.restart()
                raise PPOCRWorkerUnavailable(
                    f"{self.role} crop worker response id mismatch and was restarted"
                )
            if response.get("kind") == "crop_result":
                items = response.get("items")
                if not isinstance(items, list):
                    raise PPOCRWorkerUnavailable(
                        f"{self.role} crop worker returned no OCR items"
                    )
                return items
            if response.get("kind") == "crop_error":
                raise PPOCRWorkerRemoteError(
                    str(response.get("error") or f"{self.role} crop worker failed"),
                    error_type=str(response.get("error_type") or ""),
                )

            self.restart()
            raise PPOCRWorkerUnavailable(
                f"{self.role} crop worker returned an unknown response and was restarted"
            )

    def recognize_once(
        self,
        raw: bytes,
        profile: str,
        request_id: str,
        timeout: float,
        hard_timeout: float,
        stall_timeout: float,
        small_predict_handler=None,
        interlinear_refine: bool | None = None,
    ) -> WorkerResult:
        with self.lock:
            restarted = False
            if not self.is_alive() or self.connection is None:
                self.start()
                restarted = True
            connection = self.connection
            process = self.process
            assert connection is not None and process is not None
            pid = self.pid
            generation = self.generation
            self.active_request_id = str(request_id or "")

            try:
                connection.send({
                    "op": "recognize",
                    "request_id": request_id,
                    "profile": profile,
                    "interlinear_refine": interlinear_refine,
                    "raw": raw,
                })
            except (BrokenPipeError, EOFError, OSError) as exc:
                exit_code = process.exitcode
                self._stop_unlocked(graceful=False)
                raise PPOCRWorkerUnavailable(
                    f"{self.role} worker disconnected before inference "
                    f"(pid={pid}, exit={exit_code}); worker has been stopped"
                ) from exc

            request_started = time.monotonic()
            soft_deadline = request_started + max(0.1, float(timeout))
            hard_timeout = max(float(hard_timeout), float(timeout))
            hard_deadline = request_started + hard_timeout
            stall_timeout = max(1.0, float(stall_timeout))
            poll_interval = 0.5
            last_cpu_seconds = _process_cpu_seconds(pid)
            last_cpu_progress_at = request_started
            soft_timeout_extended = False
            soft_extension_logged = False

            while True:
                now = time.monotonic()
                response_ready = connection.poll(0)
                if now >= hard_deadline and not response_ready:
                    # The worker may finish in the same scheduler slice in which the
                    # parent reaches the absolute deadline. V3.5.11 captured exactly
                    # that race: the child printed finish at 30.479s while the parent
                    # had already decided to kill it at 30s. Give a CPU-active worker
                    # one short final pipe grace window, but never start a second OCR.
                    response_ready = connection.poll(1.5)
                    if not response_ready:
                        elapsed = time.monotonic() - request_started
                        print(
                            f"[PP-OCRv6-WORKER] {self.role} request {request_id} reached absolute "
                            f"limit {hard_timeout:.1f}s + 1.5s result grace; terminating pid={pid}",
                            flush=True,
                        )
                        self._stop_unlocked(graceful=False)
                        raise PPOCRWorkerTimeout(
                            f"{self.role} worker reached the absolute {hard_timeout:.0f}s limit "
                            f"plus result grace after {elapsed:.1f}s; worker has been stopped",
                            reason="hard_limit",
                            retryable=True,
                        )

                if not response_ready:
                    wait_for = min(poll_interval, max(0.01, hard_deadline - now))
                    if connection.poll(wait_for):
                        response_ready = True
                if not response_ready:
                    now = time.monotonic()
                    cpu_seconds = _process_cpu_seconds(pid)
                    if cpu_seconds is not None:
                        if (
                            last_cpu_seconds is None
                            or cpu_seconds - last_cpu_seconds >= 0.01
                        ):
                            last_cpu_progress_at = now
                        last_cpu_seconds = cpu_seconds

                    if now < soft_deadline:
                        continue

                    inactive_for = now - last_cpu_progress_at
                    if cpu_seconds is None or inactive_for <= stall_timeout:
                        soft_timeout_extended = True
                        if not soft_extension_logged:
                            cpu_label = (
                                f"cpu_active idle={inactive_for:.1f}s"
                                if cpu_seconds is not None
                                else "cpu_state_unavailable"
                            )
                            print(
                                f"[PP-OCRv6-WORKER] {self.role} request {request_id} exceeded "
                                f"soft limit {timeout:.1f}s but remains active ({cpu_label}); "
                                f"extending to absolute limit {hard_timeout:.1f}s",
                                flush=True,
                            )
                            soft_extension_logged = True
                        continue

                    elapsed = now - request_started
                    print(
                        f"[PP-OCRv6-WORKER] {self.role} request {request_id} made no CPU "
                        f"progress for {inactive_for:.1f}s after soft limit {timeout:.1f}s; "
                        f"terminating pid={pid}",
                        flush=True,
                    )
                    self._stop_unlocked(graceful=False)
                    raise PPOCRWorkerTimeout(
                        f"{self.role} worker stopped making CPU progress for "
                        f"{inactive_for:.0f}s after {elapsed:.1f}s; worker has been stopped",
                        reason="cpu_stalled",
                        retryable=True,
                    )

                try:
                    response = connection.recv()
                except (EOFError, OSError) as exc:
                    exit_code = process.exitcode
                    self._stop_unlocked(graceful=False)
                    raise PPOCRWorkerUnavailable(
                        f"{self.role} worker exited during inference "
                        f"(pid={pid}, exit={exit_code}); worker has been stopped"
                    ) from exc

                if not isinstance(response, dict):
                    self._stop_unlocked(graceful=False)
                    raise PPOCRWorkerUnavailable(
                        f"{self.role} worker returned an invalid response and was stopped"
                    )

                response_kind = response.get("kind")
                response_request_id = str(response.get("request_id") or "")
                if response_request_id != request_id:
                    self._stop_unlocked(graceful=False)
                    raise PPOCRWorkerUnavailable(
                        f"{self.role} worker response id mismatch and was stopped"
                    )

                if response_kind == "small_predict":
                    subrequest_id = str(response.get("subrequest_id") or "")
                    try:
                        if not callable(small_predict_handler):
                            raise RuntimeError("Small glyph prediction handler is unavailable")
                        crop_raw = response.get("raw")
                        crop_options = response.get("options")
                        if not isinstance(crop_raw, (bytes, bytearray)):
                            raise TypeError("Small glyph crop payload must be bytes")
                        if crop_options is not None and not isinstance(crop_options, dict):
                            raise TypeError("Small glyph crop options must be a dict")
                        items = small_predict_handler(
                            bytes(crop_raw),
                            dict(crop_options or {}),
                            request_id,
                            subrequest_id,
                        )
                        connection.send({
                            "kind": "small_predict_result",
                            "request_id": request_id,
                            "subrequest_id": subrequest_id,
                            "items": items,
                        })
                    except Exception as exc:
                        try:
                            connection.send({
                                "kind": "small_predict_error",
                                "request_id": request_id,
                                "subrequest_id": subrequest_id,
                                "error_type": type(exc).__name__,
                                "error": str(exc),
                            })
                        except (BrokenPipeError, EOFError, OSError) as send_exc:
                            exit_code = process.exitcode
                            self._stop_unlocked(graceful=False)
                            raise PPOCRWorkerUnavailable(
                                f"{self.role} worker disconnected during Small glyph recovery "
                                f"(pid={pid}, exit={exit_code}); worker has been stopped"
                            ) from send_exc
                    # Waiting for the isolated Small worker is legitimate progress even
                    # though the Medium process itself is temporarily CPU-idle.
                    last_cpu_progress_at = time.monotonic()
                    last_cpu_seconds = _process_cpu_seconds(pid)
                    continue

                if response_kind == "result":
                    meta = response.get("meta")
                    if not isinstance(meta, dict):
                        self._stop_unlocked(graceful=False)
                        raise PPOCRWorkerUnavailable(
                            f"{self.role} worker returned no OCR metadata and was stopped"
                        )
                    self.active_request_id = ""
                    return WorkerResult(
                        meta=meta,
                        role=self.role,
                        pid=int(response.get("pid") or pid),
                        generation=generation,
                        restarted=restarted,
                        retried=False,
                        worker_elapsed=float(response.get("elapsed") or 0.0),
                        soft_timeout_extended=soft_timeout_extended,
                        soft_timeout_seconds=float(timeout),
                        hard_timeout_seconds=hard_timeout,
                        cpu_threads=self.cpu_threads,
                        native_threads=int(self.ready_info.get("native_threads") or 1),
                        safe_mode=self.safe_mode,
                    )
                if response_kind in {"error", "fatal"}:
                    if response_kind == "fatal":
                        self._stop_unlocked(graceful=False)
                    else:
                        self.active_request_id = ""
                    raise PPOCRWorkerRemoteError(
                        str(response.get("error") or f"{self.role} worker failed"),
                        error_type=str(response.get("error_type") or ""),
                        payload=(
                            response.get("payload")
                            if isinstance(response.get("payload"), dict)
                            else {}
                        ),
                    )

                self._stop_unlocked(graceful=False)
                raise PPOCRWorkerUnavailable(
                    f"{self.role} worker returned an unknown response and was stopped"
                )


class PPOCRWorkerPool:
    """Fast/Small plus one profile-affine active Medium worker."""

    def __init__(self):
        self.context = multiprocessing.get_context("spawn")
        fast_threads = _positive_int(
            os.environ.get("MIKE_OCR_FAST_CPU_THREADS"),
            2,
        )
        # Balanced and Accurate own separate spawned processes, so each Medium
        # Predictor can use the proven four-thread CPU configuration without the
        # old cross-Predictor thread-pool switching risk. On the real E sample this
        # lowers Balanced from about 65 seconds at one thread to about 13 seconds,
        # and Accurate from about 58 seconds to about 19 seconds.
        medium_threads = _positive_int(
            os.environ.get("MIKE_OCR_MEDIUM_CPU_THREADS"),
            4,
        )
        accurate_threads = _positive_int(
            os.environ.get("MIKE_OCR_ACCURATE_CPU_THREADS"),
            4,
        )
        self.fast = _IsolatedWorker("fast", self.context, fast_threads)
        self.medium = _IsolatedWorker("medium", self.context, medium_threads)
        # Balanced and Accurate must never share one native Predictor instance. The
        # user's same 656x1640 page completed Balanced in 14.654s, then the identical
        # Balanced-warmed process hung for 55s when switched to Accurate; a freshly
        # Accurate-warmed process finished in 18.357s. Keep both worker definitions,
        # but allow only the worker matching the requested profile to stay alive.
        self.accurate = _IsolatedWorker("accurate", self.context, accurate_threads)
        self.start_lock = threading.RLock()
        self.cancel_lock = threading.RLock()
        self.cancelled_request_ids: set[str] = set()
        self.started = False

    def _active_medium_worker(self) -> _IsolatedWorker | None:
        medium_alive = self.medium.is_alive()
        accurate_alive = self.accurate.is_alive()
        if medium_alive and not accurate_alive:
            return self.medium
        if accurate_alive and not medium_alive:
            return self.accurate
        return None

    def _profile_worker(self, normalized_profile: str) -> _IsolatedWorker:
        return self.medium if normalized_profile in {"balanced", "均衡"} else self.accurate

    def _activate_profile_worker(self, normalized_profile: str) -> _IsolatedWorker:
        """Keep exactly one Medium process, warmed for the requested profile."""
        desired = self._profile_worker(normalized_profile)
        other = self.accurate if desired is self.medium else self.medium
        if other.is_alive():
            print(
                f"[PP-OCRv6-WORKER] switching Medium profile: stopping {other.role} "
                f"pid={other.pid} before starting {desired.role}",
                flush=True,
            )
            other.stop()
        if not desired.is_alive():
            self._start_worker_with_safe_fallback(desired)
        return desired

    @staticmethod
    def _start_worker_with_safe_fallback(worker: _IsolatedWorker) -> dict[str, Any]:
        """Retry one failed multi-thread warmup with concise user-facing logs."""
        role_label = {
            "fast": "极速",
            "medium": "均衡",
            "accurate": "精确",
        }.get(worker.role, worker.role)
        verbose = (
            os.environ.get("MIKE_OCR_VERBOSE_WORKER_STARTUP_ERRORS", "").strip() == "1"
        )
        try:
            return worker.start()
        except PPOCRWorkerUnavailable as first_error:
            diagnostic_text = f"{first_error}\n{first_error.remote_traceback or ''}"
            non_thread_error = any(
                marker in diagnostic_text
                for marker in (
                    "No engine bindings registered",
                    "UnknownModelError",
                    "is not registered. Known models",
                )
            )
            if non_thread_error:
                print(
                    f"[PP-OCRv6] {role_label}模式模型与当前 PaddleX/PaddleOCR 运行库不兼容；"
                    "切换线程数无法修复，跳过无意义的1线程重试。",
                    flush=True,
                )
                if verbose and first_error.remote_traceback:
                    print(
                        f"[PP-OCRv6-DEBUG] {role_label}模型注册诊断：\n"
                        f"{first_error.remote_traceback}",
                        flush=True,
                    )
                raise
            if worker.safe_mode or worker.cpu_threads <= 1:
                if first_error.remote_traceback:
                    print(
                        f"[PP-OCRv6] {role_label} Worker 启动失败，完整诊断：\n"
                        f"{first_error.remote_traceback}",
                        flush=True,
                    )
                raise

            error_label = first_error.error_type or type(first_error).__name__
            detail = str(first_error).split("initialize:", 1)[-1].strip()
            failed_threads = worker.cpu_threads
            print(
                f"[PP-OCRv6] {role_label}模式的{failed_threads}线程预热失败，正在自动改用"
                f"1线程安全模式重试（{error_label}: {detail}）。",
                flush=True,
            )
            if verbose and first_error.remote_traceback:
                print(
                    f"[PP-OCRv6-DEBUG] {role_label}首次预热诊断：\n"
                    f"{first_error.remote_traceback}",
                    flush=True,
                )

            try:
                ready = worker.switch_to_safe_mode(announce=False)
            except PPOCRWorkerUnavailable as safe_error:
                print(
                    f"[PP-OCRv6] {role_label}模式的1线程安全预热也失败，"
                    "本地OCR无法启动。完整诊断如下：",
                    flush=True,
                )
                if first_error.remote_traceback:
                    print(
                        f"[PP-OCRv6] 首次{failed_threads}线程诊断：\n{first_error.remote_traceback}",
                        flush=True,
                    )
                if safe_error.remote_traceback:
                    print(
                        f"[PP-OCRv6] 1线程安全模式诊断：\n"
                        f"{safe_error.remote_traceback}",
                        flush=True,
                    )
                raise

            print(
                f"[PP-OCRv6] {role_label}模式已使用1线程安全模式启动；"
                "功能正常，速度可能略慢。",
                flush=True,
            )
            return ready

    def start(self) -> dict[str, Any]:
        with self.start_lock:
            active_medium = self._active_medium_worker()
            if self.started and active_medium is not None:
                return self.status()

            fast_info: dict[str, Any]
            try:
                fast_info = self._start_worker_with_safe_fallback(self.fast)
            except PPOCRWorkerUnavailable as exc:
                # Small-model registration can break independently of the Medium
                # detector/recognizer. Do not take Balanced/Accurate offline merely
                # because the optional Fast worker is unavailable.
                fast_info = {
                    "unavailable": True,
                    "error_type": exc.error_type or type(exc).__name__,
                    "error": str(exc),
                }
                self.fast.stop()
                print(
                    "[PP-OCRv6] 极速模式暂不可用；继续启动均衡/精确模式。"
                    "选择极速时将自动回退到均衡模式。",
                    flush=True,
                )

            try:
                active_medium = self._active_medium_worker()
                if active_medium is None:
                    # The UI default is Accurate. Prewarm the Accurate-affine process
                    # so the first default request does not pay a profile-switch cost.
                    active_medium = self.accurate
                    self._start_worker_with_safe_fallback(active_medium)
            except Exception:
                self.fast.stop()
                self.medium.stop()
                self.accurate.stop()
                self.started = False
                raise
            self.started = True
            return {
                "fast": fast_info,
                "active_medium_role": active_medium.role,
                "medium": (
                    dict(self.medium.ready_info)
                    if self.medium.is_alive()
                    else {"profile_inactive": True}
                ),
                "accurate": (
                    dict(self.accurate.ready_info)
                    if self.accurate.is_alive()
                    else {"profile_inactive": True}
                ),
            }

    def close(self) -> None:
        with self.start_lock:
            self.fast.stop()
            self.medium.stop()
            self.accurate.stop()
            self.started = False
        with self.cancel_lock:
            self.cancelled_request_ids.clear()

    def cancel_request(self, request_id: str) -> bool:
        """Mark an interactive request superseded and interrupt its active worker."""
        request_id = str(request_id or "")
        if not request_id:
            return False
        with self.cancel_lock:
            self.cancelled_request_ids.add(request_id)
        interrupted = False
        for worker in (self.fast, self.medium, self.accurate):
            interrupted = worker.interrupt_request(request_id) or interrupted
        return interrupted

    def _is_request_cancelled(self, request_id: str) -> bool:
        with self.cancel_lock:
            return str(request_id or "") in self.cancelled_request_ids

    def _clear_request_cancelled(self, request_id: str) -> None:
        with self.cancel_lock:
            self.cancelled_request_ids.discard(str(request_id or ""))

    def status(self) -> dict[str, Any]:
        active_medium = self._active_medium_worker()
        return {
            "active_medium_role": active_medium.role if active_medium is not None else None,
            "fast": {
                "pid": self.fast.pid,
                "alive": self.fast.is_alive(),
                "generation": self.fast.generation,
                "cpu_threads": self.fast.cpu_threads,
                "safe_mode": self.fast.safe_mode,
            },
            "medium": {
                "pid": self.medium.pid,
                "alive": self.medium.is_alive(),
                "generation": self.medium.generation,
                "cpu_threads": self.medium.cpu_threads,
                "safe_mode": self.medium.safe_mode,
            },
            "accurate": {
                "pid": self.accurate.pid,
                "alive": self.accurate.is_alive(),
                "generation": self.accurate.generation,
                "cpu_threads": self.accurate.cpu_threads,
                "safe_mode": self.accurate.safe_mode,
            },
        }

    def _dispatch_small_predict(
        self,
        raw: bytes,
        options: dict[str, Any],
        request_id: str,
        subrequest_id: str,
    ) -> list[dict[str, Any]]:
        """Route tiny annotation glyphs to the already isolated Small worker."""
        timeout = _positive_float(
            os.environ.get("MIKE_OCR_GLYPH_WORKER_TIMEOUT"),
            10.0,
        )
        crop_request_id = subrequest_id or f"{request_id}:glyph"
        if not self.fast.is_alive():
            # Fast/Small is only a refinement helper for Medium profiles. If its
            # predictor is unavailable, keep the main OCR result instead of failing
            # the whole page.
            return []
        return self.fast.predict_crop_once(
            raw,
            options,
            crop_request_id,
            timeout,
        )

    def recognize(
        self,
        raw: bytes,
        profile: str | None,
        request_id: str,
        *,
        interlinear_refine: bool | None = None,
    ) -> WorkerResult:
        request_id = str(request_id or "")
        if self._is_request_cancelled(request_id):
            self._clear_request_cancelled(request_id)
            raise PPOCRWorkerCancelled(f"request {request_id} was superseded before inference")
        normalized = str(profile or "accurate").strip().lower()
        is_fast = normalized in {"fast", "极速"}
        if is_fast and not self.fast.is_alive():
            try:
                self._start_worker_with_safe_fallback(self.fast)
            except PPOCRWorkerUnavailable as exc:
                print(
                    f"[PP-OCRv6] request {request_id}: 极速模式不可用，"
                    f"自动回退到均衡模式（{exc.error_type or type(exc).__name__}）。",
                    flush=True,
                )
                normalized = "balanced"
                is_fast = False
        worker = self.fast if is_fast else self._activate_profile_worker(normalized)
        if is_fast:
            default_timeout = 12.0
            default_hard_timeout = 25.0
            safe_timeout = 20.0
            safe_hard_timeout = 35.0
            timeout = _positive_float(os.environ.get("MIKE_OCR_FAST_WORKER_TIMEOUT"), default_timeout)
            hard_timeout = _positive_float(
                os.environ.get("MIKE_OCR_FAST_WORKER_HARD_TIMEOUT"),
                default_hard_timeout,
            )
        elif normalized in {"balanced", "均衡"}:
            # Ordinary Balanced pages usually finish quickly, but high-resolution
            # pages can remain CPU-active well past the 45s cap. Keep the inactivity
            # guard for genuine stalls and allow these long-running pages a bounded
            # 75s window; the browser request timeout is 125s for this profile.
            default_timeout = 32.0
            default_hard_timeout = 75.0
            safe_timeout = 50.0
            safe_hard_timeout = 70.0
            timeout = _positive_float(os.environ.get("MIKE_OCR_BALANCED_WORKER_TIMEOUT"), default_timeout)
            hard_timeout = _positive_float(
                os.environ.get("MIKE_OCR_BALANCED_WORKER_HARD_TIMEOUT"),
                default_hard_timeout,
            )
        else:
            # Accurate now owns a dedicated four-thread Medium process. The prior
            # one-thread configuration was stable but needlessly slow (about 58–65s
            # on the user's 656x1640 page). Four-thread isolated runs complete the
            # quality sample in about 19s; retain the one-thread path only as an
            # emergency fallback after an actual worker failure.
            # Healthy real-page Accurate runs are usually about 16-22s, but a large
            # page can legitimately take longer while Paddle is still consuming CPU.
            # Allow one active attempt to extend to the absolute 70s bound; the
            # inactivity guard still terminates a stalled process. Medium timeouts
            # are never retried inside the same HTTP request.
            default_timeout = 24.0
            default_hard_timeout = 70.0
            safe_timeout = 55.0
            safe_hard_timeout = 70.0
            timeout = _positive_float(os.environ.get("MIKE_OCR_ACCURATE_WORKER_TIMEOUT"), default_timeout)
            hard_timeout = _positive_float(
                os.environ.get("MIKE_OCR_ACCURATE_WORKER_HARD_TIMEOUT"),
                default_hard_timeout,
            )
        stall_timeout = _positive_float(
            os.environ.get("MIKE_OCR_WORKER_STALL_TIMEOUT"),
            12.0,
        )

        last_error: PPOCRWorkerError | None = None
        for attempt in range(2):
            using_safe_mode = worker.safe_mode
            attempt_timeout = safe_timeout if using_safe_mode else timeout
            attempt_hard_timeout = safe_hard_timeout if using_safe_mode else hard_timeout
            try:
                result = worker.recognize_once(
                    raw,
                    normalized,
                    request_id,
                    attempt_timeout,
                    attempt_hard_timeout,
                    stall_timeout,
                    small_predict_handler=(
                        self._dispatch_small_predict
                        if worker in {self.medium, self.accurate}
                        else None
                    ),
                    interlinear_refine=interlinear_refine,
                )
                result.retried = attempt > 0
                if not is_fast and result.soft_timeout_extended:
                    print(
                        f"[PP-OCRv6-WORKER] request {request_id} completed after the soft "
                        f"limit with CPU progress; keeping {worker.role} pid={worker.pid} warm",
                        flush=True,
                    )
                self._clear_request_cancelled(request_id)
                return result
            except PPOCRWorkerTimeout as exc:
                if self._is_request_cancelled(request_id):
                    self._clear_request_cancelled(request_id)
                    raise PPOCRWorkerCancelled(f"request {request_id} was superseded") from exc
                last_error = exc
                if attempt != 0 or not exc.retryable:
                    break
                if is_fast:
                    if not using_safe_mode and worker.cpu_threads > 1:
                        print(
                            f"[PP-OCRv6-WORKER] request {request_id} failed in "
                            f"{worker.cpu_threads}-thread mode; switching {worker.role} to "
                            f"one-thread safe mode and retrying once: {exc}",
                            flush=True,
                        )
                        worker.switch_to_safe_mode()
                        continue
                    break
                # Never hide a complete second Medium inference inside one interactive
                # HTTP request. The timed-out process is already stopped by
                # recognize_once(); the next user request will start a fresh
                # profile-affine worker. This caps Accurate at ~30s instead of ~80s.
                print(
                    f"[PP-OCRv6-WORKER] request {request_id} timed out in profile-affine "
                    f"{worker.role}; no transparent Medium retry will be performed: {exc}",
                    flush=True,
                )
                break
            except PPOCRWorkerUnavailable as exc:
                if self._is_request_cancelled(request_id):
                    self._clear_request_cancelled(request_id)
                    raise PPOCRWorkerCancelled(f"request {request_id} was superseded") from exc
                last_error = exc
                if attempt != 0:
                    break
                if is_fast:
                    if not using_safe_mode:
                        print(
                            f"[PP-OCRv6-WORKER] request {request_id} lost the "
                            f"{worker.role} worker; switching to one-thread safe mode "
                            f"and retrying once: {exc}",
                            flush=True,
                        )
                        worker.switch_to_safe_mode()
                    else:
                        print(
                            f"[PP-OCRv6-WORKER] safe-mode worker unavailable for "
                            f"request {request_id}; restarting once: {exc}",
                            flush=True,
                        )
                        worker.restart(cpu_threads=1)
                    continue
                print(
                    f"[PP-OCRv6-WORKER] request {request_id} lost the profile-affine "
                    f"{worker.role} process; restarting the same profile once: {exc}",
                    flush=True,
                )
                self._start_worker_with_safe_fallback(worker)
                continue
        assert last_error is not None
        self._clear_request_cancelled(request_id)
        raise last_error


_POOL: PPOCRWorkerPool | None = None
_POOL_LOCK = threading.RLock()


def get_ppocr_worker_pool(start: bool = True) -> PPOCRWorkerPool:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = PPOCRWorkerPool()
        if start:
            _POOL.start()
        return _POOL


def shutdown_ppocr_worker_pool() -> None:
    global _POOL
    with _POOL_LOCK:
        pool = _POOL
        _POOL = None
    if pool is not None:
        pool.close()


atexit.register(shutdown_ppocr_worker_pool)
