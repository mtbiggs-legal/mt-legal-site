"""Soundtrack for a cinematic video ad: the clip's own sound under a voiceover
that reads the firm's number and website.

    python -m pip install imageio-ffmpeg numpy
    python brand/instagram/video/mix_pulled_over_audio.py [ad] [voice]   # defaults: pulled-over jameson

Each ad's clip and voiceover timing are in video_ads.py. Reads, from
brand/Video Ads/, the clip, <ad>-cinematic-reel.mp4 (make_pulled_over_cinematic.py)
and voiceover/<voice>-<line>.wav. Writes <ad>-cinematic-<voice>.mp4; the
video is copied untouched.

When the clip has a siren (the pulled-over ad), it's removed by tracking its
pitch frame by frame and turning down just those frequencies (and their
harmonics), so the rain keeps playing under the voice.
"""

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from video_ads import ADS_DIR as ADS, ad  # noqa: E402

RATE = 48000
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def decode(path):
    """Any audio (or a video's audio track) as float32 stereo at RATE."""
    raw = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(path), "-vn", "-f", "f32le", "-ac", "2", "-ar", str(RATE), "-"],
        check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def duration(path):
    out = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True).stderr
    h, m, s = out.split("Duration: ")[1].split(",")[0].split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def smooth_step(t, start, end):
    """1 before start, easing (raised cosine) to 0 at end."""
    x = np.clip((t - start) / (end - start), 0, 1)
    return 0.5 + 0.5 * np.cos(np.pi * x)


def remove_siren(audio, keep, floor_db=-35.0, n_fft=4096):
    """Turn the siren down to `keep(t)` (1 = untouched) by notching its tracked
    fundamental and harmonics in each STFT frame. Rain and other sound stay."""
    hop = n_fft // 4
    win = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, 1 / RATE)
    pad = np.pad(audio, ((n_fft, n_fft), (0, 0)))
    frames = range(0, len(pad) - n_fft, hop)
    spectra = np.stack([np.fft.rfft(pad[i:i + n_fft] * win[:, None], axis=0) for i in frames])

    # Track the siren: strongest tone between 550 and 1700 Hz, smoothed over time.
    band = (freqs > 550) & (freqs < 1700)
    mag = np.abs(spectra).mean(axis=2)
    f0 = freqs[band][np.argmax(mag[:, band], axis=1)]
    f0 = np.array([np.median(f0[max(0, k - 3):k + 4]) for k in range(len(f0))])

    floor = 10 ** (floor_db / 20)
    times = (np.array(list(frames)) + n_fft / 2 - n_fft) / RATE
    gains = floor + (1 - floor) * keep(times)
    for k, f in enumerate(f0):
        if gains[k] >= 0.999:
            continue
        mask = np.ones_like(freqs)
        for h in (1, 2, 3, 4):
            width = 45 * h
            mask[np.abs(freqs - h * f) < width] = gains[k]
        spectra[k] *= mask[:, None]

    out = np.zeros_like(pad)
    norm = np.zeros(len(pad), np.float32)
    for k, i in enumerate(frames):
        out[i:i + n_fft] += np.fft.irfft(spectra[k], n=n_fft, axis=0) * win[:, None]
        norm[i:i + n_fft] += win ** 2
    out /= np.maximum(norm, 1e-6)[:, None]
    return out[n_fft:n_fft + len(audio)].astype(np.float32)


def extend(audio, total, loop_from, xfade=0.6):
    """Lengthen the rain to `total` seconds by crossfade-looping its tail."""
    n, start, xf = int(total * RATE), int(loop_from * RATE), int(xfade * RATE)
    loop = audio[start:]
    out = audio.copy()
    ramp = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
    while len(out) < n:
        out[-xf:] = out[-xf:] * (1 - ramp) + loop[:xf] * ramp
        out = np.concatenate([out, loop[xf:]])
    return out[:n]


