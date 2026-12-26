# CoolApk API Client

[中文](#中文说明) | English

Read-only CoolApk API client (`v0.2.0`) powered by **offline Token V3 signing** (pure Python + `bcrypt`, direct connection by default). Supports optional browser-based read-only login (`login --browser`) for full article bodies, paginated replies, nested sub-replies, aggregated threads, and on-demand image downloads. The original rooted-phone `mitmproxy` + `iptables` token capture flow is preserved under `capture` as a fallback.

## Installation

Isolate `bcrypt` inside a project-local `.venv`:

```bash
python3 -m venv .venv
.venv/bin/pip install -i https://mirrors.ustc.edu.cn/pypi/simple/ bcrypt
```

Always run with `-B` to avoid creating `__pycache__`.

## Quick Start

```bash
# Search feeds (fixed /v6/search; direct connection by default; supports --days filter)
.venv/bin/python -B coolapk_api.py search "一加Ace5" --sort default --days 30 --json --limit 5
.venv/bin/python -B coolapk_api.py search "伪回锁" --sort hot --days 7 --limit 5

# Topic / device tag stream
.venv/bin/python -B coolapk_api.py topic "一加Ace5" --sort lastupdate_desc --days 30 --json --limit 5

# Hot replies (available to guests)
.venv/bin/python -B coolapk_api.py hotreply 75742825 --json

# Optional read-only login session (mode 0600 in .coolapk_session.json; no write APIs exposed)
# Note: CoolApk disabled native API login (/v6/account/sendVcode, etc.); use the official web login page.
.venv/bin/python -B coolapk_api.py login --browser               # isolated temp Chrome, auto-captures cookie
.venv/bin/python -B coolapk_api.py login --cookie-file cookie.txt # or --cookie-stdin
.venv/bin/python -B coolapk_api.py login-status --json
.venv/bin/python -B coolapk_api.py logout

# Full article detail, paginated replies & nested sub-replies
.venv/bin/python -B coolapk_api.py detail 75742825 --json
.venv/bin/python -B coolapk_api.py replies 75742825 --sort lastupdate_desc --author-only --json
.venv/bin/python -B coolapk_api.py replies 75742825 --fallback-hot --json
.venv/bin/python -B coolapk_api.py subreply 75742825 622214435 --json

# Aggregated thread (full article + links/refs/pics + author follow-ups + hot/latest/sub-replies)
.venv/bin/python -B coolapk_api.py thread 75742825 --format md
.venv/bin/python -B coolapk_api.py thread 75742825 --json

# On-demand image download (for inspecting version/partition screenshots)
.venv/bin/python -B coolapk_api.py fetch-pics 75742825 --out /tmp/coolapk_pics --json

# User profile and feeds
.venv/bin/python -B coolapk_api.py profile 123456 --json
.venv/bin/python -B coolapk_api.py feed 123456 --days 30 --json --limit 10

# Legacy rooted-phone mitmproxy capture fallback
.venv/bin/python -B coolapk_api.py capture
.venv/bin/python -B coolapk_api.py capture-and-query feed 123456
```

## Notes

- **Direct connection by default**: environment proxy variables (`http_proxy`, `https_proxy`, `all_proxy`) are ignored unless `--proxy <url>` (or `proxy` in config / `COOLAPK_PROXY`) is explicitly set.
- **Device code (`X-App-Device`) priority**: `explicit` (`COOLAPK_DEVICE_CODE` / config `device_code`) > `captured_device` (`.coolapk_token.json`) > `uid_derived` > `guest_random` (`.coolapk_device.json`). A real phone `X-App-Device` is strongly recommended for `/v6/feed/detail` and `/v6/feed/replyList` to avoid `err_request_captcha_v2`.
- **Automatic `api2` fallback**: when `api.coolapk.com` returns a captcha challenge, GET requests automatically retry once on `api2.coolapk.com`.
- **Structured errors**: `auth_required` (`2`), `captcha` (`3`), `api_error` (`4`), `network_error` (`5`). With `--json`, errors are printed as `{"error": {...}}`.

## Configuration

Priority: **environment variables (`COOLAPK_<KEY>`)** > `./coolapk-api.json` > `~/.config/coolapk-api/config.json` > defaults.

See [config.example.json](config.example.json) for available keys: `device_model`, `host_ip`, `mitm_venv`, `mitm_port`, `token_file`, `device_file`, `session_file`, `device_code`, `proxy`, `min_interval`.

## Architecture

```
coolapk_api.py              # CLI entry point & backwards-compatible Python exports
coolapk_lib/
├── auth.py                 # Offline Token V3 signing & persistent device code helpers
├── auth_blob.b64           # Token V3 lookup table
├── browser_login.py        # Zero-dependency temp Chrome + CDP login cookie capture
├── client.py               # Read-only HTTP client (direct, throttle, api2 fallback, thread, fetch-pics)
├── config.py               # Config loader
├── formatters.py           # message_raw_output parser, --days filter, links/refs/pics extraction, renderers
├── legacy_capture.py       # Preserved mitmproxy + iptables fallback capture
└── session.py              # Mode-0600 session cookie persistence
tests/
├── test_stage2.py          # Session, article parser, browser login, device code priority
└── test_stage3.py          # --days filter, image ext guard, download_feed_pics
```

## Legacy Capture Setup (`mitm_certs`)

The original rooted-phone capture flow (`coolapk_api.py capture`) requires:
1. `mitmproxy` installed in `/tmp/mitmproxy-venv` (or `COOLAPK_MITM_VENV`).
2. A Magisk/KernelSU module (`mitm_certs`) placing the mitmproxy CA cert (`<subject_hash_old>.0`) under `system/etc/security/cacerts/` (reboot required).
3. ADB connected to the rooted Android phone (single device auto-detected, or set `COOLAPK_DEVICE_MODEL`).

---

## 中文说明

面向 AI 自主刷机调研的酷安只读 API 客户端（`v0.2.0`），全部三个阶段已收官：
- **阶段 1（核心修复与离线化）**：纯 Python 离线 Token V3 + 默认强制直连（忽略环境变量代理）+ `api2.coolapk.com` 验证码回退 + 修复 `/v6/search` + 新增 `topic`、`hotreply` 和 `--json` 无截断输出。
- **阶段 2（只读登录态与整帖聚合）**：零依赖 `login --browser`（独立临时 Chrome 打开官方登录页扫码/短信登录并自动关闭，Cookie 以 `0600` 权限存 `.coolapk_session.json`，不暴露发帖/评论/点赞等写接口）；自动优先复用 `.coolapk_token.json` 的真机 `X-App-Device`；新增 `detail`（优先解析 `message_raw_output` 图文全文）、`replies`、`subreply`（对齐 `feedType=feed_reply`）、`thread` 整帖聚合。
- **阶段 3（按需拉图、时间过滤与规范收口）**：新增 `fetch-pics` 原图按需下载、`search`/`topic`/`feed` 的 `--days` 时间过滤，以及下方 AI Agent 使用指南。

### AI Agent 刷机调研使用指南

1. **运行与边界约定**
   - 始终使用项目内 `.venv/bin/python -B coolapk_api.py ...` 执行，不向系统安装依赖、不产生 `__pycache__`。
   - 默认强制直连国内酷安接口，无需清除或切换环境变量代理；仅在需要时显式传 `--proxy`。
   - 全程只读，绝不暴露或调用发帖、评论、点赞等写接口；绝不打印 `.coolapk_session.json` 里的 `SESSID` / `token`。

2. **推荐两步调研工作流**
   - **宽筛候选帖**：先用 `search "<机型/关键词>" --days 30 --json` 和 `topic "<机型名>" --days 30 --json`（必要时 `--sort dateline` / `--sort hot`）收集近期相关帖子 ID、作者机型（`device`）、发布时间和摘要。
   - **深读整帖**：对高价值 3～5 篇帖子执行 `thread <feed_id> --format md`（或 `--json`），一次拿齐完整正文（含图文 `message_raw_output`）、外链、站内引用帖 ID（`referenced_feed_ids`）、楼主追评、热评、最新评论与楼中楼纠错；再顺着 `referenced_feed_ids` 追前情帖。
   - **按需核图**：当关键版本号、熔断分界截图、分区表或模块勾选列表位于配图中时，调用 `fetch-pics <feed_id> --out /tmp/coolapk_pics_<id> --json` 下载原图，读取核验完毕后立即删除临时目录。

3. **刷机结论核验纪律**
   - **多帖交叉 + 必看评论区**：很多关键限制（如机型不兼容、伪回锁后重启丢数据、作者亲口回复「不支持」）只在楼主追评或热评楼中楼中出现，不能仅凭搜索摘要下结论。
   - **高风险步骤必附来源与边界**：涉及 BL 解锁/回锁、物理防回滚熔断（ARB）、分区刷写、9008 救砖等内容，输出给用户时必须附上对应的酷安帖子 ID、发布日期、适用机型/系统版本号及已知翻车反馈。
   - **遇到认证或风控直接汇报**：先看 `login-status --json` 的 `valid` 与 `device_source`（真机 `captured_device` 最稳）。若仍返回 `auth_required`（退出码 `2`）或 `captcha`（退出码 `3`），直接向用户汇报并降级到 `search` / `topic` / `hotreply`，不尝试绕过验证码。
