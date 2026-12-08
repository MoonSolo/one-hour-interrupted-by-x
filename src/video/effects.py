"""The effect bank: 32 DSP effects implemented with numpy only.

Every effect takes a stereo float32 array shaped (frames, 2) and returns a
new array.  Effects that add a tail (reverb, delay, echo ...), that change
the playback speed (speed, time stretch) or that stretch the sound (granular)
return arrays of a *different* length: the pipeline uses that returned length
as the real duration of the event, which is how "the duration of a sound is
computed taking into account the effect" is enforced.
"""

import numpy as np

# Order follows the specification.
EFFECT_NAMES = [
    "reverb",
    "pitch",
    "speed",
    "delay",
    "echo",
    "distortion",
    "eq",
    "compression",
    "limiter",
    "filter",
    "low-pass",
    "high-pass",
    "chorus",
    "flanger",
    "phaser",
    "tremolo",
    "vibrato",
    "auto-tune",
    "bitcrusher",
    "saturation",
    "noise-gate",
    "de-esser",
    "stereo-widening",
    "panning",
    "sidechain",
    "ducking",
    "reverse",
    "granular",
    "ring-modulation",
    "formant-shifting",
    "time-stretch",
    "pitch-shift",
]

# Aliases accepted when the user types an effect name in the GUI.
_ALIASES = {
    "lowpass": "low-pass",
    "low pass": "low-pass",
    "highpass": "high-pass",
    "high pass": "high-pass",
    "noise gate": "noise-gate",
    "stereo widening": "stereo-widening",
    "ring modulation": "ring-modulation",
    "ringmod": "ring-modulation",
    "formant shifting": "formant-shifting",
    "formant": "formant-shifting",
    "time stretch": "time-stretch",
    "timestretch": "time-stretch",
    "pitch shift": "pitch-shift",
    "autotune": "auto-tune",
    "bit crush": "bitcrusher",
    "bit-crusher": "bitcrusher",
    "compress": "compression",
    "duck": "ducking",
    "side-chain": "sidechain",
    "none": "",
    "off": "",
    "-": "",
}


def normalise_name(name):
    """Return the canonical effect name ('' for none), or None if unknown."""
    if name is None:
        return ""
    text = " ".join(str(name).strip().lower().replace("_", "-").split())
    if text in _ALIASES:
        return _ALIASES[text]
    if text in EFFECT_NAMES:
        return text
    if text.replace(" ", "-") in EFFECT_NAMES:
        return text.replace(" ", "-")
    return None


# ---------------------------------------------------------------------------
# small building blocks
# ---------------------------------------------------------------------------

def _fit_length(x, frames):
    """Pad with silence or cut to exactly *frames*."""
    frames = max(1, int(frames))
    if x.shape[0] == frames:
        return x
    if x.shape[0] > frames:
        return x[:frames]
    out = np.zeros((frames, x.shape[1]), np.float32)
    out[: x.shape[0]] = x
    return out


def _interp_resample(x, frames):
    frames = max(1, int(frames))
    src = x.shape[0]
    if src == 0:
        return np.zeros((frames, x.shape[1]), np.float32)
    positions = np.linspace(0.0, src - 1.0, frames)
    index = np.arange(src)
    out = np.empty((frames, x.shape[1]), np.float32)
    for channel in range(x.shape[1]):
        out[:, channel] = np.interp(positions, index, x[:, channel])
    return out


def _fft_resample(x, frames):
    """Band limited resampling (keeps pitch/duration relationship of a tape)."""
    frames = max(1, int(frames))
    src = x.shape[0]
    if src < 16 or frames < 16:
        return _interp_resample(x, frames)
    spectrum = np.fft.rfft(x, axis=0)
    out_bins = frames // 2 + 1
    moved = np.zeros((out_bins, x.shape[1]), np.complex128)
    keep = min(spectrum.shape[0], out_bins)
    moved[:keep] = spectrum[:keep]
    out = np.fft.irfft(moved, n=frames, axis=0)
    out *= frames / float(src)
    return out.astype(np.float32)