def ambience(seconds, seed=7):
    """A quiet roadside after a fender bender, synthesized (no licensing): steam
    hissing from under the hood, hazard lights' relay ticking, and light wind."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    t = np.arange(n) / RATE

    def lowpass(x, taps):
        return np.convolve(x, np.ones(taps) / taps, mode="same")

    # Steam: bright noise (high frequencies only), with a slow uneven flutter.
    noise = rng.standard_normal(n)
    hiss = noise - lowpass(noise, 12)                       # keep the top end
    hiss = lowpass(hiss, 3)
    hiss *= 0.75 + 0.25 * np.sin(2 * np.pi * 0.7 * t) * np.sin(2 * np.pi * 0.23 * t + 1)
    hiss /= np.abs(hiss).max()

    # Hazard relay: a tick when the lights go on, a softer tock when they go off.
    relay = np.zeros(n)
    click_len = int(0.012 * RATE)
    decay = np.exp(-np.arange(click_len) / (0.0025 * RATE))
    for k, at in enumerate(np.arange(0.15, seconds, 0.42)):
        tone = 2600 if k % 2 == 0 else 1900
        burst = (np.sin(2 * np.pi * tone * np.arange(click_len) / RATE)
                 + 0.6 * rng.standard_normal(click_len)) * decay * (1.0 if k % 2 == 0 else 0.6)
        i = int(at * RATE)
        relay[i:i + click_len] += burst[: n - i]
    relay /= np.abs(relay).max()

    # Wind: very low, slowly swelling rumble.
    wind = lowpass(rng.standard_normal(n), 400)
    wind *= 0.6 + 0.4 * np.sin(2 * np.pi * 0.11 * t + 2) ** 2
    wind /= np.abs(wind).max()

    mono = 0.10 * hiss + 0.16 * relay + 0.12 * wind
    # Hiss a touch to the right (the hood), relay centered.
    return np.stack([mono - 0.02 * hiss, mono + 0.02 * hiss], axis=1).astype(np.float32)


def envelope(n, points):
    """Piecewise-linear gain over time: points = [(seconds, gain), ...]."""
    t = np.arange(n) / RATE
    xs, ys = zip(*points)
    return np.interp(t, xs, ys).astype(np.float32)[:, None]


def main():
    key = sys.argv[1] if len(sys.argv) > 1 else "pulled-over"
    voice = sys.argv[2] if len(sys.argv) > 2 else "jameson"
    cfg = ad(key)
    reel = ADS / f"{key}-cinematic-reel.mp4"
    total = duration(reel)
    n = int(total * RATE)

    clip = decode(ADS / cfg["clip"])
    loop_from = 1.0
    if cfg["siren_fade"]:
        clip = remove_siren(clip, lambda t: smooth_step(t, *cfg["siren_fade"]))
        loop_from = cfg["siren_fade"][1] + 0.3      # loop only the siren-free part
    rain = extend(clip, total, loop_from=loop_from)
    if cfg.get("ambience"):
        rain += ambience(total)[:n]

    # The clip's sound sits back while the voice speaks and fades away at the end.
    first_vo = cfg["voiceover"][0][1]
    rain *= envelope(n, [(0, 1), (first_vo - 0.8, 1), (first_vo, 0.45), (total - 1.5, 0.45), (total, 0)])

    vo = np.zeros((n, 2), np.float32)
    for name, at in cfg["voiceover"]:
        line = decode(ADS / "voiceover" / f"{voice}-{name}.wav")
        line /= max(np.abs(line).max(), 1e-6)
        start = int(at * RATE)
        end = min(n, start + len(line))
        vo[start:end] += line[: end - start] * 0.85

    mix = rain + vo
    mix /= max(1.0, np.abs(mix).max() / 0.95)            # never clip

    out = reel.with_name(f"{key}-cinematic-{voice}.mp4")
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "mix.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes((np.clip(mix, -1, 1) * 32767).astype("<i2").tobytes())
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-i", str(reel), "-i", str(wav),
             "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-shortest", "-movflags", "+faststart", str(out)],
            check=True)
    print(f"Wrote {out} ({total:.1f}s, {out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
