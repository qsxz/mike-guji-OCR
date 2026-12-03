"""Open the reader in its dedicated pywebview window."""
from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _write_signal(path: str | None, content: str) -> None:
    if not path:
        return
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + f".{os.getpid()}.tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, destination)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open the standalone MikeOCR reader window")
    parser.add_argument("url")
    parser.add_argument("--ready-file")
    parser.add_argument("--error-file")
    parser.add_argument("--pid-file")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if not args.url.strip():
        parser.error("url must not be empty")
    _write_signal(args.pid_file, str(os.getpid()))
    try:
        from mike_ocr_app_launcher import _open_reader_window

        def signal_loaded() -> None:
            _write_signal(args.ready_file, "ready")

        _open_reader_window(args.url.strip(), on_loaded=signal_loaded)
        return 0
    except Exception as exc:
        _write_signal(args.error_file, f"{type(exc).__name__}: {exc}")
        print(f"Could not start the standalone pywebview reader: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
