"""中央民族大学信息门户通知日报：抓取 → Agent 读图写要点 → 渲染每日 Markdown 日报。"""

__version__ = "0.1.0"


def main() -> None:
    """控制台入口（pyproject 的 [project.scripts]）。"""
    from .cli import main as cli_main

    raise SystemExit(cli_main())
