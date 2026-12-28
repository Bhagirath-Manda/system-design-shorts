"""Render an episode.json into a verified 1080x1920 H.264/AAC MP4 Short."""

import argparse
import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import edge_tts
from playwright.sync_api import sync_playwright

import audio_sfx

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_HTML = ROOT / "engine" / "templates" / "stage.html"
FPS = 24
WIDTH = 1080
HEIGHT = 1920
MIN_DURATION_SEC = 50.0
SCENE_GAP_SEC = 0.18


def find_chrome() -> str | None:
    for candidate in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if Path(candidate).exists():
            return candidate
    return None


def probe_duration(media_path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        text=True,
    ).strip()
    return float(out)


def probe_video_info(video_path: Path) -> dict:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(video_path),
        ],
        text=True,
    )
    return json.loads(out)


async def synth_scene(tts_text: str, caption_text: str, voice: str, rate: str, mp3_path: Path) -> tuple[float, list[dict]]:
    """Generate MP3 audio + exact word timings for a single scene (edge-tts with gTTS fallback)."""
    boundaries = []
    used_edge = False
    for attempt in range(3):
        boundaries = []
        try:
            communicate = edge_tts.Communicate(tts_text, voice, rate=rate, boundary="WordBoundary")
            with mp3_path.open("wb") as f:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
                    elif chunk["type"] == "WordBoundary":
                        boundaries.append(
                            {
                                "text": chunk["text"],
                                "start": chunk["offset"] / 10_000_000.0,
                                "dur": chunk["duration"] / 10_000_000.0,
                            }
                        )
            if mp3_path.exists() and mp3_path.stat().st_size > 1000:
                used_edge = True
                break
        except Exception as exc:
            wait_s = 1.2 * (attempt + 1)
            print(f"   [retry {attempt + 1}/3] edge-tts error: {exc!r} — retrying in {wait_s:.1f}s")
            await asyncio.sleep(wait_s)

    if not used_edge:
        print("   [fallback] Switching this scene to gTTS (hi, co.in)...")
        from gtts import gTTS

        raw_mp3 = mp3_path.with_name(mp3_path.stem + "_raw.mp3")
        gTTS(text=tts_text, lang="hi", tld="co.in").save(str(raw_mp3))
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(raw_mp3), "-filter:a", "atempo=1.10", str(mp3_path)],
            check=True,
        )
        raw_mp3.unlink(missing_ok=True)

    dur = probe_duration(mp3_path)
    cap_words = caption_text.split()

    # Use exact WordBoundary timings when caption matches spoken word count closely
    if boundaries and abs(len(boundaries) - len(cap_words)) <= 2:
        words = []
        for idx, cw in enumerate(cap_words):
            b = boundaries[min(idx, len(boundaries) - 1)]
            words.append({"text": cw, "start": round(b["start"], 3)})
        return dur, words

    # Otherwise proportionally map caption words across spoken span
    span_start = boundaries[0]["start"] if boundaries else 0.05
    span_end = (boundaries[-1]["start"] + boundaries[-1]["dur"]) if boundaries else max(0.2, dur - 0.1)
    span_len = max(0.2, span_end - span_start)
    weights = [max(2, len(w)) for w in cap_words]
    total_w = float(sum(weights))
    acc = span_start
    words = []
    for cw, wt in zip(cap_words, weights):
        words.append({"text": cw, "start": round(acc, 3)})
        acc += span_len * (wt / total_w)
    return dur, words


