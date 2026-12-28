"""Upload a rendered MP4 to Instagram Reels via the Instagram Graph API."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

GRAPH_BASE = "https://graph.facebook.com/v21.0"


def upload_temp_github_release(video_path: Path, slug: str) -> str:
    """Publish MP4 as a public GitHub Release asset so Meta Graph API can fetch it."""
    tag = f"media-{slug}"
    # Replace if exists
    subprocess.run(["gh", "release", "delete", tag, "-y", "--cleanup-tag"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(
        ["gh", "release", "create", tag, str(video_path), "--title", f"Short Media: {slug}", "--notes", "Auto-generated Shorts/Reels media asset."],
        check=True,
    )
    out = subprocess.check_output(
        ["gh", "release", "view", tag, "--json", "assets", "--jq", ".assets[0].url"],
        text=True,
    ).strip()
    if not out.startswith("https://"):
        raise RuntimeError(f"Failed to get public asset URL from GitHub release: {out}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True)
    parser.add_argument("--episode", required=True)
    parser.add_argument("--video-url", default="")
    parser.add_argument("--result-out", default="")
    args = parser.parse_args()

    ig_user_id = os.environ.get("INSTAGRAM_USER_ID", "").strip()
    ig_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()

    if not (ig_user_id and ig_token):
        msg = "pending_credentials: INSTAGRAM_USER_ID or INSTAGRAM_ACCESS_TOKEN missing"
        print(msg)
        if args.result_out:
            Path(args.result_out).write_text(json.dumps({"status": "pending_credentials", "detail": msg}, indent=2))
        return 0

    ep = json.loads(Path(args.episode).read_text(encoding="utf-8"))
    caption = ep.get("instagram", {}).get("caption", ep["title"])

    video_url = args.video_url.strip() or os.environ.get("VIDEO_PUBLIC_URL", "").strip()
    if not video_url:
        video_url = upload_temp_github_release(Path(args.video), ep["slug"])
    print(f"Using public video URL for Instagram Reel: {video_url}")

    # Step 1: Create REELS container
    create_resp = requests.post(
        f"{GRAPH_BASE}/{ig_user_id}/media",
        data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true",
            "access_token": ig_token,
        },
        timeout=60,
    )
    create_resp.raise_for_status()
    creation_id = create_resp.json()["id"]
    print(f"Created IG media container: {creation_id}")

    # Step 2: Poll until FINISHED
    for attempt in range(36):  # up to ~3 minutes
        status_resp = requests.get(
            f"{GRAPH_BASE}/{creation_id}",
            params={"fields": "status_code,status", "access_token": ig_token},
            timeout=30,
        )
        status_resp.raise_for_status()
        data = status_resp.json()
        code = data.get("status_code")
        print(f"IG processing attempt {attempt + 1}: {code}")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram container failed: {data}")
        time.sleep(5)
    else:
        raise TimeoutError("Timed out waiting for Instagram Reel processing")

    # Step 3: Publish Reel
    pub_resp = requests.post(
        f"{GRAPH_BASE}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": ig_token},
        timeout=60,
    )
    pub_resp.raise_for_status()
    media_id = pub_resp.json()["id"]

    # Fetch permalink if available
    permalink = ""
    try:
        info = requests.get(
            f"{GRAPH_BASE}/{media_id}",
            params={"fields": "permalink", "access_token": ig_token},
            timeout=30,
        ).json()
        permalink = info.get("permalink", "")
    except Exception:
        pass

    result = {
        "status": "uploaded",
        "media_id": media_id,
        "url": permalink,
        "video_url": video_url,
    }
    print(f"Published Instagram Reel: {permalink or media_id}")
    if args.result_out:
        Path(args.result_out).write_text(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
