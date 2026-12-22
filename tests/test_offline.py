"""离线自测：用假的门户接口跑通 任务包 → 要点回写 → 日报渲染 → 去重，不访问网络。"""
from __future__ import annotations

import asyncio
import io
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image

from muc_daily.config import Settings
from muc_daily.pipeline import fetch, render, status
from muc_daily.portal import PortalClient
from muc_daily.state import State
from muc_daily.timeutil import now_cn
from muc_daily.workspace import read_summaries


def _png(color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), color).save(buf, format="PNG")
    return buf.getvalue()


class FakePortal(PortalClient):
    """绕过登录的假接口：直接返回内存里的通知与图片。"""

    def __init__(self, items: list[dict], images: dict[str, bytes]) -> None:  # 不调用父类 __init__
        self.items = items
        self.images = images

    async def iter_list(self, *, since_dt, until_dt, page_size):
        for item in self.items:
            yield item

    async def fetch_detail(self, notice_id: str) -> dict:
        return next(i for i in self.items if str(i["notice_id"]) == notice_id).get("info", {})

    async def fetch_bytes(self, url: str) -> bytes:
        return self.images[url]


def _items(now) -> list[dict]:
    stamp = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    deadline = str(int((now + timedelta(days=9)).replace(hour=0, minute=0).timestamp() * 1000))
    body = (
        "<p>各位师生：</p><p>接种安排如下，请带上证件。</p>"
        "<table><tr><td>日期</td><td>地点</td></tr><tr><td>12月23日</td><td>校医院</td></tr></table>"
        '<p><img src="http://my.muc.edu.cn:80/comsys-portal-notice-web/upload/x.jpg"></p>'
    )
    return [
        {
            "notice_type": 5,
            "notice_id": 360541,
            "notice_title": "关于流感疫苗接种的通知",
            "notice_type_name": "办公通知",
            "notice_release_time": stamp,
            "notice_content": body,
            "notice_link": None,
            "notice_deadline": deadline,
            "organization_name": "校医院",
            "info": {
                "notice_content": body,
                "notice_deadline": deadline,
                "organization_name": "校医院",
                "notice_annext": [
                    {"notice_annex_name": "知情同意书.pdf", "suffix": "pdf", "notice_annex_id": "x1"}
                ],
            },
        },
        {
            "notice_type": 6,
            "notice_id": 360542,
            "notice_title": "关于开展某项目报名的通知",
            "notice_type_name": "教学通知",
            "notice_release_time": stamp,
            "notice_content": "<p>详情请点击链接</p>",
            "notice_link": "https://jwc.muc.edu.cn/xyz",
            "info": {"notice_content": "<p>详情请点击链接</p>", "notice_link_state": "1"},
        },
        {
            "notice_type": 36,  # 活动报道：默认排除
            "notice_id": 360543,
            "notice_title": "某活动报道",
            "notice_type_name": "活动报道",
            "notice_release_time": stamp,
            "notice_content": "",
            "notice_link": "https://mp.weixin.qq.com/s/xxx",
            "info": {},
        },
        {  # 链接型通知的另一种形态：link_state=0，但有链接且正文为空
            "notice_type": 4,
            "notice_id": 360544,
            "notice_title": "时政头条某篇",
            "notice_type_name": "时政头条",
            "notice_release_time": stamp,
            "notice_content": "",
            "notice_link": "http://paper.people.com.cn/rmrb/xyz",
            "notice_link_state": "0",
            "info": {},
        },
        {  # 与 360544 同一条新闻挂在另一个类型下：按 标题+日期 去重
            "notice_type": 1,
            "notice_id": 360545,
            "notice_title": "时政头条某篇",
            "notice_type_name": "新华网",
            "notice_release_time": stamp,
            "notice_content": "",
            "notice_link": "http://paper.people.com.cn/rmrb/xyz",
            "info": {},
        },
        {  # 合并列表里才有、type 参数查不到的类型：要收录
            "notice_type": 9980,
            "notice_id": 360546,
            "notice_title": "某学术讲座预告",
            "notice_type_name": "学术信息",
            "notice_release_time": stamp,
            "notice_content": "<p>讲座时间：12月24日 14:00，地点：文华楼。</p>",
            "notice_link": None,
            "info": {},
        },
    ]


