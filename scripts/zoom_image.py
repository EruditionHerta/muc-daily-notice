"""放大图片的局部区域，输出到系统临时目录并打印路径——给 Agent 读图看不清小字时用。

用法（在项目根目录）：
    uv run python scripts/zoom_image.py <图片路径> [--top 0.1] [--bottom 0.4] [--left 0] [--right 1] [--scale 2]

--top/--bottom/--left/--right 是裁剪区域占整图的比例（0~1），--scale 是放大倍数。
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from PIL import Image


def main() -> int:
    parser = argparse.ArgumentParser(description="裁剪并放大图片局部，便于读清小字")
    parser.add_argument("image", help="图片路径")
    parser.add_argument("--top", type=float, default=0.0, help="上边界比例，默认 0")
    parser.add_argument("--bottom", type=float, default=1.0, help="下边界比例，默认 1")
    parser.add_argument("--left", type=float, default=0.0, help="左边界比例，默认 0")
    parser.add_argument("--right", type=float, default=1.0, help="右边界比例，默认 1")
    parser.add_argument("--scale", type=float, default=2.0, help="放大倍数，默认 2")
    args = parser.parse_args()

    src = Path(args.image)
    if not src.is_file():
        print(f"✗ 找不到图片：{src}")
        return 1
    with Image.open(src) as im:
        im.load()
        w, h = im.size
        box = (
            int(w * max(0.0, args.left)),
            int(h * max(0.0, args.top)),
            int(w * min(1.0, args.right)),
            int(h * min(1.0, args.bottom)),
        )
        crop = im.convert("RGB").crop(box)
    if args.scale != 1:
        crop = crop.resize(
            (max(1, round(crop.width * args.scale)), max(1, round(crop.height * args.scale))),
            Image.LANCZOS,
        )
    out = Path(tempfile.gettempdir()) / f"muc_zoom_{src.stem}.png"
    crop.save(out)
    print(f"原图 {w}x{h}，裁剪区域 {box}，输出 {crop.width}x{crop.height}")
    print(out.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
