#!/usr/bin/env python3
"""Find and download the newest Karina video files already stored in Google Drive."""
import os
import re
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

OUT = Path("karina_drive_downloads")
OUT.mkdir(exist_ok=True)
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing GitHub secret: {name}")
    return value

def drive_service():
    creds = Credentials(
        None,
        refresh_token=required("FANCAMVERSE_REFRESH_TOKEN"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=required("FANCAMVERSE_CLIENT_ID"),
        client_secret=required("FANCAMVERSE_CLIENT_SECRET"),
        scopes=SCOPES,
    )
    creds.refresh(Request())
    return build("drive", "v3", credentials=creds, cache_discovery=False)

def search_files(drive, keyword, limit):
    escaped = keyword.replace("\\", "\\\\").replace("'", "\\'")
    q = (
        "trashed = false and "
        "mimeType contains 'video/' and "
        f"name contains '{escaped}'"
    )
    found = []
    token = None
    while True:
        params = {
            "q": q,
            "pageSize": 100,
            "orderBy": "createdTime desc",
            "fields": "nextPageToken,files(id,name,mimeType,createdTime,size,webViewLink)",
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
            "corpora": "allDrives",
        }
        if token:
            params["pageToken"] = token
        result = drive.files().list(**params).execute()
        found.extend(result.get("files", []))
        token = result.get("nextPageToken")
        if not token or len(found) >= max(limit * 5, 100):
            break
    found.sort(key=lambda f: f.get("createdTime", ""), reverse=True)
    return found[:limit]

def download(drive, item):
    name = item.get("name", "video.mp4")
    safe = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" .") or f"{item['id']}.mp4"
    path = OUT / safe
    request = drive.files().get_media(fileId=item["id"], supportsAllDrives=True)
    with path.open("wb") as stream:
        downloader = MediaIoBaseDownload(stream, request, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            status, done = downloader.next_chunk()
            if status:
                print(f"Downloading {name}: {int(status.progress() * 100)}%")
    if path.stat().st_size == 0:
        path.unlink(missing_ok=True)
        raise RuntimeError(f"Empty download: {name}")
    print(f"DOWNLOADED: {path} ({path.stat().st_size} bytes)")

def main():
    keyword = os.getenv("DRIVE_FILENAME_KEYWORD", "카리나").strip() or "카리나"
    limit = max(1, min(int(os.getenv("MAX_DOWNLOADS", "5")), 20))
    drive = drive_service()
    files = search_files(drive, keyword, limit)
    if not files:
        print(f"No Drive video files matched filename keyword: {keyword}")
        return
    print(f"Found {len(files)} newest Drive video(s) matching '{keyword}':")
    for item in files:
        print(f"- {item.get('createdTime')} | {item.get('name')} | {item.get('size', '?')} bytes")
    for item in files:
        download(drive, item)

if __name__ == "__main__":
    main()
