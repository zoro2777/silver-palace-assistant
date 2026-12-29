from __future__ import annotations

import traceback

from sp_assistant.cli import main
from sp_assistant.core.paths import get_runtime_root


def _entry() -> int:
    try:
        return main()
    except Exception:
        try:
            log_dir = get_runtime_root() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise


if __name__ == "__main__":
    raise SystemExit(_entry())

