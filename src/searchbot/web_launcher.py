from __future__ import annotations

import os
import sys
import multiprocessing

from searchbot.web_app import main


def run() -> None:
    try:
        multiprocessing.freeze_support()
    except Exception:
        pass
    try:
        multiprocessing.set_start_method("spawn", force=False)
    except Exception:
        pass
    try:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass
    try:
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass
    try:
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "0")
    except Exception:
        pass
    main()


if __name__ == "__main__":
    run()
