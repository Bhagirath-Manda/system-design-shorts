"""Render an episode.json (v2 beat-driven documentary OR v1 scenes) into a verified 1080x1920 MP4 Short."""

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
import requests
from playwright.sync_api import sync_playwright

import audio_sfx

ROOT = Path(__file__).resolve().parent.parent
DOC_TEMPLATE_HTML = ROOT / "engine" / "templates" / "doc_stage.html"
V1_TEMPLATE_HTML = ROOT / "engine" / "templates" / "stage.html"
FPS = 24
WIDTH = 1080
HEIGHT = 1920
MIN_DURATION_SEC = 50.0


def find_chrome() -> str | None:
    for candidate in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
        if Path(candidate).exists():
            return candidate
    return None


def probe_duration(media_path: Path) -> float:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)],
        text=True,
    ).strip()
    return float(out)


def probe_video_info(video_path: Path) -> dict:
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video_path)],
        text=True,
    )
    return json.loads(out)


def trim_silence(in_path: Path, out_path: Path) -> None:
    """Trim accidental leading/trailing TTS dead air so our explicit documentary pauses are exact."""
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(in_path),
            "-af",
            "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-46dB:"
            "stop_periods=-1:stop_duration=0.18:stop_threshold=-46dB,"
            "areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold=-46dB,areverse",
            "-ar", "44100", "-ac", "1", str(out_path),
        ],
        check=True,
    )
    # Safety check: if trim crushed an ultra-short clip, keep raw converted wav
    if not out_path.exists() or out_path.stat().st_size < 4000:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(in_path), "-ar", "44100", "-ac", "1", str(out_path)], check=True)


def synth_chirp3_hd(text: str, voice_name: str, api_key: str, out_mp3: Path, speaking_rate: float = 0.96) -> bool:
    """Synthesize natural documentary Hindi/Hinglish via Google Cloud Chirp 3: HD."""
    url = f"https://texttospeech.googleapis.com/v1/text:synthesize?key={api_key}"
    lang_code = "-".join(voice_name.split("-")[:2]) if "-" in voice_name else "hi-IN"
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": lang_code, "name": voice_name},
        "audioConfig": {
            "audioEncoding": "MP3",
            "speakingRate": speaking_rate,
        },
    }
    resp = requests.post(url, json=payload, timeout=30)
    if resp.status_code != 200:
        print(f"   [warn] Chirp 3 HD HTTP {resp.status_code}: {resp.text[:220]}")
        return False
    audio_b64 = resp.json().get("audioContent", "")
    if not audio_b64:
        return False
    out_mp3.write_bytes(base64.b64decode(audio_b64))
    return out_mp3.stat().st_size > 1000


async def synth_edge_or_gtts(text: str, voice: str, rate: str, out_mp3: Path) -> str:
    """Relaxed-pace edge-tts with automatic gTTS fallback."""
    for attempt in range(3):
        try:
            comm = edge_tts.Communicate(text, voice, rate=rate)
            await comm.save(str(out_mp3))
            if out_mp3.exists() and out_mp3.stat().st_size > 1000:
                return f"edge-tts ({voice}, {rate})"
        except Exception as exc:
            wait_s = 1.2 * (attempt + 1)
            print(f"   [retry {attempt+1}/3] edge-tts: {exc!r} -> wait {wait_s:.1f}s")
            await asyncio.sleep(wait_s)

    from gtts import gTTS
    raw = out_mp3.with_name(out_mp3.stem + "_gtts.mp3")
    gTTS(text=text, lang="hi", tld="co.in").save(str(raw))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-filter:a", "atempo=0.98", str(out_mp3)], check=True)
    raw.unlink(missing_ok=True)
    return "gTTS (hi, co.in)"


