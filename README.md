# muc-daily · 中央民族大学信息门户通知日报

## 致谢

本项目站在以下两个项目的肩膀上，是对它们的**做减法**：

- https://github.com/KardeniaPoyu/astrbot_plugin_MUC_Notices
- https://github.com/MoMoJee/MucNoticeEngine

减去了机器人框架、常驻服务、视觉模型 API 与复杂配置，只保留一条最小链路：**登录抓取门户通知 → 交给任意多模态 Agent 读图写要点 → 生成每日 Markdown 日报**；账号密码与邮件推送都留给你和 AI 现场指定，不内置任何个人信息。

把[信息门户](https://my.muc.edu.cn/page/11#/notice/noticeList)的通知整理成**每日 Markdown 日报**。

**程序**负责登录、抓取、正文清洗、下载并切片图片、校验、渲染；**多模态 Agent**（ZCode、Claude Code、Codex、Cursor……
任何能读图的 Agent）负责读图、写要点。不依赖任何视觉模型 API。

| 你是谁 | 看哪里 |
| --- | --- |
| 想用起来 | 本文的「一键配置」「命令」「配置」 |
| 来跑每日流程的 Agent | [AGENTS.md](AGENTS.md)（操作手册，照做即可） |
| 要维护或改代码 | [docs/portal-notes.md](docs/portal-notes.md)（登录与接口事实）、[docs/pitfalls.md](docs/pitfalls.md)（踩坑与经验） |

## 它做了什么

- 抓取门户**合并列表**里的全部通知，按类型过滤。默认排除：活动报道、时政头条、新华网、民委要闻（可在 `.env` 调整）。
- 站外跳转的通知只标注链接；附件只标注名称，不下载。
- 正文里的图片（非矢量的表格、名单、日程）下载后交给 Agent 逐张读；长图按原分辨率切片，空白切片自动丢弃。
- 每天只留一份 `data/digests/YYYY-MM-DD.md`（要点 + 原文链接 + 附件/站外链接标注）和一份索引；图片用完即删。

## 一键配置

把下面这段提示词复制给任意多模态 AI Agent（WorkBuddy、Claude Code、Codex、Cursor 等），它会先向你索取必需信息，再自行完成配置并跑通，无需手动照着步骤操作：

```text
把这个仓库`https://github.com/EruditionHerta/muc-daily-notice`克隆下来

请阅读本仓库的 AGENTS.md，帮我从零配置并跑通 muc-daily：
1. 先向我询问三项必填信息：①中央民族大学统一身份认证账号和密码；②用户画像（年级、专业、当前阶段、关注方向等，用于邮件「与你相关」速览）；③如果使用 WorkBuddy 推送日报，还要问收件邮箱。我未提供的信息不要臆测，也不要套用默认值。
2. 参照 .env.example 创建 .env 并填入账号密码，用 uv sync 安装依赖，运行 status 验证登录。
3. 按 AGENTS.md 的每日流程走一遍 fetch → 读图 → 写要点 → render → status 自检，并汇报结果。
4. 若我已指定收件邮箱，按 AGENTS.md §1.5 把当日日报推送到该邮箱（发送前核对地址）。
```

------
**再往下的内容就不需要碳基人类管了，当然专业同学可以看一看** 

------

## 命令

两种入口等价：`uv run muc-daily <命令>`、`uv run python -m muc_daily <命令>`。

| 命令 | 作用 |
| --- | --- |
| `fetch` | 登录并抓取上次之后的新通知，生成 `data/work/<日期>/`（TASKS.md、图片、摘要模板） |
| `fetch --date 2026-12-20` | 补抓某一天发布的通知 |
| `fetch --days 3` | 首次运行时回看 3 天（默认 1 天） |
| `render` | 读取 `summaries.md`，生成日报与索引；缺要点会列出 id 并退出码 2。没有工作目录时刷新最近一份日报 |
| `render --allow-missing` | 允许个别通知没有要点（日报里标注「未生成要点」） |
| `render --keep-work` | 渲染后保留工作目录和图片（调试用） |
| `status` | 账号 / 会话 / 抓取类型 / 待处理情况 |
| `types` | 重新探测门户当前有效的通知类型（含只能在合并列表里看到的类型） |
| `login` / `logout` | 强制重新登录 / 删除 Cookie 缓存 |

辅助脚本：

| 脚本 | 作用 |
| --- | --- |
| `uv run python scripts/zoom_image.py <图片> --top 0.1 --bottom 0.4 --scale 2` | 裁剪并放大图片局部到系统临时目录（读图看不清小字时用） |
| `uv run python scripts/inspect_portal.py [--types]` | 只读核对门户接口的真实字段（学校改接口时用；不打印 Cookie） |

## 目录

```
AGENTS.md               给 Agent 的操作手册
CLAUDE.md               只有 @AGENTS.md 一行，供 Claude Code 自动加载
docs/
  portal-notes.md       统一身份认证与门户接口的事实笔记
  pitfalls.md           踩坑记录、bug 复盘、可复用经验
scripts/                zoom_image.py、inspect_portal.py
src/muc_daily/          源码
  auth.py               SM2 登录、Cookie 持久化、会话失效自动重登
  portal.py             门户接口（合并列表分页、详情、图片下载）
  content.py            正文 HTML → Markdown，图片占位
  images.py             图片下载、长图切片
  workspace.py          任务包（TASKS.md）与要点回写（summaries.md）解析
  state.py              SQLite 状态（只存元数据与要点）
  digest.py             日报与索引渲染
  pipeline.py           fetch / render / status / types 编排
  cli.py  config.py  models.py  timeutil.py
tests/test_offline.py   离线测试（不联网）
.env                    账号密码（已 gitignore）
data/                   日报、索引、状态库、会话（已 gitignore）
```

## 配置

全部通过 `.env`（见 `.env.example`）。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MUC_USERNAME` / `MUC_PASSWORD` | 必填 | 统一身份认证账号 |
| `MUC_TYPES` | 空 = 全部 | 只抓这些类型（type 编号，逗号分隔） |
| `MUC_EXCLUDE_TYPES` | `36` | 排除的类型编号 |
| `MUC_EXCLUDE_NAMES` | `活动报道` | 排除的类型名称（与编号双重匹配） |
| `MUC_LOOKBACK_DAYS` | `1` | 首次运行回看的天数 |
| `MUC_PAGE_SIZE` / `MUC_CONCURRENCY` / `MUC_REQUEST_TIMEOUT` | `50` / `4` / `20` | 翻页、并发、超时 |
| `MUC_IMAGE_MAX_SIDE` | `2500` | 长图切片时每片的最大像素长度，`0` = 不切片 |
| `MUC_DATA_DIR` | `data` | 数据目录 |

常见调整：

- 去掉全部新闻资讯：`MUC_TYPES=5,6,8,32,11,10,9980`。
- 只去掉某几类：`MUC_EXCLUDE_TYPES=36,4,1,3`（活动报道、时政头条、新华网、民委要闻）。
- 改了排除范围后，当天已生成的日报里旧条目不会自动消失：想清掉就告诉 Agent，或手动从 `data/state.sqlite3` 删除对应行后 `uv run muc-daily render`。

## 工作原理

- **登录**：统一身份认证（`ca.muc.edu.cn/zfca/login`）密码用 SM2 加密后提交，公钥每次从登录页解析（CAS 会轮换）；
  登录后调门户接口校验会话再缓存 Cookie；接口报告 `error_comsys_session_invalid` 时自动重登并重试。
- **抓取**：门户合并列表 `getNoticeByPage`（不带 `type`，按发布时间倒序，取到窗口起点为止）。合并列表比按类型逐个查更全
  （「学术信息」等类型用 `type` 参数查不到）。窗口至少覆盖最近 1 天，上次完成得更早则自动回看到上次；同一通知挂在多个类型下时按标题 + 日期去重（含已入库记录）。
- **站外链接**：带跳转链接、正文为空且无图片的通知，只标注不整理。
- **图片**：地址归一化为 https 后下载；长图沿长边按原分辨率切片（缩小会让表格小字不可读），相邻片重叠 40px。
- **数据最小化**：状态库只存标题、时间、单位、链接、附件名和要点；正文与图片不落库，任务包在 render 成功后删除。

## 常见问题

**登录失败怎么办？**
不要连续重试（可能触发验证码或账号锁定）。先 `uv run muc-daily status` 看原始错误，核对 `.env`；再在浏览器登录一次，
看学校是否要求验证码或短信验证。登录页结构变化时，按 `docs/portal-notes.md` 第 4 节核对。

**要点太长 / 太短？**
要点由 Agent 按 AGENTS.md 第 2 节的规则写，规则可以改：改 AGENTS.md 后，下一次运行就生效。

**怎么换一台电脑运行？**
安装 [uv](https://docs.astral.sh/uv/)，复制项目（不含 `.venv` 和 `data/`），`uv sync`，重建 `.env`。首次运行回看 1 天。

**想每天自动出日报？**
读图必须由多模态 Agent 完成，纯后台定时任务只能抓取、不能出日报。可行的做法是在 Agent 工具里建每日自动化
（例如 ZCode 的定时自动化），到点执行「读取 AGENTS.md，按流程完成今天的日报」。
