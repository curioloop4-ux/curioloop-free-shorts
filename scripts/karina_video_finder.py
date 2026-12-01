#!/usr/bin/env python3
"""Search recent Karina/Aespa YouTube videos; download only a user-authorized URL."""
import json
import os
import sys
from pathlib import Path
import yt_dlp

QUERY = "ytsearch10:카리나 aespa"
OUT = Path("downloads")
OUT.mkdir(exist_ok=True)

def search():
    opts = {"quiet": True, "skip_download": True, "extract_flat": False, "ignoreerrors": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(QUERY, download=False)
    entries = (info or {}).get("entries") or []
    results = []
    for e in entries:
        if not e:
            continue
        item = {
            "title": e.get("title"),
            "channel": e.get("channel") or e.get("uploader"),
            "upload_date": e.get("upload_date"),
            "duration": e.get("duration"),
            "url": e.get("webpage_url") or e.get("url"),
        }
        results.append(item)
        print(f"- {item['upload_date'] or '날짜 미상'} | {item['title']} | {item['channel']} | {item['url']}")
    Path("karina_latest_results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"검색 결과 {len(results)}개")

def download_authorized():
    url = os.environ.get("VIDEO_URL", "").strip()
    confirmed = os.environ.get("CONFIRM_RIGHTS", "false").lower() == "true"
    if not url:
        print("다운로드 URL이 지정되지 않아 최신 영상 검색만 완료했습니다.")
        return
    if not confirmed:
        raise SystemExit("다운로드 중단: 영상의 저작권자이거나 다운로드 및 이용 허가를 받은 경우에만 확인란을 체크하세요.")
    opts = {
        "outtmpl": str(OUT / "%(title).120s [%(id)s].%(ext)s"),
        "format": "best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "restrictfilenames": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])

if __name__ == "__main__":
    search()
    download_authorized()
