#!/usr/bin/env python
"""
prefetch_model.py — download the pinned BGE model into EMBEDDING_CACHE_DIR (plan task 5.10).

Run at build time (the Railway build command), so a start never downloads on a request. It loads the model through the same code the app uses, so it fails (and the build fails)
when the downloaded snapshot is not the pinned revision or has the wrong size: a deployed instance never starts with a
different model from the one the corpus was embedded with (arch ADR-11).

    python scripts/prefetch_model.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core.embedder import FastEmbedEmbedder  # noqa: E402


def main() -> int:
    started = time.monotonic()
    embedder = FastEmbedEmbedder(local_files_only=False)
    vector = embedder.embed_query("warm up")
    identity = embedder.identity
    print(
        f"model {identity.model} at {identity.revision}: {len(vector)} dimensions, {time.monotonic() - started:.1f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