def _freq_gain(x, sr, gain_fn):
    """Zero-phase filtering through an arbitrary magnitude response."""
    frames = x.shape[0]
    if frames < 32:
        return x.copy()
    spectrum = np.fft.rfft(x, axis=0)
    freqs = np.fft.rfftfreq(frames, 1.0 / sr)
    gain = np.asarray(gain_fn(freqs), dtype=np.float64).reshape(-1, 1)
    return np.fft.irfft(spectrum * gain, n=frames, axis=0).astype(np.float32)


def _fft_convolve(x, ir):
    total = x.shape[0] + ir.shape[0] - 1
    size = 1 << (total - 1).bit_length()
    spectrum = np.fft.rfft(x, size) * np.fft.rfft(ir, size)
    return np.fft.irfft(spectrum, size)[:total].astype(np.float32)


def _envelope(x, sr, release_ms=120.0, block=32):
    """Block peak envelope with an exponential release (vectorised)."""
    mono = np.abs(x).max(axis=1)
    blocks = max(1, int(np.ceil(mono.size / float(block))))
    padded = np.zeros(blocks * block, np.float32)
    padded[: mono.size] = mono
    peaks = padded.reshape(blocks, block).max(axis=1)
    alpha = float(np.exp(-block / (sr * max(release_ms, 1.0) / 1000.0)))
    length = int(min(blocks, max(1, np.ceil(np.log(1e-4) / np.log(alpha + 1e-12)))))
    kernel = (1.0 - alpha) * np.power(alpha, np.arange(length), dtype=np.float64)
    env = np.convolve(peaks.astype(np.float64), kernel)[:blocks]
    env = np.maximum(env, peaks)  # instant attack
    return np.repeat(env, block)[: mono.size].astype(np.float32)


def _mod_delay(x, sr, base_ms, depth_ms, rate_hz, mix, swap=False):
    frames = x.shape[0]
    tail = int((base_ms + depth_ms) / 1000.0 * sr) + 2
    padded = np.pad(x, ((0, tail), (0, 0)))
    total = padded.shape[0]
    time = np.arange(total) / float(sr)
    delay = (base_ms + depth_ms * np.sin(2.0 * np.pi * rate_hz * time)) * sr / 1000.0
    position = np.clip(np.arange(total) - delay, 0, total - 1)
    low = np.floor(position).astype(np.int64)
    frac = (position - low).astype(np.float32)
    high = np.minimum(low + 1, total - 1)
    wet = np.empty_like(padded)
    for channel in range(2):
        wet[:, channel] = padded[low, channel] * (1.0 - frac) + padded[high, channel] * frac
    if swap:
        wet = wet[:, ::-1]
    return (padded * (1.0 - mix) + wet * mix).astype(np.float32)


