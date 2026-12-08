"""Audio input/output helpers.

Sounds are decoded once with ffmpeg and kept in memory (they are short
files, reused across events).  The 1 hour mix is never held in RAM: it lives
in a numpy memmap on disk and is streamed into ffmpeg at the end.
"""

import os

import numpy as np

import ffmpeg_tools

SAMPLE_RATE = 48000
CHANNELS = 2
SOUND_EXTENSIONS = (
    ".wav", ".mp3", ".flac", ".ogg", ".oga", ".m4a", ".aac",
    ".aif", ".aiff", ".opus", ".wma", ".au",
)


class AudioError(RuntimeError):
    pass


def list_sounds(folder):
    """Return the sorted list of audio files directly inside *folder*."""
    if not os.path.isdir(folder):
        raise AudioError("folder not found: %s" % folder)
    names = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        if os.path.splitext(name)[1].lower() in SOUND_EXTENSIONS:
            names.append(path)
    return names


class Decoder:
    """Decodes sound files to stereo float32 at the project sample rate."""

    def __init__(self, ffmpeg):
        self.ffmpeg = ffmpeg
        self._cache = {}

    def load(self, path):
        cached = self._cache.get(path)
        if cached is not None:
            return cached
        raw = ffmpeg_tools.decode(self.ffmpeg, path, SAMPLE_RATE, CHANNELS)
        data = np.frombuffer(raw, dtype="<f4")
        frames = data.size // CHANNELS
        if frames == 0:
            raise AudioError("no audio data decoded from %s" % path)
        audio = data[: frames * CHANNELS].reshape(frames, CHANNELS).astype(np.float32)
        self._cache[path] = audio
        return audio


class MixBuffer:
    """A disk backed stereo float32 buffer, grown on demand."""

    def __init__(self, path, frames):
        self.path = path
        self.frames = max(1, int(frames))
        self.data = self._map(self.frames, "w+")
        self.data[:] = 0.0

    def _map(self, frames, mode):
        return np.memmap(self.path, dtype="<f4", mode=mode, shape=(frames, CHANNELS))

    def _grow(self, frames):
        if frames <= self.frames:
            return
        target = max(frames, int(self.frames * 1.5) + SAMPLE_RATE)
        self.data.flush()
        del self.data
        with open(self.path, "r+b") as handle:
            handle.truncate(target * CHANNELS * 4)
        self.frames = target
        self.data = self._map(target, "r+")

    def add(self, start_frame, audio):
        """Add *audio* (frames, 2) at *start_frame*."""
        start = int(start_frame)
        if start < 0:
            audio = audio[-start:]
            start = 0
        if audio.shape[0] == 0:
            return
        self._grow(start + audio.shape[0])
        self.data[start:start + audio.shape[0]] += audio

    def peak(self, frames):
        frames = min(int(frames), self.frames)
        peak = 0.0
        step = SAMPLE_RATE * 60
        for start in range(0, frames, step):
            block = np.asarray(self.data[start:min(start + step, frames)])
            if block.size:
                peak = max(peak, float(np.abs(block).max()))
        return peak

    def chunks(self, frames, chunk_frames=SAMPLE_RATE * 30, gain=1.0):
        """Yield exactly *frames* of audio, padding with silence past the mix."""
        frames = max(1, int(frames))
        available = min(frames, self.frames)
        for start in range(0, available, chunk_frames):
            block = np.asarray(self.data[start:min(start + chunk_frames, available)])
            if gain != 1.0:
                block = block * np.float32(gain)
            yield block.astype("<f4", copy=False).tobytes()
        remaining = frames - available
        while remaining > 0:
            step = min(chunk_frames, remaining)
            yield np.zeros((step, CHANNELS), np.float32).tobytes()
            remaining -= step

    def close(self):
        try:
            self.data.flush()
        except Exception:
            pass
        del self.data
        try:
            os.remove(self.path)
        except OSError:
            pass
