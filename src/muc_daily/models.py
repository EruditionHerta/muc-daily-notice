"""数据模型。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Attachment:
    name: str
    suffix: str = ""
    annex_id: str = ""


@dataclass
class ImageRef:
    index: int  # 正文里的第几张图（对应正文占位【图片n】）
    path: str  # 相对项目根目录的 POSIX 风格路径
    source_url: str
    part: int = 1  # 长图切片时：第几片
    parts: int = 1  # 长图切片时：共几片

    @property
    def label(self) -> str:
        if self.parts > 1:
            return f"图片{self.index}（长图第 {self.part}/{self.parts} 段）"
        return f"图片{self.index}"


@dataclass
class Notice:
    notice_id: str
    type_id: int
    type_name: str
    title: str
    release_time: str  # 'YYYY-MM-DD HH:MM'，解析失败为空串
    web_url: str  # 门户原文链接（需登录）
    organization: str = ""  # 发文单位
    deadline: str = ""  # 接口给出的截止时间，没有则为空串
    is_external: bool = False
    external_url: str = ""
    body_md: str = ""
    images: list[ImageRef] = field(default_factory=list)
    image_total: int = 0  # 正文里的图片总数；大于 len(images) 说明有下载失败的
    attachments: list[Attachment] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 抓取过程中的异常，提示 Agent

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Notice":
        return cls(
            notice_id=str(data["notice_id"]),
            type_id=int(data["type_id"]),
            type_name=str(data.get("type_name", "")),
            title=str(data.get("title", "")),
            release_time=str(data.get("release_time", "")),
            organization=str(data.get("organization", "")),
            deadline=str(data.get("deadline", "")),
            web_url=str(data.get("web_url", "")),
            is_external=bool(data.get("is_external", False)),
            external_url=str(data.get("external_url", "")),
            body_md=str(data.get("body_md", "")),
            images=[
                ImageRef(
                    index=int(i["index"]),
                    path=str(i["path"]),
                    source_url=str(i.get("source_url", "")),
                    part=int(i.get("part", 1)),
                    parts=int(i.get("parts", 1)),
                )
                for i in data.get("images", [])
            ],
            image_total=int(data.get("image_total", 0)),
            attachments=[
                Attachment(
                    name=str(a.get("name", "")),
                    suffix=str(a.get("suffix", "")),
                    annex_id=str(a.get("annex_id", "")),
                )
                for a in data.get("attachments", [])
            ],
            notes=[str(n) for n in data.get("notes", [])],
        )
