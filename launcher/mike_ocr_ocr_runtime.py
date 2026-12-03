# -*- coding: utf-8 -*-
"""Frozen entry point for the external local PP-OCRv6 runtime."""

from __future__ import annotations

import multiprocessing
import os
import runpy
import sys
from pathlib import Path


os.environ.setdefault("PYTHONNOUSERSITE", "1")


def _configure_paddle_graph_compatibility() -> None:
    """Choose graph-cache format from this sidecar's bundled Paddle version."""
    if not getattr(sys, "frozen", False):
        return

    version = ""
    try:
        from importlib.metadata import version as distribution_version

        for distribution in ("paddlepaddle-gpu", "paddlepaddle"):
            try:
                version = distribution_version(distribution)
                if version:
                    break
            except Exception:
                continue
    except Exception:
        pass

    # Paddle 3.0 requires int32 strides/paddings in the converted model cache;
    # newer Paddle versions require the native int64 graph attributes.
    use_compatibility = version.startswith("3.0.")
    os.environ["PPOCR_V6_PADDLE30_COMPAT"] = "1" if use_compatibility else "0"
    print(
        f"[MODEL] Paddle {version or 'unknown'}: using "
        f"{'paddle30-compatible' if use_compatibility else 'native'} model cache",
        flush=True,
    )


def _runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parents[1]


def main() -> int:
    multiprocessing.freeze_support()
    _configure_paddle_graph_compatibility()
    root = _runtime_root()
    for candidate in (root, root / "guji_ocr", root / "batch_ocr"):
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
    server = root / "guji_ocr" / "services" / "ocr_server.py"
    if not server.is_file():
        raise FileNotFoundError(f"External OCR server is missing: {server}")
    runpy.run_path(str(server), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
