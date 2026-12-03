# -*- coding: utf-8 -*-
"""Local validation and HTTPS forwarding for desktop feedback."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import requests


FEEDBACK_URL = "https://admin.gujimi.cn/api/desktop/feedback"
FEEDBACK_URL_ENV = "MIKE_OCR_FEEDBACK_URL"
FEEDBACK_CONFIG_NAME = "feedback_endpoint.json"
FEEDBACK_HISTORY_URL = "https://ocr.gujimi.cn/api/feedback/mine"
FEEDBACK_HISTORY_URL_ENV = "MIKE_OCR_FEEDBACK_HISTORY_URL"
MAIN_HTML = "reader/米壳OCR古籍智能整理系统.html"
_VERSION_PATTERN = re.compile(r'id="aboutVersion">(V[0-9]+(?:\.[0-9]+)*)<')
_CAPABILITIES_CACHE: tuple[float, dict[str, Any]] | None = None


def feedback_url() -> str:
    """Return the feedback receiver, allowing the OCR site backend to take over.

    Order: MIKE_OCR_FEEDBACK_URL -> %LOCALAPPDATA%/MikeOCR/feedback_endpoint.json
    -> the existing 米壳总后台 endpoint. Only https URLs (or loopback http for
    local tests) are accepted, so a bad configuration cannot downgrade privacy.
    """
    candidate = os.environ.get(FEEDBACK_URL_ENV, "").strip()
    if not candidate:
        data_dir = os.environ.get("LOCALAPPDATA", "").strip()
        if data_dir:
            config_path = Path(data_dir).expanduser() / "MikeOCR" / FEEDBACK_CONFIG_NAME
            try:
                data = json.loads(config_path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    candidate = str(data.get("url") or "").strip()
            except (OSError, ValueError, TypeError):
                candidate = ""
    if not candidate:
        return FEEDBACK_URL
    try:
        from urllib.parse import urlsplit
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        loopback = host in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme == "https" and host and not parsed.username and not parsed.password:
            return candidate
        if parsed.scheme == "http" and loopback and not parsed.username and not parsed.password:
            return candidate
    except ValueError:
        pass
    return FEEDBACK_URL


def feedback_history_url() -> str:
    """Return the optional signed-in user's feedback history endpoint.

    The public desktop submit endpoint intentionally accepts POST only.  Reply
    history is therefore a separate, account-authenticated endpoint.  Keep it
    configurable because older deployments did not expose this read route yet.
    """
    candidate = os.environ.get(FEEDBACK_HISTORY_URL_ENV, "").strip()
    if not candidate:
        data_dir = os.environ.get("LOCALAPPDATA", "").strip()
        if data_dir:
            config_path = Path(data_dir).expanduser() / "MikeOCR" / FEEDBACK_CONFIG_NAME
            try:
                data = json.loads(config_path.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    candidate = str(data.get("history_url") or "").strip()
            except (OSError, ValueError, TypeError):
                candidate = ""
    if not candidate:
        candidate = FEEDBACK_HISTORY_URL
    try:
        from urllib.parse import urlsplit
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        loopback = host in {"127.0.0.1", "localhost", "::1"}
        if parsed.scheme == "https" and host and not parsed.username and not parsed.password:
            return candidate
        if parsed.scheme == "http" and loopback and not parsed.username and not parsed.password:
            return candidate
    except ValueError:
        pass
    return FEEDBACK_HISTORY_URL


def _main_html_candidates() -> list[Path]:
    candidates = [Path(__file__).resolve().parents[1] / MAIN_HTML]
    configured = os.environ.get("MIKE_OCR_APP_ROOT", "").strip()
    if configured:
        root = Path(os.path.expandvars(configured)).expanduser()
        candidates.extend((root / "guji_ocr" / MAIN_HTML, root / MAIN_HTML))
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.extend((Path(meipass) / "guji_ocr" / MAIN_HTML, Path(meipass) / MAIN_HTML))
    executable_dir = Path(sys.executable).resolve().parent
    candidates.extend((executable_dir / "guji_ocr" / MAIN_HTML, executable_dir / MAIN_HTML))
    return candidates


def read_app_version() -> str:
    """Read the release version from the project's existing About constant."""
    for path in _main_html_candidates():
        try:
            match = _VERSION_PATTERN.search(path.read_text(encoding="utf-8-sig"))
            if match:
                return match.group(1)
        except OSError:
            continue
    raise RuntimeError("无法从主界面 About 版本字段读取软件版本")


