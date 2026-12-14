"""Add the MT Legal end card to an AI-generated video ad clip.

    python -m pip install imageio-ffmpeg pillow
    python brand/instagram/video/make_pulled_over_cinematic.py [ad]    # pulled-over (default) or wreck

Each ad's clip, headline and timing are in video_ads.py. Writes
<ad>-cinematic-reel.mp4 in brand/Video Ads/. The shot freezes when the
voiceover starts and holds still while the end card and voiceover finish.
mix_pulled_over_audio.py then replaces the soundtrack.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_pulled_over import (  # noqa: E402  same fonts, colors and helpers as the text-only ad
    BODY, F_BODY, F_SMALL, GOLD, LEFT, WHITE, appear, fraunces, inter, rule, spaced, text_block,
)
from video_ads import ADS_DIR, ad  # noqa: E402

F_BIG = fraunces(140)
F_CALL = fraunces(84)
F_PHONE = fraunces(112)
F_LABEL = inter(26, b"SemiBold")
HEADLINE_Y = 330
LINE = int(F_BIG.size * 1.18)       # text_block's line height for the headline


def scrim(w, h, strength):
    """Dark gradient over the top of the frame so the text reads on any footage."""
    g = Image.new("L", (1, h))
    stop = int(h * 0.78)
    for y in range(h):
        g.putpixel((0, y), int(255 * strength * max(0.0, 1 - y / stop) ** 0.45) if y < stop else 0)
    alpha = g.resize((w, h))
    layer = Image.new("RGBA", (w, h), (10, 12, 16, 0))
    layer.putalpha(alpha)
    return layer


def overlay(img, t, headline, card_at):
    w, h = img.size
    img = img.convert("RGBA")
    s = appear(t, card_at - 0.3, 1.0)
    if s > 0:
        img.alpha_composite(scrim(w, h, 0.9 * s))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    # Shown for the whole ad: the scene is staged. A dark backing keeps it
    # readable over bright daytime sky before the end card's gradient arrives.
    la = appear(t, 0.3)
    if la > 0:
        ImageDraw.Draw(layer).rounded_rectangle((LEFT - 16, 238, LEFT + 296, 290), radius=8,
                                                fill=(10, 12, 16, int(150 * la)))
    spaced(layer, (LEFT, 250), "DRAMATIZATION", F_LABEL, BODY, la, tracking=5)

    # Everything under the headline moves down by its height, so a two-line
    # headline pushes the rest down instead of overlapping it.
    text_block(layer, (LEFT, HEADLINE_Y), headline, F_BIG, WHITE, appear(t, card_at, 0.8), rise=50)
    below = HEADLINE_Y + LINE * (headline.count("\n") + 1)
    rule(layer, LEFT, below + 35, 80, appear(t, card_at + 0.6))
    y = text_block(layer, (LEFT, below + 85), "Call MT Legal at", F_CALL, WHITE, appear(t, card_at + 1.0))
    y = text_block(layer, (LEFT, y + 6), "615-606-2603", F_PHONE, GOLD, appear(t, card_at + 1.4))
    y = text_block(layer, (LEFT, y + 10), "midtennlegal.com", F_BODY, BODY, appear(t, card_at + 1.8))
    text_block(layer, (LEFT, y + 30), "Attorney advertising. Not legal advice.", F_SMALL, BODY,
               appear(t, card_at + 2.1), rise=0)
    img.alpha_composite(layer)
    return img.convert("RGB")


def main():
    key = sys.argv[1] if len(sys.argv) > 1 else "pulled-over"
    cfg = ad(key)
    src = ADS_DIR / cfg["clip"]
    out = ADS_DIR / f"{key}-cinematic-reel.mp4"
    freeze_at = cfg["freeze_at"]
    reader = imageio_ffmpeg.read_frames(str(src))
    meta = reader.__next__()
    (w, h), fps = meta["size"], meta["fps"]

    def card(frame, n):
        return overlay(frame, n / fps, cfg["headline"], freeze_at).tobytes()

    with tempfile.TemporaryDirectory() as tmp:
        silent = Path(tmp) / "video.mp4"
        writer = imageio_ffmpeg.write_frames(
            str(silent), (w, h), fps=fps, codec="libx264", pix_fmt_out="yuv420p", macro_block_size=1,
            output_params=["-crf", "18", "-preset", "slow"])
        writer.send(None)
        n, frozen = 0, None
        for raw in reader:
            frozen = Image.frombytes("RGB", (w, h), raw)
            writer.send(card(frozen, n))
            n += 1
            if n / fps >= freeze_at:
                break
        while n < int(cfg["total"] * fps):
            writer.send(card(frozen, n))
            n += 1
        writer.close()

        total = n / fps
        subprocess.run([
            imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y",
            "-i", str(silent), "-i", str(src),
            "-map", "0:v", "-map", "1:a?",
            "-af", f"apad,afade=t=out:st={freeze_at:.2f}:d={total - freeze_at:.2f}",
            "-t", f"{total:.2f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", str(out),
        ], check=True)
    print(f"Wrote {out} ({total:.1f}s, {out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
