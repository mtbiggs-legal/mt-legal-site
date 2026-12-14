"""Brand an "Ask Docket" vertical episode for YouTube Shorts and TikTok.

Adds, without touching the episode's own artwork:
  - "MT LEGAL" and "Attorney advertising - Not legal advice" in the empty right
    side of the episode's header bar, for the whole clip;
  - a fade into an end card (series name, firm mark, website, disclaimer);
  - an audio fade so the episode doesn't stop abruptly.

Usage:
    python brand/instagram/video/ask_docket.py <episode.mp4> <out.mp4> [--topic "Wallet attribution"]

Needs Pillow and imageio-ffmpeg (pip install imageio-ffmpeg). Layout is drawn
for the 720x1280 episode template and scales to other sizes of the same shape.
"""
import argparse
import os
import subprocess
import sys
import tempfile

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
MARK = os.path.join(HERE, "..", "..", "mt-legal-mark.png")
FONTS = "C:/Windows/Fonts/"

NAVY = (17, 29, 51)          # the episode template's header navy
GOLD = (201, 160, 92)        # the template's gold rule
CREAM = (244, 240, 230)
TEAL = (126, 220, 214)       # the template's subtitle teal
MUTED = (150, 160, 180)

END_SECONDS = 3.5
FADE = 0.5


def font(name, size):
    return ImageFont.truetype(FONTS + name, size)


def probe(path):
    out = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", path],
                         capture_output=True, text=True).stderr
    import re
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    size = re.search(r"Video: .*?, (\d{3,5})x(\d{3,5})", out)
    fps = re.search(r"([\d.]+) fps", out)
    if not (dur and size):
        sys.exit(f"Could not read {path}")
    h, m, s = dur.groups()
    return (int(h) * 3600 + int(m) * 60 + float(s), int(size.group(1)), int(size.group(2)),
            float(fps.group(1)) if fps else 30.0)


def mark_rgba(px):
    """The firm mark with its dark square made transparent, so it sits on any navy."""
    im = Image.open(MARK).convert("RGB").resize((px, px), Image.LANCZOS)
    bg = im.getpixel((2, 2))
    out = Image.new("RGBA", im.size)
    src, dst = im.load(), out.load()
    for y in range(im.height):
        for x in range(im.width):
            r, g, b = src[x, y]
            d = max(abs(r - bg[0]), abs(g - bg[1]), abs(b - bg[2]))
            dst[x, y] = (r, g, b, min(255, d * 6))
    return out


def header_overlay(w, h):
    k = w / 720
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    right = w - int(34 * k)
    d.text((right, int(62 * k)), "MT LEGAL", font=font("georgiab.ttf", int(40 * k)),
           fill=CREAM, anchor="rm")
    d.text((right, int(104 * k)), "Attorney advertising \u00b7 Not legal advice",
           font=font("segoeuib.ttf", int(15 * k)), fill=MUTED, anchor="rm")
    return im


def end_card(w, h, topic):
    k = w / 720
    im = Image.new("RGB", (w, h), NAVY)
    d = ImageDraw.Draw(im)
    cx = w // 2

    def line(y, text, f, fill):
        d.text((cx, int(y * k)), text, font=f, fill=fill, anchor="mm")

    line(150, "ASK DOCKET", font("georgiab.ttf", int(76 * k)), CREAM)
    line(215, "A COURTROOM Q&A", font("segoeuib.ttf", int(26 * k)), TEAL)
    d.rectangle([cx - int(60 * k), int(250 * k), cx + int(60 * k), int(253 * k)], fill=GOLD)
    if topic:
        line(300, f"This episode: {topic}", font("segoeui.ttf", int(26 * k)), MUTED)

    m = mark_rgba(int(210 * k))
    im.paste(m, (cx - m.width // 2, int(335 * k)), m)

    line(600, "Questions about your situation?", font("georgia.ttf", int(36 * k)), CREAM)
    line(662, "midtennlegal.com", font("segoeuib.ttf", int(48 * k)), GOLD)
    line(735, "Follow for more Ask Docket", font("segoeui.ttf", int(30 * k)), TEAL)

    # Kept above the bottom fifth, where Shorts and TikTok draw captions and buttons.
    small = font("segoeui.ttf", int(21 * k))
    line(845, "General information, not legal advice.", small, MUTED)
    line(877, "Every case is different. No attorney-client relationship", small, MUTED)
    line(907, "is formed by watching this video.", small, MUTED)
    line(947, "Attorney advertising. MT Legal, Tennessee.", small, MUTED)
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("episode")
    ap.add_argument("out")
    ap.add_argument("--topic", default="", help="shown on the end card, e.g. 'Wallet attribution'")
    a = ap.parse_args()

    dur, w, h, fps = probe(a.episode)
    tmp = tempfile.mkdtemp(prefix="ask_docket_")
    hdr, card = os.path.join(tmp, "header.png"), os.path.join(tmp, "end.png")
    header_overlay(w, h).save(hdr)
    end_card(w, h, a.topic).save(card)

    off = max(0.0, dur - FADE)
    total = off + END_SECONDS
    fc = (
        f"[0:v]fps={fps},format=yuv420p[ep0];"
        f"[1:v]format=rgba[hdr];[ep0][hdr]overlay=0:0:format=auto,format=yuv420p,setsar=1[ep];"
        f"[2:v]fps={fps},format=yuv420p,setsar=1[card];"
        f"[ep][card]xfade=transition=fade:duration={FADE}:offset={off:.3f}[v];"
        f"[0:a]afade=t=out:st={max(0.0, dur - 1.2):.3f}:d=1.2,apad,atrim=0:{total:.3f}[a]"
    )
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
           "-i", a.episode, "-loop", "1", "-i", hdr,
           "-loop", "1", "-t", f"{END_SECONDS + FADE:.3f}", "-i", card,
           "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
           "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", a.out]
    subprocess.run(cmd, check=True)
    print(f"{a.out}: {total:.1f}s ({w}x{h})")


if __name__ == "__main__":
    main()