def read_runtime_capabilities() -> dict[str, Any]:
    global _CAPABILITIES_CACHE
    now = __import__("time").monotonic()
    if _CAPABILITIES_CACHE and now - _CAPABILITIES_CACHE[0] < 60:
        return dict(_CAPABILITIES_CACHE[1])
    port = os.environ.get("MIKE_OCR_PORT", os.environ.get("OCR_PORT", "8082"))
    try:
        port_number = int(port)
        if not 1 <= port_number <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        port_number = 8082
    try:
        response = requests.get(
            f"http://127.0.0.1:{port_number}/api/runtime-capabilities",
            timeout=0.45,
            verify=True,
        )
        if response.status_code == 200:
            data = response.json()
            result = data if isinstance(data, dict) else {}
            _CAPABILITIES_CACHE = (now, result)
            return dict(result)
    except (requests.RequestException, ValueError, TypeError):
        pass
    return {}


def read_local_auth_identity(port: int = 6790) -> dict[str, Any]:
    """Read the already active local cloud-auth session; never initiate login."""
    try:
        response = requests.get(
            f"http://127.0.0.1:{int(port)}/api/cloud/session",
            timeout=0.45,
            verify=True,
        )
        data = response.json()
        if isinstance(data, dict) and data.get("logged_in") is True:
            return data
    except (requests.RequestException, ValueError, TypeError):
        pass
    try:
        from batch_ocr.paddleocr_ui import cloud_auth
        session = cloud_auth._active_session()
        if not isinstance(session, dict) or not session.get("sid"):
            return {}
        email = str(session.get("email") or "").strip()
        return {
            "logged_in": True,
            "email": email,
            "uid": "",
            "user": {"email": email} if email else {},
        }
    except Exception:
        return {}


def fetch_feedback_history(*, identity: dict[str, Any] | None = None) -> tuple[dict[str, Any], int]:
    """Fetch replies when the account service exposes the optional read API.

    A missing/unauthenticated route is treated as an empty result so opening
    the About panel never blocks the reader or shows a misleading network error.
    """
    identity = identity if isinstance(identity, dict) else {}
    if identity.get("logged_in") is not True:
        return {"ok": True, "rows": [], "available": False}, 200
    # Reuse the existing account gateway session when the optional route is
    # hosted by the OCR account service.  The session value itself is never
    # returned to the browser or written into feedback history.
    try:
        from batch_ocr.paddleocr_ui import cloud_auth
        session = cloud_auth._active_session()
        if session:
            data, status, _ = cloud_auth._remote_request(
                "GET", "/api/feedback/mine", sid=str(session.get("sid") or ""),
                cookie_name=str(session.get("cookie_name") or "sid"),
            )
            if status == 200 and isinstance(data, dict):
                rows = data.get("rows") if isinstance(data.get("rows"), list) else []
                return {"ok": bool(data.get("ok", True)), "rows": [row for row in rows if isinstance(row, dict)], "available": True}, status
            if status in (401, 403, 404, 405):
                return {"ok": True, "rows": [], "available": False}, 200
    except Exception:
        pass
    try:
        response = requests.get(
            feedback_history_url(),
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
            timeout=2.0,
            verify=True,
        )
    except requests.RequestException:
        return {"ok": True, "rows": [], "available": False}, 200
    if response.status_code in (401, 403, 404, 405):
        return {"ok": True, "rows": [], "available": False}, 200
    try:
        data = response.json()
    except (ValueError, TypeError):
        return {"ok": True, "rows": [], "available": False}, 200
    if not isinstance(data, dict):
        return {"ok": True, "rows": [], "available": False}, 200
    rows = data.get("rows")
    if not isinstance(rows, list):
        rows = data.get("feedback") if isinstance(data.get("feedback"), list) else []
    clean_rows = [row for row in rows if isinstance(row, dict)]
    return {"ok": bool(data.get("ok", True)), "rows": clean_rows, "available": True}, response.status_code


