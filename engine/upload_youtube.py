"""Upload a rendered MP4 to YouTube Shorts via YouTube Data API v3."""

import argparse
import json
import os
import sys
from pathlib import Path

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

TOKEN_URI = "https://oauth2.googleapis.com/token"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--episode", required=True)
    parser.add_argument("--result-out", default="")
    args = parser.parse_args()

    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
    privacy = os.environ.get("YOUTUBE_PRIVACY", "private").strip() or "private"

    if not (client_id and client_secret and refresh_token):
        msg = "pending_credentials: YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, or YOUTUBE_REFRESH_TOKEN missing"
        print(msg)
        if args.result_out:
            Path(args.result_out).write_text(json.dumps({"status": "pending_credentials", "detail": msg}, indent=2))
        return 0

    ep = json.loads(Path(args.episode).read_text(encoding="utf-8"))
    yt_meta = ep.get("youtube", {})
    title = yt_meta.get("title", ep["title"])
    if "#Shorts" not in title and "#shorts" not in title:
        title = f"{title} #Shorts"
    title = title[:100]

    description = yt_meta.get("description", ep["title"])
    tags = yt_meta.get("tags", ["SystemDesign", "Shorts", "Hinglish", "Coding", "SoftwareEngineering"])

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=SCOPES,
    )
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "27",  # Education
            "defaultLanguage": "hi",
            "defaultAudioLanguage": "hi",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(args.video, chunksize=4 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"YouTube upload progress: {int(status.progress() * 100)}%")

    video_id = response["id"]
    url = f"https://youtube.com/shorts/{video_id}"
    print(f"Uploaded YouTube Short ({privacy}): {url}")

    result = {
        "status": "uploaded",
        "privacy": privacy,
        "video_id": video_id,
        "url": url,
    }
    if args.result_out:
        Path(args.result_out).write_text(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
