#!/usr/bin/env python3
"""
Watch Later Reminder + AI Reading Assistant
从 B站公开收藏夹 + GitHub Issues 拉取待看视频与文章：
1. 生成 docs/data.json 供手机端 PWA 页面展示（主动获取）
2. 自动/按需调用 AI 速读助手生成摘要报告，写入 docs/summaries.json
3. 按需通过 Bark 推送随机条目（含 AI 一句话总结）到 iPhone（被动提醒）
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from summarizer import (
    format_duration,
    load_dotenv,
    load_summary_store,
    make_summary_key,
    resolve_llm_config,
    save_summary_store,
    summarize_url,
)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def http_get_json(url: str, headers: dict[str, str] | None = None, retries: int = 2) -> dict | list:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        req_headers.update(headers)

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_err = exc
            if 400 <= exc.code < 500 and exc.code not in {412, 429}:
                raise
        except Exception as exc:
            last_err = exc
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    assert last_err is not None
    raise last_err


def normalize_bark_url(bark_key: str) -> str:
    """兼容仅填写 Key、带斜杠 Key、以及直接粘贴完整 Bark URL（含自建服务器）。"""
    raw = bark_key.strip().rstrip("/")
    if not raw:
        return ""
    if re.match(r"^https?://", raw, re.I):
        return raw
    return f"https://api.day.app/{raw.lstrip('/')}"


def normalize_bili_media_id(raw: str) -> str:
    """兼容纯数字 ID 或完整 B站收藏夹链接（自动提取 fid / media_id）。"""
    val = raw.strip()
    if not val:
        return ""
    if val.isdigit():
        return val
    m = re.search(r"[?&](?:fid|media_id)=(\d+)", val)
    if m:
        return m.group(1)
    digits = re.findall(r"\d{6,}", val)
    return digits[-1] if digits else val


def send_bark(bark_key: str, title: str, body: str, jump_url: str, group: str = "待看提醒") -> str:
    endpoint = normalize_bark_url(bark_key)
    if not endpoint:
        raise ValueError("Bark Key 为空")
    payload = {
        "title": title,
        "body": body,
        "url": jump_url,
        "group": group,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        text = resp.read().decode("utf-8", errors="replace")
        try:
            res_json = json.loads(text)
            if isinstance(res_json, dict) and res_json.get("code") not in (None, 200):
                raise RuntimeError(f"Bark 返回异常: {res_json}")
        except json.JSONDecodeError:
            pass
        return text


def fetch_bili_videos(media_id: str, max_pages: int = 10, sessdata: str = "") -> list[dict]:
    clean_id = normalize_bili_media_id(media_id)
    if not clean_id:
        return []

    headers = {
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }
    if sessdata:
        headers["Cookie"] = f"SESSDATA={sessdata}"

    videos: list[dict] = []
    seen_bvids: set[str] = set()
    for page in range(1, max_pages + 1):
        url = (
            "https://api.bilibili.com/x/v3/fav/resource/list"
            f"?media_id={clean_id}&pn={page}&ps=20&platform=web"
        )
        res = http_get_json(url, headers=headers)
        if res.get("code") != 0:
            raise RuntimeError(f"B站接口返回异常 (code={res.get('code')}): {res.get('message')}")
        data = res.get("data") or {}
        medias = data.get("medias") or []
        for item in medias:
            # 过滤已失效视频
            if item.get("attr") == 9 or item.get("title") == "已失效视频":
                continue
            bvid = item.get("bvid", "")
            if not bvid or bvid in seen_bvids:
                continue
            seen_bvids.add(bvid)
            duration = int(item.get("duration") or 0)
            videos.append({
                "id": bvid,
                "bvid": bvid,
                "summary_key": f"bili:{bvid}",
                "title": item.get("title", "无标题"),
                "up": (item.get("upper") or {}).get("name", ""),
                "cover": (item.get("cover") or "").replace("http://", "https://"),
                "duration": duration,
                "duration_str": format_duration(duration),
                "fav_time": int(item.get("fav_time") or 0),
                "web_url": f"https://www.bilibili.com/video/{bvid}",
                "app_url": f"bilibili://video/{bvid}",
            })
        if not data.get("has_more"):
            break
    return videos


def extract_domain(url: str) -> str:
    match = re.match(r"https?://([^/]+)", url)
    if not match:
        return ""
    host = match.group(1).lower()
    return host[4:] if host.startswith("www.") else host


def fetch_github_articles(repo: str, token: str) -> list[dict]:
    if not (repo and token):
        return []
    url = f"https://api.github.com/repos/{repo}/issues?state=open&per_page=100"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    issues = http_get_json(url, headers=headers)
    articles: list[dict] = []
    for issue in issues:
        if "pull_request" in issue:
            continue
        body_text = issue.get("body") or ""
        title_text = issue.get("title") or ""
        match = re.search(r"https?://[^\s<>\"'）)]+", f"{body_text}\n{title_text}")
        if not match:
            continue
        article_url = match.group(0).rstrip(".,;!?")
        clean_title = title_text.strip()
        if clean_title == article_url:
            clean_title = extract_domain(article_url) or article_url
        articles.append({
            "id": issue["number"],
            "number": issue["number"],
            "summary_key": make_summary_key(article_url),
            "title": clean_title,
            "url": article_url,
            "domain": extract_domain(article_url),
            "issue_url": issue["html_url"],
            "created_at": issue.get("created_at", ""),
            "labels": [lb.get("name", "") for lb in (issue.get("labels") or [])],
        })
    return articles


def guess_pages_summaries_url(repo: str) -> str:
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    return f"https://{owner}.github.io/{name}/summaries.json"


def auto_summarize_new_items(
    videos: list[dict],
    articles: list[dict],
    summaries_path: Path,
    max_items: int = 3,
    sessdata: str = "",
) -> int:
    """自动为待看清单中尚未生成摘要的新视频/新文章生成 AI 摘要（受 max_items 限制防超时）。"""
    api_key, base_url, model = resolve_llm_config()
    if not api_key:
        print("[INFO] 未配置 LLM_API_KEY，跳过自动 AI 摘要")
        return 0
    if max_items <= 0:
        return 0

    store = load_summary_store(summaries_path)
    existing = store.get("items") or {}

    candidates: list[tuple[str, str, str]] = []
    for a in articles:
        if a["summary_key"] not in existing:
            candidates.append((a["summary_key"], a["url"], a["title"]))
    for v in videos:
        if v["summary_key"] not in existing:
            candidates.append((v["summary_key"], v["web_url"], v["title"]))

    if not candidates:
        print("[INFO] 待看清单内所有条目均已有 AI 摘要缓存")
        return 0

    generated = 0
    for key, url, title in candidates[:max_items]:
        try:
            summarize_url(
                url,
                store_path=summaries_path,
                api_key=api_key,
                base_url=base_url,
                model=model,
                sessdata=sessdata,
            )
            generated += 1
        except Exception as exc:
            print(f"[WARN] 自动摘要失败 ({title}): {exc}", file=sys.stderr)
    print(f"[OK] 本次自动生成 AI 摘要 {generated} 篇（待生成剩余 {max(0, len(candidates) - generated)} 篇）")
    return generated


def write_data_json(output_path: Path, videos: list[dict], articles: list[dict], repo: str) -> None:
    tz_cn = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(tz_cn).strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "updated_at": now_str,
        "repo": repo,
        "counts": {
            "videos": len(videos),
            "articles": len(articles),
        },
        "videos": videos,
        "articles": articles,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] 已写入 {output_path}（视频 {len(videos)} 个，文章 {len(articles)} 篇）")


def push_notifications(
    bark_key: str,
    videos: list[dict],
    articles: list[dict],
    summaries: dict[str, dict] | None = None,
) -> None:
    if not bark_key:
        print("[SKIP] 未配置 BARK_KEY，跳过推送")
        return

    summaries = summaries or {}

    if videos:
        v = random.choice(videos)
        s = summaries.get(v.get("summary_key", ""))
        tldr_line = f"\nAI速读：{s['tldr']}" if (s and s.get("tldr")) else ""
        try:
            send_bark(
                bark_key=bark_key,
                title=f"📺 待看视频 ({v['duration_str']})",
                body=f"{v['title']}\nUP: {v['up']} · 共积压 {len(videos)} 个{tldr_line}",
                jump_url=v["app_url"],
                group="B站待看",
            )
            print(f"[PUSH] 已推送视频: {v['title']} ({v['bvid']})")
        except Exception as exc:
            # 推送失败不阻断 GitHub Pages 部署，避免待看列表停止更新
            print(f"[WARN] Bark 推送视频失败（不影响页面更新）: {exc}", file=sys.stderr)
    else:
        print("[INFO] B站收藏夹为空，未推送视频")

    if articles:
        a = random.choice(articles)
        source = f" ({a['domain']})" if a["domain"] else ""
        s = summaries.get(a.get("summary_key", ""))
        tldr_line = f"\nAI速读：{s['tldr']}" if (s and s.get("tldr")) else ""
        try:
            send_bark(
                bark_key=bark_key,
                title=f"📖 待看文章 · 共 {len(articles)} 篇",
                body=f"{a['title']}{source}{tldr_line}",
                jump_url=a["url"],
                group="文章待看",
            )
            print(f"[PUSH] 已推送文章: {a['title']}")
        except Exception as exc:
            print(f"[WARN] Bark 推送文章失败（不影响页面更新）: {exc}", file=sys.stderr)
    else:
        print("[INFO] 暂无待看文章，未推送文章")


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="同步待看清单、生成 AI 摘要并按需发送 Bark 推送")
    parser.add_argument(
        "--notify",
        action="store_true",
        help="同步完成后随机抽取视频和文章发送 Bark 推送",
    )
    parser.add_argument(
        "--output",
        default="docs/data.json",
        help="输出的 JSON 数据路径（默认 docs/data.json）",
    )
    parser.add_argument(
        "--summaries",
        default="docs/summaries.json",
        help="AI 摘要库路径（默认 docs/summaries.json）",
    )
    parser.add_argument(
        "--summarize-url",
        default="",
        help="按需为指定链接生成 AI 摘要报告并写入摘要库",
    )
    parser.add_argument(
        "--force-summarize",
        action="store_true",
        help="配合 --summarize-url 忽略缓存强制重新生成",
    )
    parser.add_argument(
        "--no-auto-summarize",
        action="store_true",
        help="跳过本次自动为新收藏生成 AI 摘要",
    )
    parser.add_argument(
        "--max-summarize",
        type=int,
        default=int(os.environ.get("MAX_AUTO_SUMMARIZE", "3") or "3"),
        help="单次自动生成摘要的最大篇数（默认 3）",
    )
    args = parser.parse_args()

    bark_key = os.environ.get("BARK_KEY", "").strip()
    media_id = os.environ.get("BILI_MEDIA_ID", "").strip()
    sessdata = os.environ.get("BILI_SESSDATA", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    llm_key, _, llm_model = resolve_llm_config()

    print(
        f"[ENV] BILI_MEDIA_ID={'已配置' if media_id else '未配置'} | "
        f"BARK_KEY={'已配置' if bark_key else '未配置'} | "
        f"LLM_API_KEY={'已配置(' + llm_model + ')' if llm_key else '未配置'} | "
        f"BILI_SESSDATA={'已配置' if sessdata else '未配置'}"
    )

    summaries_path = Path(args.summaries)
    # 若本地尚无 summaries.json，尝试从已部署的 GitHub Pages 拉取以继承历史缓存
    store = load_summary_store(summaries_path, fallback_remote_url=guess_pages_summaries_url(repo))
    if not summaries_path.is_file():
        save_summary_store(summaries_path, store)

    # 1. 按需为指定链接生成 AI 摘要
    if args.summarize_url.strip():
        target_url = args.summarize_url.strip()
        target_key = make_summary_key(target_url)
        try:
            record = summarize_url(
                target_url,
                store_path=summaries_path,
                force=args.force_summarize,
                sessdata=sessdata,
            )
            latest_store = load_summary_store(summaries_path)
            latest_store["last_task"] = {
                "url": target_url,
                "key": record.get("key") or target_key,
                "status": "ok",
                "error": "",
                "updated_at": record.get("created_at") or "",
            }
            save_summary_store(summaries_path, latest_store)
            if bark_key:
                try:
                    pages_url = f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/" if "/" in repo else record["url"]
                    send_bark(
                        bark_key=bark_key,
                        title=f"🤖 AI 速读完成：{record['title'][:28]}",
                        body=f"{record.get('tldr', '')}",
                        jump_url=pages_url,
                        group="AI速读",
                    )
                except Exception as exc:
                    print(f"[WARN] Bark 推送摘要完成通知失败: {exc}", file=sys.stderr)
        except Exception as exc:
            print(f"[WARN] 指定链接摘要生成失败: {exc}", file=sys.stderr)
            latest_store = load_summary_store(summaries_path)
            latest_store["last_task"] = {
                "url": target_url,
                "key": target_key,
                "status": "error",
                "error": str(exc)[:300],
                "updated_at": datetime.datetime.now(
                    datetime.timezone(datetime.timedelta(hours=8))
                ).strftime("%Y-%m-%d %H:%M:%S"),
            }
            save_summary_store(summaries_path, latest_store)

    # 2. 同步 B站 cache 收藏夹
    videos: list[dict] = []
    if media_id:
        try:
            videos = fetch_bili_videos(media_id, sessdata=sessdata)
        except Exception as exc:
            print(f"[WARN] 拉取 B站收藏夹失败: {exc}", file=sys.stderr)
    else:
        print("[INFO] 未配置 BILI_MEDIA_ID，跳过 B站拉取")

    # 3. 同步 GitHub Issues 文章
    articles: list[dict] = []
    if repo and gh_token:
        try:
            articles = fetch_github_articles(repo, gh_token)
        except Exception as exc:
            print(f"[WARN] 拉取 GitHub Issues 失败: {exc}", file=sys.stderr)
    else:
        print("[INFO] 未配置 GITHUB_REPOSITORY / GITHUB_TOKEN，跳过文章拉取")

    # 4. 自动为新收藏生成 AI 摘要（未配置 LLM_API_KEY 或指定跳过则自动跳过）
    auto_env = os.environ.get("AUTO_SUMMARIZE", "true").strip().lower()
    if not args.no_auto_summarize and auto_env != "false" and not args.summarize_url.strip():
        auto_summarize_new_items(
            videos,
            articles,
            summaries_path=summaries_path,
            max_items=args.max_summarize,
            sessdata=sessdata,
        )

    write_data_json(Path(args.output), videos, articles, repo)

    # 5. 发送 Bark 推送（任何推送异常均已捕获，绝不阻断 Pages 部署）
    if args.notify:
        latest_store = load_summary_store(summaries_path)
        push_notifications(bark_key, videos, articles, summaries=latest_store.get("items") or {})

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
