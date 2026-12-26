#!/usr/bin/env python3
"""
CoolApk read-only API client — offline Token V3 signing by default, direct connection.

Usage:
    coolapk-api search <keyword> [page] [--sort default|dateline|hot] [--days N] [--json]
    coolapk-api topic <tag> [page] [--sort lastupdate_desc|hot] [--days N] [--json]
    coolapk-api hotreply <feed_id> [page] [--json]
    coolapk-api replies <feed_id> [page] [--sort lastupdate_desc|dateline_desc|hot] [--author-only] [--fallback-hot] [--json]
    coolapk-api subreply <feed_id> <reply_id> [page] [--json]
    coolapk-api thread <feed_id> [--format md|json] [--hot-limit N] [--latest-limit N] [--no-sub]
    coolapk-api fetch-pics <feed_id> --out <dir> [--limit N] [--overwrite] [--json]
    coolapk-api profile <uid> [--json]
    coolapk-api feed <uid> [page] [--days N] [--json]
    coolapk-api detail <feed_id> [--json]
    coolapk-api login [--browser [--chrome PATH] [--timeout SEC] | --cookie-file P | --cookie-stdin] [--json]
    coolapk-api login-status [--json]
    coolapk-api logout [--json]
    coolapk-api capture
    coolapk-api capture-and-query <action> <arg> [--json]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from coolapk_lib import (
    CoolapkApiError,
    CoolapkClient,
    adb_device,
    adb_shell,
    capture_cookie_via_browser,
    capture_token,
    clear_session,
    filter_by_days,
    load_captured_token,
    load_config,
    load_session,
    normalize_feed,
    normalize_profile,
    normalize_reply,
    render_feeds,
    render_json,
    render_profile,
    render_replies,
    render_thread_markdown,
)


def _make_client(
    *,
    proxy: str | None = None,
    use_captured_token: bool = False,
) -> CoolapkClient:
    cfg = load_config()
    captured = load_captured_token(cfg["token_file"]) if use_captured_token else None
    effective_proxy = proxy if proxy is not None else cfg.get("proxy")
    return CoolapkClient(
        device_file=cfg["device_file"],
        session_file=cfg["session_file"],
        token_file=cfg["token_file"],
        device_code=cfg.get("device_code"),
        proxy=effective_proxy,
        min_interval=float(cfg.get("min_interval", 0.5)),
        captured_headers=captured,
    )


# ── Backwards-compatible & extended Python API ───────────────────────────────

def load_token() -> dict[str, str]:
    """Load captured token headers (legacy fallback helper)."""
    return load_captured_token()


def api_get(path: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """Low-level GET helper; uses offline Token V3 when headers are omitted."""
    return _make_client().api_get(path, headers=headers)


def get_user_profile(uid: int | str) -> dict[str, Any]:
    return _make_client().user_profile(uid)


def get_user_feeds(uid: int | str, page: int = 1) -> list[dict[str, Any]]:
    return _make_client().user_feeds(uid, page=page)


def get_feed_detail(feed_id: int | str) -> dict[str, Any]:
    return _make_client().feed_detail(feed_id)


def search_feeds(
    keyword: str,
    page: int = 1,
    *,
    sort: str = "default",
    feed_type: str = "all",
) -> list[dict[str, Any]]:
    return _make_client().search_feeds(keyword, page=page, sort=sort, feed_type=feed_type)


def get_topic_feeds(
    tag: str,
    page: int = 1,
    *,
    list_type: str = "lastupdate_desc",
) -> list[dict[str, Any]]:
    return _make_client().topic_feeds(tag, page=page, list_type=list_type)


def get_hot_replies(feed_id: int | str, page: int = 1) -> list[dict[str, Any]]:
    return _make_client().hot_replies(feed_id, page=page)


def get_feed_replies(
    feed_id: int | str,
    page: int = 1,
    *,
    list_type: str = "lastupdate_desc",
    author_only: bool = False,
    fallback_hot: bool = False,
) -> list[dict[str, Any]]:
    return _make_client().feed_replies(
        feed_id,
        page=page,
        list_type=list_type,
        author_only=author_only,
        fallback_hot=fallback_hot,
    )


def get_sub_replies(feed_id: int | str, reply_id: int | str, page: int = 1) -> list[dict[str, Any]]:
    return _make_client().sub_replies(feed_id, reply_id, page=page)


def get_thread(
    feed_id: int | str,
    *,
    hot_limit: int = 10,
    latest_limit: int = 20,
    fetch_sub_replies: bool = True,
    max_sub_expand: int = 5,
) -> dict[str, Any]:
    return _make_client().fetch_thread(
        feed_id,
        hot_limit=hot_limit,
        latest_limit=latest_limit,
        fetch_sub_replies=fetch_sub_replies,
        max_sub_expand=max_sub_expand,
    )


def download_feed_pics(
    feed_id: int | str,
    out_dir: str | Path,
    *,
    limit: int | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    return _make_client().download_feed_pics(feed_id, out_dir, limit=limit, overwrite=overwrite)


def check_login_status() -> dict[str, Any]:
    client = _make_client()
    if not client.logged_in:
        return {"logged_in": False, "valid": False, "uid": "", "username": ""}
    info = client.check_login_info()
    return {
        "logged_in": True,
        "valid": True,
        "uid": str(info.get("uid") or client.uid),
        "username": str(info.get("username") or client.session_username),
    }


# ── CLI helpers ──────────────────────────────────────────────────────────────

def _normalize_feed_list(
    raw_items: list[dict[str, Any]],
    limit: int | None,
    days: int | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        norm = normalize_feed(raw)
        if norm is not None:
            items.append(norm)
    items = filter_by_days(items, days)
    if limit is not None:
        items = items[:limit]
    return items


def _normalize_reply_list(raw_items: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        norm = normalize_reply(raw)
        if norm is not None:
            items.append(norm)
            if limit is not None and len(items) >= limit:
                break
    return items


def _resolve_page(pos_page: int | None, opt_page: int | None) -> int:
    if opt_page is not None:
        return opt_page
    if pos_page is not None:
        return pos_page
    return 1


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="输出完整结构化 JSON（不截断正文）")
    parser.add_argument("--proxy", default=None, help="显式指定代理 URL（默认强制直连，忽略环境变量）")
    parser.add_argument(
        "--use-captured-token",
        action="store_true",
        help="改用 capture 抓包保存的旧版 token 文件（兜底模式）",
    )
    parser.add_argument("--limit", type=int, default=None, help="最多输出条目数")


def _run_action(args: argparse.Namespace) -> None:
    cmd = args.command
    if cmd == "capture":
        capture_token()
        return

    if cmd == "logout":
        cfg = load_config()
        removed = clear_session(cfg["session_file"])
        if args.json:
            print(render_json({"logged_out": True, "removed": removed}))
        else:
            print("已清除本地登录会话。" if removed else "本地无已保存的登录会话。")
        return

    client = _make_client(proxy=args.proxy, use_captured_token=args.use_captured_token)

    if cmd == "login":
        if args.cookie_file:
            cookie_text = Path(args.cookie_file).read_text(encoding="utf-8").strip()
            info = client.login_by_cookie(cookie_text)
        elif args.cookie_stdin:
            cookie_text = sys.stdin.read().strip()
            info = client.login_by_cookie(cookie_text)
        else:
            if not args.json:
                print("正在打开独立临时 Chrome 登录窗口（直连酷安官方登录页）...")
                print("请在弹出窗口内使用微信扫码或短信登录，登录成功后窗口会自动关闭。")
            def _silent_verify(candidate_cookie: str) -> bool:
                probe = _make_client(proxy=args.proxy, use_captured_token=args.use_captured_token)
                probe.cookie = candidate_cookie
                try:
                    info = probe.check_login_info()
                    uid = str(info.get("uid") or "")
                    return bool(uid and uid not in ("0", "10000"))
                except CoolapkApiError:
                    return False

            cookie_text = capture_cookie_via_browser(
                chrome_path=args.chrome,
                timeout=args.timeout,
                verify_cookie=_silent_verify,
            )
            info = client.login_by_cookie(cookie_text)

        res = {
            "logged_in": True,
            "uid": str(info.get("uid") or client.uid),
            "username": str(info.get("username") or client.session_username),
            "session_file": str(client.session_file),
        }
        if args.json:
            print(render_json(res))
        else:
            print(f"登录成功：{res['username']} (uid={res['uid']})，会话已以 0600 权限保存到 {client.session_file}")
        return

    if cmd == "login-status":
        local = load_session(client.session_file)
        if not local:
            res = {
                "logged_in": False,
                "valid": False,
                "uid": "",
                "username": "",
                "device_source": client.device_code_source,
                "session_file": str(client.session_file),
            }
        else:
            try:
                info = client.check_login_info()
                res = {
                    "logged_in": True,
                    "valid": True,
                    "uid": str(info.get("uid") or local["uid"]),
                    "username": str(info.get("username") or local["username"]),
                    "device_source": client.device_code_source,
                    "session_file": str(client.session_file),
                }
            except CoolapkApiError as exc:
                res = {
                    "logged_in": True,
                    "valid": False,
                    "uid": local["uid"],
                    "username": local["username"],
                    "device_source": client.device_code_source,
                    "session_file": str(client.session_file),
                    "error": str(exc),
                }
        if args.json:
            print(render_json(res))
        elif not res["logged_in"]:
            print(f"当前为游客态（未登录，device_source={res['device_source']}）。")
        elif res["valid"]:
            print(f"已登录：{res['username']} (uid={res['uid']})，会话有效（device_source={res['device_source']}）。")
        else:
            print(f"本地存在会话（{res['username']} / uid={res['uid']}），但校验失败：{res.get('error', '')}")
        return

    if cmd == "search":
        page = _resolve_page(args.page_pos, args.page)
        raw = client.search_feeds(args.keyword, page=page, sort=args.sort, feed_type=args.feed_type)
        items = _normalize_feed_list(raw, args.limit, days=args.days)
        if args.json:
            print(render_json(items))
        else:
            days_note = f" | days={args.days}" if args.days else ""
            header = f"搜索: '{args.keyword}' | sort={args.sort}{days_note} | 第 {page} 页 | {len(items)} 条"
            print(render_feeds(items, header))
        return

    if cmd == "topic":
        page = _resolve_page(args.page_pos, args.page)
        raw = client.topic_feeds(args.tag, page=page, list_type=args.sort)
        items = _normalize_feed_list(raw, args.limit, days=args.days)
        if args.json:
            print(render_json(items))
        else:
            days_note = f" | days={args.days}" if args.days else ""
            header = f"话题: '{args.tag}' | sort={args.sort}{days_note} | 第 {page} 页 | {len(items)} 条"
            print(render_feeds(items, header))
        return

    if cmd == "hotreply":
        page = _resolve_page(args.page_pos, args.page)
        raw = client.hot_replies(args.feed_id, page=page)
        items = _normalize_reply_list(raw, args.limit)
        if args.json:
            print(render_json(items))
        else:
            header = f"热门评论: feed={args.feed_id} | 第 {page} 页 | {len(items)} 条"
            print(render_replies(items, header))
        return

    if cmd == "replies":
        page = _resolve_page(args.page_pos, args.page)
        raw = client.feed_replies(
            args.feed_id,
            page=page,
            list_type=args.sort,
            author_only=args.author_only,
            fallback_hot=args.fallback_hot,
        )
        items = _normalize_reply_list(raw, args.limit)
        if args.json:
            print(render_json(items))
        else:
            suffix = " | 仅楼主" if args.author_only else ""
            header = f"评论: feed={args.feed_id} | sort={args.sort}{suffix} | 第 {page} 页 | {len(items)} 条"
            print(render_replies(items, header))
        return

    if cmd == "subreply":
        page = _resolve_page(args.page_pos, args.page)
        raw = client.sub_replies(args.feed_id, args.reply_id, page=page)
        items = _normalize_reply_list(raw, args.limit)
        if args.json:
            print(render_json(items))
        else:
            header = f"楼中楼: feed={args.feed_id} | reply={args.reply_id} | 第 {page} 页 | {len(items)} 条"
            print(render_replies(items, header))
        return

    if cmd == "thread":
        thread = client.fetch_thread(
            args.feed_id,
            hot_limit=args.hot_limit,
            latest_limit=args.latest_limit,
            fetch_sub_replies=not args.no_sub,
        )
        out_format = "json" if args.json else args.format
        if out_format == "json":
            print(render_json(thread))
        else:
            print(render_thread_markdown(thread))
        return

    if cmd == "profile":
        profile = normalize_profile(client.user_profile(args.uid))
        if args.json:
            print(render_json(profile))
        else:
            print(render_profile(profile))
        return

    if cmd == "feed":
        page = _resolve_page(args.page_pos, args.page)
        raw = client.user_feeds(args.uid, page=page)
        items = _normalize_feed_list(raw, args.limit, days=args.days)
        if args.json:
            print(render_json(items))
        else:
            days_note = f" | days={args.days}" if args.days else ""
            header = f"用户动态: uid={args.uid}{days_note} | 第 {page} 页 | {len(items)} 条"
            print(render_feeds(items, header))
        return

    if cmd == "fetch-pics":
        res = client.download_feed_pics(
            args.feed_id,
            args.out,
            limit=args.limit,
            overwrite=args.overwrite,
        )
        if args.json:
            print(render_json(res))
        else:
            skipped = sum(1 for d in res["downloaded"] if d.get("skipped"))
            fetched = len(res["downloaded"]) - skipped
            print(
                f"配图目录: {res['out_dir']} | 总计 {res['total']} 张 "
                f"(下载 {fetched} / 跳过 {skipped} / 失败 {len(res['failed'])})"
            )
            for item in res["downloaded"]:
                tag = " [跳过]" if item.get("skipped") else ""
                print(f"  图{item['index']}: {item['path']} ({item['bytes']} bytes){tag}")
            for err in res["failed"]:
                print(f"  图{err['index']} 失败: {err['error']} ({err['url']})")
        return

    if cmd == "detail":
        raw = client.feed_detail(args.feed_id)
        item = normalize_feed(raw)
        if item is None:
            raise CoolapkApiError(f"未获取到动态 {args.feed_id} 的有效内容", kind="api_error")
        if args.json:
            print(render_json(item))
        else:
            print(render_feeds([item], f"动态详情: id={args.feed_id}"))
        return

    if cmd == "capture-and-query":
        capture_token()
        sub_argv = [args.action, *args.action_args]
        if args.json:
            sub_argv.append("--json")
        if args.proxy:
            sub_argv.extend(["--proxy", args.proxy])
        sub_argv.append("--use-captured-token")
        sub_args = _build_parser().parse_args(sub_argv)
        _run_action(sub_args)
        return

    raise CoolapkApiError(f"未知命令：{cmd}", kind="api_error")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coolapk-api",
        description="CoolApk 只读 API 客户端（默认离线 Token V3 + 强制直连）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="按关键词搜索全站动态（/v6/search）")
    p_search.add_argument("keyword", help="搜索关键词")
    p_search.add_argument("page_pos", nargs="?", type=int, help="页码（位置参数兼容）")
    p_search.add_argument("--page", type=int, default=None, help="页码（默认 1）")
    p_search.add_argument("--sort", choices=("default", "dateline", "hot"), default="default", help="排序方式")
    p_search.add_argument("--feed-type", choices=("all", "feed", "feedArticle"), default="all", help="内容类型")
    p_search.add_argument("--days", type=int, default=None, help="仅保留最近 N 天内的动态")
    _add_common_flags(p_search)

    p_topic = sub.add_parser("topic", help="拉取话题/机型板块动态（/v6/topic/tagFeedList）")
    p_topic.add_argument("tag", help="话题名（不带 #）")
    p_topic.add_argument("page_pos", nargs="?", type=int, help="页码（位置参数兼容）")
    p_topic.add_argument("--page", type=int, default=None, help="页码（默认 1）")
    p_topic.add_argument("--sort", choices=("lastupdate_desc", "hot"), default="lastupdate_desc", help="话题排序方式")
    p_topic.add_argument("--days", type=int, default=None, help="仅保留最近 N 天内的动态")
    _add_common_flags(p_topic)

    p_hr = sub.add_parser("hotreply", help="获取动态热门评论（游客可用）")
    p_hr.add_argument("feed_id", help="动态 ID")
    p_hr.add_argument("page_pos", nargs="?", type=int, help="页码（位置参数兼容）")
    p_hr.add_argument("--page", type=int, default=None, help="页码（默认 1）")
    _add_common_flags(p_hr)

    p_rp = sub.add_parser("replies", help="获取完整翻页评论列表（/v6/feed/replyList）")
    p_rp.add_argument("feed_id", help="动态 ID")
    p_rp.add_argument("page_pos", nargs="?", type=int, help="页码（位置参数兼容）")
    p_rp.add_argument("--page", type=int, default=None, help="页码（默认 1）")
    p_rp.add_argument("--sort", choices=("lastupdate_desc", "dateline_desc", "hot"), default="lastupdate_desc")
    p_rp.add_argument("--author-only", action="store_true", help="只看楼主追评")
    p_rp.add_argument("--fallback-hot", action="store_true", help="游客态或遇风控时自动降级到热评")
    _add_common_flags(p_rp)

    p_sr = sub.add_parser("subreply", help="获取某条评论的楼中楼回复（/v6/feed/replyList?feedType=feed_reply）")
    p_sr.add_argument("feed_id", help="动态 ID")
    p_sr.add_argument("reply_id", help="父评论 ID")
    p_sr.add_argument("page_pos", nargs="?", type=int, help="页码（位置参数兼容）")
    p_sr.add_argument("--page", type=int, default=None, help="页码（默认 1）")
    _add_common_flags(p_sr)

    p_th = sub.add_parser("thread", help="聚合整帖（全文 + 外链/引用/配图 + 楼主追评 + 热评/最新/楼中楼）")
    p_th.add_argument("feed_id", help="动态 ID")
    p_th.add_argument("--format", choices=("md", "json"), default="md", help="输出格式（默认 md）")
    p_th.add_argument("--hot-limit", type=int, default=10, help="最多热评数")
    p_th.add_argument("--latest-limit", type=int, default=20, help="最多最新评论数")
    p_th.add_argument("--no-sub", action="store_true", help="不额外展开楼中楼")
    _add_common_flags(p_th)

    p_profile = sub.add_parser("profile", help="查看用户资料")
    p_profile.add_argument("uid", type=int, help="用户 UID")
    _add_common_flags(p_profile)

    p_feed = sub.add_parser("feed", help="查看用户动态列表")
    p_feed.add_argument("uid", type=int, help="用户 UID")
    p_feed.add_argument("page_pos", nargs="?", type=int, help="页码（位置参数兼容）")
    p_feed.add_argument("--page", type=int, default=None, help="页码（默认 1）")
    p_feed.add_argument("--days", type=int, default=None, help="仅保留最近 N 天内的动态")
    _add_common_flags(p_feed)

    p_fp = sub.add_parser("fetch-pics", help="按需直连下载帖子配图原图到本地目录")
    p_fp.add_argument("feed_id", help="动态 ID")
    p_fp.add_argument("--out", required=True, help="图片保存目录")
    p_fp.add_argument("--overwrite", action="store_true", help="覆盖已存在的同名图片")
    _add_common_flags(p_fp)

    p_detail = sub.add_parser("detail", help="查看动态详情（图文长帖优先解析 message_raw_output；需登录态）")
    p_detail.add_argument("feed_id", help="动态 ID")
    _add_common_flags(p_detail)

    p_login = sub.add_parser("login", help="建立只读登录会话（保存为 0600 权限 .coolapk_session.json）")
    p_login.add_argument("--browser", action="store_true", help="打开独立临时 Chrome 完成扫码/短信登录（默认方式）")
    p_login.add_argument("--chrome", default=None, help="显式指定 Chrome / Chromium 可执行文件路径")
    p_login.add_argument("--timeout", type=int, default=180, help="浏览器登录等待超时秒数（默认 180）")
    p_login.add_argument("--cookie-file", help="从文件读取 Cookie 导入")
    p_login.add_argument("--cookie-stdin", action="store_true", help="从 stdin 读取 Cookie 导入")
    _add_common_flags(p_login)

    p_ls = sub.add_parser("login-status", help="查看并校验当前登录会话状态")
    _add_common_flags(p_ls)

    p_lo = sub.add_parser("logout", help="清除本地登录会话")
    _add_common_flags(p_lo)

    sub.add_parser("capture", help="保留的旧版手机抓包获取 token 功能（兜底）")

    p_cq = sub.add_parser("capture-and-query", help="先抓包再查询（兜底兼容）")
    p_cq.add_argument(
        "action",
        choices=("search", "topic", "hotreply", "replies", "subreply", "thread", "fetch-pics", "profile", "feed", "detail"),
        help="抓包后执行的查询命令",
    )
    p_cq.add_argument("action_args", nargs="+", help="传递给查询命令的参数")
    _add_common_flags(p_cq)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    want_json = bool(getattr(args, "json", False))
    try:
        _run_action(args)
        return 0
    except CoolapkApiError as exc:
        if want_json:
            print(render_json({"error": exc.to_dict()}))
        else:
            print(f"[{exc.kind}] {exc}", file=sys.stderr)
        return exc.exit_code
    except RuntimeError as exc:
        if want_json:
            print(render_json({"error": {"kind": "runtime_error", "exit_code": 1, "message": str(exc)}}))
        else:
            print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
