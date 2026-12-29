"""Render an episode.json (v3 beat-driven documentary) into a broadcast-mastered 1080x1920 30fps MP4 Short."""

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
FPS = 30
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


def clean_beat_audio(in_path: Path, out_path: Path) -> None:
    """Trim accidental TTS dead air and apply smooth 18ms micro-fades so cuts have zero clicks/pops."""
    tmp_trim = out_path.with_name(out_path.stem + "_trim.wav")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(in_path),
            "-af",
            "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-46dB:"
            "stop_periods=-1:stop_duration=0.22:stop_threshold=-46dB,"
            "areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold=-46dB,areverse",
            "-ar", "44100", "-ac", "1", str(tmp_trim),
        ],
        check=True,
    )
    if not tmp_trim.exists() or tmp_trim.stat().st_size < 4000:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(in_path), "-ar", "44100", "-ac", "1", str(tmp_trim)], check=True)

    dur = probe_duration(tmp_trim)
    fade_out_st = max(0.02, dur - 0.022)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(tmp_trim),
            "-af", f"afade=t=in:st=0:d=0.018:curve=qsin,afade=t=out:st={fade_out_st:.3f}:d=0.022:curve=qsin",
            "-ar", "44100", "-ac", "1", str(out_path),
        ],
        check=True,
    )
    tmp_trim.unlink(missing_ok=True)


def synth_chirp3_hd(text: str, voice_name: str, api_key: str, out_wav: Path, speaking_rate: float = 0.96) -> tuple[bool, str]:
    """Synthesize uncompressed studio 24kHz LINEAR16 audio via Google Cloud Chirp 3: HD."""
    url = f"https://texttospeech.googleapis.com/v1/text:synthesize?key={api_key}"
    lang_code = "-".join(voice_name.split("-")[:2]) if "-" in voice_name else "hi-IN"
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": lang_code, "name": voice_name},
        "audioConfig": {
            "audioEncoding": "LINEAR16",
            "sampleRateHertz": 24000,
            "speakingRate": speaking_rate,
        },
    }
    for attempt in range(3):
        try:
            resp = requests.post(url, json=payload, timeout=40)
            if resp.status_code == 200:
                audio_b64 = resp.json().get("audioContent", "")
                if audio_b64:
                    out_wav.write_bytes(base64.b64decode(audio_b64))
                    if out_wav.stat().st_size > 2000:
                        return True, "ok"
            err_msg = f"HTTP {resp.status_code}: {resp.text[:300]}"
            print(f"   [Chirp3 attempt {attempt+1}/3] {err_msg}", flush=True)
            # Don't retry permanent client/auth errors
            if resp.status_code in (400, 401, 403, 404):
                return False, err_msg
        except Exception as exc:
            err_msg = repr(exc)
            print(f"   [Chirp3 attempt {attempt+1}/3] error: {err_msg}", flush=True)
        import time
        time.sleep(1.5 * (attempt + 1))
    return False, "retries_exhausted"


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
            print(f"   [retry {attempt+1}/3] edge-tts: {exc!r} -> wait {wait_s:.1f}s", flush=True)
            await asyncio.sleep(wait_s)

    from gtts import gTTS
    raw = out_mp3.with_name(out_mp3.stem + "_gtts.mp3")
    gTTS(text=text, lang="hi", tld="co.in").save(str(raw))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-filter:a", "atempo=0.98", str(out_mp3)], check=True)
    raw.unlink(missing_ok=True)
    return "gTTS (hi, co.in)"


