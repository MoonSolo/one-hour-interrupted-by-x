"""Thin wrapper around the ffmpeg executable.

ffmpeg is the only external program used by the pipeline: it decodes every
sound format and it encodes/ muxes the mp4.  Nothing is downloaded here, the
binary is looked up in PATH (or in the FFMPEG environment variable).
"""

import os
import shlex
import shutil
import subprocess


class FfmpegMissing(RuntimeError):
    pass


class FfmpegError(RuntimeError):
    pass


_SEARCH_PATHS = (
    "/usr/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "/snap/bin/ffmpeg",
    "/opt/homebrew/bin/ffmpeg",
    "C:/ffmpeg/bin/ffmpeg.exe",
    "C:/Program Files/ffmpeg/bin/ffmpeg.exe",
)


def find_ffmpeg():
    """Return the ffmpeg path or None."""
    env = os.environ.get("FFMPEG")
    if env and os.path.isfile(env):
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in _SEARCH_PATHS:
        if os.path.isfile(candidate):
            return candidate
    return None


def require_ffmpeg(reporter=None):
    path = find_ffmpeg()
    if path is None:
        raise FfmpegMissing(
            "ffmpeg was not found. Install it (for example: sudo apt install ffmpeg) "
            "or set the FFMPEG environment variable to its full path."
        )
    if reporter:
        reporter.debug("[ffmpeg] using %s" % path)
    return path


def decode(ffmpeg, path, sample_rate, channels):
    """Decode the first audio stream of *path* to interleaved f32le bytes."""
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", path,
        "-map", "0:a:0",
        "-ac", str(channels),
        "-ar", str(sample_rate),
        "-f", "f32le",
        "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise FfmpegError("cannot decode %s: %s" % (path, message[-1] if message else "unknown error"))
    return proc.stdout


def run(ffmpeg, args, total_seconds=0.0, on_progress=None, reporter=None):
    """Run ffmpeg with '-progress pipe:1' and stream its progress.

    Args:
        args: ffmpeg arguments placed after the global flags.
        total_seconds: expected output duration, used to turn the timer into
            a fraction.
        on_progress: callable(fraction) called during the run.
    """
    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
    ] + args
    if reporter:
        reporter.debug("[ffmpeg] " + " ".join(shlex.quote(a) for a in cmd[1:]))

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        universal_newlines=True,
    )
    tail = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if not line:
            continue
        key, _, value = line.partition("=")
        if key == "out_time_us":
            if on_progress and total_seconds > 0:
                try:
                    seconds = int(value) / 1e6
                except ValueError:
                    seconds = 0.0
                on_progress(min(1.0, max(0.0, seconds / total_seconds)))
            continue
        if key in ("progress", "out_time", "frame", "fps", "bitrate", "total_size",
                   "out_time_ms", "dup_frames", "drop_frames", "speed"):
            if key == "progress" and value == "end" and on_progress:
                on_progress(1.0)
            continue
        tail.append(line)
        if len(tail) > 40:
            tail.pop(0)
        if reporter:
            reporter.debug("ffmpeg: " + line)

    code = proc.wait()
    if code != 0:
        reason = " | ".join(tail[-5:]) if tail else "no message"
        raise FfmpegError("ffmpeg exited with %d (%s)" % (code, reason))


def run_with_audio_stdin(ffmpeg, args_before_input, args_after_input, chunks,
                         total_seconds=0.0, on_progress=None, reporter=None):
    """Run ffmpeg feeding raw f32le audio on stdin.

    The writer runs in a thread so the progress stream can be read meanwhile.
    """
    import threading

    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
    ] + args_before_input + args_after_input
    if reporter:
        reporter.debug("[ffmpeg] " + " ".join(shlex.quote(a) for a in cmd[1:]))

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        universal_newlines=True,
    )

    def feed():
        try:
            for chunk in chunks:
                proc.stdin.write(chunk)
        except (BrokenPipeError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()

    tail = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if not line:
            continue
        key, _, value = line.partition("=")
        if key == "out_time_us":
            if on_progress and total_seconds > 0:
                try:
                    seconds = int(value) / 1e6
                except ValueError:
                    seconds = 0.0
                on_progress(min(1.0, max(0.0, seconds / total_seconds)))
            continue
        if key in ("progress", "out_time", "frame", "fps", "bitrate", "total_size",
                   "out_time_ms", "dup_frames", "drop_frames", "speed"):
            if key == "progress" and value == "end" and on_progress:
                on_progress(1.0)
            continue
        tail.append(line)
        if len(tail) > 40:
            tail.pop(0)
        if reporter:
            reporter.debug("ffmpeg: " + line)

    writer.join()
    code = proc.wait()
    if code != 0:
        reason = " | ".join(tail[-5:]) if tail else "no message"
        raise FfmpegError("ffmpeg exited with %d (%s)" % (code, reason))
