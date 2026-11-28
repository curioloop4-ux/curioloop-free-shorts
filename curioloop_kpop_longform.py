import os
import re
import json
import math
import wave
import random
import subprocess
from pathlib import Path
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFont
from googleapiclient.http import MediaFileUpload

# Keep this workflow separate from all Shorts pipelines.
os.environ.setdefault("FANCAMVERSE_WORK_DIR", "work_curioloop_longform")
from curioloop_fancam import make_services, required, list_source_videos, identify_artist

ROOT = Path(__file__).parent
WORK = ROOT / "work_curioloop_longform"
WORK.mkdir(parents=True, exist_ok=True)
OUTPUT = WORK / "curioloop_kpop_highlights_longform.mp4"
WIDTH, HEIGHT, FPS = 1080, 1920, 30
VIDEO_COUNT = 10
MIN_CLIP, MAX_CLIP = 45.0, 70.0
EXPECTED_CHANNEL = os.getenv("EXPECTED_YOUTUBE_CHANNEL", "DailyNibble").strip()
FONT_PATH = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"


def run(args):
    subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def duration_of(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=True, capture_output=True, text=True
    )
    return float(result.stdout.strip())


def make_services_checked():
    drive, youtube = make_services()
    response = youtube.channels().list(part="snippet", mine=True).execute()
    channels = response.get("items", [])
    if len(channels) != 1:
        raise RuntimeError("Could not uniquely verify the authenticated YouTube channel.")
    actual = channels[0].get("snippet", {}).get("title", "")
    channel_id = channels[0].get("id", "")
    print(f"Authenticated YouTube channel: {actual} ({channel_id})")
    if actual.casefold() != EXPECTED_CHANNEL.casefold():
        raise RuntimeError(
            f"Upload blocked: expected channel '{EXPECTED_CHANNEL}', but OAuth belongs to '{actual}'."
        )
    return drive, youtube, channel_id


def download_source(drive, item, index):
    suffix = Path(item["name"]).suffix or ".mp4"
    target = WORK / f"source_{index:02d}{suffix}"
    request = drive.files().get_media(fileId=item["id"], supportsAllDrives=True)
    from googleapiclient.http import MediaIoBaseDownload
    with target.open("wb") as handle:
        downloader = MediaIoBaseDownload(handle, request, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            status, done = downloader.next_chunk()
            if status:
                print(f"Download {index}/10: {int(status.progress() * 100)}%")
    if not target.exists() or target.stat().st_size == 0:
        raise RuntimeError(f"Drive download failed or was empty: {item['name']}")
    return target


def make_contact_sheet(source, duration, index):
    frames_dir = WORK / f"frames_{index:02d}"
    frames_dir.mkdir(exist_ok=True)
    usable_start = min(3.0, max(0.0, duration - 1))
    usable_end = max(usable_start + 1, duration - 0.5)
    stamps = [usable_start + (usable_end - usable_start) * i / 23 for i in range(24)]
    images = []
    for n, stamp in enumerate(stamps):
        frame = frames_dir / f"f_{n:02d}.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{stamp:.2f}", "-i", str(source),
             "-frames:v", "1", "-vf", "scale=320:180:force_original_aspect_ratio=decrease,"
             "pad=320:180:(ow-iw)/2:(oh-ih)/2", str(frame)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if frame.exists() and frame.stat().st_size:
            images.append((stamp, Image.open(frame).convert("RGB")))
    if len(images) < 8:
        raise RuntimeError(f"Not enough readable frames to analyze {source.name}.")
    sheet = Image.new("RGB", (1280, 6 * 210), "black")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()
    for n, (stamp, img) in enumerate(images):
        x, y = (n % 4) * 320, (n // 4) * 210
        sheet.paste(img, (x, y))
        draw.text((x + 6, y + 183), f"{stamp:.1f}s", fill="white", font=font)
    path = WORK / f"contact_{index:02d}.jpg"
    sheet.save(path, quality=86)
    return path


def choose_highlight(source, duration, filename, index):
    clip_len = random.uniform(MIN_CLIP, min(MAX_CLIP, duration))
    if duration <= clip_len:
        return 0.0, duration
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        start = random.uniform(0, duration - clip_len)
        print(f"No Gemini key; random fallback segment for {filename}: {start:.1f}s")
        return start, clip_len

    sheet = make_contact_sheet(source, duration, index)
    prompt = (
        "Select ONE visually strongest continuous performance highlight from this K-pop fancam. "
        "Avoid waiting, walking, camera setup, empty stage, and transitions. "
        f"Source duration: {duration:.2f} seconds. Choose a segment between {MIN_CLIP:.0f} and "
        f"{min(MAX_CLIP, duration):.0f} seconds. Use the contact sheet timestamps to estimate "
        "the best segment. Return JSON only: "
        '{"start": 12.0, "duration": 58.0}. '
        "The segment must remain fully inside the source."
    )
    import base64
    import requests
    model = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    try:
        response = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": api_key},
            json={"contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg",
                                 "data": base64.b64encode(sheet.read_bytes()).decode("ascii")}}
            ]}], "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}},
            timeout=120
        )
        response.raise_for_status()
        raw = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        match = re.search(r"\{.*?\}", raw, re.S)
        if not match:
            raise RuntimeError("Gemini returned no highlight JSON.")
        data = json.loads(match.group(0))
        start = float(data["start"])
        length = float(data["duration"])
        if length < MIN_CLIP or length > MAX_CLIP or start < 0 or start + length > duration:
            raise RuntimeError(f"Gemini returned invalid highlight boundaries: {data}")
        return start, length
    except Exception as exc:
        start = random.uniform(0, duration - clip_len)
        print(f"Highlight AI fallback for {filename}: {type(exc).__name__}; using random {start:.1f}s segment.")
        return start, clip_len


