"""Render the "Pulled over in Tennessee?" video ad (vertical Reel, 1080x1920).

    python -m pip install imageio-ffmpeg pillow
    python brand/instagram/video/make_pulled_over.py

Writes pulled-over-reel.mp4 and pulled-over-poster.png next to this file.
Copy matches brand/instagram/04-pulled-over.png. Text stays inside Instagram's
Reels safe zone (clear of the top bar, the caption and the side buttons).
"""

from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[3]
FONTS = ROOT / "static" / "fonts"
HEADSHOT = ROOT / "static" / "images" / "managing-partner.jpg"
OUT = Path(__file__).resolve().parent

W, H, FPS, SECONDS = 1080, 1920, 30, 16
LEFT, RIGHT = 110, 960          # text column; Reels buttons sit right of ~980
TOP_SAFE = 300                  # below Instagram's top bar

INK = (20, 24, 31)              # --ink
GOLD = (185, 174, 147)          # --gold-lt
WHITE = (247, 245, 240)         # --bg
BODY = (214, 209, 198)
MUTED = (150, 146, 136)


def fraunces(size):
    f = ImageFont.truetype(str(FONTS / "fraunces-var.woff2"), size)
    axes = {a["name"]: a for a in f.get_variation_axes()}
    want = {b"Optical Size": 144, b"Weight": 400}
    f.set_variation_by_axes([want.get(name, a["default"]) for name, a in axes.items()])
    return f


def inter(size, weight=b"Regular"):
    f = ImageFont.truetype(str(FONTS / "inter-var.woff2"), size)
    f.set_variation_by_name(weight)
    return f


F_HEAD = fraunces(132)
F_POINT = fraunces(76)
F_CLOSE = fraunces(92)
F_EYEBROW = inter(34, b"SemiBold")
F_NUM = inter(30, b"SemiBold")
F_BODY = inter(40)
F_NAME = inter(44, b"SemiBold")
F_SMALL = inter(28)


# ── Timing helpers ───────────────────────────────────────────────────────────

def ease(t):
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def appear(t, start, dur=0.6):
    """0 before start, easing to 1 over dur seconds."""
    return ease((t - start) / dur)


def scene_alpha(t, start, end, fade=0.4):
    return min(appear(t, start, fade), 1 - appear(t, end - fade, fade))


# ── Drawing helpers ──────────────────────────────────────────────────────────

def wrap(draw, text, font, width):
    """Word-wrap to width; a newline in the text forces a break."""
    if "\n" in text:
        return [l for part in text.split("\n") for l in wrap(draw, part, font, width)]
    lines, line = [], ""
    for word in text.split():
        test = f"{line} {word}".strip()
        if draw.textlength(test, font=font) <= width or not line:
            line = test
        else:
            lines.append(line)
            line = word
    lines.append(line)
    return lines


def text_block(layer, xy, text, font, fill, alpha, width=RIGHT - LEFT, spacing=1.18, rise=40):
    """Draw wrapped text that fades in while rising `rise` px. Returns the bottom y."""
    x, y = xy
    y += int(rise * (1 - alpha))
    d = ImageDraw.Draw(layer)
    size = font.size
    for line in wrap(d, text, font, width):
        d.text((x, y), line, font=font, fill=fill + (int(255 * alpha),))
        y += int(size * spacing)
    return y


def spaced(layer, xy, text, font, fill, alpha, tracking=7):
    """Letter-spaced uppercase label, like the eyebrows on the site."""
    d = ImageDraw.Draw(layer)
    x, y = xy
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill + (int(255 * alpha),))
        x += d.textlength(ch, font=font) + tracking
    return x


def rule(layer, x, y, length, alpha, width=3):
    ImageDraw.Draw(layer).line([(x, y), (x + int(length * alpha), y)], fill=GOLD + (255,), width=width)


def headshot_circle(size):
    img = Image.open(HEADSHOT).convert("RGB")
    w, h = img.size
    side = int(w * 0.86)                       # head and shoulders from the top of the portrait
    left = (w - side) // 2
    img = img.crop((left, int(h * 0.04), left + side, int(h * 0.04) + side)).resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    img.putalpha(mask)
    return img


