#!/usr/bin/env python3
"""Video maker pipeline.

The SDL2 GUI (bin/video-maker) starts this script and reads its
@@STATUS / @@DEBUG / @@PROGRESS / @@DONE lines.  It also works standalone:

    python3 src/video/main.py --folder sounds/ --image cover.png \
        --title "One hour interrupted" --length 1h --events 120 --gpu 0

Requirements: python3, numpy, and the ffmpeg executable.
"""

import argparse
import os
import re
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import effects  # noqa: E402
import ffmpeg_tools  # noqa: E402
import protocol  # noqa: E402
import render  # noqa: E402
import thumbnail  # noqa: E402


class UsageError(RuntimeError):
    pass


DEFAULT_LENGTH = "1h"
DEFAULT_EVENTS = 100
DEFAULT_LIMIT = 1


def project_root():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))


def parse_length(text):
    """Accept 3600, '3600s', '60m', '1h', '01:00:00' and return seconds."""
    raw = (text or "").strip().lower()
    if not raw:
        return 3600.0
    if ":" in raw:
        parts = raw.split(":")
        if len(parts) > 3:
            raise UsageError("cannot read the length: %s" % text)
        try:
            values = [float(part) for part in parts]
        except ValueError:
            raise UsageError("cannot read the length: %s" % text)
        seconds = 0.0
        for value in values:
            seconds = seconds * 60.0 + value
        if seconds <= 0:
            raise UsageError("length must be positive")
        return seconds

    match = re.fullmatch(r"([0-9]*\.?[0-9]+)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)?", raw)
    if not match:
        raise UsageError("cannot read the length: %s" % text)
    value = float(match.group(1))
    unit = match.group(2) or "s"
    if unit.startswith("h"):
        value *= 3600.0
    elif unit.startswith("m"):
        value *= 60.0
    if value <= 0:
        raise UsageError("length must be positive")
    return value


def parse_gpu(text):
    """'cpu' -> None, '0'/'1'/'auto' -> the device number."""
    raw = (text or "").strip().lower()
    if not raw or raw == "cpu":
        return None
    if raw == "auto":
        return 0
    try:
        index = int(raw)
    except ValueError:
        raise UsageError("--gpu must be 'cpu', 'auto' or a device number, got %r" % text)
    if index < 0:
        raise UsageError("--gpu must be at least 0")
    return index


def parse_seed(text):
    """Empty / 'random' -> None (a fresh seed every run), otherwise the seed."""
    raw = (text or "").strip().lower()
    if not raw or raw in ("random", "auto", "none", "-1"):
        return None
    try:
        value = int(raw)
    except ValueError:
        raise UsageError("--seed must be a whole number, got %r" % text)
    return value & 0x7FFFFFFF


