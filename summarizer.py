#!/usr/bin/env python3
"""
AI Reading Assistant (summarizer.py)
阅读指定链接的视频（B站 / YouTube）或网页文章，调用 OpenAI 兼容大模型 API 生成结构化速读摘要报告。

既可作为本地 CLI 独立使用，也可被 remind.py 与 GitHub Actions 调用，写入 docs/summaries.json。
仅使用 Python 标准库，零第三方依赖。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

TRACKING_QUERY_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "spm_id_from", "vd_source", "from_spmid", "plat_id", "share_source",
    "share_medium", "share_plat", "share_session_id", "share_tag", "bbid",
    "ts", "fbclid", "gclid", "igshid", "ref", "s",
}

MAX_CONTENT_CHARS = 24000


def load_dotenv(env_path: Path | None = None) -> None:
    """加载本地 .env 文件（仅补充未设置的环境变量）。"""
    path = env_path or (Path(__file__).resolve().parent / ".env")
    if not path.is_file():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except Exception:
        pass


def now_cn_str() -> str:
    tz_cn = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime.now(tz_cn).strftime("%Y-%m-%d %H:%M:%S")


def format_duration(seconds: int | float) -> str:
    seconds = max(0, int(seconds or 0))
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def http_request(
    url: str,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    method: str = "GET",
    timeout: int = 25,
    retries: int = 2,
) -> tuple[bytes, str]:
    """发起 HTTP 请求并返回 (body_bytes, final_url)，带简单重试。"""
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        req_headers.update(headers)

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), resp.geturl()
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace").strip()[:300]
            except Exception:
                pass
            detail = f"HTTP {exc.code} {exc.reason}" + (f": {err_body}" if err_body else "")
            last_err = RuntimeError(detail)
            # 4xx（除 429）一般无需重试
            if 400 <= exc.code < 500 and exc.code != 429:
                raise last_err from exc
        except Exception as exc:
            last_err = exc
        if attempt < retries:
            time.sleep(1.2 * (attempt + 1))
    assert last_err is not None
    raise last_err


def http_get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> dict | list:
    raw, _ = http_request(url, headers=headers, timeout=timeout)
    return json.loads(raw.decode("utf-8"))


def normalize_url(url: str) -> str:
    """清理 URL 中的追踪参数与首尾空白。"""
    url = url.strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urllib.parse.urlsplit(url)
    if parsed.query:
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        filtered = [(k, v) for k, v in pairs if k.lower() not in TRACKING_QUERY_PARAMS]
        query = urllib.parse.urlencode(filtered)
    else:
        query = ""
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))


def resolve_redirect(url: str) -> str:
    """解析 b23.tv 等短链接的真实目标 URL。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.geturl()
    except Exception:
        return url


def extract_bili_bvid(url: str) -> str:
    """从 B站链接或文本中提取 BV 号（自动解析 b23.tv 短链）。"""
    target = url.strip()
    if "b23.tv/" in target:
        target = resolve_redirect(target)
    match = re.search(r"(BV[0-9A-Za-z]{10})", target)
    return match.group(1) if match else ""


def extract_youtube_id(url: str) -> str:
    """从 YouTube 链接提取 video_id。"""
    parsed = urllib.parse.urlsplit(url.strip())
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        vid = parsed.path.strip("/").split("/")[0]
        return vid if re.match(r"^[0-9A-Za-z_-]{11}$", vid) else ""
    if host in {"youtube.com", "m.youtube.com", "music.youtube.com"}:
        if parsed.path == "/watch":
            qs = urllib.parse.parse_qs(parsed.query)
            vid = (qs.get("v") or [""])[0]
            return vid if re.match(r"^[0-9A-Za-z_-]{11}$", vid) else ""
        m = re.match(r"^/(shorts|embed|live)/([0-9A-Za-z_-]{11})", parsed.path)
        if m:
            return m.group(2)
    return ""


def make_summary_key(url: str, bvid: str = "") -> str:
    """生成稳定的缓存 key，确保待看列表条目与手动输入 URL 可命中同一份缓存。"""
    if bvid:
        return f"bili:{bvid}"
    detected_bvid = extract_bili_bvid(url) if ("bilibili.com" in url or "b23.tv" in url) else ""
    if detected_bvid:
        return f"bili:{detected_bvid}"
    yt_id = extract_youtube_id(url)
    if yt_id:
        return f"yt:{yt_id}"
    norm = normalize_url(url)
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
    return f"url:{digest}"


