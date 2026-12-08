"""Compilation: mix the scheduled events, encode the still image, mux the mp4."""

import json
import os
import shutil
import time

import numpy as np

import audio_io
import effects
import ffmpeg_tools
import thumbnail
import timeline
from audio_io import CHANNELS, SAMPLE_RATE

VIDEO_WIDTH = 1920
VIDEO_HEIGHT = 1080
VIDEO_FPS = 30
IMAGE_BOX = 512

# The first event always lands here; the others are spread over the video.
MANDATORY_START = 1.0
RANDOM_FIRST_SECOND = 1.0

# Progress bar layout: each stage owns a slice of the bar.
P_PREPARE_END = 0.03
P_MIX_END = 0.55
P_VIDEO_END = 0.93


class RenderError(RuntimeError):
    pass


def format_time(seconds):
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    rest = seconds % 60
    return "%d:%02d:%05.2f" % (hours, minutes, rest)


class Renderer:
    def __init__(self, options, reporter):
        self.o = options
        self.rep = reporter
        self.ffmpeg = None
        self.workdir = None
        self.job_dir = None
        self.frame_path = None
        self.thumb_path = None
        self.video_path = None
        self.records = []
        self.seed = 0
        self.pool = list(effects.EFFECT_NAMES)

    # -- public -------------------------------------------------------------
    def run(self):
        self._check_inputs()
        self.ffmpeg = ffmpeg_tools.require_ffmpeg(self.rep)
        os.makedirs(self.o.output_dir, exist_ok=True)
        self.job_dir = self._new_job_dir()
        os.makedirs(self.job_dir, exist_ok=True)
        self.rep.debug("[output] video folder: %s" % self.job_dir)
        self.workdir = os.path.join(self.o.output_dir, ".work-%d" % os.getpid())
        os.makedirs(self.workdir, exist_ok=True)
        try:
            return self._run()
        finally:
            shutil.rmtree(self.workdir, ignore_errors=True)

    # -- steps --------------------------------------------------------------
    def _new_job_dir(self):
        """<output>/<title-slug>-<timestamp>/, one folder per video."""
        slug = _slug(self.o.title.strip() or "untitled")
        base = "%s-%s" % (slug, time.strftime("%Y%m%d-%H%M%S"))
        candidate = os.path.join(self.o.output_dir, base)
        suffix = 2
        while os.path.exists(candidate):
            candidate = os.path.join(self.o.output_dir, "%s-%d" % (base, suffix))
            suffix += 1
        return candidate

    def _check_inputs(self):
        if not os.path.isdir(self.o.folder):
            raise RenderError("sound folder not found: %s" % self.o.folder)
        if not os.path.isfile(self.o.image):
            raise RenderError("image not found: %s" % self.o.image)
        if self.o.seconds <= 0:
            raise RenderError("length must be positive")

    def _run(self):
        rep = self.rep
        started = time.time()
        rep.status("[timeline] scanning %s" % self.o.folder)
        sounds = audio_io.list_sounds(self.o.folder)
        if not sounds:
            raise RenderError("no sound file found in %s" % self.o.folder)
        rep.debug("[timeline] %d sound(s): %s" % (
            len(sounds), ", ".join(os.path.basename(p) for p in sounds[:8]) +
            (" ..." if len(sounds) > 8 else "")))

        limits = timeline.build_limits(
            sounds, self.o.limit, timeline.split_entries(self.o.overrides), rep)
        specials = timeline.parse_specials(self.o.specials, sounds, rep)
        if specials:
            rep.debug("[timeline] %d special event(s)" % len(specials))

        self.pool = [str(name) for name in (getattr(self.o, "effects", None) or [])]
        if self.pool:
            rep.debug("[effects] %d of %d effect(s) allowed: %s" % (
                len(self.pool), len(effects.EFFECT_NAMES),
                ", ".join(self.pool[:8]) + (" ..." if len(self.pool) > 8 else "")))
        else:
            rep.warn("[effects] every effect is unchecked, all events will stay dry")

        if getattr(self.o, "seed", None) is None:
            self.seed = int(np.random.SeedSequence().entropy % 4294967296)
        else:
            self.seed = int(self.o.seed)
        rng = np.random.default_rng(self.seed)
        rep.debug("[timeline] seed %d (enter it in the seed field to reproduce)" % self.seed)
        plan = timeline.build_plan(sounds, self.o.events, limits, specials, rng, rep)
        if not plan:
            raise RenderError("no event could be planned, check the appearance limits")
        rep.debug("[timeline] %d event(s) planned, %d of them special" % (
            len(plan), sum(1 for slot in plan if slot.forced)))

        rep.progress(P_PREPARE_END, "preparing the image")
        self._prepare_image()
        self._make_thumbnail()

        events_end = self._render_audio(plan, rng)

        requested = float(self.o.seconds)
        total = max(requested, events_end + 0.5)
        if total > requested + 0.001:
            rep.warn(
                "[timeline] the queue pushed events past the requested length: "
                "video will be %s instead of %s" % (format_time(total), format_time(requested))
            )
            rep.status("[timeline] actual length: %s" % format_time(total))
        else:
            rep.debug("[timeline] length kept at %s" % format_time(total))

        rep.progress(P_MIX_END, "encoding the video")
        self._encode_video(total)

        rep.progress(P_VIDEO_END, "muxing audio and video")
        output = self._mux(total)
        self._write_timeline(total, output)

        rep.debug("[render] done in %.1f s" % (time.time() - started))
        rep.progress(1.0, "finished")
        rep.done(output)
        return output

    def _prepare_image(self):
        target = os.path.join(self.workdir, "frame.png")
        filters = (
            "scale=%d:%d:force_original_aspect_ratio=decrease,"
            "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,"
            "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black"
        ) % (
            IMAGE_BOX, IMAGE_BOX, IMAGE_BOX, IMAGE_BOX,
            VIDEO_WIDTH, VIDEO_HEIGHT,
        )
        ffmpeg_tools.run(self.ffmpeg, [
            "-y", "-i", self.o.image, "-vf", filters, "-frames:v", "1", target,
        ], reporter=self.rep)
        self.frame_path = target
        self.rep.debug("[image] %dx%d canvas, %dx%d image box" % (
            VIDEO_WIDTH, VIDEO_HEIGHT, IMAGE_BOX, IMAGE_BOX))

    def _make_thumbnail(self):
        """1920x1080 still next to the video; a failure is not fatal."""
        slug = _slug(self.o.title.strip() or "video")
        target = os.path.join(self.job_dir, "%s-thumbnail.png" % slug)
        try:
            self.thumb_path = thumbnail.build(
                self.ffmpeg,
                self.o.image,
                getattr(self.o, "keywords", ""),
                getattr(self.o, "text_color", thumbnail.DEFAULT_COLOR),
                self.workdir,
                target,
                self.rep,
            )
        except Exception as error:  # noqa: BLE001 - the mp4 matters more
            self.thumb_path = None
            self.rep.warn("[thumb] the thumbnail could not be created (%s)" % error)
            return
        self.rep.debug("[thumb] %s" % self.thumb_path)

    def _render_audio(self, plan, rng):
        rep = self.rep
        rep.status("[mix] mixing %d event(s) at %d Hz" % (len(plan), SAMPLE_RATE))
        mix = audio_io.MixBuffer(
            os.path.join(self.workdir, "mix.f32"),
            int(round(self.o.seconds * SAMPLE_RATE)),
        )
        decoder = audio_io.Decoder(self.ffmpeg)
        scheduler = timeline.QueueScheduler()
        placed = 0
        try:
            for index, slot in enumerate(plan, start=1):
                try:
                    raw = decoder.load(slot.path)
                except Exception as error:  # unreadable file: skip, do not abort
                    rep.warn("[mix] skipped %s (%s)" % (slot.name, error))
                    continue

                chain = list(slot.effects)
                if not slot.forced:
                    chain = effects.random_chain(rng, self.pool)
                try:
                    audio = effects.apply_chain(raw, SAMPLE_RATE, chain, rng)
                except Exception as error:
                    rep.warn("[mix] effect failed on %s (%s), event kept dry" % (slot.name, error))
                    audio = raw

                audio = effects.finalise(audio)
                duration = audio.shape[0] / float(SAMPLE_RATE)
                if index == 1:
                    desired = MANDATORY_START          # one sound at second 1
                else:
                    desired = float(rng.uniform(RANDOM_FIRST_SECOND,
                                                max(RANDOM_FIRST_SECOND, self.o.seconds)))
                start = scheduler.place(desired, duration)
                mix.add(int(round(start * SAMPLE_RATE)), audio)
                placed += 1
                self.records.append({
                    "index": placed,
                    "sound": slot.name,
                    "path": slot.path,
                    "start": round(float(start), 3),
                    "duration": round(float(duration), 3),
                    "end": round(float(start) + float(duration), 3),
                    "effects": list(chain),
                    "special": bool(slot.forced),
                    "mandatory": bool(index == 1),
                })

                rep.debug("[mix] %3d/%d %-28s t=%s dur=%.2fs fx=%s" % (
                    index, len(plan), slot.name, format_time(start), duration,
                    "+".join(chain) if chain else "none"))
                rep.progress(
                    P_PREPARE_END + (P_MIX_END - P_PREPARE_END) * index / float(len(plan)),
                    "mixing %d/%d" % (index, len(plan)),
                )
        except Exception:
            mix.close()
            raise

        if placed == 0:
            raise RenderError("no event could be decoded from %s" % self.o.folder)

        end = scheduler.last_end or float(self.o.seconds)
        rep.debug("[mix] %d timestamp(s) pushed to avoid overlap" % scheduler.pushed)
        rep.debug("[mix] last event ends at %s" % format_time(end))
        self._mix = mix
        return end

    def _encode_video(self, seconds):
        target = os.path.join(self.workdir, "video.mp4")
        rep = self.rep

        plan = ffmpeg_tools.video_encoder(self.ffmpeg, self.o.gpu, rep)
        rep.debug("[video] encoder: %s" % plan["label"])
        try:
            self._run_encoder(plan, target, seconds)
        except ffmpeg_tools.FfmpegError as error:
            if self.o.gpu is None:
                raise
            # An encoder can be compiled in without a usable device.
            rep.warn("[video] the gpu encoder failed (%s); retrying on the cpu" % error)
            self.o.gpu = None
            plan = ffmpeg_tools.video_encoder(self.ffmpeg, None, rep)
            rep.debug("[video] encoder: %s" % plan["label"])
            self._run_encoder(plan, target, seconds)
        self.video_path = target
        rep.debug("[video] %d frame(s) encoded" % int(round(seconds * VIDEO_FPS)))

    def _run_encoder(self, plan, target, seconds):
        rep = self.rep

        def on_progress(fraction):
            rep.progress(P_MIX_END + (P_VIDEO_END - P_MIX_END) * fraction,
                         "encoding video %.0f%%" % (fraction * 100.0))

        args = ["-y"] + list(plan["input_args"]) + [
            "-loop", "1",
            "-framerate", str(VIDEO_FPS),
            "-i", self.frame_path,
            "-t", "%.3f" % seconds,
        ]
        if plan["filters"]:
            args += ["-vf", plan["filters"]]
        args += list(plan["codec_args"]) + [target]
        ffmpeg_tools.run(self.ffmpeg, args, total_seconds=seconds,
                         on_progress=on_progress, reporter=rep)

    def _mux(self, seconds):
        rep = self.rep
        title = self.o.title.strip() or "untitled"
        output = os.path.join(self.job_dir, "%s.mp4" % _slug(title))

        mix = self._mix
        frames = int(round(seconds * SAMPLE_RATE))
        peak = mix.peak(frames)
        gain = 1.0
        if peak <= 1e-6:
            rep.warn("[mix] the mixed audio is silent, the video would have no sound")
        else:
            rep.debug("[mix] peak %.3f" % peak)
        if peak > 0.99:
            gain = 0.99 / peak
            rep.debug("[mix] master gain %.3f (peak was %.2f)" % (gain, peak))

        args_before = ["-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
                       "-i", "pipe:0"]

        def on_progress(fraction):
            rep.progress(P_VIDEO_END + (1.0 - P_VIDEO_END) * fraction,
                         "writing mp4 %.0f%%" % (fraction * 100.0))

        try:
            ffmpeg_tools.run_with_audio_stdin(
                self.ffmpeg,
                args_before,
                [
                    "-i", self.video_path,
                    "-map", "0:a", "-map", "1:v",
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
                    "-movflags", "+faststart",
                    "-metadata", "title=%s" % title,
                    "-metadata", "artist=video-maker",
                    "-metadata", "comment=video-maker timeline",
                    "-shortest",
                    output,
                ],
                mix.chunks(frames, gain=gain),
                total_seconds=seconds,
                on_progress=on_progress,
                reporter=rep,
            )
        finally:
            mix.close()
        return output

    def _write_timeline(self, total, output):
        """Record the chosen timestamps next to the video."""
        target = os.path.join(self.job_dir, "timestamps.json")
        data = {
            "title": self.o.title.strip() or "untitled",
            "video": os.path.basename(output),
            "thumbnail": os.path.basename(self.thumb_path) if self.thumb_path else None,
            "thumbnail_keywords": getattr(self.o, "keywords", ""),
            "thumbnail_text_color": getattr(self.o, "text_color", thumbnail.DEFAULT_COLOR),
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "requested_seconds": round(float(self.o.seconds), 3),
            "actual_seconds": round(float(total), 3),
            "sample_rate": SAMPLE_RATE,
            "channels": CHANNELS,
            "seed": self.seed,
            "gap_seconds": timeline.GAP_SECONDS,
            "mandatory_second": MANDATORY_START,
            "effects_allowed": list(self.pool),
            "event_count": len(self.records),
            "events": sorted(self.records, key=lambda item: item["start"]),
        }
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        self.rep.debug("[timeline] %d timestamp(s) written to %s" % (
            len(self.records), target))


def _slug(text):
    cleaned = "".join(c if c.isalnum() or c in "-_ " else "-" for c in text).strip()
    cleaned = "-".join(cleaned.split())
    return (cleaned[:60] or "video").lower()