def parse_effects(text, reporter=None):
    """Return the effects allowed for this run (empty list = no effect)."""
    if text is None:
        return list(effects.EFFECT_NAMES)
    names = []
    for chunk in re.split(r"[,;\n]", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        name = effects.normalise_name(chunk)
        if name is None:
            if reporter:
                reporter.warn("[effects] unknown effect ignored: %s" % chunk)
            continue
        if name and name not in names:
            names.append(name)
    return names


def parse_int(text, name, default, minimum=0):
    raw = (text or "").strip()
    if not raw:
        return default
    try:
        value = int(float(raw))
    except ValueError:
        raise UsageError("%s must be a number, got %r" % (name, text))
    if value < minimum:
        raise UsageError("%s must be at least %d" % (name, minimum))
    return value


def build_parser():
    parser = argparse.ArgumentParser(
        description="Compile a one hour mp4 from a folder of sounds and one image.",
    )
    parser.add_argument("--folder", required=True, help="folder containing the sounds")
    parser.add_argument("--image", required=True, help="image shown in the middle of the video")
    parser.add_argument("--title", default="", help="title stored in the mp4 metadata")
    parser.add_argument("--length", default=DEFAULT_LENGTH, help="video length (1h, 90m, 3600)")
    parser.add_argument("--events", default=str(DEFAULT_EVENTS), help="total number of sound events")
    parser.add_argument("--limit", default=str(DEFAULT_LIMIT),
                        help="maximum appearances of each sound (default 1)")
    parser.add_argument("--specials", default="",
                        help="forced events, e.g. 'boom.wav=reverb, click.wav=none'")
    parser.add_argument("--overrides", default="",
                        help="per sound appearance limit, e.g. 'kick.wav=3, hat.wav=0'")
    parser.add_argument("--output-dir", default=None,
                        help="output folder (default: <project>/output)")
    parser.add_argument("--gpu", default="cpu",
                        help="'cpu' (default) or a gpu number such as 0 / 1 / auto")
    parser.add_argument("--effects", default=None,
                        help="comma separated effects picked at random, "
                             "'' for no effect at all (default: all of them)")
    parser.add_argument("--seed", default="",
                        help="random seed; empty means a new seed every run")
    parser.add_argument("--keywords", default="",
                        help="thumbnail keywords, drawn as 'interrupted by ...'")
    parser.add_argument("--text-color", default=thumbnail.DEFAULT_COLOR,
                        help="thumbnail text colour as hex, e.g. '#ffcc00'")
    return parser


def run(args, reporter):
    seconds = parse_length(args.length)
    events = parse_int(args.events, "number of events", DEFAULT_EVENTS, minimum=1)
    limit = parse_int(args.limit, "appearance limit", DEFAULT_LIMIT, minimum=0)
    gpu = parse_gpu(args.gpu)
    pool = parse_effects(args.effects, reporter)
    seed = parse_seed(args.seed)
    keywords = " ".join((args.keywords or "").split())
    try:
        text_color = thumbnail.parse_color(args.text_color)
    except ValueError as error:
        raise UsageError(str(error))
    output_dir = args.output_dir or os.path.join(project_root(), "output")

    reporter.status("[main] title: %s" % (args.title.strip() or "untitled"))
    reporter.debug("[main] folder=%s" % args.folder)
    reporter.debug("[main] image=%s" % args.image)
    reporter.debug("[main] length=%.1fs events=%d limit=%d" % (seconds, events, limit))
    reporter.debug("[main] encoder=%s" % ("cpu" if gpu is None else "gpu %d" % gpu))
    reporter.debug("[main] effects=%d/%d seed=%s" % (
        len(pool), len(effects.EFFECT_NAMES), "random" if seed is None else seed))
    reporter.debug("[main] thumbnail keywords=%r colour=%s" % (keywords, text_color))
    reporter.debug("[main] output=%s" % output_dir)

    options = argparse.Namespace(
        folder=os.path.abspath(args.folder),
        image=os.path.abspath(args.image),
        title=args.title,
        seconds=seconds,
        events=events,
        limit=limit,
        specials=args.specials,
        overrides=args.overrides,
        output_dir=output_dir,
        gpu=gpu,
        effects=pool,
        seed=seed,
        keywords=keywords,
        text_color=text_color,
    )
    return render.Renderer(options, reporter).run()


def main(argv=None):
    reporter = protocol.Reporter()
    args = build_parser().parse_args(argv)
    try:
        path = run(args, reporter)
    except UsageError as error:
        reporter.error(str(error))
        return 2
    except ffmpeg_tools.FfmpegMissing as error:
        reporter.error(str(error))
        return 3
    except (render.RenderError, ffmpeg_tools.FfmpegError) as error:
        reporter.error(str(error))
        return 4
    except KeyboardInterrupt:
        reporter.error("interrupted")
        return 130
    except Exception as error:  # noqa: BLE001 - report everything to the GUI
        reporter.error("%s: %s" % (type(error).__name__, error))
        for line in traceback.format_exc().strip().splitlines():
            reporter.debug(line)
        return 1
    reporter.status("[main] output written to %s" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
