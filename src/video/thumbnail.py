#!/usr/bin/env python3
"""Thumbnail: a 1920x1080 still with the image in the middle and a caption.

Layout, top to bottom:

    1hr of silence
    [ the chosen image, 512x512, centred ]
    interrupted by <keywords>

The text colour is a hex string chosen in the GUI.  Everything is drawn by
ffmpeg itself (scale/pad/drawtext), so there is no extra dependency; the text
goes through textfile= so no character of the keywords has to be escaped.

Standalone:

    python3 src/video/thumbnail.py --image cover.png \
        --keywords "rain, thunder" --text-color "#ffcc00" --output thumb.png
"""

import argparse
import os
import sys

import ffmpeg_tools

WIDTH = 1920
HEIGHT = 1080
IMAGE_BOX = 512

HEADLINE = "1hr of silence"
CAPTION = "interrupted by"

HEADLINE_SIZE = 120
CAPTION_SIZE = 72
MIN_SIZE = 32
TEXT_MAX_WIDTH = 1720

HEADLINE_Y = 110
CAPTION_Y = 856

DEFAULT_COLOR = "#ffffff"

# The pipeline measures its characters at roughly 0.58 em, which is close
# enough to shrink a long keyword list until it fits the 1920 px canvas.
EM_RATIO = 0.58

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/impact.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
)

# Characters the filtergraph parser reads as syntax when they sit in a value.
_FILTER_SPECIALS = "\\':,[];"


class ThumbnailError(RuntimeError):
    pass


def find_font():
    """Return a bold .ttf path, or None (THUMBNAIL_FONT overrides the search)."""
    env = os.environ.get("THUMBNAIL_FONT")
    if env and os.path.isfile(env):
        return env
    for candidate in FONT_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return None


def parse_color(text):
    """'#ffcc00', '0xffcc00', 'fc0' -> '#ffcc00'; empty means white."""
    raw = (text or "").strip()
    if not raw:
        return DEFAULT_COLOR
    value = raw.lstrip("#")
    if value[:2].lower() == "0x":
        value = value[2:]
    if len(value) == 3:
        value = "".join(digit * 2 for digit in value)
    if len(value) != 6 or any(digit not in "0123456789abcdefABCDEF" for digit in value):
        raise ValueError("cannot read the text colour %r (expected hex, e.g. #ffcc00)" % text)
    return "#" + value.lower()


def ffmpeg_color(color):
    """'#ffcc00' -> '0xffcc00', the form ffmpeg's drawtext accepts."""
    return "0x" + parse_color(color)[1:]


def caption_text(keywords):
    words = " ".join((keywords or "").split())
    return CAPTION + (" " + words if words else "")


def _filter_value(text):
    """Escape one filter option value (a font path, mostly)."""
    out = []
    for char in text:
        if char in _FILTER_SPECIALS:
            out.append("\\")
        out.append(char)
    return "".join(out)


def _ffmpeg_path(path):
    return path.replace("\\", "/")


def _fit_size(text, preferred, minimum=MIN_SIZE):
    """Shrink the font until the line fits TEXT_MAX_WIDTH (rough estimate)."""
    size = preferred
    while size > minimum and len(text) * size * EM_RATIO > TEXT_MAX_WIDTH:
        size -= 2
    return size


def _drawtext(font, textfile, size, color, y):
    return (
        "drawtext=fontfile=%s:textfile=%s:expansion=none:fontcolor=%s:fontsize=%d:"
        "x=(w-text_w)/2:y=%d"
    ) % (_filter_value(_ffmpeg_path(font)), textfile, ffmpeg_color(color), size, y)


def build(ffmpeg, image, keywords, color, workdir, output, reporter=None):
    """Write the thumbnail to *output* and return it.

    The two text files live in *workdir*, which also becomes ffmpeg's working
    directory, so drawtext only ever sees plain relative names.
    """
    font = find_font()
    if font is None:
        raise ThumbnailError(
            "no usable font found; install a ttf font or set THUMBNAIL_FONT"
        )
    if not os.path.isdir(workdir):
        os.makedirs(workdir, exist_ok=True)

    headline_path = os.path.join(workdir, "thumb-headline.txt")
    caption_path = os.path.join(workdir, "thumb-caption.txt")
    lines = ((headline_path, HEADLINE), (caption_path, caption_text(keywords)))
    for path, text in lines:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    filters = ",".join((
        "scale=%d:%d:force_original_aspect_ratio=decrease" % (IMAGE_BOX, IMAGE_BOX),
        "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black" % (WIDTH, HEIGHT),
        _drawtext(font, os.path.basename(headline_path),
                  _fit_size(HEADLINE, HEADLINE_SIZE), color, HEADLINE_Y),
        _drawtext(font, os.path.basename(caption_path),
                  _fit_size(caption_text(keywords), CAPTION_SIZE), color, CAPTION_Y),
        "format=rgb24",
    ))

    if reporter:
        reporter.debug("[thumb] %dx%d thumbnail, font %s, colour %s" % (
            WIDTH, HEIGHT, font, parse_color(color)))
    try:
        ffmpeg_tools.run(
            ffmpeg,
            ["-y", "-i", image, "-vf", filters, "-frames:v", "1", output],
            cwd=workdir,
            reporter=reporter,
        )
    except ffmpeg_tools.FfmpegError as error:
        raise ThumbnailError(
            "ffmpeg could not draw the text (%s); it needs the drawtext filter" % error
        )
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description="Make a 1920x1080 thumbnail.")
    parser.add_argument("--image", required=True, help="image shown in the middle")
    parser.add_argument("--keywords", default="", help="drawn as 'interrupted by ...'")
    parser.add_argument("--text-color", default=DEFAULT_COLOR,
                        help="hex text colour, e.g. #ffcc00")
    parser.add_argument("--output", default="thumbnail.png", help="png to write")
    args = parser.parse_args(argv)

    try:
        color = parse_color(args.text_color)
    except ValueError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    try:
        ffmpeg = ffmpeg_tools.require_ffmpeg()
        output = os.path.abspath(args.output)
        workdir = os.path.dirname(output) or "."
        build(ffmpeg, os.path.abspath(args.image), args.keywords, color,
              workdir, output)
    except (ThumbnailError, ffmpeg_tools.FfmpegMissing) as error:
        print("error: %s" % error, file=sys.stderr)
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