def label_image(group, artist, index):
    image = Image.new("RGBA", (WIDTH, 190), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((32, 26, WIDTH - 32, 164), radius=28, fill=(0, 0, 0, 175))
    try:
        font = ImageFont.truetype(FONT_PATH, 54)
    except OSError:
        font = ImageFont.load_default()
    text = f"{group}  |  {artist}"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    while tw > WIDTH - 100 and getattr(font, "size", 54) > 24:
        font = ImageFont.truetype(FONT_PATH, font.size - 2)
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((WIDTH - tw) / 2, (190 - th) / 2 - 4), text, font=font,
              fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(0, 0, 0, 220))
    path = WORK / f"label_{index:02d}.png"
    image.save(path)
    return path


def render_segment(source, start, length, group, artist, index):
    label = label_image(group, artist, index)
    output = WORK / f"segment_{index:02d}.mp4"
    # Keep the original frame centered over a blurred vertical fill; remove source audio.
    vf = (
        "[0:v]split=2[bg][fg];"
        "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=24:12[blur];"
        "[fg]scale=1080:1920:force_original_aspect_ratio=decrease[front];"
        "[blur][front]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30,format=yuv420p[base];"
        "[base][1:v]overlay=0:70:enable='between(t,0,4)'[out]"
    )
    run([
        "ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(source),
        "-loop", "1", "-i", str(label), "-t", f"{length:.3f}",
        "-filter_complex", vf, "-map", "[out]", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-pix_fmt", "yuv420p", "-r", str(FPS), "-movflags", "+faststart", str(output)
    ])
    return output


def make_end_card():
    path = WORK / "end_card.png"
    image = Image.new("RGB", (WIDTH, HEIGHT), (12, 12, 20))
    draw = ImageDraw.Draw(image)
    try:
        title_font = ImageFont.truetype(FONT_PATH, 88)
        sub_font = ImageFont.truetype(FONT_PATH, 54)
    except OSError:
        title_font = sub_font = ImageFont.load_default()
    for text, y, font in [
        ("THANK YOU FOR WATCHING", 720, title_font),
        ("구독과 댓글 부탁드립니다", 930, sub_font),
        ("DAILYNIBBLE", 1080, sub_font),
    ]:
        box = draw.textbbox((0, 0), text, font=font)
        draw.text(((WIDTH - (box[2] - box[0])) / 2, y), text, font=font, fill="white")
    image.save(path)
    return path