def build_doc_audio(beats_meta: list[dict], total_duration: float, tmp_dir: Path, out_wav: Path) -> None:
    """Stitch beat audio at exact documentary timestamps + SFX + sidechain-ducked music bed + -14 LUFS mastering."""
    sfx_files = audio_sfx.generate_all(tmp_dir / "sfx")
    bed_wav = audio_sfx.generate_ambient_bed(tmp_dir / "bg_bed.wav", total_duration + 0.5)

    # 1. Build clean voiceover stem first so sidechaincompress ducks music ONLY during speech!
    vo_inputs = []
    vo_filters = []
    vo_labels = []
    for idx, b in enumerate(beats_meta):
        delay_ms = int(round(b["start"] * 1000))
        vo_inputs.extend(["-i", str(b["wav_path"])])
        lbl = f"v{idx}"
        vo_filters.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms}[{lbl}]")
        vo_labels.append(f"[{lbl}]")
    vo_filters.append(
        f"{''.join(vo_labels)}amix=inputs={len(vo_labels)}:duration=longest:normalize=0,"
        f"acompressor=threshold=-19dB:ratio=3.0:attack=12:release=140,"
        f"highpass=f=75,apad=whole_dur={total_duration:.3f}[vo]"
    )
    vo_wav = tmp_dir / "vo_stem.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *vo_inputs, "-filter_complex", ";".join(vo_filters),
         "-map", "[vo]", "-t", f"{total_duration:.3f}", "-ar", "44100", "-ac", "1", str(vo_wav)],
        check=True,
    )

    # 2. Build SFX stem at beat cuts
    sfx_inputs = []
    sfx_filters = []
    sfx_labels = []
    sidx = 0
    prev_img = None
    for b in beats_meta:
        sfx_name = b.get("sfx")
        if not sfx_name and prev_img is not None and b["image"] != prev_img:
            sfx_name = "whoosh"
        prev_img = b["image"]
        if not sfx_name or sfx_name not in sfx_files:
            continue
        delay_ms = int(round(b["start"] * 1000))
        vol = 0.24 if sfx_name in ("whoosh", "pop") else 0.28
        sfx_inputs.extend(["-i", str(sfx_files[sfx_name])])
        lbl = f"s{sidx}"
        sfx_filters.append(f"[{sidx}:a]adelay={delay_ms}|{delay_ms},volume={vol}[{lbl}]")
        sfx_labels.append(f"[{lbl}]")
        sidx += 1

    sfx_wav = tmp_dir / "sfx_stem.wav"
    if sfx_labels:
        sfx_filters.append(f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:normalize=0,apad=whole_dur={total_duration:.3f}[sfx]")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", *sfx_inputs, "-filter_complex", ";".join(sfx_filters),
             "-map", "[sfx]", "-t", f"{total_duration:.3f}", "-ar", "44100", "-ac", "1", str(sfx_wav)],
            check=True,
        )
    else:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
             "-t", f"{total_duration:.3f}", str(sfx_wav)],
            check=True,
        )

    # 3. Sidechain ducking: music swells softly during pauses & dips under voice + broadcast -14 LUFS loudness!
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(bed_wav), "-i", str(vo_wav), "-i", str(sfx_wav),
            "-filter_complex",
            "[1:a]asplit=2[vo_sc][vo_mix];"
            "[0:a]volume=0.82[bed_in];"
            "[bed_in][vo_sc]sidechaincompress=threshold=0.03:ratio=4.5:attack=40:release=320[bed_duck];"
            "[vo_mix]volume=1.18[vo_loud];"
            "[bed_duck][vo_loud][2:a]amix=inputs=3:duration=longest:normalize=0,"
            "loudnorm=I=-14:TP=-1.5:LRA=7[outa]",
            "-map", "[outa]", "-t", f"{total_duration:.3f}", "-ar", "44100", "-ac", "2", str(out_wav),
        ],
        check=True,
    )