def truncate_content(text: str, max_chars: int = MAX_CONTENT_CHARS) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.82)
    tail_len = max_chars - head_len - 40
    return (
        text[:head_len].rstrip()
        + "\n\n[... 原文较长，中间部分已省略 ...]\n\n"
        + text[-tail_len:].lstrip()
    )


# ---------------------------------------------------------------------------
# Content Extractors: Bilibili / YouTube / Web Article
# ---------------------------------------------------------------------------

def _bili_headers(sessdata: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
        "Accept": "application/json, text/plain, */*",
    }
    if sessdata:
        headers["Cookie"] = f"SESSDATA={sessdata}"
    return headers


def extract_bilibili_content(url: str, sessdata: str = "") -> dict:
    bvid = extract_bili_bvid(url)
    if not bvid:
        raise ValueError(f"无法从链接中识别 B站 BV 号: {url}")

    headers = _bili_headers(sessdata)
    view_res = http_get_json(
        f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
        headers=headers,
    )
    if view_res.get("code") != 0:
        raise RuntimeError(f"获取 B站视频信息失败: {view_res.get('message')}")

    data = view_res.get("data") or {}
    title = data.get("title") or bvid
    desc = (data.get("desc") or "").strip()
    author = (data.get("owner") or {}).get("name") or ""
    duration = int(data.get("duration") or 0)
    aid = data.get("aid")
    cid = data.get("cid")
    pages = data.get("pages") or []
    cover = (data.get("pic") or "").replace("http://", "https://")
    canonical_url = f"https://www.bilibili.com/video/{bvid}"

    # 1. 尝试获取字幕（CC / AI 字幕）
    transcript_lines: list[str] = []
    if cid:
        player_endpoints = [
            f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={cid}",
            f"https://api.bilibili.com/x/player/v2?bvid={bvid}&cid={cid}",
        ]
        subtitles = []
        for ep in player_endpoints:
            try:
                p_res = http_get_json(ep, headers=headers, timeout=15)
                if p_res.get("code") == 0:
                    subtitles = ((p_res.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                    if subtitles:
                        break
            except Exception:
                continue

        if subtitles:
            # 优先选择中文字幕
            def _sub_priority(item: dict) -> int:
                lan = (item.get("lan") or "").lower()
                if lan in {"zh-cn", "zh-hans"}:
                    return 0
                if "zh" in lan:
                    return 1
                if lan.startswith("en"):
                    return 2
                return 3

            subtitles.sort(key=_sub_priority)
            sub_url = subtitles[0].get("subtitle_url") or ""
            if sub_url.startswith("//"):
                sub_url = "https:" + sub_url
            if sub_url:
                try:
                    sub_json = http_get_json(sub_url, headers=headers, timeout=15)
                    for seg in sub_json.get("body") or []:
                        text = (seg.get("content") or "").strip()
                        if text:
                            ts = format_duration(seg.get("from") or 0)
                            transcript_lines.append(f"[{ts}] {text}")
                except Exception:
                    pass

    # 2. 获取标签 & 热门评论作为补充上下文（尤其在无字幕时非常有价值）
    tags: list[str] = []
    try:
        tag_res = http_get_json(
            f"https://api.bilibili.com/x/tag/archive/tags?bvid={bvid}",
            headers=headers,
            timeout=10,
        )
        if tag_res.get("code") == 0:
            tags = [t.get("tag_name", "") for t in (tag_res.get("data") or []) if t.get("tag_name")]
    except Exception:
        pass

    hot_comments: list[str] = []
    if aid and not transcript_lines:
        try:
            rep_res = http_get_json(
                f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={aid}&mode=3&ps=8",
                headers=headers,
                timeout=10,
            )
            if rep_res.get("code") == 0:
                replies = (rep_res.get("data") or {}).get("replies") or []
                for r in replies[:8]:
                    msg = ((r.get("content") or {}).get("message") or "").strip()
                    if msg:
                        hot_comments.append(msg[:220])
        except Exception:
            pass

    parts_text = ""
    if len(pages) > 1:
        parts_text = "\n".join(
            f"- P{p.get('page')}: {p.get('part')} ({format_duration(p.get('duration') or 0)})"
            for p in pages[:30]
        )

    sections = [
        f"视频标题：{title}",
        f"UP主：{author}" if author else "",
        f"时长：{format_duration(duration)}",
        f"标签：{', '.join(tags)}" if tags else "",
        f"视频简介：\n{desc}" if desc else "",
        f"分P目录：\n{parts_text}" if parts_text else "",
    ]

    if transcript_lines:
        content_basis = "subtitle"
        sections.append("完整字幕（含时间戳）：\n" + "\n".join(transcript_lines))
    else:
        content_basis = "metadata_only"
        if hot_comments:
            sections.append("观众热门评论（辅助参考）：\n" + "\n".join(f"- {c}" for c in hot_comments))

    return {
        "key": f"bili:{bvid}",
        "url": canonical_url,
        "bvid": bvid,
        "title": title,
        "author": author,
        "cover": cover,
        "duration": duration,
        "duration_str": format_duration(duration),
        "source_type": "bilibili",
        "content_basis": content_basis,
        "content": truncate_content("\n\n".join(s for s in sections if s)),
    }


def extract_youtube_content(url: str) -> dict:
    vid = extract_youtube_id(url)
    if not vid:
        raise ValueError(f"无法识别 YouTube 视频 ID: {url}")

    watch_url = f"https://www.youtube.com/watch?v={vid}"
    raw, _ = http_request(watch_url, timeout=25)
    page_html = raw.decode("utf-8", errors="replace")

    # 提取 ytInitialPlayerResponse
    player_resp: dict = {}
    m = re.search(r"ytInitialPlayerResponse\s*=\s*(\{.+?\});\s*(?:var|</script>)", page_html, re.S)
    if m:
        try:
            player_resp = json.loads(m.group(1))
        except Exception:
            pass

    details = player_resp.get("videoDetails") or {}
    title = details.get("title") or f"YouTube Video ({vid})"
    author = details.get("author") or ""
    duration = int(details.get("lengthSeconds") or 0)
    desc = (details.get("shortDescription") or "").strip()

    transcript_lines: list[str] = []
    tracks = (
        ((player_resp.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {})
        .get("captionTracks") or []
    )
    if tracks:
        def _yt_priority(t: dict) -> int:
            code = (t.get("languageCode") or "").lower()
            if code in {"zh-hans", "zh-cn"}:
                return 0
            if code.startswith("zh"):
                return 1
            if code.startswith("en"):
                return 2
            return 3

        tracks.sort(key=_yt_priority)
        base_url = tracks[0].get("baseUrl") or ""
        if base_url:
            try:
                cap_raw, _ = http_request(base_url, timeout=20)
                root = ET.fromstring(cap_raw)
                for node in root.findall(".//text"):
                    start = float(node.attrib.get("start") or 0)
                    txt = html.unescape("".join(node.itertext())).replace("\n", " ").strip()
                    if txt:
                        transcript_lines.append(f"[{format_duration(start)}] {txt}")
            except Exception:
                pass

    sections = [
        f"视频标题：{title}",
        f"频道：{author}" if author else "",
        f"时长：{format_duration(duration)}" if duration else "",
        f"简介：\n{desc[:3000]}" if desc else "",
    ]
    if transcript_lines:
        content_basis = "subtitle"
        sections.append("完整字幕（含时间戳）：\n" + "\n".join(transcript_lines))
    else:
        content_basis = "metadata_only"

    return {
        "key": f"yt:{vid}",
        "url": watch_url,
        "title": title,
        "author": author,
        "cover": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        "duration": duration,
        "duration_str": format_duration(duration) if duration else "",
        "source_type": "youtube",
        "content_basis": content_basis,
        "content": truncate_content("\n\n".join(s for s in sections if s)),
    }


class _ReadableHTMLParser(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside"}
    BLOCK_TAGS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "tr"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title = ""
        self.meta_desc = ""
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if attr_map.get("name", "").lower() == "description" and attr_map.get("content"):
                self.meta_desc = attr_map["content"].strip()
        elif tag in self.BLOCK_TAGS and self._skip_depth == 0:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth == 0:
            cleaned = re.sub(r"[ \t\r]+", " ", data)
            if cleaned.strip():
                self._chunks.append(cleaned)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        lines = [line.strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def extract_article_content(url: str) -> dict:
    norm_url = normalize_url(url)
    title = ""
    content_text = ""

    # 1. 优先使用 Jina Reader（对知乎、微信、Medium、SPA 博客正文提取效果极佳）
    try:
        jina_url = f"https://r.jina.ai/{norm_url}"
        raw, _ = http_request(
            jina_url,
            headers={"Accept": "text/plain", "X-Return-Format": "markdown"},
            timeout=25,
            retries=1,
        )
        jina_text = raw.decode("utf-8", errors="replace").strip()
        if len(jina_text) > 150:
            m_title = re.search(r"^Title:\s*(.+)$", jina_text, re.M)
            if m_title:
                title = m_title.group(1).strip()
            # 去掉 Jina 头部元信息，保留正文
            marker = "Markdown Content:"
            idx = jina_text.find(marker)
            content_text = jina_text[idx + len(marker):].strip() if idx != -1 else jina_text
    except Exception:
        pass

    # 2. 兜底直接请求原网页 + HTML 正文提取
    if len(content_text) < 150:
        raw, final_url = http_request(norm_url, timeout=20, retries=1)
        html_str = raw.decode("utf-8", errors="replace")
        parser = _ReadableHTMLParser()
        parser.feed(html_str)
        if not title:
            title = parser.title.strip()
        extracted = parser.get_text()
        if parser.meta_desc and parser.meta_desc not in extracted:
            extracted = f"页面简介：{parser.meta_desc}\n\n{extracted}"
        content_text = extracted
        norm_url = normalize_url(final_url)

    domain = urllib.parse.urlsplit(norm_url).netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]
    if not title:
        title = domain or norm_url

    content_basis = "article_text" if len(content_text) >= 120 else "metadata_only"

    return {
        "key": make_summary_key(norm_url),
        "url": norm_url,
        "title": title,
        "author": domain,
        "cover": "",
        "duration": 0,
        "duration_str": "",
        "source_type": "article",
        "content_basis": content_basis,
        "content": truncate_content(f"文章标题：{title}\n来源：{norm_url}\n\n正文：\n{content_text}"),
    }


def extract_content(url: str, sessdata: str = "") -> dict:
    """自动识别链接类型并提取待摘要内容。"""
    target = url.strip()
    if "b23.tv/" in target:
        target = resolve_redirect(target)
    if "bilibili.com" in target or re.match(r"^BV[0-9A-Za-z]{10}$", target):
        return extract_bilibili_content(target, sessdata=sessdata)
    if extract_youtube_id(target):
        return extract_youtube_content(target)
    return extract_article_content(target)


# ---------------------------------------------------------------------------
# OpenAI-Compatible LLM Summarizer
# ---------------------------------------------------------------------------

def resolve_llm_config(
    api_key: str = "",
    base_url: str = "",
    model: str = "",
) -> tuple[str, str, str]:
    key = (
        api_key
        or os.environ.get("LLM_API_KEY", "").strip()
        or os.environ.get("OPENAI_API_KEY", "").strip()
        or os.environ.get("DEEPSEEK_API_KEY", "").strip()
    )
    url = (
        base_url
        or os.environ.get("LLM_BASE_URL", "").strip()
        or os.environ.get("OPENAI_BASE_URL", "").strip()
    )
    if not url:
        if os.environ.get("DEEPSEEK_API_KEY", "").strip() and not os.environ.get("OPENAI_API_KEY", "").strip():
            url = "https://api.deepseek.com/v1"
        else:
            url = "https://api.openai.com/v1"
    url = url.rstrip("/")

    mdl = model or os.environ.get("LLM_MODEL", "").strip()
    if not mdl:
        mdl = "deepseek-chat" if "deepseek" in url.lower() else "gpt-4o-mini"
    return key, url, mdl


def _parse_llm_json(raw_text: str) -> dict:
    text = raw_text.strip()
    # 剥离 ```json ... ``` 代码块
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start:end + 1]
    return json.loads(text)


def call_llm_summarize(
    extracted: dict,
    api_key: str,
    base_url: str,
    model: str,
) -> dict:
    if not api_key:
        raise RuntimeError(
            "未配置 LLM_API_KEY（或 OPENAI_API_KEY / DEEPSEEK_API_KEY），无法生成 AI 摘要。"
        )

    basis_note = ""
    if extracted["content_basis"] == "metadata_only":
        basis_note = (
            "\n注意：未能获取到完整字幕或正文，仅提供了标题/简介/目录/热评等元信息。"
            "请严格基于给定信息总结，绝不要编造未出现的细节，并在 rating_reason 或 detailed_summary 中如实注明“仅基于简介/元信息生成”。"
        )

    system_prompt = (
        "你是一位高效、严谨的中文信息速读助手，专门帮用户快速消化待看视频与长文章。\n"
        "请阅读用户提供的内容，输出一份严格合法的 JSON（不要输出除 JSON 以外的任何多余文字），包含以下字段：\n"
        "{\n"
        '  "tldr": "一句话核心结论（不超过 60 字，直击要害）",\n'
        '  "rating": 4,\n'
        '  "rating_reason": "推荐观看/阅读指数的简短理由（1-5星，5星最值得精看原片/原文）",\n'
        '  "tags": ["3到5个简洁中文主题标签"],\n'
        '  "key_points": ["核心要点1（若原文含时间戳请保留如 [03:12]）", "核心要点2", "...（4到8条）"],\n'
        '  "detailed_summary": "结构化精读笔记（使用简洁 Markdown 小标题与要点，帮助用户 1 分钟读完核心干货）",\n'
        '  "takeaways": ["可直接落地的启发或行动建议1", "启发2（1到3条）"]\n'
        "}\n"
        "要求：语言精炼、信息密度高、去除水话与客套，忠实于原内容。" + basis_note
    )

    endpoint = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": extracted["content"]},
        ],
    }

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    raw, _ = http_request(
        endpoint,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json; charset=utf-8",
        },
        data=body_bytes,
        method="POST",
        timeout=90,
        retries=1,
    )
    resp_json = json.loads(raw.decode("utf-8"))
    choices = resp_json.get("choices") or []
    if not choices:
        raise RuntimeError(f"大模型返回异常: {resp_json}")
    msg_content = ((choices[0].get("message") or {}).get("content") or "").strip()

    try:
        parsed = _parse_llm_json(msg_content)
    except Exception:
        # 兜底：模型未严格返回 JSON 时，保留原始文本为精读笔记
        parsed = {
            "tldr": extracted["title"],
            "rating": 3,
            "rating_reason": "模型返回非标准 JSON，已保留原始摘要文本",
            "tags": [],
            "key_points": [],
            "detailed_summary": msg_content,
            "takeaways": [],
        }

    rating = parsed.get("rating", 3)
    try:
        rating = max(1, min(5, int(rating)))
    except Exception:
        rating = 3

    return {
        "key": extracted["key"],
        "url": extracted["url"],
        "title": extracted["title"],
        "author": extracted.get("author", ""),
        "cover": extracted.get("cover", ""),
        "duration_str": extracted.get("duration_str", ""),
        "source_type": extracted["source_type"],
        "content_basis": extracted["content_basis"],
        "tldr": str(parsed.get("tldr") or "").strip(),
        "rating": rating,
        "rating_reason": str(parsed.get("rating_reason") or "").strip(),
        "tags": [str(t).strip() for t in (parsed.get("tags") or []) if str(t).strip()][:6],
        "key_points": [str(p).strip() for p in (parsed.get("key_points") or []) if str(p).strip()][:10],
        "detailed_summary": str(parsed.get("detailed_summary") or "").strip(),
        "takeaways": [str(t).strip() for t in (parsed.get("takeaways") or []) if str(t).strip()][:5],
        "model": model,
        "created_at": now_cn_str(),
    }


