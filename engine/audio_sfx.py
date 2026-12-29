"""Studio-grade zero-copyright documentary SFX and evolving warm ambient score."""

from pathlib import Path
import wave
import numpy as np

SAMPLE_RATE = 44100


def _write_wav(path: Path, samples: np.ndarray) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def _lowpass_smooth(sig: np.ndarray, width: int) -> np.ndarray:
    kernel = np.hanning(max(3, width | 1))
    kernel /= kernel.sum()
    return np.convolve(sig, kernel, mode="same")


def generate_all(out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(77)

    # 1. Silky cinematic page/air whoosh (0.48s)
    dur = 0.48
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    noise = rng.normal(0, 1, t.shape)
    low_air = _lowpass_smooth(noise, 75)
    mid_air = _lowpass_smooth(noise, 27) - _lowpass_smooth(noise, 91)
    env = (np.sin(np.pi * (t / dur)) ** 1.55) * np.exp(-((t - dur * 0.44) ** 2) / 0.032)
    f_sweep = 75 + 190 * np.sin(np.pi * (t / dur))
    sub = np.sin(2 * np.pi * np.cumsum(f_sweep) / SAMPLE_RATE) * env * 0.14
    whoosh_path = out_dir / "whoosh.wav"
    _write_wav(whoosh_path, (low_air * 0.58 + mid_air * 0.22) * env + sub)

    # 2. Crisp warm wooden/brass pop (0.14s)
    dur = 0.14
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    f = 520 * np.exp(-t * 16) + 180
    pop = (
        np.sin(2 * np.pi * np.cumsum(f) / SAMPLE_RATE) * 0.28
        + np.sin(2 * np.pi * np.cumsum(f * 2.02) / SAMPLE_RATE) * 0.07
    ) * np.exp(-t * 26)
    pop_path = out_dir / "pop.wav"
    _write_wav(pop_path, pop)

    # 3. Documentary tension alert thud (0.42s)
    dur = 0.42
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    f = 195 * np.exp(-t * 3.8) + 62
    thud = np.sin(2 * np.pi * np.cumsum(f) / SAMPLE_RATE) * np.exp(-t * 6.2) * 0.36
    buzz = np.sin(2 * np.pi * 240 * t) * np.exp(-t * 12) * 0.12
    alert_path = out_dir / "alert.wav"
    _write_wav(alert_path, thud + buzz)

    # 4. Warm golden chime (0.85s) for solutions / takeaways
    dur = 0.85
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    chime = (
        np.sin(2 * np.pi * 523.25 * t) * np.exp(-t * 4.8) * 0.20
        + np.sin(2 * np.pi * 659.25 * np.maximum(0, t - 0.07)) * (t >= 0.07) * np.exp(-np.maximum(0, t - 0.07) * 4.4) * 0.16
        + np.sin(2 * np.pi * 783.99 * np.maximum(0, t - 0.14)) * (t >= 0.14) * np.exp(-np.maximum(0, t - 0.14) * 3.9) * 0.14
        + np.sin(2 * np.pi * 1046.5 * np.maximum(0, t - 0.21)) * (t >= 0.21) * np.exp(-np.maximum(0, t - 0.21) * 3.5) * 0.09
    )
    chime_path = out_dir / "chime.wav"
    _write_wav(chime_path, chime)

    # 5. Subtle cinematic swell riser (0.90s)
    dur = 0.90
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    n = _lowpass_smooth(rng.normal(0, 1, t.shape), 31)
    env = (t / dur) ** 2.1 * np.minimum(1.0, (dur - t) / 0.08)
    sweep = np.sin(2 * np.pi * np.cumsum(110 + 340 * (t / dur) ** 1.8) / SAMPLE_RATE) * 0.16
    riser_path = out_dir / "riser.wav"
    _write_wav(riser_path, (n * 0.28 + sweep) * env)

    # 6. Heavy rubber-stamp thump (0.28s)
    dur = 0.28
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    f = 160 * np.exp(-t * 18) + 48
    body = np.sin(2 * np.pi * np.cumsum(f) / SAMPLE_RATE) * np.exp(-t * 14) * 0.42
    slap = _lowpass_smooth(rng.normal(0, 1, t.shape), 15) * np.exp(-t * 36) * 0.28
    stamp_path = out_dir / "stamp.wav"
    _write_wav(stamp_path, body + slap)

    return {
        "whoosh": whoosh_path,
        "pop": pop_path,
        "alert": alert_path,
        "chime": chime_path,
        "riser": riser_path,
        "stamp": stamp_path,
    }


def generate_ambient_bed(out_path: Path, duration_sec: float) -> Path:
    """Warm, evolving documentary underscore (Vox / @meanwhilemayank style — calm, cinematic, non-distracting)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_dur = duration_sec + 1.0
    n = int(SAMPLE_RATE * total_dur)
    t = np.linspace(0, total_dur, n, endpoint=False)

    # Warm investigative progression (Dm -> Bb -> F -> C, 9s each)
    chords = [
        (73.42, 146.83, 220.00, 261.63, 349.23),  # Dm7
        (58.27, 116.54, 174.61, 220.00, 293.66),  # Bbmaj7
        (87.31, 130.81, 174.61, 220.00, 261.63),  # Fmaj
        (65.41, 130.81, 196.00, 246.94, 293.66),  # Cmaj9
    ]
    bed = np.zeros(n, dtype=np.float64)
    chord_len = 9.0
    for i in range(int(np.ceil(total_dur / chord_len))):
        start = i * chord_len
        end = start + chord_len
        mask = (t >= start) & (t < end)
        lt = t[mask] - start
        # Ultra-smooth 2.2s overlapping fade
        win = np.sin(np.pi * np.clip(lt / chord_len, 0, 1)) ** 0.45
        notes = chords[i % len(chords)]
        sig = np.zeros_like(lt)
        for idx, freq in enumerate(notes):
            amp = 0.042 if idx == 0 else (0.022 if idx == 1 else 0.011)
            # Subtle warm analog chorus detune
            sig += amp * 0.55 * np.sin(2 * np.pi * freq * lt + idx * 0.7)
            sig += amp * 0.45 * np.sin(2 * np.pi * (freq * 1.003) * lt + idx * 1.3)
        bed[mask] += sig * win

    # Gentle warm documentary heartbeat pulse (92 BPM, muted sub + soft pluck)
    beat_period = 60.0 / 92.0
    phase = np.mod(t, beat_period)
    sub_pulse = np.sin(2 * np.pi * 56.0 * phase) * np.exp(-phase * 19.0) * 0.032
    bed += sub_pulse

    # Soft filtered clock-tick curiosity texture on alternating eighth notes
    tick_phase = np.mod(t, beat_period * 0.5)
    tick_env = np.exp(-tick_phase * 95.0)
    tick = np.sin(2 * np.pi * 1120.0 * tick_phase) * tick_env * 0.0055
    bed += tick

    # Smooth fade in/out
    fade_in = np.minimum(1.0, t / 1.2)
    fade_out = np.minimum(1.0, np.maximum(0.0, (total_dur - 0.3 - t) / 2.2))
    bed = _lowpass_smooth(bed, 13) * fade_in * fade_out

    _write_wav(out_path, bed)
    return out_path
