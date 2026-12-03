"""Optional, disclosed startup counts: timestamp only; server derives source IP.

No report is sent until the user has opted in AND a real ingestion URL has been
configured. The admin dashboard URL is not an ingestion endpoint.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import threading
from urllib.parse import urlsplit

import requests

NOTICE_VERSION = 1
PROCESS_STARTED_AT = datetime.now(timezone.utc).isoformat(timespec='seconds')
# Fill only after the server owner confirms/deploys the receiving route.
INGEST_URL = ''


def preference_path():
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    return Path(base) / 'MikeOCR' / 'startup-statistics.json'


def read_preference():
    try:
        value = json.loads(preference_path().read_text(encoding='utf-8'))
        return (isinstance(value, dict) and value.get('enabled') is True
                and value.get('notice_version') == NOTICE_VERSION)
    except (OSError, ValueError, TypeError):
        return False


def configured_endpoint():
    value = os.environ.get('MIKE_OCR_STARTUP_STATS_URL', INGEST_URL).strip()
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or parsed.hostname != 'admin.gjmi.cn'
                or parsed.port not in (None, 443) or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path.rstrip('/') in ('', '/api/admin')
                or not parsed.path.startswith('/api/')):
            return ''
    except ValueError:
        return ''
    return value


class StartupStatistics:
    def __init__(self):
        self._lock = threading.Lock()
        self._attempted = False
        self._thread = None

    def status(self):
        return {'enabled': read_preference(), 'configured': bool(configured_endpoint()),
                'notice_version': NOTICE_VERSION}

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('统计开关必须为布尔值')
        path = preference_path()
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + '.' + secrets.token_hex(6) + '.tmp')
            try:
                temporary.write_text(json.dumps({'enabled': enabled, 'notice_version': NOTICE_VERSION}), encoding='utf-8')
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        if enabled:
            self.start()
        return self.status()

    def start(self):
        """At most one daemon request per host process; no retry/offline queue."""
        endpoint = configured_endpoint()
        with self._lock:
            if self._attempted or not endpoint or not read_preference():
                return False
            if os.environ.get('MIKE_OCR_NO_WINDOW') == '1' or os.environ.get('MIKE_OCR_TEST_INSTANCE_SUFFIX'):
                return False
            self._attempted = True
            self._thread = threading.Thread(target=self._send, args=(endpoint,),
                                            daemon=True, name='MikeOCR-startup-statistics')
            try:
                self._thread.start()
            except RuntimeError:
                return False
        return True

    def _send(self, endpoint):
        # Re-check preference in case it was switched off before the worker ran.
        if not read_preference():
            return
        try:
            with requests.Session() as session:
                # Do not inherit .netrc credentials, proxy credentials, cookies,
                # account sessions or a machine-specific User-Agent.
                session.trust_env = False
                session.headers.clear()
                session.headers.update({'User-Agent': 'MikeOCR-StartupStatistics',
                                        'Accept': 'application/json'})
                with session.post(endpoint, json={'started_at': PROCESS_STARTED_AT},
                                  timeout=(1.5, 2.0), allow_redirects=False, verify=True,
                                  stream=True):
                    pass
        except Exception:
            # Optional delivery never reaches startup/UI error handling. There
            # is no persisted payload, retry loop, or shutdown wait.
            return


_REPORTER = StartupStatistics()


def reporter():
    return _REPORTER