def build_audio_track(scenes_meta: list[dict], total_duration: float, tmp_dir: Path, out_wav: Path) -> None:
    """Concatenate voice clips at exact scene timestamps + SFX + ambient dark-tech music bed."""
    sfx_files = audio_sfx.generate_all(tmp_dir / "sfx")
    bed_wav = audio_sfx.generate_ambient_bed(tmp_dir / "bg_bed.wav", total_duration)

    inputs = ["-i", str(bed_wav)]
    filter_parts = ["[0:a]volume=0.85[bed]"]
    mix_labels = ["[bed]"]
    idx = 1

    for sc in scenes_meta:
        delay_ms = int(round(sc["start"] * 1000))
        inputs.extend(["-i", str(sc["audio_path"])])
        label = f"v{idx}"
        filter_parts.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms},volume=1.08[{label}]")
        mix_labels.append(f"[{label}]")
        idx += 1

        # Add transition whoosh at scene start (except very first frame -> subtle pop)
        sfx_name = sc.get("sfx") or ("pop" if sc["start"] == 0 else "whoosh")
        sfx_path = sfx_files.get(sfx_name, sfx_files["whoosh"])
        sfx_vol = 0.28 if sfx_name in ("whoosh", "pop") else 0.32
        inputs.extend(["-i", str(sfx_path)])
        slabel = f"s{idx}"
        filter_parts.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms},volume={sfx_vol}[{slabel}]")
        mix_labels.append(f"[{slabel}]")
        idx += 1

    n_inputs = len(mix_labels)
    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={n_inputs}:duration=longest:normalize=0,"
        f"acompressor=threshold=-16dB:ratio=2.5:attack=15:release=180,"
        f"alimiter=limit=0.95[outa]"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[outa]",
        "-t",
        f"{total_duration:.3f}",
        "-ar",
        "44100",
        "-ac",
        "2",
        str(out_wav),
    ]
    subprocess.run(cmd, check=True)


