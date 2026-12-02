#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate [n] footnote marker images for an EPUB.

Usage:
  python make_note_icons.py --out OEBPS/images --max 904 \
      --font "/System/Library/Fonts/STHeiti Medium.ttc"

Creates fn-1.png ... fn-N.png and fn-star.png. The images are small,
transparent, dark-grey text, meant to be displayed at `height: 0.78em`.
"""
import argparse
import os
import sys

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("Pillow is required: pip install pillow")

DEFAULT_FONTS = [
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Songti.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "C:/Windows/Fonts/simsun.ttc",
]


def pick_font(explicit):
    if explicit:
        return explicit
    for p in DEFAULT_FONTS:
        if os.path.exists(p):
            return p
    return None


def make(text, path, font, size, color):
    bbox = font.getbbox(text)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    img = Image.new("RGBA", (w + 8, h + 8), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.text((4 - bbox[0], 4 - bbox[1]), text, font=font, fill=color)
    img.save(path, optimize=True)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--max", type=int, default=904)
    ap.add_argument("--font", default=None)
    ap.add_argument("--size", type=int, default=72)
    ap.add_argument("--color", default="46,46,46,255",
                    help="RGBA, e.g. '70,70,70,255'")
    args = ap.parse_args()

    font_path = pick_font(args.font)
    if not font_path or not os.path.exists(font_path):
        sys.exit("No usable CJK font found; pass --font /path/to/font.ttc")
    font = ImageFont.truetype(font_path, args.size, index=0)
    color = tuple(int(x) for x in args.color.split(","))
    if len(color) == 3:
        color = color + (255,)

    os.makedirs(args.out, exist_ok=True)
    for i in range(1, args.max + 1):
        make("[%d]" % i, os.path.join(args.out, "fn-%d.png" % i),
             font, args.size, color)
    make("*", os.path.join(args.out, "fn-star.png"), font, args.size, color)
    print("generated fn-1.png ... fn-%d.png and fn-star.png in %s"
          % (args.max, args.out))


if __name__ == "__main__":
    main()
