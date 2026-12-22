"""让 `python -m muc_daily` 与 `uv run muc-daily` 等价。"""

from .cli import main

raise SystemExit(main())