def build_doc_audio(beats_meta: list[dict], total_duration: float, tmp_dir: Path, out_wav: Path) -> None:
    """ElevenLabs-standard studio vocal mastering + evolving underscore + graceful sidechain ducking + -14 LUFS."""
    sfx_files = audio_sfx.generate_all(tmp_dir / "sfx")
    bed_wav = audio_sfx.generate_ambient_bed(tmp_dir / "bg_bed.wav", total_duration + 0.6)

    # 1. Voice stem with warm studio EQ + intimate documentary compression (target LRA ~2.5-3.5 LU)
    vo_inputs = []
    vo_filters = []
    vo_labels = []
    for idx, b in enumerate(beats_meta):
        delay_ms = int(round(b["start"] * 1000))
        vo_inputs.extend(["-i", str(b["wav_path"])])
        lbl = f"v{idx}"
        vo_filters.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms}[{lbl}]")
        vo_labels.append(f"[{lbl}]")

    vocal_chain = (
        "highpass=f=70,"
        "equalizer=f=145:t=q:w=1.0:g=2.2,"     # warm chest presence
        "equalizer=f=340:t=q:w=1.4:g=-1.8,"    # remove boxiness/mud
        "equalizer=f=3200:t=q:w=1.2:g=2.0,"    # crisp spoken intelligibility
        "treble=g=1.4:f=8500,"                 # silky studio condenser air
        "acompressor=threshold=-20dB:ratio=2.8:attack=10:release=140:makeup=1.6,"
        "acompressor=threshold=-11dB:ratio=2.2:attack=5:release=90:makeup=1.0,"
        f"apad=whole_dur={total_duration:.3f}"
    )
    vo_filters.append(f"{''.join(vo_labels)}amix=inputs={len(vo_labels)}:duration=longest:normalize=0,{vocal_chain}[vo]")

    vo_wav = tmp_dir / "vo_stem.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *vo_inputs, "-filter_complex", ";".join(vo_filters),
         "-map", "[vo]", "-t", f"{total_duration:.3f}", "-ar", "44100", "-ac", "1", str(vo_wav)],
        check=True,
    )

    # 2. SFX stem synced to shot changes & story beats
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
        # Slightly pre-roll whooshes so the air peak lands right on the visual transition!
        offset = -0.10 if sfx_name == "whoosh" else (-0.45 if sfx_name == "riser" else 0.0)
        delay_ms = max(0, int(round((b["start"] + offset) * 1000)))
        vol = 0.22 if sfx_name in ("whoosh", "pop") else (0.26 if sfx_name in ("chime", "riser") else 0.30)
        sfx_inputs.extend(["-i", str(sfx_files[sfx_name])])
        lbl = f"s{sidx}"
        sfx_filters.append(f"[{sidx}:a]adelay={delay_ms}|{delay_ms},volume={vol}[{lbl}]")
        sfx_labels.append(f"[{lbl}]")
        sidx += 1

    sfx_wav = tmp_dir / "sfx_stem.wav"
    if sfx_labels:
        sfx_filters.append(
            f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:normalize=0,apad=whole_dur={total_duration:.3f}[sfx]"
        )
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

    # 3. Graceful sidechain ducking (bed swells gently in pauses, sits plushly behind voice) + -14 LUFS master
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(bed_wav), "-i", str(vo_wav), "-i", str(sfx_wav),
            "-filter_complex",
            "[1:a]asplit=2[vo_sc][vo_mix];"
            "[0:a]volume=0.80[bed_in];"
            "[bed_in][vo_sc]sidechaincompress=threshold=0.028:ratio=4.2:attack=35:release=440[bed_duck];"
            "[vo_mix]volume=1.22[vo_loud];"
            "[bed_duck][vo_loud][2:a]amix=inputs=3:duration=longest:normalize=0,"
            "loudnorm=I=-14:TP=-1.2:LRA=6[outa]",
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
    edge_rate = os.environ.get("TTS_RATE") or ep.get("edge_rate", "+2%")
    fps = int(ep.get("fps", FPS))

    tmp_dir = ROOT / "tmp_render" / slug
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_video.parent.mkdir(parents=True, exist_ok=True)

    beats = ep["beats"]
    provider_label = (
        f"Google Cloud Chirp 3: HD LINEAR16 ({chirp_voice}, rate={chirp_rate})"
        if google_key
        else f"edge-tts ({edge_voice}, rate={edge_rate}) [GOOGLE_CLOUD_TTS_API_KEY not set]"
    )
    print(f"[1/4] Synthesizing {len(beats)} documentary beats with {provider_label}...", flush=True)

    beats_payload = []
    cursor = 0.0
    used_engines = set()
    chirp_errors = []

    async def synth_all():
        nonlocal cursor
        for i, b in enumerate(beats):
            raw_audio = tmp_dir / f"beat_{i:02d}_raw.{'wav' if google_key else 'mp3'}"
            wav_path = tmp_dir / f"beat_{i:02d}.wav"
            text = b["tts"].strip()

            ok_chirp = False
            if google_key:
                ok_chirp, err = synth_chirp3_hd(text, chirp_voice, google_key, raw_audio, speaking_rate=chirp_rate)
                if ok_chirp:
                    used_engines.add(f"Chirp3-HD:{chirp_voice}")
                else:
                    chirp_errors.append(f"beat {i+1}: {err}")
                    raw_audio = tmp_dir / f"beat_{i:02d}_fallback.mp3"
            if not ok_chirp:
                eng = await synth_edge_or_gtts(text, edge_voice, edge_rate, raw_audio)
                used_engines.add(eng)

            clean_beat_audio(raw_audio, wav_path)
            speech_dur = probe_duration(wav_path)
            pause_after = float(b.get("pause_after", 0.52))

            item = dict(b)
            item["start"] = round(cursor, 3)
            item["speech_dur"] = round(speech_dur, 3)
            item["pause_after"] = pause_after
            item["end"] = round(cursor + speech_dur + pause_after, 3)
            item["wav_path"] = str(wav_path)
            beats_payload.append(item)
            print(f"   Beat {i+1:02d}/{len(beats)} [{b['image']} | tr={b.get('transition','zoom_dissolve')}]: {speech_dur:.2f}s + {pause_after:.2f}s -> {item['end']:.2f}s", flush=True)
            cursor = item["end"]

    asyncio.run(synth_all())

    # Tail cushion so final chord fades gracefully
    total_duration = round(cursor + 0.90, 3)
    beats_payload[-1]["end"] = total_duration

    # Overlay group durations so animated simulations persist smoothly across related beats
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
                beats_payload[k]["_grp_start"] = grp_start
            i = j
        else:
            i += 1

    print(f"   Total documentary duration: {total_duration:.2f}s | Engines: {', '.join(sorted(used_engines))}", flush=True)
    if chirp_errors:
        print(f"   [WARNING] Chirp 3 HD fallback triggered on {len(chirp_errors)} beats: {chirp_errors[0]}", flush=True)
    if total_duration < MIN_DURATION_SEC and not allow_short:
        raise RuntimeError(f"Duration {total_duration:.2f}s is below minimum {MIN_DURATION_SEC:.0f}s!")

    print("[2/4] Mastering ElevenLabs-standard vocal chain + sidechain score + -14 LUFS...", flush=True)
    mixed_wav = tmp_dir / "master_audio.wav"
    build_doc_audio(beats_payload, total_duration, tmp_dir, mixed_wav)

    images_dir = (episode_path.parent / "images").resolve()
    stage_data = {
        "slug": slug,
        "series_mark": ep.get("series_mark", "SYSTEM DESIGN • DAY 01"),
        "images_base_url": images_dir.as_uri(),
        "total_duration": total_duration,
        "beats": [{k: v for k, v in b.items() if k != "wav_path"} for b in beats_payload],
    }

    total_frames = int(round(total_duration * fps))
    print(f"[3/4] Rendering {total_frames} buttery-smooth frames ({WIDTH}x{HEIGHT} @ {fps}fps) -> H.264...", flush=True)

    ffmpeg_cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(fps), "-i", "-",
        "-i", str(mixed_wav),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest",
        str(out_video),
    ]
    ff_proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE)

    snap_indices = {
        "cover": int(min(total_frames - 1, fps * 2.2)),
        "p_mid1": int(min(total_frames - 1, total_frames * 0.25)),
        "p_sim": int(min(total_frames - 1, total_frames * 0.45)),
        "p_cmp": int(min(total_frames - 1, total_frames * 0.65)),
        "p_end": int(min(total_frames - 1, total_frames * 0.88)),
    }

    chrome_exec = find_chrome()
    launch_kwargs = {"args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu-sandbox"]}
    if chrome_exec:
        launch_kwargs["executable_path"] = chrome_exec

    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.goto(DOC_TEMPLATE_HTML.as_uri(), wait_until="load")
        page.evaluate("payload => { window.loadEpisodeData(payload); }", stage_data)
        cdp = page.context.new_cdp_session(page)

        for frame_idx in range(total_frames):
            t = frame_idx / fps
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

            if frame_idx % (fps * 15) == 0 or frame_idx == total_frames - 1:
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
        "style": "doc_collage_v3_smooth",
        "fps": fps,
        "voice_engines": sorted(used_engines),
        "chirp_errors": chirp_errors[:5],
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
    print(f"DONE! {out_video} ({meta['width']}x{meta['height']} @ {fps}fps, {meta['duration_sec']}s, {meta['file_size_mb']} MB, voice={meta['voice_engines']})", flush=True)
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