def create_original_bgm(path, seconds):
    # Original synthesized instrumental: no third-party recording or sample is used.
    # Randomized tempo/key makes each render's backing track different.
    sample_rate = 22050
    bpm = random.choice([108, 112, 116, 120, 124])
    roots = random.choice([
        [0, 7, 9, 5, 0, 7, 4, 5, 0, 7, 9, 5, 2, 9, 7, 5],
        [2, 9, 11, 7, 2, 9, 4, 11, 0, 7, 9, 5, 2, 9, 7, 11],
        [4, 11, 0, 7, 4, 11, 2, 9, 5, 0, 7, 9, 4, 11, 7, 0]
    ])
    beat = 60.0 / bpm
    bar = beat * 4
    loop_seconds = bar * len(roots)
    count = int(sample_rate * loop_seconds)
    notes = []
    for bar_index in range(4):
        root = roots[bar_index]
        notes.append((bar_index * bar, root))
    samples = []
    for n in range(count):
        t = n / sample_rate
        local = t % loop_seconds
        bar_index = int(local // bar)
        beat_index = int((local % bar) // beat)
        root = roots[bar_index]
        chord = [root, root + 4, root + 7]
        value = 0.0
        # Soft bright chord pad and plucked eighth-note arpeggio.
        for semitone in chord:
            freq = 110.0 * (2 ** (semitone / 12))
            value += 0.055 * math.sin(2 * math.pi * freq * t)
        arp_note = chord[int((local % beat) / (beat / 2)) % 3]
        arp_freq = 220.0 * (2 ** (arp_note / 12))
        decay = math.exp(-((local % (beat / 2)) * 7.0))
        value += 0.12 * decay * math.sin(2 * math.pi * arp_freq * t)
        # Kick on each beat, clap on beats 2 and 4, and light hi-hat eighths.
        beat_pos = local % beat
        if beat_pos < 0.16:
            value += 0.42 * math.sin(2 * math.pi * (55 + 80 * math.exp(-beat_pos * 22)) * beat_pos) * math.exp(-beat_pos * 18)
        if beat_index in (1, 3) and beat_pos < 0.11:
            value += 0.12 * (random.random() * 2 - 1) * math.exp(-beat_pos * 28)
        eighth_pos = local % (beat / 2)
        if eighth_pos < 0.025:
            value += 0.045 * (random.random() * 2 - 1) * math.exp(-eighth_pos * 120)
        samples.append(max(-1.0, min(1.0, value)))
    import array
    pcm = array.array("h", (int(v * 24000) for v in samples))
    chunk = pcm.tobytes()
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        loops = int(seconds // loop_seconds) + 1
        for _ in range(loops):
            wav.writeframesraw(chunk)
        wav.writeframes(b"")
    run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-t", f"{seconds:.3f}",
         "-ac", "2", "-ar", "44100", str(path.with_suffix(".stereo.wav"))])
    path.with_suffix(".stereo.wav").replace(path)
    print(f"Generated original upbeat instrumental: {bpm} BPM; duration {seconds:.1f}s")


def main():
    drive, youtube, channel_id = make_services_checked()
    folder_id = required("FANCAMVERSE_DRIVE_FOLDER_ID")
    files = list_source_videos(drive, folder_id)
    eligible = []
    for item in files:
        artist, group, _ = identify_artist(item["name"])
        if artist and group:
            eligible.append((item, artist, group))
        else:
            print(f"Skipping unrecognized artist/group filename: {item['name']}")
    if len(eligible) < VIDEO_COUNT:
        raise RuntimeError(
            f"Need 10 identifiable original videos; found only {len(eligible)} in the Drive folder."
        )
    random.shuffle(eligible)
    selected = eligible[:VIDEO_COUNT]
    print("Randomly selected 10 distinct Drive originals:")
    for item, artist, group in selected:
        print(f" - {group} / {artist}: {item['name']}")

    segments = []
    manifest = []
    total_seconds = 0.0
    for index, (item, artist, group) in enumerate(selected, 1):
        source = download_source(drive, item, index)
        source_duration = duration_of(source)
        if source_duration < MIN_CLIP:
            raise RuntimeError(f"Source shorter than 45 seconds: {item['name']}")
        start, length = choose_highlight(source, source_duration, item["name"], index)
        print(f"Highlight {index}/10: {start:.1f}s to {start + length:.1f}s ({length:.1f}s)")
        segment = render_segment(source, start, length, group, artist, index)
        segments.append(segment)
        total_seconds += length
        manifest.append({
            "drive_file_id": item["id"], "source": item["name"],
            "group": group, "artist": artist, "start": round(start, 2),
            "duration": round(length, 2)
        })

    concat_list = WORK / "concat.txt"
    with concat_list.open("w", encoding="utf-8") as handle:
        for segment in segments:
            handle.write("file '" + str(segment.resolve()).replace("'", "'\\''") + "'\n")
    montage = WORK / "montage_no_audio.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", str(concat_list), "-c", "copy", str(montage)])

    end_card = make_end_card()
    end_card_video = WORK / "end_card.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(end_card),
         "-t", "4", "-r", str(FPS), "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-an", str(end_card_video)])
    final_concat = WORK / "final_concat.txt"
    with final_concat.open("w", encoding="utf-8") as handle:
        handle.write("file '" + str(montage.resolve()).replace("'", "'\\''") + "'\n")
        handle.write("file '" + str(end_card_video.resolve()).replace("'", "'\\''") + "'\n")
    silent_final = WORK / "silent_final.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", str(final_concat), "-c", "copy", str(silent_final)])

    final_seconds = duration_of(silent_final)
    music = WORK / "original_upbeat_bgm.wav"
    create_original_bgm(music, final_seconds)
    run(["ffmpeg", "-v", "error", "-y", "-i", str(silent_final), "-i", str(music),
         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
         "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(OUTPUT)])

    metadata = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "channel": EXPECTED_CHANNEL, "video_count": VIDEO_COUNT,
        "duration_seconds": round(duration_of(OUTPUT), 2),
        "format": "1080x1920 vertical", "original_audio": "removed",
        "music": "original procedurally synthesized instrumental",
        "sources": manifest
    }
    (WORK / "manifest.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Verify the rendered video dimensions and audio presence before upload.
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
         "-of", "json", str(OUTPUT)], check=True, capture_output=True, text=True
    )
    streams = json.loads(probe.stdout).get("streams", [])
    video_streams = [x for x in streams if x.get("codec_type") == "video"]
    audio_streams = [x for x in streams if x.get("codec_type") == "audio"]
    if not video_streams or (int(video_streams[0]["width"]), int(video_streams[0]["height"])) != (1080, 1920):
        raise RuntimeError("Output failed vertical-resolution verification.")
    if not audio_streams:
        raise RuntimeError("Output has no background-music audio stream.")
    print(f"Rendered and verified: {OUTPUT} ({metadata['duration_seconds']:.1f}s)")

    title = "K-POP Fancam Highlights | 10 Idol Performance Moments"
    description = (
        "A collection of 10 K-pop fancam performance highlights.\n"
        "Original camera audio has been removed and replaced with an original instrumental backing track.\n"
        "Subscribe and leave a comment with the next artist you want to see.\n\n"
        "#KPOP #Fancam #KpopHighlights #KpopPerformance #KpopIdol"
    )
    tags = ["K-pop", "K-pop fancam", "fancam highlights", "K-pop performance",
            "K-pop idols", "idol fancam", "K-pop compilation", "K-pop dance",
            "Korean pop", "K-pop stage"]
    body = {
        "snippet": {"title": title, "description": description, "tags": tags, "categoryId": "10"},
        "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
    }
    result = youtube.videos().insert(
        part="snippet,status", body=body,
        media_body=MediaFileUpload(str(OUTPUT), mimetype="video/mp4", resumable=True)
    ).execute()
    video_id = result.get("id")
    if not video_id:
        raise RuntimeError("YouTube did not return a video ID after upload.")
    returned_channel = (result.get("snippet") or {}).get("channelTitle", "")
    returned_privacy = (result.get("status") or {}).get("privacyStatus", "")
    if returned_channel.casefold() != EXPECTED_CHANNEL.casefold() or returned_privacy != "private":
        raise RuntimeError(
            f"Upload response mismatch: channel={returned_channel}, privacy={returned_privacy}, "
            f"expected channel={EXPECTED_CHANNEL}, privacy=private."
        )
    print(f"PRIVATE UPLOAD VERIFIED: https://www.youtube.com/watch?v={video_id}")
    print(f"Channel ID verified before upload: {channel_id}")


if __name__ == "__main__":
    main()
