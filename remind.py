#!/usr/bin/env python3
"""
Watch Later Reminder
从 B站公开收藏夹 + GitHub Issues 拉取待看视频与文章：
1. 生成 docs/data.json 供手机端 PWA 页面展示（主动获取）
2. 按需通过 Bark 推送随机条目到 iPhone（被动提醒）
"""

import argparse
import datetime
import json
import os
import random
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def http_get_json(url: str, headers: dict | None = None) -> dict | list:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_bark(bark_key: str, title: str, body: str, jump_url: str, group: str = "待看提醒") -> str:
    payload = {
        "title": title,
        "body": body,
        "url": jump_url,
        "group": group,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.day.app/{bark_key}",
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8")


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds or 0))
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fetch_bili_videos(media_id: str, max_pages: int = 5) -> list[dict]:
    if not media_id:
        return []
    videos = []
    for page in range(1, max_pages + 1):
        url = (
            "https://api.bilibili.com/x/v3/fav/resource/list"
            f"?media_id={media_id}&pn={page}&ps=20&platform=web"
        )
        res = http_get_json(url, headers={"Referer": "https://www.bilibili.com/"})
        if res.get("code") != 0:
            raise RuntimeError(f"B站接口返回异常 (code={res.get('code')}): {res.get('message')}")
        data = res.get("data") or {}
        medias = data.get("medias") or []
        for item in medias:
            # 过滤已失效视频
            if item.get("attr") == 9 or item.get("title") == "已失效视频":
                continue
            bvid = item.get("bvid", "")
            if not bvid:
                continue
            duration = int(item.get("duration") or 0)
            videos.append({
                "id": bvid,
                "bvid": bvid,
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
    articles = []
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
            "title": clean_title,
            "url": article_url,
            "domain": extract_domain(article_url),
            "issue_url": issue["html_url"],
            "created_at": issue.get("created_at", ""),
            "labels": [lb.get("name", "") for lb in (issue.get("labels") or [])],
        })
    return articles


def write_data_json(output_path: Path, videos: list[dict], articles: list[dict], repo: str) -> None:
    tz_cn = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(tz_cn).strftime("%Y-%m-%d %H:%M")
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


def push_notifications(bark_key: str, videos: list[dict], articles: list[dict]) -> None:
    if not bark_key:
        print("[SKIP] 未配置 BARK_KEY，跳过推送")
        return

    if videos:
        v = random.choice(videos)
        send_bark(
            bark_key=bark_key,
            title=f"📺 待看视频 ({v['duration_str']})",
            body=f"{v['title']}\nUP: {v['up']} · 共积压 {len(videos)} 个",
            jump_url=v["app_url"],
            group="B站待看",
        )
        print(f"[PUSH] 已推送视频: {v['title']} ({v['bvid']})")
    else:
        print("[INFO] B站收藏夹为空，未推送视频")

    if articles:
        a = random.choice(articles)
        source = f" ({a['domain']})" if a["domain"] else ""
        send_bark(
            bark_key=bark_key,
            title=f"📖 待看文章 · 共 {len(articles)} 篇",
            body=f"{a['title']}{source}",
            jump_url=a["url"],
            group="文章待看",
        )
        print(f"[PUSH] 已推送文章: {a['title']}")
    else:
        print("[INFO] 暂无待看文章，未推送文章")


def main() -> int:
    parser = argparse.ArgumentParser(description="同步待看清单并按需发送 Bark 推送")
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
    args = parser.parse_args()

    bark_key = os.environ.get("BARK_KEY", "").strip()
    media_id = os.environ.get("BILI_MEDIA_ID", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()

    videos = []
    if media_id:
        try:
            videos = fetch_bili_videos(media_id)
        except Exception as exc:
            print(f"[WARN] 拉取 B站收藏夹失败: {exc}", file=sys.stderr)
    else:
        print("[INFO] 未配置 BILI_MEDIA_ID，跳过 B站拉取")

    articles = []
    if repo and gh_token:
        try:
            articles = fetch_github_articles(repo, gh_token)
        except Exception as exc:
            print(f"[WARN] 拉取 GitHub Issues 失败: {exc}", file=sys.stderr)
    else:
        print("[INFO] 未配置 GITHUB_REPOSITORY / GITHUB_TOKEN，跳过文章拉取")

    write_data_json(Path(args.output), videos, articles, repo)

    if args.notify:
        push_notifications(bark_key, videos, articles)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
