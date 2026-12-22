# 门户登录与接口笔记

> 2026-12-22 在真实环境核对过的事实。学校可能调整；代码报字段错误时，先运行
> `uv run python scripts/inspect_portal.py` 重新核对，再对照本文修改。
> 标注「来自参考仓库」的条目是校友项目里的结论，本次联调没有直接验证。

## 1. 统一身份认证（CAS）

- 登录页：`GET https://ca.muc.edu.cn/zfca/login?service=https://my.muc.edu.cn/user/simpleSSOLogin`
  （未登录访问 `https://my.muc.edu.cn/page/11` 也会跳到这里）
- 页面是服务端渲染的模板，登录需要的值都在里面：

  | 值 | 位置 | 备注 |
  | --- | --- | --- |
  | `flowId` | `<input name="flowId" value="flow-…">` | 每次加载都变 |
  | SM2 公钥 | 脚本里的 `"publicKey":"BLMm…"` | base64，65 字节非压缩点 `04‖X‖Y`；**会轮换**，必须每次解析，不能写死（两个参考仓库里写死的兜底公钥已与线上不同） |
  | 验证码 | `#captchaParent` 默认 `display:none` | 正常登录 `captcha` 传空字符串即可 |
  | 错误信息 | `var error = null;` | 登录失败时服务端渲染成 `var error = "…";` |
  | 多因素验证 | `var mfaType = null;` | 同上；非空表示需要短信等额外验证 |

- **不要用关键词匹配「验证码」来判断失败原因**：登录页本来就一直有「验证码」「短信」字样，会误报。读上面两个模板槽位。
- 提交：`POST` 同一 URL，`application/x-www-form-urlencoded`，字段：
  `username`、`password`（SM2 密文的 base64）、`loginType=username_password`、`flowId`、`captcha=""`、`delegator=""`、
  `tokenCode=""`、`continue=""`、`asserts=""`、`submit=登录`、`pageFrom=""`。
- 密码加密：`gmssl.sm2.CryptSM2(private_key="unused", public_key=<X+Y 的 hex>, mode=1)`，`encrypt(utf-8 字节)` 后 base64。
  `mode=1` 即 C1C3C2 结构，与门户前端 `sm2.encrypt` 一致；密文长度 = 64 + 32 + 明文字节数。
- 成功后是一串 302（带 ticket），最终落在 `my.muc.edu.cn`。**落回门户且状态 200 不等于登录成功**（公钥错了也会这样），
  必须再调一次门户接口确认会话。
- CAS 侧会话（`SSO_TGC`）仍有效时，GET 登录页会直接 302 回门户，可免密续期。
- 缓存到的 Cookie（8 个）：`sso.locale`、`JSESSIONID`×2、`SSO_TGC`、`nginx`，以及 3 个名为 `Path` 的
  （服务端 Set-Cookie 写法不规范所致，无害）。域名：`.muc.edu.cn`、`ca.muc.edu.cn`、`my.muc.edu.cn`。
- 会话时长：参考仓库作者注明「不到一天就过期」；本次只实测了 15 分钟内可复用，没测上界。程序按「随时可能过期」处理。
- 会话失效的标志：响应正文开头含 `error_comsys_session_invalid`，HTTP 状态仍是 200。（来自参考仓库，本次未遇到）

## 2. 门户通知接口

都需要登录后的 Cookie，并带 AJAX 头：

```
X-Requested-With: XMLHttpRequest
Referer: https://my.muc.edu.cn/page/11
Content-Type: application/x-www-form-urlencoded; charset=UTF-8
```

### 2.1 列表

`POST https://my.muc.edu.cn/comsys-portal-notice-web/getNoticeByPage`

表单：`currentPage`（从 1 起）、`pageSize`（实测 50 可用）、`type`（**可选**）。

响应结构：

```jsonc
{
  "state": true,
  "msg": "success",
  "datas": {
    "tables": [ /* 通知，字段见下表 */ ],
    "page": { "currentPage": 1, "pageSize": 50, "total": 45776, "totalCounts": 916 /* 总页数 */, "...": "..." }
  }
}
```

- **不带 `type` 返回全部类型的合并列表**，按 `notice_release_time` 严格倒序（实测跨 4 页 200 条无违例），所以可以按时间窗口提前停止翻页。
- 带 `type` 只返回该类型。用 `type` 参数探测 0~120，有效的只有 11 个；但合并列表里还有 **`9980 学术信息`，用 `type` 参数查不到**。
  本项目因此改走合并列表，再按 `notice_type` / `notice_type_name` 过滤。
- 同一条通知可能在合并列表里出现多次：例如一篇校园新闻同时挂在 `9 校园新闻` 和 `1 新华网` 下，`notice_id` 不同、标题和链接相同。
  要按「标题 + 日期」去重，而且去重集合要包含已入库的记录（否则下一轮会把另一个 id 当成新通知，见 docs/pitfalls.md）。