def edition_from_capabilities(capabilities: dict[str, Any]) -> str:
    """Use the same runtime-capability/device test as the OCR availability UI."""
    if not capabilities.get("localOcrAvailable"):
        return "cpu"
    device = str(
        capabilities.get("localOcrDevice")
        or capabilities.get("localOcrResolvedDevice")
        or capabilities.get("resolved_device")
        or ""
    ).strip().lower()
    try:
        gpu_count = int(capabilities.get("localOcrGpuCount", capabilities.get("gpu_count", 0)) or 0)
    except (TypeError, ValueError):
        gpu_count = 0
    has_gpu = device.startswith("gpu") or (
        bool(capabilities.get("localOcrCudaAvailable", capabilities.get("cuda_available")))
        and gpu_count > 0
    )
    return "gpu" if has_gpu else "cpu"


def feedback_meta(
    module: str,
    *,
    identity: dict[str, Any] | None = None,
    saved_meta: dict[str, Any] | None = None,
) -> dict[str, str]:
    if module not in {"guji_ocr", "single_ocr", "batch"}:
        raise ValueError("反馈入口标识无效")
    saved_meta = saved_meta if isinstance(saved_meta, dict) else {}
    capabilities = read_runtime_capabilities()
    saved_edition = saved_meta.get("edition")
    edition = saved_edition if saved_edition in {"gpu", "cpu"} else edition_from_capabilities(capabilities)
    saved_version = saved_meta.get("app_version")
    app_version = str(saved_version) if isinstance(saved_version, str) and re.fullmatch(r"V\d+(?:\.\d+)*", saved_version) else read_app_version()
    meta = {
        "app_version": app_version,
        "edition": edition,
        "platform": "windows",
        "module": module,
    }
    identity = identity if isinstance(identity, dict) else {}
    user = identity.get("user") if isinstance(identity.get("user"), dict) else {}
    logged_in = identity.get("logged_in") is True
    email = str(user.get("email") or user.get("username") or identity.get("email") or "").strip()
    uid = str(user.get("uid") or user.get("id") or user.get("user_id") or identity.get("uid") or "").strip()
    if logged_in:
        if email:
            meta["user"] = email[:120]
        if uid:
            meta["uid"] = uid[:120]
    elif saved_meta.get("user") or saved_meta.get("uid"):
        # Preserve identity metadata already captured in an offline queue.
        if saved_meta.get("user"):
            meta["user"] = str(saved_meta["user"])[:120]
        if saved_meta.get("uid"):
            meta["uid"] = str(saved_meta["uid"])[:120]
    return meta


def _local_error(message: str, status: int) -> tuple[dict[str, Any], int]:
    return {"ok": False, "error": message}, status


def submit_feedback(
    data: Any,
    *,
    module: str,
    identity: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:
    if not isinstance(data, dict):
        return _local_error("请求数据无效", 400)
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return _local_error("反馈内容不能为空", 400)
    content = content.strip()
    if len(content) > 2000:
        return _local_error("反馈内容不能超过2000字", 400)
    email = data.get("email")
    if email is not None:
        if not isinstance(email, str):
            return _local_error("联系方式格式无效", 400)
        email = email.strip()
        if len(email) > 120:
            return _local_error("联系方式不能超过120字", 400)
    else:
        email = ""

    try:
        meta = feedback_meta(module, identity=identity, saved_meta=data.get("meta"))
    except (RuntimeError, ValueError) as exc:
        return _local_error(str(exc), 500)

    payload: dict[str, Any] = {"content": content, "meta": meta}
    identity = identity if isinstance(identity, dict) else {}
    identity_user = identity.get("user") if isinstance(identity.get("user"), dict) else {}
    saved_meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    logged_email = str(
        identity_user.get("email") or identity_user.get("username")
        or identity.get("email") or saved_meta.get("user") or ""
    ).strip()
    contact = email or (logged_email if identity.get("logged_in") is True else "")
    if contact:
        payload["email"] = contact[:120]

    try:
        response = requests.post(
            feedback_url(),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=4.5,
            verify=True,
        )
    except requests.Timeout:
        return _local_error("提交超时，请检查网络连接", 504)
    except requests.RequestException:
        return _local_error("网络连接失败，请检查网络后重试", 502)

    try:
        result = response.json()
        if not isinstance(result, dict):
            result = {"ok": False, "error": "反馈服务返回格式无效"}
    except ValueError:
        result = {"ok": False, "error": "反馈服务暂时异常"}
    return result, int(response.status_code)
