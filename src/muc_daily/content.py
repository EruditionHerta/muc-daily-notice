"""正文 HTML → 给 Agent 阅读的轻量 Markdown；同时提取图片。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag
from markdownify import markdownify

from .auth import PORTAL_BASE_URL

IMG_MARK = "【图片{n}】"
# 懒加载图片的真实地址可能放在这些属性里
IMAGE_ATTRS = ("data-src", "data-original", "data-lazy-src", "src")
_MARK_PATTERN = re.compile(r"【图片(\d+)】")
_EMPTY_TABLE_HEADER = re.compile(r"^\|(\s*\|)+\s*$")
_TABLE_SEPARATOR = re.compile(r"^\|(\s*:?-+:?\s*\|)+\s*$")
_RULE_LINE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")


@dataclass
class BodyExtraction:
    body_md: str = ""
    image_urls: list[str] = field(default_factory=list)
    text_len: int = 0  # 去掉图片占位与链接地址后的正文字数


def is_http_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def portal_https(url: str) -> str:
    """门户正文图片常写成 http://my.muc.edu.cn:80/...，请求会 301 到明文地址；统一改成 https。"""
    parts = urlsplit(url)
    if parts.scheme == "http" and parts.hostname == "my.muc.edu.cn":
        return urlunsplit(("https", parts.hostname, parts.path, parts.query, parts.fragment))
    return url


def absolute_url(value: object, base: str = PORTAL_BASE_URL) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("data:"):
        return raw
    try:
        return urljoin(base, raw)
    except ValueError:
        return ""


def _image_source(img) -> str:
    for attr in IMAGE_ATTRS:
        value = str(img.get(attr) or "").strip()
        if value and not value.lower().startswith(("javascript:", "#")):
            return value
    return ""


def _tidy(md: str) -> str:
    lines = [line.replace("\u00a0", " ").rstrip() for line in md.splitlines()]
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # markdownify 给没有表头的 <table> 补了一个空表头，去掉更好读
        if (
            _EMPTY_TABLE_HEADER.match(line)
            and i + 1 < len(lines)
            and _TABLE_SEPARATOR.match(lines[i + 1])
        ):
            i += 2
            continue
        if _RULE_LINE.match(line):
            i += 1
            continue
        out.append(line)
        i += 1
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _merge_adjacent_bolds(soup: BeautifulSoup) -> None:
    """合并紧挨着的 <b>/<strong>。

    从 Word 粘贴来的正文常把一句话拆成 <b>202</b><b>6</b><b>年</b>…，转出来会变成
    `**202****6****年**` 这样的碎片，合并后才是一段完整的加粗。
    """
    changed = True
    while changed:
        changed = False
        for tag in soup.find_all(["b", "strong"]):
            nxt = tag.next_sibling
            if isinstance(nxt, Tag) and nxt.name in ("b", "strong"):
                for child in list(nxt.children):
                    tag.append(child.extract())
                nxt.decompose()
                changed = True


def extract_body(html: str, base_url: str = PORTAL_BASE_URL) -> BodyExtraction:
    """把正文 HTML 转成 Markdown，图片替换为【图片n】占位，并按顺序给出图片地址。"""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    _merge_adjacent_bolds(soup)

    image_urls: list[str] = []
    for idx, img in enumerate(soup.find_all("img"), start=1):
        src = _image_source(img)
        img.replace_with(soup.new_string(f"\n\n{IMG_MARK.format(n=idx)}\n\n"))
        url = absolute_url(src, base_url) if src else ""
        url = absolute_url(src, base_url) if src else ""
        if src.startswith("data:"):
            image_urls.append(src)
        elif is_http_url(url):
            image_urls.append(portal_https(url))

    md = markdownify(
        str(soup),
        heading_style="ATX",
        bullets="-",
        escape_asterisks=False,
        escape_underscores=False,
        escape_misc=False,
    )
    md = _tidy(md)
    plain = _MARK_PATTERN.sub("", md)
    plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", plain)  # 链接只留文字
    text_len = len(re.sub(r"[\s*#>|_-]", "", plain))
    return BodyExtraction(body_md=md, image_urls=image_urls, text_len=text_len)
