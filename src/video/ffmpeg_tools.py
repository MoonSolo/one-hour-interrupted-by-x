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


# Hardware encoders tried for "use gpu", most common first per platform.
GPU_ENCODERS_POSIX = ("h264_nvenc", "h264_vaapi", "h264_qsv")
GPU_ENCODERS_WINDOWS = ("h264_nvenc", "h264_amf", "h264_qsv")

CPU_ENCODER = {
    "label": "cpu (libx264)",
    "input_args": [],
    "filters": "format=yuv420p",
    "codec_args": [
        "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
        "-crf", "20", "-g", "300", "-pix_fmt", "yuv420p",
    ],
}


def encoder_names(ffmpeg):
    """Return the set of encoder names this ffmpeg build was compiled with."""
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-encoders"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
    except OSError:
        return set()
    names = set()
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith("V"):
            names.add(parts[1])
    return names


def _gpu_plan(name, index):
    """ffmpeg arguments for one hardware encoder, or None if unknown."""
    if name == "h264_nvenc":
        return {
            "label": "h264_nvenc (gpu %d)" % index,
            "input_args": [],
            "filters": "format=yuv420p",
            "codec_args": [
                "-c:v", "h264_nvenc", "-gpu", str(index),
                "-preset", "p5", "-tune", "hq",
                "-rc", "vbr", "-cq", "20", "-b:v", "0", "-g", "300",
            ],
        }
    if name == "h264_vaapi":
        device = "/dev/dri/renderD%d" % (128 + index)
        return {
            "label": "h264_vaapi (gpu %d, %s)" % (index, device),
            "input_args": ["-vaapi_device", device],
            "filters": "format=nv12,hwupload",
            "codec_args": ["-c:v", "h264_vaapi", "-qp", "20", "-g", "300"],
        }
    if name == "h264_qsv":
        return {
            "label": "h264_qsv (gpu %d)" % index,
            "input_args": [],
            "filters": None,
            "codec_args": [
                "-c:v", "h264_qsv", "-preset", "veryfast",
                "-global_quality", "20", "-g", "300",
            ],
        }
    if name == "h264_amf":
        return {
            "label": "h264_amf (gpu %d)" % index,
            "input_args": [],
            "filters": None,
            "codec_args": [
                "-c:v", "h264_amf", "-quality", "balanced",
                "-rc", "cqp", "-qp_i", "20", "-qp_p", "20", "-g", "300",
            ],
        }
    return None


def video_encoder(ffmpeg, gpu, reporter=None):
    """Pick the video encoder.

    gpu is None to encode on the cpu, otherwise the device number (0, 1, ...).
    Returns a dict with input_args, filters and codec_args.
    """
    if gpu is None:
        return CPU_ENCODER

    index = max(0, int(gpu))
    available = encoder_names(ffmpeg)
    order = GPU_ENCODERS_WINDOWS if os.name == "nt" else GPU_ENCODERS_POSIX
    for name in order:
        if name not in available:
            continue
        plan = _gpu_plan(name, index)
        if plan is None:
            continue
        if reporter:
            reporter.debug("[gpu] asked for gpu %d, using %s" % (index, plan["label"]))
        return plan

    if reporter:
        reporter.warn(
            "[gpu] this ffmpeg has no usable hardware encoder "
            "(looked for %s); encoding on the cpu" % ", ".join(order)
        )
    return CPU_ENCODER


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


_PROGRESS_KEYS = ("progress", "out_time", "frame", "fps", "bitrate", "total_size",
                  "out_time_ms", "dup_frames", "drop_frames", "speed")


def _progress_line(text, total_seconds, on_progress, reporter, tail):
    """Handle one line of ffmpeg's '-progress pipe:1' output."""
    line = text.strip()
    if not line:
        return
    key, _, value = line.partition("=")
    if key == "out_time_us":
        if on_progress and total_seconds > 0:
            try:
                seconds = int(value) / 1e6
            except ValueError:
                seconds = 0.0
            on_progress(min(1.0, max(0.0, seconds / total_seconds)))
        return
    if key in _PROGRESS_KEYS:
        if key == "progress" and value == "end" and on_progress:
            on_progress(1.0)
        return
    tail.append(line)
    if len(tail) > 40:
        tail.pop(0)
    if reporter:
        reporter.debug("ffmpeg: " + line)


def _read_progress(proc, total_seconds, on_progress, reporter, tail):
    """Read ffmpeg's stdout as bytes and split it into lines.

    Binary mode matters: stdin is a pipe in run_with_audio_stdin, and a text
    mode Popen rejects the raw float32 chunks the writer thread sends.
    """
    pending = b""
    assert proc.stdout is not None
    while True:
        block = proc.stdout.read(4096)
        if not block:
            break
        pending += block
        while True:
            index = pending.find(b"\n")
            if index < 0:
                break
            raw, pending = pending[:index], pending[index + 1:]
            _progress_line(raw.decode("utf-8", "replace"),
                           total_seconds, on_progress, reporter, tail)
    if pending.strip():
        _progress_line(pending.decode("utf-8", "replace"),
                       total_seconds, on_progress, reporter, tail)


def run(ffmpeg, args, total_seconds=0.0, on_progress=None, reporter=None,
        cwd=None):
    """Run ffmpeg with '-progress pipe:1' and stream its progress.

    Args:
        args: ffmpeg arguments placed after the global flags.
        total_seconds: expected output duration, used to turn the timer into
            a fraction.
        on_progress: callable(fraction) called during the run.
        cwd: working directory, used by the thumbnail to pass textfile= names
            without any path escaping.
    """
    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
    ] + args
    if reporter:
        reporter.debug("[ffmpeg] " + " ".join(shlex.quote(a) for a in cmd[1:]))

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        cwd=cwd,
    )
    tail = []
    _read_progress(proc, total_seconds, on_progress, reporter, tail)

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

    # Binary stdin and stdout: the audio chunks are raw float32 bytes, and a
    # text mode pipe would fail on every single one of them (silent video).
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    failure = []
    sent = [0]

    def feed():
        try:
            assert proc.stdin is not None
            for chunk in chunks:
                proc.stdin.write(chunk)
                sent[0] += len(chunk)
        except Exception as error:  # noqa: BLE001 - reported once the run ends
            failure.append("%s: %s" % (type(error).__name__, error))
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()

    tail = []
    _read_progress(proc, total_seconds, on_progress, reporter, tail)

    writer.join()
    code = proc.wait()
    if failure:
        raise FfmpegError("could not feed the audio to ffmpeg (%s)" % failure[0])
    if code != 0:
        reason = " | ".join(tail[-5:]) if tail else "no message"
        raise FfmpegError("ffmpeg exited with %d (%s)" % (code, reason))
    if reporter:
        reporter.debug("[ffmpeg] %d MiB of audio written to stdin" % (sent[0] // (1024 * 1024)))