def render_doc_episode(episode_path: Path, out_video: Path, allow_short: bool = False) -> dict:
    ep = json.loads(episode_path.read_text(encoding="utf-8"))
    slug = ep["slug"]
    google_key = os.environ.get("GOOGLE_CLOUD_TTS_API_KEY", "").strip()
    chirp_voice = os.environ.get("CHIRP_VOICE") or ep.get("chirp_voice", "hi-IN-Chirp3-HD-Charon")
    chirp_rate = float(os.environ.get("CHIRP_RATE") or ep.get("chirp_rate", 0.96))
    edge_voice = os.environ.get("TTS_VOICE") or ep.get("edge_voice", "hi-IN-MadhurNeural")
    edge_rate = os.environ.get("TTS_RATE") or ep.get("edge_rate", "-4%")

    tmp_dir = ROOT / "tmp_render" / slug
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_video.parent.mkdir(parents=True, exist_ok=True)

    beats = ep["beats"]
    provider_label = f"Google Cloud Chirp 3: HD ({chirp_voice}, rate={chirp_rate})" if google_key else f"edge-tts ({edge_voice}, rate={edge_rate}) [Chirp 3 HD key not set]"
    print(f"[1/4] Synthesizing {len(beats)} documentary beats with {provider_label}...", flush=True)

    beats_payload = []
    cursor = 0.0
    used_engines = set()

    async def synth_all():
        nonlocal cursor
        for i, b in enumerate(beats):
            raw_mp3 = tmp_dir / f"beat_{i:02d}_raw.mp3"
            wav_path = tmp_dir / f"beat_{i:02d}.wav"
            text = b["tts"].strip()

            ok_chirp = False
            if google_key:
                ok_chirp = synth_chirp3_hd(text, chirp_voice, google_key, raw_mp3, speaking_rate=chirp_rate)
                if ok_chirp:
                    used_engines.add(f"Chirp3-HD:{chirp_voice}")
            if not ok_chirp:
                eng = await synth_edge_or_gtts(text, edge_voice, edge_rate, raw_mp3)
                used_engines.add(eng)

            trim_silence(raw_mp3, wav_path)
            speech_dur = probe_duration(wav_path)
            pause_after = float(b.get("pause_after", 0.48))

            item = dict(b)
            item["start"] = round(cursor, 3)
            item["speech_dur"] = round(speech_dur, 3)
            item["pause_after"] = pause_after
            item["end"] = round(cursor + speech_dur + pause_after, 3)
            item["wav_path"] = str(wav_path)
            beats_payload.append(item)
            print(f"   Beat {i+1:02d}/{len(beats)} [{b['image']}]: {speech_dur:.2f}s + {pause_after:.2f}s pause -> {item['end']:.2f}s", flush=True)
            cursor = item["end"]

    asyncio.run(synth_all())

    # Tail breathing space so ending doesn't chop off
    total_duration = round(cursor + 0.65, 3)
    beats_payload[-1]["end"] = total_duration

    # Compute overlay_elapsed / overlay_duration for consecutive beats sharing the same overlay_group
    i = 0
    while i < len(beats_payload):
        grp = beats_payload[i].get("overlay_group")
        if grp:
            j = i
            while j < len(beats_payload) and beats_payload[j].get("overlay_group") == grp:
                j += 1
            grp_start = beats_payload[i]["start"]
            grp_end = beats_payload[j - 1]["end"]
            grp_dur = round(grp_end - grp_start, 3)
            for k in range(i, j):
                beats_payload[k]["overlay_duration"] = grp_dur
                # Store base offset so JS can add local bt cleanly
                beats_payload[k]["_grp_start"] = grp_start
            i = j
        else:
            i += 1

    print(f"   Total documentary duration: {total_duration:.2f}s | Engines: {', '.join(sorted(used_engines))}", flush=True)
    if total_duration < MIN_DURATION_SEC and not allow_short:
        raise RuntimeError(f"Duration {total_duration:.2f}s is below minimum {MIN_DURATION_SEC:.0f}s!")

    print("[2/4] Mastering documentary audio (trim + exact pauses + sidechain ducking + -14 LUFS)...", flush=True)
    mixed_wav = tmp_dir / "master_audio.wav"
    build_doc_audio(beats_payload, total_duration, tmp_dir, mixed_wav)

    images_dir = (episode_path.parent / "images").resolve()
    stage_data = {
        "slug": slug,
        "series_mark": ep.get("series_mark", "SYSTEM DESIGN • EP 01"),
        "images_base_url": images_dir.as_uri(),
        "total_duration": total_duration,
        "beats": [{k: v for k, v in b.items() if k != "wav_path"} for b in beats_payload],
    }

    total_frames = int(round(total_duration * FPS))
    print(f"[3/4] Rendering {total_frames} frames ({WIDTH}x{HEIGHT} @ {FPS}fps) via doc_stage.html -> H.264...", flush=True)

    ffmpeg_cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(FPS), "-i", "-",
        "-i", str(mixed_wav),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
        str(out_video),
    ]
    ff_proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)

    # Save keyframe snapshots at representative moments for instant QA
    snap_indices = {
        "cover": int(min(total_frames - 1, FPS * 2.0)),
        "p_burn": int(min(total_frames - 1, total_frames * 0.22)),
        "p_arch": int(min(total_frames - 1, total_frames * 0.42)),
        "p_rr": int(min(total_frames - 1, total_frames * 0.56)),
        "p_l7": int(min(total_frames - 1, total_frames * 0.78)),
    }

    chrome_exec = find_chrome()
    launch_kwargs = {"args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"]}
    if chrome_exec:
        launch_kwargs["executable_path"] = chrome_exec

    # Inject live group-elapsed time helper right before calling renderAt(t)
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.goto(DOC_TEMPLATE_HTML.as_uri(), wait_until="load")
        page.evaluate("payload => { window.loadEpisodeData(payload); }", stage_data)
        cdp = page.context.new_cdp_session(page)

        for frame_idx in range(total_frames):
            t = frame_idx / FPS
            page.evaluate(
                """t => {
                  const bs = DATA.beats;
                  for (const b of bs) {
                    if (t >= b.start && t < b.end && b._grp_start !== undefined) {
                      b.overlay_elapsed = Math.max(0, t - b._grp_start);
                      break;
                    }
                  }
                  window.renderAt(t);
                }""",
                t,
            )
            shot = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 86, "optimizeForSpeed": True})
            ff_proc.stdin.write(base64.b64decode(shot["data"]))

            for name, sidx in snap_indices.items():
                if frame_idx == sidx:
                    suffix = "_cover.png" if name == "cover" else f"_{name}.png"
                    page.screenshot(path=str(out_video.with_name(f"{out_video.stem}{suffix}")), type="png")

            if frame_idx % (FPS * 15) == 0 or frame_idx == total_frames - 1:
                print(f"   Frame {frame_idx + 1}/{total_frames} ({(frame_idx + 1) / total_frames * 100:.0f}%)", flush=True)

        browser.close()

    ff_proc.stdin.close()
    ret = ff_proc.wait()
    if ret != 0:
        raise RuntimeError(f"FFmpeg encoding failed with exit code {ret}")

    print("[4/4] Verifying final MP4 with ffprobe...", flush=True)
    info = probe_video_info(out_video)
    streams = info.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream or not a_stream:
        raise RuntimeError("Rendered MP4 is missing video or audio stream!")

    meta = {
        "slug": slug,
        "title": ep["title"],
        "day": ep.get("day"),
        "topic_number": ep.get("topic_number"),
        "style": "doc_collage_v2",
        "voice_engines": sorted(used_engines),
        "duration_sec": round(float(info["format"]["duration"]), 2),
        "beats_count": len(beats),
        "width": int(v_stream["width"]),
        "height": int(v_stream["height"]),
        "video_codec": v_stream["codec_name"],
        "audio_codec": a_stream["codec_name"],
        "file_size_mb": round(out_video.stat().st_size / (1024 * 1024), 2),
        "output_video": str(out_video),
    }
    (episode_path.parent / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    print(f"DONE! {out_video} ({meta['width']}x{meta['height']}, {meta['duration_sec']}s, {meta['file_size_mb']} MB, voice={meta['voice_engines']})", flush=True)
    return meta


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--out", default="")
    parser.add_argument("--allow-short", action="store_true")
    args = parser.parse_args()

    ep_path = Path(args.episode).resolve()
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    out_video = Path(args.out).resolve() if args.out else ROOT / "output" / f"{ep['slug']}.mp4"
    render_doc_episode(ep_path, out_video, allow_short=args.allow_short)
    return 0


if __name__ == "__main__":
    sys.exit(main())