def format_markdown_report(record: dict) -> str:
    """将摘要记录格式化为易读的 Markdown 速读报告。"""
    stars = "★" * int(record.get("rating") or 3) + "☆" * (5 - int(record.get("rating") or 3))
    source_label = {
        "bilibili": "B站视频",
        "youtube": "YouTube 视频",
        "article": "网页文章",
    }.get(record.get("source_type", ""), "链接")

    basis_label = {
        "subtitle": "完整字幕",
        "article_text": "文章正文",
        "metadata_only": "简介/元信息（未获取到字幕或完整正文）",
    }.get(record.get("content_basis", ""), "")

    lines = [
        f"# {record.get('title', '速读报告')}",
        "",
        f"- **来源**：{source_label} · {record.get('url', '')}",
    ]
    if record.get("author"):
        lines.append(f"- **作者/站点**：{record['author']}")
    if record.get("duration_str"):
        lines.append(f"- **时长**：{record['duration_str']}")
    if basis_label:
        lines.append(f"- **摘要依据**：{basis_label}")
    lines.append(f"- **推荐指数**：{stars}（{record.get('rating_reason', '')}）")
    if record.get("tags"):
        lines.append(f"- **标签**：{' / '.join(record['tags'])}")
    lines.append(f"- **生成时间**：{record.get('created_at', '')}（模型：`{record.get('model', '')}`）")
    lines.append("")
    lines.append("## 一句话总结（TL;DR）")
    lines.append(f"> {record.get('tldr', '')}")
    lines.append("")

    if record.get("key_points"):
        lines.append("## 核心要点")
        for pt in record["key_points"]:
            lines.append(f"- {pt}")
        lines.append("")

    if record.get("detailed_summary"):
        lines.append("## 结构化精读笔记")
        lines.append(record["detailed_summary"])
        lines.append("")

    if record.get("takeaways"):
        lines.append("## 启发与行动建议")
        for tw in record["takeaways"]:
            lines.append(f"- {tw}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------
# Summary Store (docs/summaries.json)
# ---------------------------------------------------------------------------

def load_summary_store(store_path: Path, fallback_remote_url: str = "") -> dict:
    if store_path.is_file():
        try:
            data = json.loads(store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), dict):
                return data
        except Exception:
            pass
    if fallback_remote_url:
        try:
            data = http_get_json(fallback_remote_url, timeout=15)
            if isinstance(data, dict) and isinstance(data.get("items"), dict):
                return data
        except Exception:
            pass
    return {"updated_at": "", "items": {}}


