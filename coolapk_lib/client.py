"""Read-only HTTP client for CoolApk API with direct connection, optional session, and thread aggregation."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .auth import build_headers, device_code_for_uid, load_or_create_device_code
from .config import REPO_ROOT
from .formatters import normalize_feed, normalize_reply
from .session import (
    load_session,
    merge_cookie,
    parse_cookie,
    sanitize_cookie,
    save_session,
)

API_ORIGIN = "https://api.coolapk.com"
API_ORIGIN_ALT = "https://api2.coolapk.com"

_GUEST_BLOCKED_PATHS = ("/v6/feed/detail", "/v6/feed/replyList")

_EXIT_CODES = {
    "auth_required": 2,
    "captcha": 3,
    "api_error": 4,
    "network_error": 5,
}


class CoolapkApiError(RuntimeError):
    """Structured error carrying machine-readable kind and process exit code."""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "api_error",
        status_code: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind if kind in _EXIT_CODES else "api_error"
        self.exit_code = _EXIT_CODES[self.kind]
        self.status_code = status_code
        self.payload = payload

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "exit_code": self.exit_code,
            "message": str(self),
            "status_code": self.status_code,
        }


_ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif"})


def _safe_image_ext(url: str) -> str:
    path = urllib.parse.urlparse(str(url or "")).path
    ext = Path(path).suffix.lower()
    return ext if ext in _ALLOWED_IMAGE_EXTS else ".jpg"


def _is_captcha_payload(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    msg_status = str(payload.get("messageStatus") or "")
    if msg_status == "err_request_captcha_v2":
        return True
    msg = payload.get("message")
    if isinstance(msg, str) and ("captcha" in msg.lower() or "验证" in msg):
        return True
    return False


class CoolapkClient:
    """Read-only CoolApk API client (with login-only account endpoints).

    By default, ignores environment proxy variables (forces direct connection)
    so domestic CoolApk requests never accidentally route through AI/overseas proxies.
    """

    def __init__(
        self,
        *,
        device_file: str | Path | None = None,
        session_file: str | Path | None = None,
        token_file: str | Path | None = None,
        device_code: str | None = None,
        cookie: str | None = None,
        auto_load_session: bool = True,
        proxy: str | None = None,
        min_interval: float = 0.5,
        timeout: int = 15,
        captured_headers: dict[str, str] | None = None,
    ) -> None:
        self.device_file = Path(device_file) if device_file else REPO_ROOT / ".coolapk_device.json"
        self.session_file = Path(session_file) if session_file else REPO_ROOT / ".coolapk_session.json"
        self.token_file = Path(token_file) if token_file else REPO_ROOT / ".coolapk_token.json"
        self.explicit_device_code = (
            device_code.strip() if isinstance(device_code, str) and device_code.strip() else None
        )
        self.proxy = proxy.strip() if isinstance(proxy, str) and proxy.strip() else None
        self.min_interval = max(0.0, float(min_interval))
        self.timeout = timeout
        self.captured_headers = dict(captured_headers) if captured_headers else None
        self._device_code: str | None = None
        self._device_code_source: str = ""
        self._last_request_ts = 0.0
        self._opener = self._build_opener(self.proxy)

        self.cookie = ""
        self.session_username = ""
        if cookie is not None:
            self.cookie = sanitize_cookie(cookie)
        elif auto_load_session:
            loaded = load_session(self.session_file)
            if loaded:
                self.cookie = loaded["cookie"]
                self.session_username = loaded.get("username") or ""

    @property
    def uid(self) -> str:
        return parse_cookie(self.cookie).get("uid", "")

    @property
    def logged_in(self) -> bool:
        return bool(self.uid) and "SESSID=" in self.cookie

    @staticmethod
    def _build_opener(proxy: str | None) -> urllib.request.OpenerDirector:
        if proxy:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        else:
            handler = urllib.request.ProxyHandler({})
        return urllib.request.build_opener(handler)

    def _load_captured_device_code(self) -> str | None:
        if not self.token_file.exists():
            return None
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        headers = data.get("headers") if isinstance(data, dict) else None
        if not isinstance(headers, dict):
            return None
        code = headers.get("X-App-Device")
        if isinstance(code, str) and code.strip():
            return code.strip()
        return None

    def _resolve_device_code(self) -> tuple[str, str]:
        """Priority: explicit > captured_device (.coolapk_token.json) > uid_derived > guest_random."""
        if self.explicit_device_code:
            return self.explicit_device_code, "explicit"
        captured = self._load_captured_device_code()
        if captured:
            return captured, "captured_device"
        if self.uid:
            return device_code_for_uid(self.uid), "uid_derived"
        if self._device_code is None:
            self._device_code = load_or_create_device_code(self.device_file)
        return self._device_code, "guest_random"

    @property
    def device_code_source(self) -> str:
        _, source = self._resolve_device_code()
        self._device_code_source = source
        return source

    def _get_device_code(self) -> str:
        code, source = self._resolve_device_code()
        self._device_code_source = source
        return code

    def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        if self._last_request_ts > 0 and elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request_ts = time.monotonic()

    def _resolve_headers(
        self,
        explicit_headers: dict[str, str] | None,
        *,
        include_cookie: bool = True,
    ) -> dict[str, str]:
        if explicit_headers is not None:
            headers = dict(explicit_headers)
        elif self.captured_headers is not None:
            headers = dict(self.captured_headers)
        else:
            headers = build_headers(self._get_device_code())

        if include_cookie and self.cookie and "Cookie" not in headers:
            headers["Cookie"] = sanitize_cookie(self.cookie)
        return headers

    def _raise_for_captcha(
        self,
        path: str,
        msg: str,
        *,
        status_code: int | None = None,
        payload: Any = None,
    ) -> None:
        if path.startswith(_GUEST_BLOCKED_PATHS) and not self.logged_in:
            raise CoolapkApiError(
                f"该接口（{path}）在游客态受限（{msg}），需登录态后读取完整内容；当前可改用 hotreply 查看热评",
                kind="auth_required",
                status_code=status_code,
                payload=payload,
            )
        raise CoolapkApiError(
            f"触发验证码风控：{msg}",
            kind="captcha",
            status_code=status_code,
            payload=payload,
        )

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
        origin: str = API_ORIGIN,
        allow_fallback: bool = True,
        include_cookie: bool = True,
    ) -> dict[str, Any]:
        self._throttle()
        req_headers = self._resolve_headers(headers, include_cookie=include_cookie)
        url = f"{origin}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        req = urllib.request.Request(url, headers=req_headers, method=method)

        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            body_text = exc.read().decode("utf-8", errors="replace")
            msg = exc.reason
            payload: Any = None
            try:
                payload = json.loads(body_text)
                if isinstance(payload, dict) and payload.get("message"):
                    msg = str(payload["message"])
            except json.JSONDecodeError:
                pass
            if _is_captcha_payload(payload):
                if allow_fallback and origin == API_ORIGIN and method == "GET":
                    return self._request(
                        method,
                        path,
                        params,
                        headers=headers,
                        origin=API_ORIGIN_ALT,
                        allow_fallback=False,
                        include_cookie=include_cookie,
                    )
                self._raise_for_captcha(path, str(msg), status_code=exc.code, payload=payload)
            raise CoolapkApiError(
                f"HTTP {exc.code}: {msg}",
                kind="api_error",
                status_code=exc.code,
                payload=payload,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise CoolapkApiError(f"网络连接失败：{reason}", kind="network_error") from exc

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CoolapkApiError("酷安接口返回了非 JSON 响应", kind="api_error") from exc

        if isinstance(payload, dict):
            if _is_captcha_payload(payload):
                if allow_fallback and origin == API_ORIGIN and method == "GET":
                    return self._request(
                        method,
                        path,
                        params,
                        headers=headers,
                        origin=API_ORIGIN_ALT,
                        allow_fallback=False,
                        include_cookie=include_cookie,
                    )
                msg = str(payload.get("message") or "当前访问需要验证码")
                self._raise_for_captcha(path, msg, payload=payload)

            error = payload.get("error")
            if isinstance(error, str) and error and error != "0":
                raise CoolapkApiError(f"API 错误：{error}", kind="api_error", payload=payload)

            status = payload.get("status")
            msg_status = str(payload.get("messageStatus") or "")
            if isinstance(status, int) and status < 0:
                msg = str(payload.get("message") or error or "请求被拒绝")
                raise CoolapkApiError(f"API 错误 ({status})：{msg}", kind="api_error", payload=payload)
            if msg_status.startswith("err_"):
                msg = str(payload.get("message") or msg_status)
                raise CoolapkApiError(f"API 错误：{msg}", kind="api_error", payload=payload)
            if status not in (None, 0, 1, 200):
                msg = str(payload.get("message") or f"未知状态 {status}")
                raise CoolapkApiError(f"API 错误：{msg}", kind="api_error", payload=payload)

        return payload if isinstance(payload, dict) else {"data": payload}

    def api_get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
        origin: str = API_ORIGIN,
        allow_fallback: bool = True,
    ) -> dict[str, Any]:
        """Execute a GET request and return the decoded JSON envelope."""
        return self._request(
            "GET",
            path,
            params,
            headers=headers,
            origin=origin,
            allow_fallback=allow_fallback,
        )

    # ── Account / Read-only session management ───────────────────────────────

    def check_login_info(self) -> dict[str, Any]:
        """Verify current session cookie against /v6/account/checkLoginInfo."""
        if not self.cookie or "SESSID=" not in self.cookie:
            raise CoolapkApiError("当前未登录（缺少 SESSID 会话）", kind="auth_required")
        payload = self.api_get("/v6/account/checkLoginInfo", allow_fallback=False)
        data = payload.get("data", {})
        if not isinstance(data, dict) or not data.get("uid"):
            raise CoolapkApiError("登录态校验失败，会话可能已过期", kind="auth_required", payload=payload)
        return data

    def login_by_cookie(self, cookie: str) -> dict[str, Any]:
        """Import a Cookie string, verify it (re-verifying with UID device code if uid was absent), and save with mode 0600."""
        clean = sanitize_cookie(cookie)
        if "SESSID=" not in clean:
            raise CoolapkApiError("Cookie 中缺少 SESSID，无法建立会话", kind="auth_required")
        parsed = parse_cookie(clean)
        had_uid = bool(parsed.get("uid") and parsed.get("uid") not in ("0", "10000"))

        prev_cookie = self.cookie
        prev_username = self.session_username
        self.cookie = clean
        try:
            info = self.check_login_info()
            real_uid = str(info.get("uid") or parsed.get("uid") or "")
            real_username = str(info.get("username") or parsed.get("username") or "")
            if not real_uid or real_uid in ("0", "10000"):
                raise CoolapkApiError("Cookie 未通过账号校验", kind="auth_required", payload=info)
            merged = merge_cookie(
                self.cookie,
                {"uid": real_uid if "uid" not in parse_cookie(self.cookie) else ""},
            )
            self.cookie = merged
            if not had_uid:
                info = self.check_login_info()
                real_uid = str(info.get("uid") or real_uid)
                real_username = str(info.get("username") or real_username)
        except Exception:
            self.cookie = prev_cookie
            self.session_username = prev_username
            raise

        self.session_username = real_username
        save_session(self.session_file, self.cookie, uid=real_uid, username=real_username)
        return info

    # ── Read-only content endpoints ──────────────────────────────────────────

    def search_feeds(
        self,
        keyword: str,
        page: int = 1,
        *,
        sort: str = "default",
        feed_type: str = "all",
        search_type: str = "feed",
    ) -> list[dict[str, Any]]:
        """Search feeds via /v6/search."""
        params: dict[str, Any] = {
            "q": keyword,
            "type": search_type,
            "feedType": feed_type,
            "sort": sort,
            "page": str(page),
        }
        payload = self.api_get("/v6/search", params)
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    def topic_feeds(
        self,
        tag: str,
        page: int = 1,
        *,
        list_type: str = "lastupdate_desc",
    ) -> list[dict[str, Any]]:
        """Fetch feeds under a topic tag via /v6/topic/tagFeedList."""
        payload = self.api_get(
            "/v6/topic/tagFeedList",
            {"tag": tag, "page": str(page), "listType": list_type},
        )
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    def hot_replies(self, feed_id: int | str, page: int = 1) -> list[dict[str, Any]]:
        """Fetch hot replies (available to guest sessions)."""
        payload = self.api_get(
            "/v6/feed/hotReplyList",
            {"id": str(feed_id), "page": str(page), "discussMode": "1"},
        )
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    def feed_replies(
        self,
        feed_id: int | str,
        page: int = 1,
        *,
        list_type: str = "lastupdate_desc",
        author_only: bool = False,
        fallback_hot: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch paginated replies via /v6/feed/replyList (optionally falling back to hotReplyList)."""
        params = {
            "id": str(feed_id),
            "listType": list_type,
            "page": str(page),
            "discussMode": "1",
            "feedType": "feed",
            "blockStatus": "0",
            "fromFeedAuthor": "1" if author_only else "0",
        }
        try:
            payload = self.api_get("/v6/feed/replyList", params)
        except CoolapkApiError as exc:
            if fallback_hot and exc.kind in ("auth_required", "captcha"):
                return self.hot_replies(feed_id, page=page)
            raise
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    def sub_replies(
        self,
        feed_id: int | str,
        reply_id: int | str,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        """Fetch nested replies under a parent reply via /v6/feed/replyList?feedType=feed_reply."""
        payload = self.api_get(
            "/v6/feed/replyList",
            {
                "id": str(reply_id),
                "listType": "",
                "page": str(page),
                "discussMode": "0",
                "feedType": "feed_reply",
                "blockStatus": "0",
                "fromFeedAuthor": "0",
            },
        )
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    def user_profile(self, uid: int | str) -> dict[str, Any]:
        payload = self.api_get("/v6/user/profile", {"uid": str(uid)})
        data = payload.get("data", {})
        return data if isinstance(data, dict) else {}

    def user_feeds(self, uid: int | str, page: int = 1) -> list[dict[str, Any]]:
        payload = self.api_get("/v6/user/feedList", {"uid": str(uid), "page": str(page)})
        data = payload.get("data", [])
        return data if isinstance(data, list) else []

    def feed_detail(self, feed_id: int | str) -> dict[str, Any]:
        payload = self.api_get("/v6/feed/detail", {"id": str(feed_id)})
        data = payload.get("data", {})
        return data if isinstance(data, dict) else {}

    def download_feed_pics(
        self,
        feed_id: int | str,
        out_dir: str | Path,
        *,
        limit: int | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Download original images attached to a feed into out_dir (direct by default)."""
        fid = str(feed_id)
        raw_detail = self.feed_detail(fid)
        norm = normalize_feed(raw_detail)
        if norm is None:
            raise CoolapkApiError(f"未获取到动态 {fid} 的有效内容", kind="api_error")

        pics = list(norm.get("pics") or [])
        if limit is not None and limit >= 0:
            pics = pics[:limit]

        dest_dir = Path(out_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        downloaded: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        for idx, url in enumerate(pics, 1):
            ext = _safe_image_ext(url)
            target = dest_dir / f"{fid}_{idx:02d}{ext}"
            if target.exists() and target.stat().st_size > 0 and not overwrite:
                downloaded.append(
                    {
                        "index": idx,
                        "url": url,
                        "path": str(target),
                        "bytes": target.stat().st_size,
                        "skipped": True,
                    }
                )
                continue

            self._throttle()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    "Referer": "https://www.coolapk.com/",
                },
            )
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    data = resp.read()
                target.write_bytes(data)
                downloaded.append(
                    {
                        "index": idx,
                        "url": url,
                        "path": str(target),
                        "bytes": len(data),
                        "skipped": False,
                    }
                )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                failed.append({"index": idx, "url": url, "error": str(reason)})

        return {
            "feed_id": fid,
            "out_dir": str(dest_dir),
            "total": len(pics),
            "downloaded": downloaded,
            "failed": failed,
        }

    def _expand_sub_replies(
        self,
        feed_id: str,
        replies: list[dict[str, Any]],
        max_expand: int,
    ) -> int:
        expanded = 0
        for reply in replies:
            if expanded >= max_expand:
                break
            rid = reply.get("id")
            if not rid:
                continue
            existing = reply.get("sub_replies") or []
            total = int(reply.get("reply_count") or 0)
            if total <= len(existing):
                continue
            try:
                raw_subs = self.sub_replies(feed_id, rid, page=1)
            except CoolapkApiError:
                continue
            seen_ids = {str(s.get("id") or "") for s in existing}
            merged = list(existing)
            for raw_sub in raw_subs:
                norm_sub = normalize_reply(raw_sub)
                if norm_sub is None:
                    continue
                sid = norm_sub["id"]
                if sid in seen_ids:
                    continue
                seen_ids.add(sid)
                merged.append(
                    {
                        "id": sid,
                        "created_at": norm_sub["created_at"],
                        "dateline": norm_sub["dateline"],
                        "author": norm_sub["author"],
                        "uid": norm_sub["uid"],
                        "likes": norm_sub["likes"],
                        "text": norm_sub["text"],
                    }
                )
            reply["sub_replies"] = merged
            expanded += 1
        return expanded

    def fetch_thread(
        self,
        feed_id: int | str,
        *,
        hot_limit: int = 10,
        latest_limit: int = 20,
        fetch_sub_replies: bool = True,
        max_sub_expand: int = 5,
    ) -> dict[str, Any]:
        """Aggregate full post, author follow-ups, hot replies, latest replies, and sub-replies."""
        fid = str(feed_id)
        notices: list[str] = []
        degraded = False
        post: dict[str, Any] | None = None
        author_replies: list[dict[str, Any]] = []
        hot_list: list[dict[str, Any]] = []
        latest_list: list[dict[str, Any]] = []

        auth_mode = "logged_in" if self.logged_in else "guest"

        if self.logged_in:
            try:
                raw_detail = self.feed_detail(fid)
                post = normalize_feed(raw_detail)
                if post is None:
                    degraded = True
                    notices.append("未解析到主帖详情内容。")
            except CoolapkApiError as exc:
                degraded = True
                notices.append(f"主帖详情获取失败：{exc}")
        else:
            degraded = True
            notices.append("当前为游客态：无法拉取 /v6/feed/detail 完整正文与翻页评论，已降级为热评模式。执行 `login` 后可获取全文。")

        try:
            raw_hot = self.hot_replies(fid, page=1)
            for r in raw_hot:
                norm = normalize_reply(r)
                if norm is not None:
                    hot_list.append(norm)
                    if len(hot_list) >= hot_limit:
                        break
        except CoolapkApiError as exc:
            notices.append(f"热门评论获取失败：{exc}")

        if self.logged_in:
            try:
                raw_latest = self.feed_replies(fid, page=1, list_type="lastupdate_desc")
                for r in raw_latest:
                    norm = normalize_reply(r)
                    if norm is not None:
                        latest_list.append(norm)
                        if len(latest_list) >= latest_limit:
                            break
            except CoolapkApiError as exc:
                degraded = True
                notices.append(f"最新评论获取失败：{exc}")

            try:
                raw_author = self.feed_replies(
                    fid, page=1, list_type="lastupdate_desc", author_only=True
                )
                for r in raw_author:
                    norm = normalize_reply(r)
                    if norm is not None:
                        author_replies.append(norm)
            except CoolapkApiError as exc:
                notices.append(f"楼主追评获取失败：{exc}")

            if fetch_sub_replies and max_sub_expand > 0:
                used = self._expand_sub_replies(fid, author_replies, max_sub_expand)
                remaining = max(0, max_sub_expand - used)
                if remaining > 0:
                    self._expand_sub_replies(fid, hot_list, remaining)

        return {
            "feed_id": fid,
            "auth_mode": auth_mode,
            "degraded": degraded,
            "notices": notices,
            "post": post,
            "author_replies": author_replies,
            "hot_replies": hot_list,
            "latest_replies": latest_list,
        }