def render_episode(episode_path: Path, out_video: Path, allow_short: bool = False) -> dict:
    ep = json.loads(episode_path.read_text(encoding="utf-8"))
    slug = ep["slug"]
    voice = os.environ.get("TTS_VOICE") or ep.get("voice", "hi-IN-MadhurNeural")
    rate = os.environ.get("TTS_RATE") or ep.get("voice_rate", "+5%")

    tmp_dir = ROOT / "tmp_render" / slug
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_video.parent.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] Synthesizing Hinglish voiceover ({voice}, rate={rate}) for {len(ep['scenes'])} scenes...")
    cursor = 0.0
    scenes_payload = []

    async def synth_all():
        nonlocal cursor
        for i, sc in enumerate(ep["scenes"]):
            mp3_path = tmp_dir / f"scene_{i:02d}.mp3"
            tts_text = sc.get("tts_text") or sc["narration"]
            cap_text = sc.get("caption_text") or sc["narration"]
            dur, words = await synth_scene(tts_text, cap_text, voice, rate, mp3_path)
            pad = SCENE_GAP_SEC if i < len(ep["scenes"]) - 1 else 0.65
            scene_obj = dict(sc)
            scene_obj["start"] = round(cursor, 3)
            scene_obj["end"] = round(cursor + dur + pad, 3)
            scene_obj["audio_path"] = str(mp3_path)
            scene_obj["words"] = words
            scenes_payload.append(scene_obj)
            print(f"   Scene {i + 1} ({sc['type']}): {dur:.2f}s (window {scene_obj['start']:.2f}s -> {scene_obj['end']:.2f}s)")
            cursor = scene_obj["end"]

    asyncio.run(synth_all())
    total_duration = round(cursor, 3)
    print(f"   Total duration: {total_duration:.2f}s")

    if total_duration < MIN_DURATION_SEC and not allow_short:
        raise RuntimeError(
            f"Episode duration {total_duration:.2f}s is below minimum {MIN_DURATION_SEC:.0f}s! "
            f"Expand narration/examples and re-render."
        )

    print("[2/4] Mixing voiceover + zero-copyright SFX + dark-tech ambient bed...")
    mixed_wav = tmp_dir / "master_audio.wav"
    build_audio_track(scenes_payload, total_duration, tmp_dir, mixed_wav)

    stage_data = {
        "slug": slug,
        "title": ep["title"],
        "series_label": ep.get("series_label", "SYSTEM DESIGN"),
        "topic_badge": ep.get("topic_badge", ep["title"]),
        "footer": ep.get("footer", "SAVE FOR INTERVIEWS • DAILY SYSTEM DESIGN"),
        "total_duration": total_duration,
        "scenes": [
            {k: v for k, v in s.items() if k != "audio_path"}
            for s in scenes_payload
        ],
    }

    total_frames = int(round(total_duration * FPS))
    print(f"[3/4] Rendering {total_frames} deterministic frames ({WIDTH}x{HEIGHT} @ {FPS}fps) -> FFmpeg H.264...")

    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-i",
        str(mixed_wav),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        "-shortest",
        str(out_video),
    ]
    ff_proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)
    cover_path = out_video.with_name(f"{out_video.stem}_cover.png")
    preview_frames = {
        "cover": int(min(total_frames - 1, FPS * 2.2)),
        "arch": int(min(total_frames - 1, total_frames * 0.40)),
        "compare": int(min(total_frames - 1, total_frames * 0.62)),
    }

    chrome_exec = find_chrome()
    launch_kwargs = {"args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"]}
    if chrome_exec:
        launch_kwargs["executable_path"] = chrome_exec

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.goto(TEMPLATE_HTML.as_uri(), wait_until="load")
        page.evaluate("payload => window.loadEpisodeData(payload)", stage_data)
        cdp = page.context.new_cdp_session(page)

        for frame_idx in range(total_frames):
            t = frame_idx / FPS
            page.evaluate("t => window.renderAt(t)", t)
            shot = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 86, "optimizeForSpeed": True})
            jpg_bytes = base64.b64decode(shot["data"])
            ff_proc.stdin.write(jpg_bytes)

            if frame_idx == preview_frames["cover"]:
                page.screenshot(path=str(cover_path), type="png", full_page=False)
            elif frame_idx == preview_frames["arch"]:
                page.screenshot(path=str(out_video.with_name(f"{out_video.stem}_preview_arch.png")), type="png")
            elif frame_idx == preview_frames["compare"]:
                page.screenshot(path=str(out_video.with_name(f"{out_video.stem}_preview_compare.png")), type="png")

            if frame_idx % (FPS * 10) == 0 or frame_idx == total_frames - 1:
                print(f"   Frame {frame_idx + 1}/{total_frames} ({(frame_idx + 1) / total_frames * 100:.0f}%)", flush=True)

        browser.close()

    ff_proc.stdin.close()
    ret = ff_proc.wait()
    if ret != 0:
        raise RuntimeError(f"FFmpeg encoding failed with exit code {ret}")

    print("[4/4] Verifying output video with ffprobe...")
    info = probe_video_info(out_video)
    streams = info.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream or not a_stream:
        raise RuntimeError("Rendered MP4 is missing video or audio stream!")

    final_dur = float(info["format"]["duration"])
    file_mb = out_video.stat().st_size / (1024 * 1024)
    meta = {
        "slug": slug,
        "title": ep["title"],
        "day": ep.get("day"),
        "topic_number": ep.get("topic_number"),
        "voice": voice,
        "duration_sec": round(final_dur, 2),
        "width": int(v_stream["width"]),
        "height": int(v_stream["height"]),
        "video_codec": v_stream["codec_name"],
        "audio_codec": a_stream["codec_name"],
        "file_size_mb": round(file_mb, 2),
        "output_video": str(out_video),
        "cover_image": str(cover_path),
    }

    meta_path = episode_path.parent / "metadata.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    print(f"DONE! {out_video} ({meta['width']}x{meta['height']}, {meta['duration_sec']}s, {meta['file_size_mb']} MB)")
    return meta


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True, help="Path to episode.json")
    parser.add_argument("--out", default="", help="Output MP4 path")
    parser.add_argument("--allow-short", action="store_true")
    args = parser.parse_args()

    ep_path = Path(args.episode).resolve()
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    out_video = Path(args.out).resolve() if args.out else ROOT / "output" / f"{ep['slug']}.mp4"
    render_episode(ep_path, out_video, allow_short=args.allow_short)
    return 0


if __name__ == "__main__":
    sys.exit(main())
