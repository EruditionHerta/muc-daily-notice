"""正文图片下载与整理：只保留 Agent 能直接读的 PNG/JPEG；过长的图（整页截图、扫描件）
不缩小而是沿长边切片，保证表格小字可读。"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import re
from pathlib import Path

from PIL import Image

from .models import ImageRef, Notice
from .portal import PortalClient

logger = logging.getLogger(__name__)

_READABLE = {"PNG": ".png", "JPEG": ".jpg"}
_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9_-]+")


def safe_filename(name: str) -> str:
    cleaned = _UNSAFE_CHARS.sub("_", name).strip("_")
    return cleaned[:64] or "notice"


def decode_data_uri(uri: str) -> bytes | None:
    """解析 data:image/...;base64,... 形式的内嵌图片。"""
    try:
        head, _, payload = uri.partition(",")
        if "base64" not in head:
            return None
        return base64.b64decode(payload)
    except (ValueError, TypeError):
        return None


def normalize(data: bytes, max_side: int) -> list[tuple[bytes, str]]:
    """校验是图片并整理成 Agent 可直接读的 PNG/JPEG；返回若干片 (内容, 扩展名)。

    长边超过 max_side 的图（常见于整页截图、扫描件）不做等比缩小——缩小会让表格小字
    变得不可读——而是沿长边切片，每片保持原分辨率，片与片之间留一点重叠以免表格行被切断。
    """
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            fmt, size, mode = im.format, im.size, im.mode
            if fmt in _READABLE and (not max_side or max(size) <= max_side):
                return [(data, _READABLE[fmt])]
            has_alpha = mode in ("RGBA", "LA") or (mode == "P" and "transparency" in im.info)
            # with 块退出后 im 会被销毁，所以转换必须在块内完成
            base = im.convert("RGBA" if has_alpha else "RGB")
    except Exception:  # noqa: BLE001 - 不是图片或已损坏
        return []
    if base.mode == "RGBA":
        def encode(tile: Image.Image) -> tuple[bytes, str]:
            buf = io.BytesIO()
            tile.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), ".png"
    else:
        def encode(tile: Image.Image) -> tuple[bytes, str]:
            buf = io.BytesIO()
            tile.save(buf, format="JPEG", quality=90, optimize=True)
            return buf.getvalue(), ".jpg"
    return [encode(tile) for tile in _tiles(base, max_side)]


def _tiles(im: Image.Image, max_side: int) -> list[Image.Image]:
    w, h = im.size
    if not max_side or max(w, h) <= max_side:
        return [im]
    overlap = 40  # 相邻切片重叠像素，避免表格行正好被切开
    if h >= w:  # 竖长图：横切成若干段
        count = -(-h // max_side)
        step = h / count
        boxes = [
            (0, max(0, int(i * step) - overlap), w, min(h, int((i + 1) * step) + overlap))
            for i in range(count)
        ]
    else:  # 横长图：竖切成若干段
        count = -(-w // max_side)
        step = w / count
        boxes = [
            (max(0, int(i * step) - overlap), 0, min(w, int((i + 1) * step) + overlap), h)
            for i in range(count)
        ]
    tiles = [im.crop(box) for box in boxes]
    # 长图末尾常有大段空白，全白切片不值得让 Agent 再读一遍（但至少保留一片）
    kept = [tile for tile in tiles if not _is_blank(tile)]
    return kept or tiles[:1]


def _is_blank(tile: Image.Image, ratio: float = 0.0005) -> bool:
    """非白像素占比低于 ratio（约等于不到 7 个汉字）即视为空白切片。"""
    hist = tile.convert("L").histogram()
    ink = sum(hist[:215])
    return ink <= tile.width * tile.height * ratio


async def download_images(
    portal: PortalClient,
    notice: Notice,
    urls: list[str],
    images_dir: Path,
    root: Path,
    max_side: int,
) -> tuple[list[ImageRef], list[str]]:
    """下载一条通知的全部正文图片；返回 (成功的引用, 失败说明)。"""
    images_dir.mkdir(parents=True, exist_ok=True)
    refs: list[ImageRef] = []
    errors: list[str] = []

    async def one(idx: int, url: str) -> None:
        try:
            if url.startswith("data:"):
                data = decode_data_uri(url)
            else:
                data = await portal.fetch_bytes(url)
            tiles = normalize(data, max_side) if data else []
            if not tiles:
                raise ValueError("内容不是可识别的图片")
        except Exception as exc:  # noqa: BLE001 - 单张失败不影响其他
            errors.append(f"图片{idx} 下载或解析失败（{type(exc).__name__}），要点里请注明需查看原文")
            logger.warning("图片下载失败 notice=%s url=%s：%s", notice.notice_id, url[:120], exc)
            return
        total = len(tiles)
        for part, (content, ext) in enumerate(tiles, start=1):
            stem = f"{safe_filename(notice.notice_id)}_{idx:02d}"
            if total > 1:
                stem += f"_{part:02d}"
            path = images_dir / f"{stem}{ext}"
            path.write_bytes(content)
            rel = os.path.relpath(path, root).replace("\\", "/")
            refs.append(
                ImageRef(
                    index=idx,
                    path=rel,
                    source_url=url,
                    part=part,
                    parts=total,
                )
            )

    await asyncio.gather(*(one(i, u) for i, u in enumerate(urls, start=1)))
    refs.sort(key=lambda r: (r.index, r.part))
    return refs, errors