def save_summary_store(store_path: Path, store: dict) -> None:
    store["updated_at"] = now_cn_str()
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")


def summarize_url(
    url: str,
    store_path: Path | None = None,
    force: bool = False,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    sessdata: str = "",
) -> dict:
    """对指定 URL 生成摘要报告（支持缓存复用）。"""
    load_dotenv()
    sess = sessdata or os.environ.get("BILI_SESSDATA", "").strip()
    key_val, base_val, model_val = resolve_llm_config(api_key, base_url, model)

    store: dict | None = None
    pre_key = make_summary_key(url)
    if store_path is not None:
        store = load_summary_store(store_path)
        if not force and pre_key in store["items"]:
            print(f"[CACHE] 命中已有摘要缓存: {pre_key}")
            return store["items"][pre_key]

    extracted = extract_content(url, sessdata=sess)
    real_key = extracted["key"]
    if store is not None and not force and real_key in store["items"]:
        print(f"[CACHE] 命中已有摘要缓存: {real_key}")
        return store["items"][real_key]

    print(
        f"[AI] 正在生成摘要 ({extracted['source_type']} / {extracted['content_basis']}): "
        f"{extracted['title']}"
    )
    record = call_llm_summarize(extracted, api_key=key_val, base_url=base_val, model=model_val)

    if store is not None and store_path is not None:
        store["items"][real_key] = record
        save_summary_store(store_path, store)
        print(f"[OK] 已写入摘要缓存 {store_path} ({real_key})")

    return record


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="AI 速读助手：读取 B站/YouTube 视频或文章链接并生成结构化摘要报告"
    )
    parser.add_argument("url", help="要阅读的视频或文章链接（也支持直接输入 BV 号）")
    parser.add_argument("--store", default="", help="可选：写入摘要库 JSON 路径（如 docs/summaries.json）")
    parser.add_argument("--output", "-o", default="", help="可选：将 Markdown 报告保存到指定文件")
    parser.add_argument("--force", action="store_true", help="忽略缓存强制重新生成")
    parser.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式输出")
    parser.add_argument("--model", default="", help="覆盖默认大模型名称")
    parser.add_argument("--base-url", default="", help="覆盖默认 OpenAI 兼容 Base URL")
    args = parser.parse_args()

    store_path = Path(args.store) if args.store else None
    try:
        record = summarize_url(
            args.url,
            store_path=store_path,
            force=args.force,
            base_url=args.base_url,
            model=args.model,
        )
    except Exception as exc:
        print(f"[ERROR] 生成摘要失败: {exc}", file=sys.stderr)
        return 1

    output_text = (
        json.dumps(record, ensure_ascii=False, indent=2)
        if args.as_json
        else format_markdown_report(record)
    )

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output_text, encoding="utf-8")
        print(f"[OK] 报告已保存到 {out_path}")
    else:
        print(output_text)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
