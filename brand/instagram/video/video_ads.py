"""The cinematic video ads: one entry per AI-generated clip in brand/Video Ads/.

make_pulled_over_cinematic.py adds the end card and freeze; mix_pulled_over_audio.py
adds the voiceover. Both take the ad's key (default "pulled-over"):

    python brand/instagram/video/make_pulled_over_cinematic.py wreck
    python brand/instagram/video/mix_pulled_over_audio.py wreck

Voiceover clips live in brand/Video Ads/voiceover/<voice>-<line>.wav.
"""

from pathlib import Path

ADS_DIR = Path(__file__).resolve().parents[3] / "brand" / "Video Ads"

ADS = {
    "pulled-over": {
        "clip": "Pulled Over Vid.mp4",
        "headline": "Pulled over?",
        "freeze_at": 5.0,            # the camera reaches the grille; the voiceover starts
        "total": 16.6,
        "siren_fade": (3.5, 5.0),    # the clip has a siren: ease it out over these seconds
        "voiceover": (               # (line, start seconds)
            ("pulled-over", 5.0),    # "Pulled over?"
            ("call", 6.1),           # "Call MT Legal for help."
            ("number", 7.9),         # "615... 606... 2603."
            ("visit", 12.4),         # "Or visit Mid Tenn Legal dot com to schedule a consultation."
        ),
    },
    "wreck": {
        "clip": "Wreck Vid.mp4",
        "headline": "Injured in\na wreck?",
        "freeze_at": 3.8,
        "total": 16.1,
        "siren_fade": None,
        "ambience": True,            # the clip is nearly silent: add steam hiss, hazard clicks, wind
        "voiceover": (
            ("injured", 3.8),        # "Injured in a wreck?"
            ("call", 5.4),
            ("number", 7.2),
            ("visit", 11.8),
        ),
    },
}


def ad(key):
    if key not in ADS:
        raise SystemExit(f"Unknown ad {key!r}. Choose one of: {', '.join(ADS)}")
    return ADS[key]