PORTRAIT = headshot_circle(300)


def frame(t):
    img = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(img)
    d.rectangle((48, 48, W - 49, H - 49), outline=GOLD, width=2)   # the stills' gold border
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    # Scene 1 (0–3.8s): the question.
    a = scene_alpha(t, 0.0, 3.8)
    if a > 0:
        spaced(layer, (LEFT, 560), "KNOW YOUR RIGHTS", F_EYEBROW, GOLD, min(a, appear(t, 0.2)))
        rule(layer, LEFT, 620, 70, min(a, appear(t, 0.4)))
        text_block(layer, (LEFT, 700), "Pulled over in\nTennessee?", F_HEAD, WHITE,
                   min(a, appear(t, 0.6, 0.8)), rise=60)

    # Scene 2 (3.8–12.2s): three things to remember, one at a time.
    a = scene_alpha(t, 3.8, 12.2)
    if a > 0:
        spaced(layer, (LEFT, TOP_SAFE + 60), "IF YOU'RE PULLED OVER", F_EYEBROW, GOLD, min(a, appear(t, 4.0)))
        rule(layer, LEFT, TOP_SAFE + 120, 70, min(a, appear(t, 4.2)))
        points = [
            (4.5, "Stay calm and be polite."),
            (6.9, "You can decline to answer questions without a lawyer."),
            (9.4, "You can decline consent\nto a search."),
        ]
        y = TOP_SAFE + 210
        for i, (start, text) in enumerate(points, 1):
            pa = min(a, appear(t, start, 0.7))
            if pa > 0:
                spaced(layer, (LEFT, y + int(30 * (1 - pa))), f"0{i}", F_NUM, GOLD, pa, tracking=3)
            y = text_block(layer, (LEFT, y + 52), text, F_POINT, WHITE, pa) + 70

    # Scene 3 (12.2–16s): what to do next, and who to call.
    a = appear(t, 12.2, 0.5)
    if a > 0:
        text_block(layer, (LEFT, 420), "Ask for counsel.", F_CLOSE, WHITE, min(a, appear(t, 12.3)))
        text_block(layer, (LEFT, 530), "Then call one.", F_CLOSE, GOLD, min(a, appear(t, 12.8)))
        pa = min(a, appear(t, 13.3, 0.7))
        if pa > 0:
            p = PORTRAIT.copy()
            p.putalpha(p.getchannel("A").point(lambda v: int(v * pa)))
            layer.alpha_composite(p, (LEFT, 760 + int(30 * (1 - pa))))
            ImageDraw.Draw(layer).ellipse((LEFT - 6, 754 + int(30 * (1 - pa)), LEFT + 306, 1066 + int(30 * (1 - pa))),
                                          outline=GOLD + (int(255 * pa),), width=3)
        ia = min(a, appear(t, 13.7, 0.7))
        y = text_block(layer, (LEFT, 1120), "Madison T. Biggs", F_NAME, WHITE, ia)
        y = text_block(layer, (LEFT, y + 4), "Criminal Defense  ·  Nashville", F_BODY, BODY, ia)
        ca = min(a, appear(t, 14.2, 0.7))
        y = text_block(layer, (LEFT, y + 50), "615-606-2603", F_CLOSE, GOLD, ca)
        y = text_block(layer, (LEFT, y + 6), "midtennlegal.com", F_BODY, WHITE, ca)
        text_block(layer, (LEFT, y + 40), "Attorney advertising. General information, not legal advice.",
                   F_SMALL, MUTED, min(a, appear(t, 14.6)), rise=0)

    img.paste(layer, (0, 0), layer)
    return img


def main():
    out = OUT / "pulled-over-reel.mp4"
    writer = imageio_ffmpeg.write_frames(
        str(out), (W, H), fps=FPS, codec="libx264", pix_fmt_out="yuv420p", macro_block_size=1,
        output_params=["-crf", "18", "-preset", "slow", "-movflags", "+faststart"])
    writer.send(None)
    for n in range(FPS * SECONDS):
        writer.send(frame(n / FPS).tobytes())
    writer.close()
    frame(15.5).save(OUT / "pulled-over-poster.png")
    print(f"Wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