@pytest.fixture
def env(tmp_path: Path):
    now = now_cn()
    settings = Settings(
        username="u", password="p", data_dir=tmp_path / "data", root=tmp_path
    )
    portal = FakePortal(
        _items(now),
        {"https://my.muc.edu.cn/comsys-portal-notice-web/upload/x.jpg": _png()},
    )
    return settings, portal, now.strftime("%Y-%m-%d")


def test_full_round_trip(env, capsys):
    settings, portal, today = env
    work = settings.work_dir / today

    assert asyncio.run(fetch(settings, date=None, lookback_days=1, portal=portal)) == 0
    tasks = (work / "TASKS.md").read_text(encoding="utf-8")
    assert "关于流感疫苗接种的通知" in tasks
    assert "【图片1】" in tasks and "校医院" in tasks  # 矢量表格转成了文本
    assert "发文单位：校医院" in tasks and "门户有效期至" in tasks
    assert "知情同意书.pdf" in tasks
    assert "某学术讲座预告" in tasks  # 合并列表里才有的类型也收录
    assert "bbb2" not in tasks and "360542" not in tasks.split("**正文：**")[0]  # 站外链接不交给 Agent
    assert "某活动报道" not in tasks  # 活动报道已过滤
    assert (work / "images" / "360541_01.png").exists()
    assert str((work / "images" / "360541_01.png").resolve()) in tasks  # 图片以绝对路径给出
    assert "## notice:360541" in (work / "summaries.template.md").read_text(encoding="utf-8")

    counts = State(settings.db_path).open().status_counts()
    assert counts == {"pending": 2, "external": 2}  # 学术信息 + 办公通知 待摘要；两条站外链接

    # 要点没写全 → render 拒绝
    (work / "summaries.md").write_text("", encoding="utf-8")
    assert render(settings, date=None, allow_missing=False, keep_work=False) == 2
    assert not (settings.digest_dir / f"{today}.md").exists()

    # Agent 回写要点（标题级别、id 后多写文字都要认）
    (work / "summaries.md").write_text(
        "\ufeff# 摘要\n\n### notice: 360541 流感疫苗\n- 12月23日 校医院接种\n- 带证件\n\n"
        "## notice:360546\n12月24日 14:00 文华楼，学术讲座。\n",
        encoding="utf-8",
    )
    assert read_summaries(work / "summaries.md") == {
        "360541": "- 12月23日 校医院接种\n- 带证件",
        "360546": "12月24日 14:00 文华楼，学术讲座。",
    }
    assert render(settings, date=None, allow_missing=False, keep_work=False) == 0

    digest = (settings.digest_dir / f"{today}.md").read_text(encoding="utf-8")
    assert "## 办公通知（1）" in digest and "## 教学通知（1）" in digest and "## 学术信息（1）" in digest
    assert "站外链接" in digest and "https://jwc.muc.edu.cn/xyz" in digest
    assert "- 12月23日 校医院接种" in digest and "校医院" in digest
    assert "截止 20" not in digest  # notice_deadline 是展示期限，不在日报里当截止时间显示
    assert "12月24日 14:00 文华楼，学术讲座。" in digest  # 单行要点补列表符号
    assert "- 12月24日 14:00 文华楼" in digest
    assert "附件" in digest and "知情同意书.pdf" in digest
    assert "活动报道" not in digest
    assert digest.count("时政头条某篇") == 1  # 去重后只剩一条
    assert not work.exists()  # 图片与工作目录已清理
    assert f"[{today}]({today}.md)" in (settings.digest_dir / "README.md").read_text(encoding="utf-8")

    # 再抓一次：全部已入库，不应重复
    assert asyncio.run(fetch(settings, date=None, lookback_days=1, portal=portal)) == 0
    assert "没有新通知" in capsys.readouterr().out
    assert State(settings.db_path).open().status_counts() == {"done": 2, "external": 2}


