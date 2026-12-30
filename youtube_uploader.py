# -*- coding: utf-8 -*-
"""
YouTube Data API v3 Uploader for Anchor Aadhya
- Authenticates via GitHub Secrets (YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN)
  or local youtube_token.json fallback.
- Uploads 16:9 10+ min documentaries & 9:16 companion Shorts.
- Attaches custom thumbnails and posts pinned/author comments with main video URLs.
"""

import os
import sys
import json
import argparse
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(BASE_DIR, "youtube_token.json")


def sanitize_youtube_title(raw_title, max_chars=95):
    if not raw_title:
        return "Anchor Aadhya Documentary"
    clean = str(raw_title).replace("<", "").replace(">", "").strip()
    return clean[:max_chars]


def sanitize_youtube_description(raw_desc, max_chars=4900):
    if not raw_desc:
        return ""
    clean = str(raw_desc).replace("<", "").replace(">", "").strip()
    return clean[:max_chars]


def sanitize_youtube_tags(raw_tags, max_chars=420):
    if not raw_tags:
        return ["Anchor Aadhya", "Hindi Documentary", "Knowledge"]
    clean = []
    total_len = 0
    disallowed = '<>,;\'"\\\r\n'
    for t in raw_tags:
        if not t:
            continue
        s = str(t)
        for ch in disallowed:
            s = s.replace(ch, " ")
        s = "".join(c for c in s if c.isalnum() or c in " -#.").strip()
        s = " ".join(s.split())
        if len(s) < 2 or len(s) > 80:
            continue
        add_len = len(s) + (1 if clean else 0)
        if total_len + add_len > max_chars:
            break
        if s.lower() not in [x.lower() for x in clean]:
            clean.append(s)
            total_len += add_len
    return clean or ["Anchor Aadhya", "Hindi Documentary", "Knowledge"]


def get_authenticated_service():
    client_id = os.environ.get("YOUTUBE_CLIENT_ID")
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN")

    if not (client_id and client_secret and refresh_token) and os.path.exists(TOKEN_FILE):
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                client_id = data.get("client_id")
                client_secret = data.get("client_secret")
                refresh_token = data.get("refresh_token")
        except Exception as e:
            print(f"Error reading local token file: {e}", flush=True)

    if not (client_id and client_secret and refresh_token):
        print("[ERROR] YouTube Credentials not found!", flush=True)
        return None

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube",
        ],
    )
    return build("youtube", "v3", credentials=creds)


def post_interactive_comment(youtube, video_id, comment_text):
    if not comment_text:
        return None
    try:
        body = {
            "snippet": {
                "videoId": video_id,
                "topLevelComment": {
                    "snippet": {"textOriginal": comment_text}
                },
            }
        }
        res = youtube.commentThreads().insert(part="snippet", body=body).execute()
        cid = res.get("id")
        print(f"  --> [SUCCESS] Comment posted! ID: {cid}", flush=True)
        return cid
    except Exception as e:
        print(f"  --> [Notice] Comment posting skipped or failed: {e}", flush=True)
        return None


def upload_direct_video(video_path, meta_path, thumb_path=None):
    if not os.path.exists(video_path):
        print(f"[ERROR] Video file not found: {video_path}")
        return False, None, None
    if not os.path.exists(meta_path):
        print(f"[ERROR] Metadata file not found: {meta_path}")
        return False, None, None

    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    youtube = get_authenticated_service()
    if not youtube:
        print("[CRITICAL] YouTube authentication failed! Check GitHub Secrets.", flush=True)
        return False, None, None

    privacy = os.environ.get("YOUTUBE_PRIVACY_STATUS", meta.get("privacy_status", "public")).strip() or "public"
    body = {
        "snippet": {
            "title": sanitize_youtube_title(meta.get("title", "Anchor Aadhya Documentary")),
            "description": sanitize_youtube_description(meta.get("description", "")),
            "tags": sanitize_youtube_tags(meta.get("tags", [])),
            "categoryId": str(meta.get("category_id", "27")),
            "defaultLanguage": "hi",
            "defaultAudioLanguage": "hi",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
            "containsSyntheticMedia": True,
        },
    }

    print(f"  --> Title: {body['snippet']['title']}", flush=True)
    print(f"  --> Privacy: {privacy}", flush=True)
    print(f"  --> Video File: {video_path} ({os.path.getsize(video_path)/(1024*1024):.2f} MB)", flush=True)

    media = MediaFileUpload(video_path, mimetype="video/mp4", chunksize=1024 * 1024 * 4, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    try:
        while response is None:
            status, response = request.next_chunk()
            if status:
                print(f"  --> Upload Progress: {int(status.progress() * 100)}%", flush=True)
    except Exception as e:
        if "uploadLimitExceeded" in str(e):
            print("[WARNING] YOUTUBE DAILY UPLOAD LIMIT EXCEEDED!", flush=True)
            return False, None, None
        raise

    video_id = response.get("id")
    video_url = f"https://youtu.be/{video_id}"
    print(f"[SUCCESS] VIDEO UPLOADED! URL: {video_url}", flush=True)

    if thumb_path and os.path.exists(thumb_path):
        try:
            upload_thumb = thumb_path
            if os.path.getsize(thumb_path) > 1_900_000 or not thumb_path.lower().endswith((".jpg", ".jpeg")):
                from PIL import Image
                upload_thumb = thumb_path + ".yt.jpg"
                with Image.open(thumb_path) as im:
                    im = im.convert("RGB").resize((1280, 720), Image.Resampling.LANCZOS)
                    for q in (90, 82, 74, 65, 55):
                        im.save(upload_thumb, "JPEG", quality=q, optimize=True)
                        if os.path.getsize(upload_thumb) <= 1_900_000:
                            break
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(upload_thumb, mimetype="image/jpeg"),
            ).execute()
            print("  --> [SUCCESS] Custom Thumbnail Attached!", flush=True)
            if upload_thumb != thumb_path and os.path.exists(upload_thumb):
                os.remove(upload_thumb)
        except Exception as e:
            print(f"  --> [WARNING] Thumbnail upload failed: {e}", flush=True)

    custom_comment = meta.get("custom_comment")
    if custom_comment:
        post_interactive_comment(youtube, video_id, custom_comment)

    return True, video_id, video_url


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True, help="Video file to upload")
    parser.add_argument("--meta", required=True, help="Metadata JSON file")
    parser.add_argument("--thumb", default=None, help="Optional thumbnail JPG")
    args = parser.parse_args()
    ok, _, _ = upload_direct_video(args.video, args.meta, thumb_path=args.thumb)
    if not ok:
        sys.exit(1)
