"""Normalization, article parsing, metadata extraction, and renderers for CoolApk API data."""

from __future__ import annotations

import html
import json
import re
import time
from typing import Any

_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
_FEED_ID_RE = re.compile(r"(?:coolapk\.com)?/feed/(\d+)", re.IGNORECASE)
_TAG_RE = re.compile(r"#([^#\s<>{}]{1,40})#")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BLOCK_END_RE = re.compile(r"</(?:p|div|li|h[1-6])>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def _parse_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
    return default


def html_to_text(raw: str | None) -> str:
    """Convert CoolApk HTML snippets to plain text without truncating."""
    if not raw:
        return ""
    text = _BR_RE.sub("\n", str(raw))
    text = _BLOCK_END_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(lines)
    return _MULTI_NL_RE.sub("\n\n", text).strip()


def format_timestamp(ts: Any) -> str:
    """Format Unix timestamp (int, float, or numeric string) as YYYY-MM-DD HH:MM."""
    iv = _parse_int(ts, 0)
    if iv > 0:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(iv))
    return ""


def filter_by_days(
    items: list[dict[str, Any]],
    days: int | None,
    *,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Filter normalized feed dicts to keep only items created within the last N days."""
    if days is None or days <= 0:
        return list(items)
    cutoff = (now if now is not None else time.time()) - days * 86400
    return [it for it in items if _parse_int(it.get("dateline"), 0) >= cutoff]


def _unique(seq: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in seq:
        val = str(item).strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _collect_url(url: str, links: list[str], ref_ids: list[str]) -> None:
    clean = html.unescape(str(url or "")).strip()
    if not clean:
        return
    feed_match = _FEED_ID_RE.search(clean)
    if feed_match:
        ref_ids.append(feed_match.group(1))
        return
    if clean.startswith(("/t/", "/u/", "/apk/", "/game/", "/product/")):
        return
    if clean.startswith(("http://", "https://")):
        links.append(clean)


def extract_links_and_refs(item: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """Extract (external_links, referenced_feed_ids, tags) from a feed payload."""
    raw_msg = str(item.get("message") or "")
    links: list[str] = []
    ref_ids: list[str] = []
    tags: list[str] = []

    for href in _HREF_RE.findall(raw_msg):
        _collect_url(href, links, ref_ids)

    for url_field in (str(item.get("extra_url") or ""), str(item.get("media_url") or "")):
        if url_field.strip():
            _collect_url(url_field, links, ref_ids)

    rel_rows = item.get("relationRows")
    if isinstance(rel_rows, list):
        for row in rel_rows:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()
            et = str(row.get("entityType") or "")
            if title and (et == "topic" or "t/" in str(row.get("url") or "")):
                tags.append(title)

    plain = html_to_text(raw_msg)
    for tag in _TAG_RE.findall(plain):
        tags.append(tag)

    own_id = str(item.get("id") or item.get("entityId") or "")
    ref_ids = [rid for rid in _unique(ref_ids) if rid != own_id]
    return _unique(links), ref_ids, _unique(tags)


def extract_pics(item: dict[str, Any]) -> list[str]:
    """Merge picArr and pic fields into a deduplicated list of URLs."""
    pics: list[str] = []
    pic_arr = item.get("picArr")
    if isinstance(pic_arr, list):
        for p in pic_arr:
            if isinstance(p, str) and p.strip():
                pics.append(p.strip())
    single = item.get("pic")
    if isinstance(single, str) and single.strip():
        pics.append(single.strip())
    return _unique(pics)


def parse_article_raw_output(raw_output: Any) -> dict[str, Any] | None:
    """Parse CoolApk message_raw_output JSON blocks into full text, pics, links, and ref IDs."""
    if not raw_output:
        return None
    blocks: Any = raw_output
    if isinstance(raw_output, str):
        stripped = raw_output.strip()
        if not stripped or not stripped.startswith("["):
            return None
        try:
            blocks = json.loads(stripped)
        except json.JSONDecodeError:
            return None
    if not isinstance(blocks, list) or not blocks:
        return None

    parts: list[str] = []
    pics: list[str] = []
    links: list[str] = []
    ref_ids: list[str] = []
    img_idx = 0

    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "").strip()
        if btype == "text":
            raw_msg = str(block.get("message") or "")
            for href in _HREF_RE.findall(raw_msg):
                _collect_url(href, links, ref_ids)
            text = html_to_text(raw_msg)
            if text:
                parts.append(text)
        elif btype == "image":
            url = str(block.get("url") or "").strip()
            desc = html_to_text(block.get("description") or "")
            if url:
                pics.append(url)
            img_idx += 1
            if desc:
                parts.append(f"[图{img_idx}: {desc}]")
            else:
                parts.append(f"[图{img_idx}]")
        elif btype in ("shareUrl", "url", "link") or block.get("url"):
            url = str(block.get("url") or "").strip()
            title = html_to_text(block.get("title") or block.get("message") or url)
            if url:
                _collect_url(url, links, ref_ids)
                parts.append(f"[{title}]({url})")
            elif title:
                parts.append(title)
        else:
            fallback = html_to_text(block.get("message") or block.get("title") or "")
            if fallback:
                parts.append(fallback)

    full_text = _MULTI_NL_RE.sub("\n\n", "\n\n".join(parts)).strip()
    if not full_text and not pics:
        return None
    return {
        "text": full_text,
        "pics": _unique(pics),
        "links": _unique(links),
        "referenced_feed_ids": _unique(ref_ids),
    }


def normalize_feed(item: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a CoolApk feed dict; return None for non-content cards."""
    if not isinstance(item, dict):
        return None
    entity_type = str(item.get("entityType") or item.get("type") or "")
    if entity_type in ("card", "sponsorCard") or "entities" in item:
        return None
    feed_id = item.get("id") or item.get("entityId")
    if feed_id in (None, ""):
        return None

    own_id = str(feed_id)
    dateline = _parse_int(item.get("dateline"), 0)
    lastupdate = _parse_int(item.get("lastupdate"), 0)
    feed_type = str(item.get("feedType") or "")
    links, ref_ids, tags = extract_links_and_refs(item)
    pics = extract_pics(item)

    article = parse_article_raw_output(item.get("message_raw_output"))
    if article is not None:
        text = article["text"]
        pics = _unique(pics + article["pics"])
        links = _unique(links + article["links"])
        ref_ids = [rid for rid in _unique(ref_ids + article["referenced_feed_ids"]) if rid != own_id]
        for tag in _TAG_RE.findall(text):
            tags.append(tag)
        tags = _unique(tags)
        is_article = True
    else:
        body_raw = item.get("message") or item.get("summary") or ""
        text = html_to_text(body_raw)
        is_article = feed_type == "feedArticle"

    return {
        "id": own_id,
        "entity_type": entity_type,
        "feed_type": feed_type,
        "is_article": is_article,
        "created_at": format_timestamp(dateline),
        "updated_at": format_timestamp(lastupdate),
        "dateline": dateline,
        "author": str(item.get("username") or ""),
        "uid": str(item.get("uid") or ""),
        "device": str(item.get("device_title") or ""),
        "likes": _parse_int(item.get("likenum"), 0),
        "replies": _parse_int(item.get("replynum"), 0),
        "title": html_to_text(item.get("title") or ""),
        "text": text,
        "tags": tags,
        "links": links,
        "referenced_feed_ids": ref_ids,
        "pics": pics,
    }


def normalize_reply(item: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a CoolApk reply dict including nested replyRows."""
    if not isinstance(item, dict):
        return None
    et = str(item.get("entityType") or item.get("type") or "")
    if et in ("card", "sponsorCard") or "entities" in item:
        return None
    rid = item.get("id") or item.get("entityId")
    if rid in (None, "") or str(rid).startswith("sponsor"):
        return None
    dateline = _parse_int(item.get("dateline"), 0)
    sub_replies: list[dict[str, Any]] = []
    rows = item.get("replyRows")
    if isinstance(rows, list):
        for sr in rows:
            if not isinstance(sr, dict):
                continue
            sdt = _parse_int(sr.get("dateline"), 0)
            sub_replies.append(
                {
                    "id": str(sr.get("id") or ""),
                    "created_at": format_timestamp(sdt),
                    "dateline": sdt,
                    "author": str(sr.get("username") or ""),
                    "uid": str(sr.get("uid") or ""),
                    "likes": _parse_int(sr.get("likenum"), 0),
                    "text": html_to_text(sr.get("message") or ""),
                }
            )
    return {
        "id": str(rid),
        "created_at": format_timestamp(dateline),
        "dateline": dateline,
        "author": str(item.get("username") or ""),
        "uid": str(item.get("uid") or ""),
        "likes": _parse_int(item.get("likenum"), 0),
        "reply_count": _parse_int(item.get("replynum"), len(sub_replies)),
        "is_feed_author": bool(_parse_int(item.get("isFeedAuthor"), 0)),
        "text": html_to_text(item.get("message") or ""),
        "sub_replies": sub_replies,
    }


def normalize_profile(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "uid": str(item.get("uid") or ""),
        "username": str(item.get("username") or ""),
        "level": item.get("level", "?"),
        "feeds": item.get("feed", "?"),
        "follows": item.get("follow", "?"),
        "fans": item.get("fans", "?"),
        "bio": html_to_text(item.get("userBio") or ""),
    }


def render_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def render_profile(profile: dict[str, Any]) -> str:
    lines = [
        f"=== {profile['username']} (UID: {profile['uid']}) ===",
        f"等级: {profile['level']} | 动态: {profile['feeds']} | 关注: {profile['follows']} | 粉丝: {profile['fans']}",
    ]
    if profile.get("bio"):
        lines.append(f"简介: {profile['bio']}")
    return "\n".join(lines)


def render_feeds(feeds: list[dict[str, Any]], header: str = "") -> str:
    lines: list[str] = []
    if header:
        lines.append(f"=== {header} ===")
        lines.append("")
    if not feeds:
        lines.append("（无匹配内容）")
        return "\n".join(lines)
    for item in feeds:
        dev = f" [{item['device']}]" if item["device"] else ""
        title = f" | {item['title']}" if item["title"] else ""
        lines.append(
            f"[{item['created_at']}] id={item['id']} ({item['entity_type']}) "
            f"@{item['author']}{dev} 赞{item['likes']} 评{item['replies']}{title}"
        )
        if item["text"]:
            lines.append(item["text"])
        meta: list[str] = []
        if item["tags"]:
            meta.append("话题: " + ", ".join(item["tags"]))
        if item["links"]:
            meta.append("外链: " + ", ".join(item["links"]))
        if item["referenced_feed_ids"]:
            meta.append("引用帖: " + ", ".join(item["referenced_feed_ids"]))
        if item["pics"]:
            meta.append(f"图片: {len(item['pics'])} 张")
        if meta:
            lines.append(" | ".join(meta))
        lines.append("")
    return "\n".join(lines).rstrip()


def render_replies(replies: list[dict[str, Any]], header: str = "") -> str:
    lines: list[str] = []
    if header:
        lines.append(f"=== {header} ===")
        lines.append("")
    if not replies:
        lines.append("（无评论）")
        return "\n".join(lines)
    for r in replies:
        tag = " [楼主]" if r.get("is_feed_author") else ""
        lines.append(f"[{r['created_at']}] @{r['author']}{tag} 赞{r['likes']}: {r['text']}")
        for sr in r.get("sub_replies") or []:
            lines.append(f"  -> [{sr['created_at']}] @{sr['author']} 赞{sr['likes']}: {sr['text']}")
    return "\n".join(lines)


def _append_reply_md(lines: list[str], replies: list[dict[str, Any]]) -> None:
    for r in replies:
        tag = " `[楼主]`" if r.get("is_feed_author") else ""
        lines.append(f"- **@{r['author']}**{tag} ({r['created_at']} · 赞{r['likes']}): {r['text']}")
        for sr in r.get("sub_replies") or []:
            lines.append(f"  - **@{sr['author']}** ({sr['created_at']} · 赞{sr['likes']}): {sr['text']}")


def render_thread_markdown(thread: dict[str, Any]) -> str:
    """Render an aggregated thread dict into structured Markdown for AI or human reading."""
    lines: list[str] = []
    post = thread.get("post")
    fid = thread.get("feed_id", "")
    title = (post or {}).get("title") or f"酷安帖子 {fid}"
    lines.append(f"# {title}")
    lines.append("")

    mode = "已登录" if thread.get("auth_mode") == "logged_in" else "游客态"
    degraded = "（降级）" if thread.get("degraded") else ""
    lines.append(f"- 帖子 ID: `{fid}` | 模式: {mode}{degraded}")
    if post:
        dev = f" | 机型: {post['device']}" if post.get("device") else ""
        lines.append(
            f"- 作者: @{post['author']} (`uid={post['uid']}`){dev} | "
            f"发布时间: {post['created_at']} | 赞: {post['likes']} | 评: {post['replies']}"
        )
        if post.get("tags"):
            lines.append(f"- 话题: {', '.join(post['tags'])}")
    lines.append("")

    notices = thread.get("notices") or []
    if notices:
        lines.append("> 提示：")
        for n in notices:
            lines.append(f"> - {n}")
        lines.append("")

    if post:
        lines.append("## 正文")
        lines.append("")
        lines.append(post.get("text") or "（空正文）")
        lines.append("")

        if post.get("links"):
            lines.append("## 外链")
            for u in post["links"]:
                lines.append(f"- {u}")
            lines.append("")

        if post.get("referenced_feed_ids"):
            lines.append("## 站内引用帖 ID")
            for rid in post["referenced_feed_ids"]:
                lines.append(f"- `{rid}`")
            lines.append("")

        if post.get("pics"):
            lines.append(f"## 配图（{len(post['pics'])} 张）")
            for i, p in enumerate(post["pics"], 1):
                lines.append(f"- 图{i}: {p}")
            lines.append("")

    seen_ids: set[str] = set()
    author_replies = thread.get("author_replies") or []
    if author_replies:
        lines.append(f"## 楼主追评（{len(author_replies)} 条）")
        _append_reply_md(lines, author_replies)
        seen_ids.update(str(r.get("id") or "") for r in author_replies)
        lines.append("")

    hot_replies = [r for r in (thread.get("hot_replies") or []) if str(r.get("id") or "") not in seen_ids]
    if hot_replies:
        lines.append(f"## 热门评论（{len(hot_replies)} 条）")
        _append_reply_md(lines, hot_replies)
        seen_ids.update(str(r.get("id") or "") for r in hot_replies)
        lines.append("")

    latest_replies = [
        r for r in (thread.get("latest_replies") or []) if str(r.get("id") or "") not in seen_ids
    ]
    if latest_replies:
        lines.append(f"## 最新评论（{len(latest_replies)} 条，已去重）")
        _append_reply_md(lines, latest_replies)
        lines.append("")

    if not author_replies and not hot_replies and not latest_replies:
        lines.append("## 评论")
        lines.append("（暂无可用评论）")
        lines.append("")

    return "\n".join(lines).rstrip()