- 信息量：最近 200 条约覆盖 13 天，活动报道约占三分之一。按当前 `.env` 的排除范围，每天大约 8 条需要写要点。

列表项字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `notice_id` | int | 主键（代码里统一转成字符串） |
| `notice_title` | str | |
| `notice_type` / `notice_type_name` | int / str | 类型编号与官方名称 |
| `notice_release_time` | str | `YYYY-MM-DD HH:MM`，分钟精度 |
| `notice_first_time` / `notice_create_time` | str | 首次发布 / 创建时间 |
| `notice_content` | str | 完整正文 HTML，列表里就有 |
| `notice_link` | str 或 None | 跳转链接（微信公众号、校内新闻站等） |
| `notice_link_state` | int | **不可靠**：多数链接型通知为 1，但也有链接型通知为 0 |
| `notice_deadline` | str | 毫秒时间戳**字符串**。96 条非活动报道里只有 2 条有值，且都与正文的办事截止日无关——是发布者设置的展示期限，不是截止日期 |
| `organization_name` | str | 发文单位；新闻类常是占位符「暂无数据」 |
| `notice_stick`、`notice_source`、`notice_receive`… | | 与本项目无关 |

链接型通知（只标注、不整理）的判定：`notice_link` 非空 **且** 正文无有效文字 **且** 无图片。

### 2.2 详情

`POST https://my.muc.edu.cn/comsys-portal-notice-web/getNotice`，表单 `notice_id`。

响应 `datas.notice_info`，比列表项多出附件列表：

```jsonc
"notice_annext": [
  {
    "notice_annex_id": "37b6dfbc-…",
    "notice_annex_name": "附件1：….xls",
    "notice_annex_path": "/data/notice_upload_file/…",
    "suffix": "xls",
    "type": "1,2"
  }
]
```

列表项里**没有** `notice_annext`，要拿附件名必须调详情。另有 `user_name`（发布人姓名，个人信息，不要写进日报）、`home_url` 等。

### 2.3 正文图片

- 正文 HTML 里的图片地址形如
  `http://my.muc.edu.cn:80/comsys-portal-notice-web/upload/ueditor/<日期>/<uuid>.jpg`（扩展名大小写不定）。
- 原样请求会 **301 到明文的 `http://my.muc.edu.cn/...`**，拿到的是 HTML；把 scheme 换成 `https`、去掉 `:80` 后直接 200 返回图片。
- 单张可达 2MB 以上，常见的是整页截图（竖长图）。**必须切片而不是缩小**，否则表格小字不可读（见 docs/pitfalls.md）。

### 2.4 附件下载

`GET https://my.muc.edu.cn/comsys-portal-notice-web/download?id=<notice_annex_id>&notice_id=<notice_id>`。
（来自参考仓库；本项目不下载附件，未实测。）

### 2.5 通知的网页地址

`https://my.muc.edu.cn/page/11#/print?type=<notice_type>&notice_id=<notice_id>&show_type=1`。
（来自参考仓库；`#` 之后是前端路由，服务端无法验证。日报里的「原文」链接用的是这个格式。）

## 3. 类型一览（2026-12-22 探测）

| type | 名称 | 总条数 | 当前 `.env` |
| --- | --- | ---: | --- |
| 1 | 新华网 | 2570 | 已排除 |
| 3 | 民委要闻 | 682 | 已排除 |
| 4 | 时政头条 | 12901 | 已排除 |
| 5 | 办公通知 | 2398 | 收录 |
| 6 | 教学通知 | 2736 | 收录 |
| 8 | 科研通知 | 1064 | 收录 |
| 9 | 校园新闻 | 1281 | 收录 |
| 10 | 就业信息 | 1045 | 收录 |
| 11 | 公示公告 | 2447 | 收录 |
| 32 | 学工通知 | 1498 | 收录 |
| 36 | 活动报道 | 12923 | 已排除 |
| 9980 | 学术信息 | — | 收录（仅合并列表可见，按 type 查不到） |

排除范围由 `.env` 的 `MUC_EXCLUDE_TYPES` / `MUC_EXCLUDE_NAMES` / `MUC_TYPES` 控制；`uv run muc-daily types` 可重新探测
（它也会扫合并列表的前几页，把按 type 查不到的类型一并列出来）。

## 4. 核对脚本

`scripts/inspect_portal.py` 只读地打印列表项与详情的字段名、类型和截断后的值（不打印 Cookie 和发布人姓名）：

```bash
uv run python scripts/inspect_portal.py          # 字段结构
uv run python scripts/inspect_portal.py --types  # 另外探测有效的类型编号
```
