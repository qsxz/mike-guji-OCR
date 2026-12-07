# -*- coding: utf-8 -*-
"""Windows SAPI speech bridge used by the embedded WebView2 reader."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import secrets
import threading
from collections import deque
from typing import Any
from urllib.parse import urlsplit


_LOGIN_WINDOW_LOCK = threading.RLock()
_LOGIN_WINDOW = None
DESKTOP_LOGIN_ENABLED = False
CLOSE_TO_TRAY_DEFAULT = True


def _desktop_prefs_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "MikeOCR" / "desktop-prefs.json"


def _load_desktop_prefs() -> dict[str, Any]:
    try:
        value = json.loads(_desktop_prefs_path().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_close_to_tray() -> bool:
    """关闭按钮行为：默认只缩到托盘，用户可在系统配置里取消。"""
    value = _load_desktop_prefs().get("close_to_tray", CLOSE_TO_TRAY_DEFAULT)
    return bool(value) if isinstance(value, bool) else CLOSE_TO_TRAY_DEFAULT


def save_close_to_tray(enabled: bool) -> bool:
    """Persist the 系统配置 choice. Returns the stored value.

    Written by the reader page through the local HTTP bridge because the embedded
    WebView's pywebview API is not always injected before the page scripts run.
    """
    value = bool(enabled)
    path = _desktop_prefs_path()
    try:
        data = _load_desktop_prefs()
        data["close_to_tray"] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        # Persisting the preference must never break the current session.
        pass
    return value


class _LoginWindowApi:
    """Small account window bridge used only to close after sign-in."""

    def __init__(self) -> None:
        # pywebview recursively inspects public, non-callable API attributes.
        # Keep the native Window private or its .NET AccessibilityObject graph
        # is traversed recursively while the login page initializes.
        self._window = None

    def close_login_window(self) -> bool:
        window = self._window
        if window is None:
            return False
        try:
            window.destroy()
            return True
        except Exception:
            return False


def _centered_login_window_position(webview: Any, width: int, height: int) -> tuple[int | None, int | None]:
    """Center the login window over the active main reader window."""
    try:
        main_window = next(
            window for window in webview.windows
            if getattr(window, "uid", None) == "master"
        )
        native = getattr(main_window, "native", None)
        bounds = getattr(native, "Bounds", None)
        if bounds is None:
            return None, None

        scale = float(getattr(native, "_scale", 1.0) or 1.0)
        physical_width = width * scale
        physical_height = height * scale
        x = bounds.X + max(0, (bounds.Width - physical_width) / 2)
        y = bounds.Y + max(0, (bounds.Height - physical_height) / 2)
        return round(x / scale), round(y / scale)
    except Exception:
        # pywebview will use its default centered placement if the reader
        # window bounds are not available yet.
        return None, None


class WindowsSpeechApi:
    """Expose Windows System.Speech voices and playback controls to pywebview."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._synth: Any = None
        self._synthesizer_type: Any = None
        self._object_type: Any = None
        self._active_prompt: Any = None
        self._run_id: str | None = None
        self._latest_run_session: str | None = None
        self._latest_run_sequence = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=512)
        self._load_error = ""
        self._load_warning_reported = False
        self._main_window = None
        self._main_close_approved = False
        self._main_close_pending = False
        self._close_to_tray = load_close_to_tray()
        try:
            from .cloud_auth_webview import start_auth_gateway, install_webview_auth_gate
            start_auth_gateway()
            install_webview_auth_gate()
        except Exception:
            # 登录网关不可用时，WebView 仍可进入本地离线工作模式。
            pass

    def open_login_window(self, url: Any) -> dict[str, Any]:
        """Open the account page in a separate, windowed WebView2 popup."""
        if not DESKTOP_LOGIN_ENABLED:
            return {"ok": False, "error": "桌面版登录功能暂时关闭"}
        global _LOGIN_WINDOW
        target = str(url or "")
        try:
            parts = urlsplit(target)
            if not (
                parts.scheme == "http"
                and parts.hostname == "127.0.0.1"
                and parts.port == 6790
                and parts.path == "/login"
                and not parts.username
                and not parts.password
            ):
                return {"ok": False, "error": "登录地址无效"}
        except (TypeError, ValueError):
            return {"ok": False, "error": "登录地址无效"}

        with _LOGIN_WINDOW_LOCK:
            import webview

            x, y = _centered_login_window_position(webview, 480, 590)
            if _LOGIN_WINDOW is not None:
                try:
                    _LOGIN_WINDOW.restore()
                    _LOGIN_WINDOW.resize(480, 590)
                    if x is not None and y is not None:
                        _LOGIN_WINDOW.move(x, y)
                    _LOGIN_WINDOW.show()
                    return {"ok": True, "reused": True}
                except Exception:
                    _LOGIN_WINDOW = None
            try:
                api = _LoginWindowApi()
                window = webview.create_window(
                    "米壳 OCR · 账号登录",
                    url=target,
                    width=480,
                    height=590,
                    x=x,
                    y=y,
                    min_size=(420, 540),
                    maximized=False,
                    fullscreen=False,
                    resizable=True,
                    confirm_close=False,
                    background_color="#f5f0e5",
                    js_api=api,
                )
                api._window = window
                _LOGIN_WINDOW = window

                def clear_login_window(*_args: Any) -> None:
                    global _LOGIN_WINDOW
                    with _LOGIN_WINDOW_LOCK:
                        if _LOGIN_WINDOW is window:
                            _LOGIN_WINDOW = None

                window.events.closed += clear_login_window
                return {"ok": True, "reused": False}
            except Exception as exc:
                return {"ok": False, "error": f"登录小窗创建失败：{type(exc).__name__}"}

    def confirm_main_window_close(self) -> bool:
        """Close the main reader after the in-page OCR-result confirmation."""
        window = self._main_window
        if window is None:
            return False
        self._main_close_approved = True
        self._main_close_pending = False
        try:
            window.destroy()
            return True
        except Exception:
            self._main_close_approved = False
            return False

    def cancel_main_window_close(self) -> bool:
        """Allow the reader's next native close request after the user cancels."""
        self._main_close_pending = False
        return True

    @property
    def close_to_tray_enabled(self) -> bool:
        # Read the persisted value on demand: the reader page saves it through the
        # local HTTP bridge, which cannot reach this instance directly.
        return load_close_to_tray()

    def set_close_to_tray(self, enabled: Any) -> dict[str, Any]:
        """Save the 系统配置 option that decides what the window close button does.

        True  → only hide the main window; double-click the tray icon to restore.
        False → closing the window quits the app (running screenshot OCR still
                keeps the process in the tray, matching the documented exception).
        """
        value = save_close_to_tray(bool(enabled))
        self._close_to_tray = value
        return {"ok": True, "closeToTray": value}

    def _ensure_synthesizer(self) -> Any:
        if os.name != "nt":
            raise RuntimeError("Windows 原生语音仅在 Windows 上可用")
        if self._synth is not None:
            return self._synth
        if self._load_error:
            raise RuntimeError(self._load_error)
        try:
            import clr

            # Some Python.NET/.NET Framework combinations do not resolve this
            # framework assembly by its short name even though it is installed
            # in the GAC. Load the GAC file explicitly first, then retain the
            # normal name-based path as a fallback for other Windows installs.
            windir = Path(os.environ.get("WINDIR") or r"C:\Windows")
            gac_root = windir / "Microsoft.NET" / "assembly" / "GAC_MSIL" / "System.Speech"
            gac_assemblies = sorted(gac_root.glob("*/System.Speech.dll"), reverse=True)
            if gac_assemblies and hasattr(clr, "AddReferenceToFileAndPath"):
                try:
                    clr.AddReferenceToFileAndPath(str(gac_assemblies[0]))
                except Exception:
                    clr.AddReference("System.Speech")
            else:
                clr.AddReference("System.Speech")
            from System import Object
            from System.Speech.Synthesis import SpeechSynthesizer

            synth = SpeechSynthesizer()
            synth.SpeakProgress += self._on_speak_progress
            synth.SpeakCompleted += self._on_speak_completed
            self._synthesizer_type = SpeechSynthesizer
            self._object_type = Object
            self._synth = synth
            return synth
        except Exception as exc:
            self._load_error = f"Windows 原生语音初始化失败：{type(exc).__name__}: {exc}"
            raise RuntimeError(self._load_error) from exc

    def get_voices(self) -> list[dict[str, str]]:
        """Return installed Chinese Windows speech voices."""
        with self._lock:
            try:
                synth = self._ensure_synthesizer()
                voices: list[dict[str, str]] = []
                for installed in synth.GetInstalledVoices():
                    try:
                        if not installed.Enabled:
                            continue
                        info = installed.VoiceInfo
                        culture = str(info.Culture.Name or "")
                        if not culture.lower().startswith("zh-"):
                            continue
                        voices.append({
                            "name": str(info.Name or "Windows 中文语音"),
                            "culture": culture,
                        })
                    except Exception:
                        continue
                return voices
            except Exception:
                # Voice enumeration is an optional startup capability. Web Speech
                # voices are the normal fallback in environments without pythonnet
                # or SAPI; keep the runtime log free of expected-downgrade noise.
                self._load_warning_reported = True
                return []

    @staticmethod
    def _rate_to_sapi(rate: Any) -> int:
        try:
            multiplier = float(rate)
        except (TypeError, ValueError):
            multiplier = 1.0
        if not math.isfinite(multiplier) or multiplier <= 0:
            multiplier = 1.0
        # SAPI exposes a -10..10 rate scale. A log mapping uses that range for
        # the UI's supported 0.5x..2x interval and keeps 1x at SAPI's default.
        return max(-10, min(10, int(round(10 * math.log(multiplier, 2)))))

    def speak(self, run_id: Any, text: Any, voice_name: Any, rate: Any = 1.0) -> dict[str, Any]:
        """Start one text chunk asynchronously; progress is returned by get_events."""
        run_key = str(run_id or "")
        content = str(text or "")
        if not run_key or not content:
            return {"ok": False, "error": "朗读内容为空"}
        if len(content) > 12000:
            return {"ok": False, "error": "单段朗读文字过长"}

        with self._lock:
            run_identity = self._parse_run_identity(run_key)
            if run_identity is not None:
                run_session, run_sequence = run_identity
                if self._latest_run_session != run_session:
                    if (self._latest_run_session is not None
                            and self._session_order(run_session) <= self._session_order(self._latest_run_session)):
                        return {"ok": False, "error": "朗读请求已取消"}
                    self._latest_run_session = run_session
                    self._latest_run_sequence = 0
                if run_sequence < self._latest_run_sequence:
                    return {"ok": False, "error": "朗读请求已取消"}
                self._latest_run_session = run_session
                self._latest_run_sequence = max(self._latest_run_sequence, run_sequence)
            try:
                synth = self._ensure_synthesizer()
                # Invalidate the old prompt before cancelling it so its delayed
                # completion event cannot advance the current OCR reading run.
                self._run_id = None
                self._active_prompt = None
                synth.SpeakAsyncCancelAll()
                synth.Rate = self._rate_to_sapi(rate)
                selected_name = str(voice_name or "").strip()
                if selected_name:
                    synth.SelectVoice(selected_name)
                self._events.clear()
                self._run_id = run_key
                self._active_prompt = synth.SpeakAsync(content)
                return {"ok": True}
            except Exception as exc:
                self._run_id = None
                self._active_prompt = None
                message = f"Windows 原生语音朗读失败：{type(exc).__name__}: {exc}"
                self._append_event({"type": "error", "message": message}, run_key)
                return {"ok": False, "error": message}

    def get_events(self, run_id: Any) -> list[dict[str, Any]]:
        run_key = str(run_id or "")
        with self._lock:
            if run_key != self._run_id:
                return []
            events = list(self._events)
            self._events.clear()
            return events

    def pause(self) -> dict[str, Any]:
        with self._lock:
            try:
                synth = self._ensure_synthesizer()
                synth.Pause()
                return {"ok": True}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def resume(self) -> dict[str, Any]:
        with self._lock:
            try:
                synth = self._ensure_synthesizer()
                synth.Resume()
                return {"ok": True}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    def cancel(self, run_id: Any = None) -> dict[str, Any]:
        with self._lock:
            run_identity = self._parse_run_identity(str(run_id or ""))
            if run_identity is not None:
                run_session, run_sequence = run_identity
                if self._latest_run_session != run_session:
                    if (self._latest_run_session is not None
                            and self._session_order(run_session) <= self._session_order(self._latest_run_session)):
                        return {"ok": False, "error": "朗读请求已取消"}
                    self._latest_run_session = run_session
                    self._latest_run_sequence = run_sequence
                else:
                    if run_sequence < self._latest_run_sequence:
                        return {"ok": False, "error": "朗读请求已取消"}
                    self._latest_run_sequence = max(self._latest_run_sequence, run_sequence)
            self._run_id = None
            self._active_prompt = None
            self._events.clear()
            try:
                if self._synth is not None:
                    self._synth.SpeakAsyncCancelAll()
                return {"ok": True}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

    @staticmethod
    def _parse_run_identity(run_id: str) -> tuple[str, int] | None:
        try:
            session, sequence = str(run_id).rsplit(":", 1)
            if not session:
                return None
            return session, int(sequence)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _session_order(session: str) -> int:
        try:
            return int(str(session).split("-", 1)[0])
        except (TypeError, ValueError):
            return 0

    def _append_event(self, event: dict[str, Any], run_id: str) -> None:
        self._events.append(dict(event, runId=run_id))

    def _matches_active_prompt(self, event_args: Any) -> bool:
        prompt = self._active_prompt
        if prompt is None:
            return False
        try:
            event_prompt = event_args.Prompt
            if self._object_type is not None:
                return bool(self._object_type.ReferenceEquals(prompt, event_prompt))
            return bool(prompt.Equals(event_prompt))
        except Exception:
            try:
                return bool(prompt == event_args.Prompt)
            except Exception:
                return False

    def _on_speak_progress(self, _sender: Any, event_args: Any) -> None:
        with self._lock:
            if not self._run_id or not self._matches_active_prompt(event_args):
                return
            try:
                char_index = int(event_args.CharacterPosition)
                char_length = int(event_args.CharacterCount)
            except Exception:
                return
            self._append_event({
                "type": "boundary",
                "charIndex": char_index,
                "charLength": max(1, char_length),
            }, self._run_id)

    def _on_speak_completed(self, _sender: Any, event_args: Any) -> None:
        with self._lock:
            if not self._run_id or not self._matches_active_prompt(event_args):
                return
            run_key = self._run_id
            if bool(getattr(event_args, "Cancelled", False)):
                self._append_event({"type": "cancelled"}, run_key)
            else:
                self._append_event({"type": "end"}, run_key)
            self._active_prompt = None