def _spectral_envelope(magnitude, freqs, points=256, smooth_div=8):
    lo = np.log(max(freqs[1] if freqs.size > 1 else 20.0, 20.0))
    hi = np.log(max(freqs[-1], 40.0))
    grid = np.exp(np.linspace(lo, hi, points))
    values = np.interp(grid, freqs, magnitude, left=magnitude[0], right=magnitude[-1])
    width = max(3, points // smooth_div)
    kernel = np.hanning(width)
    kernel /= kernel.sum()
    values = np.convolve(values, kernel, "same")
    return grid, np.maximum(values, 1e-9)


def _f0_estimate(x, sr):
    """Median fundamental frequency of the first channel, 0.0 if tonal enough."""
    mono = x.mean(axis=1).astype(np.float64)
    window = 2048
    hop = 1024
    if mono.size < window:
        mono = np.pad(mono, (0, window - mono.size))
    found = []
    low_lag = int(sr / 1000.0)
    high_lag = int(sr / 60.0)
    for start in range(0, mono.size - window + 1, hop):
        frame = mono[start:start + window] * np.hanning(window)
        frame -= frame.mean()
        if np.sqrt(np.mean(frame ** 2)) < 1e-4:
            continue
        size = 1 << (2 * window - 1).bit_length()
        spectrum = np.fft.rfft(frame, size)
        auto = np.fft.irfft(spectrum * np.conj(spectrum), size)[:window]
        auto /= (auto[0] + 1e-12)
        if high_lag >= auto.size:
            continue
        segment = auto[max(1, low_lag):high_lag]
        if segment.size == 0:
            continue
        peak = int(np.argmax(segment)) + max(1, low_lag)
        if auto[peak] < 0.3:
            continue
        offset = 0.0
        if 0 < peak < auto.size - 1:
            a, b, c = auto[peak - 1], auto[peak], auto[peak + 1]
            denom = a - 2.0 * b + c
            if abs(denom) > 1e-12:
                offset = 0.5 * (a - c) / denom
        found.append(sr / (peak + offset))
    if not found:
        return 0.0
    return float(np.median(found))


def _phase_vocoder_stretch(x, rate):
    """Time stretch without pitch change (phase vocoder, rate > 1 = longer)."""
    if rate <= 1e-3:
        return x.copy()
    frames_in = x.shape[0]
    if frames_in < 4096:
        return _fft_resample(x, int(round(frames_in * rate))) if abs(rate - 1.0) > 0.01 else x.copy()

    n_fft = 1024
    hop_a = 256
    hop_s = max(1, int(round(hop_a * rate)))
    window = np.hanning(n_fft).astype(np.float32)
    pad = n_fft * 2
    padded = np.pad(x, ((pad, pad + n_fft), (0, 0)))
    count = 1 + (padded.shape[0] - n_fft) // hop_a
    index = np.arange(n_fft)[None, :] + hop_a * np.arange(count)[:, None]
    frames = padded[index] * window[None, :, None]
    spectrum = np.fft.rfft(frames, axis=1)
    magnitude = np.abs(spectrum)
    phase = np.angle(spectrum)
    bins = n_fft // 2 + 1
    omega = 2.0 * np.pi * hop_a * np.arange(bins) / n_fft
    delta = np.diff(phase, axis=0, prepend=phase[:1]) - omega[None, :, None]
    delta = np.mod(delta + np.pi, 2.0 * np.pi) - np.pi
    true_freq = omega[None, :, None] + delta
    accumulated = np.cumsum(true_freq * (hop_s / float(hop_a)), axis=0)
    rebuilt = np.fft.irfft(magnitude * np.exp(1j * accumulated), n=n_fft, axis=1)
    rebuilt *= window[None, :, None]

    out_frames = hop_s * (count - 1) + n_fft + pad
    out = np.zeros((out_frames, 2), np.float32)
    norm = np.zeros(out_frames, np.float32)
    for i in range(count):
        start = i * hop_s
        out[start:start + n_fft] += rebuilt[i]
        norm[start:start + n_fft] += window * window
    norm[norm < 1e-6] = 1.0
    out /= norm[:, None]
    target = int(round(frames_in * rate))
    return _fit_length(out[pad:pad + target], target)


def _pitch_shift(x, sr, semitones):
    ratio = 2.0 ** (semitones / 12.0)
    if abs(ratio - 1.0) < 1e-3:
        return x.copy()
    stretched = _phase_vocoder_stretch(x, 1.0 / ratio)
    return _fit_length(_fft_resample(stretched, x.shape[0]), x.shape[0])


# ---------------------------------------------------------------------------
# effects
# ---------------------------------------------------------------------------

def _reverb(x, sr, rng):
    rt60 = float(rng.uniform(0.8, 2.4))
    wet = float(rng.uniform(0.28, 0.5))
    length = max(64, int(sr * rt60))
    decay = np.exp(-4.0 * np.arange(length) / float(length))
    noise = rng.standard_normal((length, 2)).astype(np.float32) * decay[:, None]
    ir = _freq_gain(noise, sr, lambda f: 1.0 / np.sqrt(1.0 + (f / 5000.0) ** 2))
    ir /= (np.abs(ir).sum(axis=0, keepdims=True) + 1e-9)
    total = x.shape[0] + length - 1
    dry = np.zeros((total, 2), np.float32)
    dry[: x.shape[0]] = x
    wet_signal = np.stack([_fft_convolve(x[:, c], ir[:, c]) for c in range(2)], axis=1)
    return ((1.0 - wet) * dry + wet * wet_signal).astype(np.float32)


def _pitch(x, sr, rng):
    return _pitch_shift(x, sr, float(rng.uniform(-7.0, 7.0)))


def _speed(x, sr, rng):
    factor = float(rng.uniform(0.7, 1.5))
    return _fft_resample(x, int(round(x.shape[0] / factor)))


def _delay(x, sr, rng):
    step = int(sr * float(rng.uniform(0.12, 0.4)))
    feedback = float(rng.uniform(0.2, 0.45))
    repeats = 3
    out = np.zeros((x.shape[0] + step * repeats, 2), np.float32)
    out[: x.shape[0]] += x
    tap = x.copy()
    for i in range(repeats):
        start = step * (i + 1)
        segment = tap[: out.shape[0] - start] * (feedback ** (i + 1))
        out[start:start + segment.shape[0]] += segment
    return out


def _echo(x, sr, rng):
    first = int(sr * float(rng.uniform(0.18, 0.45)))
    second = first + int(sr * float(rng.uniform(0.1, 0.35)))
    gain = float(rng.uniform(0.25, 0.55))
    out = np.zeros((x.shape[0] + second, 2), np.float32)
    out[: x.shape[0]] += x
    for start, amount in ((first, gain), (second, gain * 0.6)):
        segment = x[: out.shape[0] - start] * amount
        out[start:start + segment.shape[0]] += segment
    return out


def _distortion(x, sr, rng):
    drive = float(rng.uniform(2.0, 12.0))
    shaped = np.tanh(x * drive) / np.tanh(drive)
    return shaped.astype(np.float32)


def _eq(x, sr, rng):
    low_gain = 10.0 ** (float(rng.uniform(-6.0, 6.0)) / 20.0)
    mid_gain = 10.0 ** (float(rng.uniform(-6.0, 6.0)) / 20.0)
    high_gain = 10.0 ** (float(rng.uniform(-6.0, 6.0)) / 20.0)
    centre = float(rng.uniform(700.0, 1800.0))

    def response(freqs):
        safe = np.maximum(freqs, 1.0)
        low = 1.0 / (1.0 + (safe / 250.0) ** 2)
        high = 1.0 / (1.0 + (2500.0 / safe) ** 2)
        mid = np.clip(1.0 - low - high, 0.0, 1.0) * np.exp(
            -((np.log(safe / centre)) ** 2) / (2.0 * 0.45 ** 2)
        )
        return low * low_gain + mid * mid_gain + high * high_gain

    return _freq_gain(x, sr, response)


def _compression(x, sr, rng):
    ratio = float(rng.uniform(3.0, 8.0))
    threshold = 10.0 ** (float(rng.uniform(-28.0, -14.0)) / 20.0)
    env = _envelope(x, sr, release_ms=float(rng.uniform(80.0, 250.0)))
    gain = np.ones_like(env)
    over = env > threshold
    gain[over] = (threshold + (env[over] - threshold) / ratio) / env[over]
    return (x * gain[:, None]).astype(np.float32)


def _limiter(x, sr, rng):
    ceiling = 10.0 ** (-1.0 / 20.0)
    peak = float(np.abs(x).max())
    if peak <= ceiling:
        return x.copy()
    return (x * (ceiling / peak)).astype(np.float32)


def _filter(x, sr, rng):
    centre = float(rng.uniform(300.0, 6000.0))
    q = float(rng.uniform(1.0, 4.0))

    def response(freqs):
        safe = np.maximum(freqs, 1.0)
        ratio = safe / centre
        return ratio ** 2 / np.sqrt((1.0 - ratio ** 2) ** 2 + (ratio / q) ** 2 + 1e-12)

    return _freq_gain(x, sr, response)


def _low_pass(x, sr, rng):
    cutoff = float(rng.uniform(300.0, 4000.0))
    return _freq_gain(x, sr, lambda f: 1.0 / np.sqrt(1.0 + (np.maximum(f, 1.0) / cutoff) ** 4))


def _high_pass(x, sr, rng):
    cutoff = float(rng.uniform(120.0, 1500.0))
    return _freq_gain(x, sr, lambda f: 1.0 / np.sqrt(1.0 + (cutoff / np.maximum(f, 1.0)) ** 4))


def _chorus(x, sr, rng):
    return _mod_delay(
        x, sr,
        base_ms=float(rng.uniform(12.0, 25.0)),
        depth_ms=float(rng.uniform(4.0, 9.0)),
        rate_hz=float(rng.uniform(0.3, 1.2)),
        mix=float(rng.uniform(0.35, 0.55)),
        swap=True,
    )


def _flanger(x, sr, rng):
    return _mod_delay(
        x, sr,
        base_ms=float(rng.uniform(2.0, 5.0)),
        depth_ms=float(rng.uniform(1.5, 3.0)),
        rate_hz=float(rng.uniform(0.08, 0.5)),
        mix=float(rng.uniform(0.4, 0.6)),
    )


def _phaser(x, sr, rng):
    notch = float(rng.uniform(400.0, 2500.0))
    depth = float(rng.uniform(0.4, 0.8))
    stages = int(rng.integers(4, 9))

    def response(freqs):
        safe = np.maximum(freqs, 1.0)
        comb = np.ones_like(safe)
        for stage in range(stages):
            centre = notch * (1.4 ** stage)
            comb *= 1.0 - depth * np.exp(-((np.log(safe / centre)) ** 2) / (2.0 * 0.35 ** 2))
        return comb

    return _freq_gain(x, sr, response)


def _tremolo(x, sr, rng):
    rate = float(rng.uniform(3.0, 9.0))
    depth = float(rng.uniform(0.4, 0.85))
    time = np.arange(x.shape[0]) / float(sr)
    lfo = 1.0 - depth * 0.5 * (1.0 - np.cos(2.0 * np.pi * rate * time))
    return (x * lfo[:, None]).astype(np.float32)


def _vibrato(x, sr, rng):
    return _mod_delay(
        x, sr,
        base_ms=float(rng.uniform(4.0, 8.0)),
        depth_ms=float(rng.uniform(2.0, 4.0)),
        rate_hz=float(rng.uniform(3.0, 7.0)),
        mix=1.0,
    )


def _auto_tune(x, sr, rng):
    f0 = _f0_estimate(x, sr)
    if f0 <= 0.0:
        return x.copy()
    midi = 69.0 + 12.0 * np.log2(f0 / 440.0)
    shift = round(midi) - midi
    return _pitch_shift(x, sr, float(shift))


def _bitcrusher(x, sr, rng):
    bits = int(rng.integers(4, 9))
    hold = int(rng.integers(1, 5))
    step = 2.0 / float(2 ** bits)
    out = np.round(x / step) * step
    if hold > 1:
        out = np.repeat(out[::hold], hold, axis=0)[: x.shape[0]]
    return out.astype(np.float32)


def _saturation(x, sr, rng):
    drive = float(rng.uniform(1.2, 3.5))
    return (np.tanh(x * drive) / np.tanh(drive)).astype(np.float32)


def _noise_gate(x, sr, rng):
    threshold = 10.0 ** (float(rng.uniform(-48.0, -30.0)) / 20.0)
    env = _envelope(x, sr, release_ms=float(rng.uniform(20.0, 60.0)))
    gain = np.clip((env - threshold) / max(threshold, 1e-6), 0.0, 1.0)
    return (x * gain[:, None]).astype(np.float32)


def _de_esser(x, sr, rng):
    split = float(rng.uniform(3500.0, 6000.0))
    low = _freq_gain(x, sr, lambda f: 1.0 / np.sqrt(1.0 + (np.maximum(f, 1.0) / split) ** 4))
    high = x - low
    env = _envelope(high, sr, release_ms=40.0)
    threshold = 10.0 ** (float(rng.uniform(-30.0, -20.0)) / 20.0)
    reduction = np.clip(env / max(threshold, 1e-6), 1.0, float(rng.uniform(2.0, 4.0)))
    return (low + high / reduction[:, None]).astype(np.float32)


def _stereo_widening(x, sr, rng):
    width = float(rng.uniform(1.3, 2.0))
    mid = x.mean(axis=1, keepdims=True)
    side = (x[:, :1] - x[:, 1:]) * 0.5
    side = side * width
    return np.hstack([mid + side, mid - side]).astype(np.float32)


def _panning(x, sr, rng):
    pan = float(rng.uniform(-1.0, 1.0))
    angle = (pan + 1.0) * np.pi / 4.0
    left = np.sqrt(2.0) * np.cos(angle)
    right = np.sqrt(2.0) * np.sin(angle)
    out = x.copy()
    out[:, 0] *= left
    out[:, 1] *= right
    return out


def _duck(x, sr, rng, rate, depth_db):
    time = np.arange(x.shape[0]) / float(sr)
    phase = np.mod(time * rate, 1.0)
    pulse = np.exp(-phase * 6.0)
    gain = 10.0 ** (-(depth_db * (1.0 - pulse)) / 20.0)
    return (x * gain[:, None]).astype(np.float32)


def _sidechain(x, sr, rng):
    return _duck(x, sr, rng, float(rng.uniform(1.6, 2.4)), float(rng.uniform(6.0, 12.0)))


def _ducking(x, sr, rng):
    return _duck(x, sr, rng, float(rng.uniform(0.8, 3.0)), float(rng.uniform(3.0, 7.0)))


def _reverse(x, sr, rng):
    return x[::-1].copy()


def _granular(x, sr, rng):
    stretch = float(rng.uniform(1.2, 1.8))
    frames = x.shape[0]
    out_frames = max(frames, int(frames * stretch))
    grain = max(256, int(0.07 * sr))
    hop = max(1, grain // 2)
    window = np.hanning(grain).astype(np.float32)
    out = np.zeros((out_frames + grain, 2), np.float32)
    norm = np.zeros(out_frames + grain, np.float32)
    position = 0
    source_limit = max(1, frames - grain)
    while position < out_frames:
        source = int(rng.integers(0, source_limit))
        segment = x[source:source + grain]
        if segment.shape[0] < grain:
            segment = np.pad(segment, ((0, grain - segment.shape[0]), (0, 0)))
        out[position:position + grain] += segment * window[:, None]
        norm[position:position + grain] += window
        position += hop
    norm[norm < 1e-6] = 1.0
    return (out / norm[:, None])[:out_frames].astype(np.float32)


def _ring_modulation(x, sr, rng):
    carrier_hz = float(rng.uniform(80.0, 1200.0))
    time = np.arange(x.shape[0]) / float(sr)
    carrier = np.sin(2.0 * np.pi * carrier_hz * time)
    return (x * carrier[:, None] * 0.9).astype(np.float32)


def _formant_shifting(x, sr, rng):
    factor = float(rng.uniform(0.75, 1.3))
    frames = x.shape[0]
    if frames < 64:
        return x.copy()
    spectrum = np.fft.rfft(x, axis=0)
    freqs = np.fft.rfftfreq(frames, 1.0 / sr)
    magnitude = np.abs(spectrum).mean(axis=1)
    grid, envelope = _spectral_envelope(magnitude, freqs)
    shifted = np.interp(grid / factor, grid, envelope)
    ratio = np.clip(shifted / envelope, 0.05, 20.0)
    per_bin = np.interp(freqs, grid, ratio)
    return np.fft.irfft(spectrum * per_bin[:, None], n=frames, axis=0).astype(np.float32)


def _time_stretch(x, sr, rng):
    rate = float(rng.uniform(1.2, 1.9)) if rng.random() < 0.7 else float(rng.uniform(0.6, 0.9))
    return _phase_vocoder_stretch(x, rate)


def _pitch_shift_effect(x, sr, rng):
    semitones = float(rng.choice([-12, -7, -5, -3, 3, 5, 7, 12]))
    return _pitch_shift(x, sr, semitones)


_EFFECTS = {
    "reverb": _reverb,
    "pitch": _pitch,
    "speed": _speed,
    "delay": _delay,
    "echo": _echo,
    "distortion": _distortion,
    "eq": _eq,
    "compression": _compression,
    "limiter": _limiter,
    "filter": _filter,
    "low-pass": _low_pass,
    "high-pass": _high_pass,
    "chorus": _chorus,
    "flanger": _flanger,
    "phaser": _phaser,
    "tremolo": _tremolo,
    "vibrato": _vibrato,
    "auto-tune": _auto_tune,
    "bitcrusher": _bitcrusher,
    "saturation": _saturation,
    "noise-gate": _noise_gate,
    "de-esser": _de_esser,
    "stereo-widening": _stereo_widening,
    "panning": _panning,
    "sidechain": _sidechain,
    "ducking": _ducking,
    "reverse": _reverse,
    "granular": _granular,
    "ring-modulation": _ring_modulation,
    "formant-shifting": _formant_shifting,
    "time-stretch": _time_stretch,
    "pitch-shift": _pitch_shift_effect,
}


def apply_effect(audio, sr, name, rng):
    """Apply one effect and return the resulting array."""
    effect = _EFFECTS.get(name)
    if effect is None:
        raise ValueError("unknown effect: %s" % name)
    out = effect(audio.astype(np.float32, copy=False), sr, rng)
    out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
    return np.ascontiguousarray(out, dtype=np.float32)


def apply_chain(audio, sr, names, rng):
    """Apply effect names in order; the returned length is the real duration."""
    out = np.ascontiguousarray(audio, dtype=np.float32)
    for name in names:
        if not name:
            continue
        out = apply_effect(out, sr, name, rng)
    return out


def parse_effect_list(text):
    """'reverb, delay' -> (canonical names, unknown names)."""
    names = []
    unknown = []
    for chunk in str(text or "").replace(";", ",").replace("\n", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        name = normalise_name(chunk)
        if name is None:
            unknown.append(chunk)
            continue
        if name and name not in names:
            names.append(name)
    return names, unknown


def random_chain(rng, pool=None, none_probability=0.45):
    """Pick the effects applied to one regular event.

    pool is the list of effects the user allowed (None means all of them);
    an empty pool means the event stays dry.  Roughly 45% of the events stay
    dry, the others get one or two effects from that pool only.
    """
    available = [str(name) for name in (EFFECT_NAMES if pool is None else pool) if name]
    if not available:
        return []
    if float(rng.random()) < none_probability:
        return []
    count = min(1 if float(rng.random()) < 0.7 else 2, len(available))
    return [str(name) for name in rng.choice(available, size=count, replace=False)]


def finalise(audio, peak_target=0.95):
    """Keep events from clipping on their own (the mix sums nothing on top)."""
    if audio.size == 0:
        return audio
    peak = float(np.abs(audio).max())
    if peak <= peak_target:
        return audio
    return (audio * (peak_target / peak)).astype(np.float32)
