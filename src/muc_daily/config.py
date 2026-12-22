"""配置读取：项目根目录的 .env + 环境变量。"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# 门户通知类型（type → 官方名称）。名称取自接口字段 notice_type_name；
# 编号是门户内部编码，学校可能调整，可用 `muc-daily types` 重新探测。
# 9980「学术信息」只在合并列表里出现，用 type 参数单独查不到。
KNOWN_TYPES: dict[int, str] = {
    1: "新华网",
    3: "民委要闻",
    4: "时政头条",
    5: "办公通知",
    6: "教学通知",
    8: "科研通知",
    9: "校园新闻",
    10: "就业信息",
    11: "公示公告",
    32: "学工通知",
    36: "活动报道",
    9980: "学术信息",
}

# 日报分组的顺序：事务通知在前，学术/就业次之，新闻资讯最后；未知类型排在末尾。
TYPE_ORDER: tuple[int, ...] = (5, 6, 8, 32, 11, 10, 9980, 9, 1, 3, 4)
# 默认排除「活动报道」：编号和名称双重匹配，学校调整编号时仍能按名称过滤
DEFAULT_EXCLUDE_TYPES: tuple[int, ...] = (36,)
DEFAULT_EXCLUDE_NAMES: tuple[str, ...] = ("活动报道",)


def find_project_root() -> Path:
    """从包所在目录向上找 pyproject.toml；找不到则退回当前工作目录。"""
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").exists():
            return parent
    return Path.cwd()


def _parse_list(raw: str | None, default: tuple, cast=str) -> tuple:
    if raw is None or not raw.strip():
        return default
    return tuple(cast(part) for part in re.split(r"[,，、;；\s]+", raw.strip()) if part)


def _int(env: dict[str, str], key: str, default: int) -> int:
    try:
        return int(env.get(key, "") or default)
    except ValueError:
        return default


def _float(env: dict[str, str], key: str, default: float) -> float:
    try:
        return float(env.get(key, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    username: str
    password: str
    data_dir: Path
    include_types: tuple[int, ...] = ()  # 为空 = 合并列表里的全部类型
    exclude_types: tuple[int, ...] = DEFAULT_EXCLUDE_TYPES
    exclude_names: tuple[str, ...] = DEFAULT_EXCLUDE_NAMES
    page_size: int = 50
    request_timeout: float = 20.0
    concurrency: int = 4
    image_max_side: int = 2500
    lookback_days: float = 1.0
    root: Path | None = None

    @property
    def has_credentials(self) -> bool:
        return bool(self.username and self.password)

    def accepts(self, type_id: int, type_name: str) -> bool:
        """这条通知的类型是否在抓取范围内。"""
        if type_id in self.exclude_types or type_name in self.exclude_names:
            return False
        return not self.include_types or type_id in self.include_types

    def describe_types(self) -> str:
        if self.include_types:
            return "、".join(f"{t} {KNOWN_TYPES.get(t, '?')}" for t in self.include_types)
        shown = [f"{t} {KNOWN_TYPES[t]}" for t in TYPE_ORDER if t not in self.exclude_types]
        return "全部类型（" + "、".join(shown) + "）"

    @property
    def session_dir(self) -> Path:
        return self.data_dir / ".session"

    @property
    def cookie_path(self) -> Path:
        return self.session_dir / "cookies.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "state.sqlite3"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"

    @property
    def digest_dir(self) -> Path:
        return self.data_dir / "digests"

    @classmethod
    def load(cls, project_root: Path | None = None) -> "Settings":
        root = project_root or find_project_root()
        load_dotenv(root / ".env")  # 已存在的环境变量优先，不被 .env 覆盖
        env = dict(os.environ)
        data_dir = Path(env["MUC_DATA_DIR"]).expanduser() if env.get("MUC_DATA_DIR") else root / "data"
        if not data_dir.is_absolute():
            data_dir = root / data_dir
        return cls(
            username=env.get("MUC_USERNAME", "").strip(),
            password=env.get("MUC_PASSWORD", "").strip(),
            data_dir=data_dir,
            include_types=_parse_list(env.get("MUC_TYPES"), (), int),
            exclude_types=_parse_list(env.get("MUC_EXCLUDE_TYPES"), DEFAULT_EXCLUDE_TYPES, int),
            exclude_names=_parse_list(env.get("MUC_EXCLUDE_NAMES"), DEFAULT_EXCLUDE_NAMES),
            page_size=max(1, _int(env, "MUC_PAGE_SIZE", 50)),
            request_timeout=_float(env, "MUC_REQUEST_TIMEOUT", 20.0),
            concurrency=max(1, _int(env, "MUC_CONCURRENCY", 4)),
            image_max_side=max(0, _int(env, "MUC_IMAGE_MAX_SIDE", 2500)),
            lookback_days=_float(env, "MUC_LOOKBACK_DAYS", 1.0),
            root=root,
        )