def test_allow_missing_marks_skipped(env):
    settings, portal, today = env
    asyncio.run(fetch(settings, date=None, lookback_days=1, portal=portal))
    assert render(settings, date=None, allow_missing=True, keep_work=True) == 0
    digest = (settings.digest_dir / f"{today}.md").read_text(encoding="utf-8")
    assert "未生成要点" in digest
    assert (settings.work_dir / today).exists()  # --keep-work
    assert State(settings.db_path).open().status_counts() == {"skipped": 2, "external": 2}


def test_status_offline(env, capsys):
    """status 传 check_session=False 时绝不触网（有凭据时默认会尝试登录）。"""
    settings, _, today = env
    assert asyncio.run(status(settings, check_session=False)) == 0
    out = capsys.readouterr().out
    assert "全部类型" in out and "待写要点 0" in out and "工作目录：无" in out
    asyncio.run(fetch(settings, date=None, lookback_days=1, portal=env[1]))
    assert asyncio.run(status(settings, check_session=False)) == 0
    out = capsys.readouterr().out
    assert f"{today}  待写要点 2 条" in out and "待写要点 2" in out and "站外链接 2" in out


def test_login_failure_description_uses_error_slot():
    from muc_daily.auth import MucAuth

    class Resp:
        url = "https://ca.muc.edu.cn/zfca/login?service=x"
        status_code = 200
        text = '<span>验证码</span><script>var error = "用户名或密码错误";\n</script>'

    assert "用户名或密码错误" in MucAuth._describe_failure(Resp())
    Resp.text = '<script>var error = null;\nvar mfaType = "sms";\n</script>'
    assert "多因素验证" in MucAuth._describe_failure(Resp())


def test_portal_image_url_is_upgraded_to_https():
    from muc_daily.content import portal_https

    assert portal_https("http://my.muc.edu.cn:80/a/b.jpg?q=1") == "https://my.muc.edu.cn/a/b.jpg?q=1"
    assert portal_https("http://other.muc.edu.cn/a.jpg") == "http://other.muc.edu.cn/a.jpg"


def test_short_image_kept_as_is():
    from muc_daily.images import normalize

    data = _png()
    assert normalize(data, 2500) == [(data, ".png")]


def test_long_image_is_tiled_not_shrunk():
    """整页截图/扫描件不能缩小（表格小字会看不清），要沿长边原分辨率切片。"""
    from muc_daily.images import normalize

    buf = io.BytesIO()
    canvas = Image.new("RGB", (1200, 7000), (255, 255, 255))
    for y in range(50, 6950, 12):  # 贯穿全高的深色横线，模拟每一片都有表格内容
        for x in range(100, 1100, 2):
            canvas.putpixel((x, y), (0, 0, 0))
    canvas.save(buf, format="JPEG")
    tiles = normalize(buf.getvalue(), 2500)
    assert len(tiles) == 3
    sizes = [Image.open(io.BytesIO(content)).size for content, _ in tiles]
    assert all(w == 1200 for w, _ in sizes)  # 宽度保持原分辨率
    assert max(h for _, h in sizes) <= 2500 + 80
    assert sum(h for _, h in sizes) >= 7000  # 覆盖整图（含重叠）


def test_blank_tiles_are_dropped():
    """长图末尾的大段空白不应生成切片让 Agent 白读一遍。"""
    from muc_daily.images import normalize

    buf = io.BytesIO()
    canvas = Image.new("RGB", (1200, 7000), (255, 255, 255))
    for y in range(100, 900, 4):  # 只在顶部画一些深色横线，模拟一小段内容
        for x in range(100, 1100):
            canvas.putpixel((x, y), (0, 0, 0))
    canvas.save(buf, format="JPEG")
    assert len(normalize(buf.getvalue(), 2500)) == 1


def test_adjacent_bold_tags_are_merged():
    """Word 粘贴来的 <b>202</b><b>6</b><b>年</b> 不能转成 **202****6****年** 这种碎片。"""
    from muc_daily.content import extract_body

    html = "<p><b>202</b><b>6</b><b>年</b><b>12</b>月<b>25</b>日报名</p>"
    assert extract_body(html).body_md == "**2026年12**月**25**日报名"
