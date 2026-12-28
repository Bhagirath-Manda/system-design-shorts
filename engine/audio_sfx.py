"""Procedural zero-copyright SFX and subtle ambient dark-tech music bed."""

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


def generate_all(out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(42)

    # 1. Soft cinematic whoosh (0.34s)
    dur = 0.34
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    noise = rng.normal(0, 1, t.shape)
    # Simple moving-average smoothing to shape low-mid air swoosh
    kernel = np.hanning(41)
    kernel /= kernel.sum()
    shaped = np.convolve(noise, kernel, mode="same")
    env = np.sin(np.pi * (t / dur)) ** 1.6
    whoosh = shaped * env * 0.55
    # Add faint sub sweep
    freq = 90 + 260 * np.sin(np.pi * (t / dur))
    sub = np.sin(2 * np.pi * np.cumsum(freq) / SAMPLE_RATE) * env * 0.14
    whoosh_path = out_dir / "whoosh.wav"
    _write_wav(whoosh_path, whoosh + sub)

    # 2. Crisp tech pop (0.12s)
    dur = 0.12
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    f = 420 * np.exp(-t * 14) + 160
    pop = np.sin(2 * np.pi * np.cumsum(f) / SAMPLE_RATE) * np.exp(-t * 28) * 0.32
    pop_path = out_dir / "pop.wav"
    _write_wav(pop_path, pop)

    # 3. Alert blip (0.28s) for crash/errors
    dur = 0.28
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    f = 340 - 150 * (t / dur)
    tone = (
        np.sin(2 * np.pi * np.cumsum(f) / SAMPLE_RATE) * 0.6
        + np.sin(2 * np.pi * np.cumsum(f * 2) / SAMPLE_RATE) * 0.18
    )
    env = np.minimum(1.0, t / 0.015) * np.exp(-t * 9)
    alert_path = out_dir / "alert.wav"
    _write_wav(alert_path, tone * env * 0.30)

    # 4. Warm solution chime (0.55s)
    dur = 0.55
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    chime = (
        np.sin(2 * np.pi * 523.25 * t) * np.exp(-t * 6.5) * 0.22
        + np.sin(2 * np.pi * 659.25 * np.maximum(0, t - 0.06)) * (t >= 0.06) * np.exp(-np.maximum(0, t - 0.06) * 5.8) * 0.18
        + np.sin(2 * np.pi * 783.99 * np.maximum(0, t - 0.12)) * (t >= 0.12) * np.exp(-np.maximum(0, t - 0.12) * 5.0) * 0.16
    )
    chime_path = out_dir / "chime.wav"
    _write_wav(chime_path, chime)

    return {
        "whoosh": whoosh_path,
        "pop": pop_path,
        "alert": alert_path,
        "chime": chime_path,
    }


def generate_ambient_bed(out_path: Path, duration_sec: float) -> Path:
    """Create a subtle, warm dark-tech documentary pulse pad matching exact duration."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = int(SAMPLE_RATE * (duration_sec + 0.5))
    t = np.linspace(0, duration_sec + 0.5, n, endpoint=False)

    # Warm A-minor / F / C / G documentary chord progression (8s per chord)
    chords = [
        (110.0, 164.81, 220.0, 261.63),  # Am
        (87.31, 130.81, 174.61, 220.0),  # Fmaj
        (130.81, 196.0, 261.63, 329.63), # Cmaj
        (98.0, 146.83, 196.0, 246.94),   # Gmaj
    ]
    bed = np.zeros(n, dtype=np.float64)
    chord_len = 8.0
    for i in range(int(np.ceil((duration_sec + 0.5) / chord_len))):
        start = i * chord_len
        end = start + chord_len
        mask = (t >= start) & (t < end)
        local_t = t[mask] - start
        # Smooth crossfade envelope inside chord window
        win = np.minimum(1.0, local_t / 1.2) * np.minimum(1.0, (chord_len - local_t) / 1.2)
        notes = chords[i % len(chords)]
        sig = np.zeros_like(local_t)
        for idx, freq in enumerate(notes):
            amp = 0.032 if idx == 0 else 0.015
            sig += amp * np.sin(2 * np.pi * freq * local_t + idx * 0.4)
        bed[mask] += sig * win

    # Very soft 100 BPM heartbeat-like documentary pulse
    bpm = 100.0
    beat_period = 60.0 / bpm
    beat_phase = np.mod(t, beat_period)
    pulse = np.sin(2 * np.pi * 62.0 * beat_phase) * np.exp(-beat_phase * 22.0) * 0.028
    bed += pulse

    # Fade in 0.8s, fade out 1.5s
    fade_in = np.minimum(1.0, t / 0.8)
    fade_out = np.minimum(1.0, np.maximum(0.0, (duration_sec + 0.4 - t) / 1.5))
    bed *= fade_in * fade_out

    _write_wav(out_path, bed)
    return out_path
