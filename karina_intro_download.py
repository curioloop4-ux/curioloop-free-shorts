#!/usr/bin/env python3
"""Render a Karina artist-introduction MP4 from the existing CurioLoop Drive inbox.
This workflow deliberately does not create a YouTube client or upload anything.
"""
import json
import os
import re
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

import artist_intro

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "work_artist_intro"
OUT.mkdir(parents=True, exist_ok=True)
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing GitHub secret: {name}")
    return value

def drive_client():
    credentials = Credentials(
        None,
        refresh_token=required("FANCAMVERSE_REFRESH_TOKEN"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=required("FANCAMVERSE_CLIENT_ID"),
        client_secret=required("FANCAMVERSE_CLIENT_SECRET"),
        scopes=SCOPES,
    )
    credentials.refresh(Request())
    return build("drive", "v3", credentials=credentials, cache_discovery=False)

def main():
    folder = required("FANCAMVERSE_DRIVE_FOLDER_ID")
    drive = drive_client()
    all_videos = artist_intro.scan(drive, folder)
    # The requested source is specifically the 2026-11-28 original.
    # Require both the date token and Karina's name; never silently fall back
    # to another date's source.
    matches = [
        item for item in all_videos
        if "261128" in item.get("name", "").casefold()
        and (
            "카리나" in item.get("name", "").casefold()
            or "karina" in item.get("name", "").casefold()
        )
    ]
    if not matches:
        raise RuntimeError(
            "No matching 261128 Karina original was found in the configured Google Drive folder. "
            "The workflow requires both 261128 and Karina/카리나 in the filename; "
            "it will not silently use a different date or guess the artist."
        )

    print(f"Found {len(matches)} matching 261128 Karina original(s); newest matching files are tried first.")
    failures = []
    for attempt, item in enumerate(matches[:10], 1):
        print(f"RENDER ATTEMPT {attempt}/{min(len(matches), 10)}: {item['name']}")
        try:
            profile = artist_intro.profile(item["name"], target_hint="카리나")
            source = artist_intro.download(drive, item)
            research = {
                "artist": profile["artist"],
                "group": profile["group"],
                "narration": profile["narration"],
                "sources": profile.get("sources", []),
                "recent_news": profile.get("recent_news", {}),
                "research_queries": profile.get("research_queries", []),
                "drive_source_name": item["name"],
                "drive_source_id": item["id"],
            }
            research_path = OUT / "karina_research.json"
            research_path.write_text(
                json.dumps(research, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            history = {"opening_frames": {}, "used_background_music_ids": []}
            os.environ["INTRO_SOURCE_OFFSET_SECONDS"] = "10"
            os.environ["INTRO_VIDEO_CRF"] = "17"
            # The prior renderer always chose the single highest-motion segment.
            # Start this rotation at variant 1 so the next output differs from it;
            # every new manual workflow run advances to another non-overlapping segment.
            run_number = max(1, int(os.getenv("GITHUB_RUN_NUMBER", "1")))
            os.environ["INTRO_SEGMENT_VARIANT"] = str(run_number)
            print(f"Karina segment rotation: selecting non-overlapping segment variant {run_number + 1}.")
            rendered = artist_intro.render(source, profile, history, drive, folder)
            if not rendered.exists() or rendered.stat().st_size < 100_000:
                raise RuntimeError("Rendered MP4 is missing or unexpectedly small.")
            print(f"INTRO_VIDEO_READY: {rendered} ({rendered.stat().st_size} bytes)")
            print(f"DRIVE_SOURCE_USED: {item['name']}")
            return
        except Exception as exc:
            message = f"{item.get('name')}: {type(exc).__name__}: {exc}"
            failures.append(message)
            print("RENDER FAILED; trying the next newest Karina source:", message)

    raise RuntimeError(
        "Could not render a Karina introduction from the first 10 matching Drive files. "
        + " | ".join(failures[-10:])
    )

if __name__ == "__main__":
    main()
