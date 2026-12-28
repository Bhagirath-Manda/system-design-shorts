# System Design Shorts — Automated Video Pipeline

Automated Hinglish animated **YouTube Shorts & Instagram Reels** (`1080×1920`, 30fps, ≥50s) generated daily from [`Bhagirath-Manda/System-design`](https://github.com/Bhagirath-Manda/System-design).

## Daily Schedule (IST)
- **9:00 AM IST** — `Bhagirath-Manda/System-design` gets 2 new topics (`Day-XX/`).
- **11:00 AM IST** — Topic 1 animated Short rendered & published.
- **7:00 PM IST** — Topic 2 animated Short rendered & published.

## How It Works
1. Each episode lives in `episodes/<slug>/episode.json`.
2. `engine/render.py`:
   - Synthesizes Indian neural Hinglish voiceover via `edge-tts` (`hi-IN-MadhurNeural`) with exact `WordBoundary` subtitle timings.
   - Generates zero-copyright procedural SFX + dark-tech ambient pulse bed (`engine/audio_sfx.py`).
   - Renders deterministic 30fps animated motion graphics from `engine/templates/stage.html` via headless Chromium + Playwright.
   - Encodes H.264/AAC MP4 via FFmpeg and verifies resolution (`1080×1920`) and duration (`>= 50s`) with `ffprobe`.
3. `.github/workflows/render-and-publish.yml` runs automatically on push to `episodes/*/episode.json`, uploads to **YouTube Shorts** & **Instagram Reels** using encrypted GitHub Actions Secrets, and logs status in `shorts_log.json`.

## Required GitHub Actions Secrets (Repo Settings → Secrets and variables → Actions)

| Secret | Purpose | Notes |
| --- | --- | --- |
| `YOUTUBE_CLIENT_ID` | YouTube Data API v3 OAuth client ID | Enable YouTube Data API v3 in Google Cloud |
| `YOUTUBE_CLIENT_SECRET` | YouTube Data API v3 OAuth secret | Scope: `youtube.upload` |
| `YOUTUBE_REFRESH_TOKEN` | Long-lived refresh token for your channel | Unverified apps upload as `private` (default) until audited |
| `INSTAGRAM_USER_ID` | Instagram Business/Creator account ID | Required for Graph API publishing |
| `INSTAGRAM_ACCESS_TOKEN` | Long-lived / System User Meta token | Needs `instagram_basic` & `instagram_content_publish` |

Optional Repo Variable:
- `YOUTUBE_PRIVACY` — set to `public` once your Google Cloud project passes YouTube API audit (defaults to `private`).

## Local Test Render
```bash
pip install -r requirements.txt
python engine/render.py --episode episodes/day-01-topic-1-load-balancing/episode.json
```
