"""Audio codec transcoding and resampling utilities for telecom carriers.

Converts carrier audio (e.g. Exotel G.711 mu-law, 8kHz PCM) into
canonical Voice Engine format (PCM16, 16kHz mono, 20ms frames), and
transcodes outbound synthesized Voice Engine audio back to carrier format.
"""

import math
import struct
from typing import Final

# Precomputed ITU-T G.711 mu-law decompression table (8-bit mu-law -> 16-bit linear PCM)
_MULAW_DECODE_TABLE: Final[list[int]] = []
for i in range(256):
    raw = ~i & 0xFF
    sign = raw & 0x80
    exponent = (raw >> 4) & 0x07
    mantissa = raw & 0x0F
    sample = ((mantissa << 3) + 0x84) << exponent
    sample -= 0x84
    _MULAW_DECODE_TABLE.append(-sample if sign else sample)

# Precomputed 16-bit linear PCM -> 8-bit mu-law compression table
_LINEAR_TO_MULAW_MAP: Final[list[int]] = []
_BIAS = 0x84
_CLIP = 32635

for i in range(65536):
    val = i - 32768
    sign = 0x80 if val < 0 else 0
    if val < 0:
        val = -val
    val = min(val, _CLIP)
    val += _BIAS
    exponent = 7
    for exp, mask in enumerate((0x4000, 0x2000, 0x1000, 0x0800, 0x0400, 0x0200, 0x0100)):
        if val >= mask:
            exponent = 7 - exp
            break
    else:
        exponent = 0
    mantissa = (val >> (exponent + 3)) & 0x0F
    mulaw_byte = ~(sign | (exponent << 4) | mantissa) & 0xFF
    _LINEAR_TO_MULAW_MAP.append(mulaw_byte)


def mulaw_to_pcm16(mulaw_bytes: bytes) -> bytes:
    """Decode G.711 mu-law 8-bit byte string into signed 16-bit linear PCM."""
    if not mulaw_bytes:
        return b""
    samples = [_MULAW_DECODE_TABLE[b] for b in mulaw_bytes]
    return struct.pack(f"<{len(samples)}h", *samples)


def pcm16_to_mulaw(pcm16_bytes: bytes) -> bytes:
    """Encode signed 16-bit linear PCM into G.711 mu-law 8-bit bytes."""
    if not pcm16_bytes:
        return b""
    num_samples = len(pcm16_bytes) // 2
    if num_samples == 0:
        return b""
    samples = struct.unpack(f"<{num_samples}h", pcm16_bytes[: num_samples * 2])
    return bytes(_LINEAR_TO_MULAW_MAP[s + 32768] for s in samples)


def resample_8k_to_16k(pcm16_8k: bytes) -> bytes:
    """Upsample 8kHz 16-bit mono PCM to 16kHz 16-bit mono PCM via linear interpolation."""
    if len(pcm16_8k) < 2:
        return b""
    num_samples = len(pcm16_8k) // 2
    samples = struct.unpack(f"<{num_samples}h", pcm16_8k[: num_samples * 2])
    out_samples: list[int] = []
    for i in range(num_samples - 1):
        s0 = samples[i]
        s1 = samples[i + 1]
        mid = (s0 + s1) // 2
        out_samples.extend((s0, mid))
    if num_samples > 0:
        last = samples[-1]
        out_samples.extend((last, last))
    return struct.pack(f"<{len(out_samples)}h", *out_samples)


def _design_lowpass(num_taps: int = 31, cutoff_hz: float = 3600.0, rate_hz: float = 16000.0) -> tuple:
    """Windowed-sinc (Blackman) low-pass taps, normalised to unity DC gain."""
    fc = cutoff_hz / rate_hz
    mid = (num_taps - 1) / 2.0
    taps = []
    for n in range(num_taps):
        x = n - mid
        h = 2 * fc if x == 0 else math.sin(2 * math.pi * fc * x) / (math.pi * x)
        w = 0.42 - 0.5 * math.cos(2 * math.pi * n / (num_taps - 1)) + 0.08 * math.cos(4 * math.pi * n / (num_taps - 1))
        taps.append(h * w)
    total = sum(taps)
    return tuple(t / total for t in taps)


_LOWPASS_16K_TAPS = _design_lowpass()


class Downsampler16kTo8k:
    """Anti-aliased 16 kHz -> 8 kHz PCM16 converter that keeps filter state across frames.

    Plain 2:1 decimation folds everything between 4 and 8 kHz back into the
    phone band, which makes TTS voices (especially full-band ElevenLabs audio)
    sound harsh and lispy on calls. This low-passes at ~3.6 kHz first.
    """

    def __init__(self, taps: tuple = _LOWPASS_16K_TAPS) -> None:
        self.taps = taps
        self.history: list[int] = [0] * (len(taps) - 1)
        self.phase = 0  # index (into history+new) of the next sample to output

    def process(self, pcm16_16k: bytes) -> bytes:
        n = len(pcm16_16k) // 2
        if n == 0:
            return b""
        new = struct.unpack(f"<{n}h", pcm16_16k[: n * 2])
        buf = self.history + list(new)
        taps = self.taps
        k = len(taps)
        out: list[int] = []
        # output sample j is centred on buf[j + k - 1] (causal FIR), every 2nd input sample
        j = self.phase
        last = len(buf) - k
        while j <= last:
            acc = 0.0
            seg = buf[j : j + k]
            for t, v in zip(taps, seg):
                acc += t * v
            v = int(round(acc))
            out.append(32767 if v > 32767 else (-32768 if v < -32768 else v))
            j += 2
        consumed = len(buf) - (k - 1)
        self.phase = j - consumed
        self.history = buf[consumed:]
        return struct.pack(f"<{len(out)}h", *out)


def resample_16k_to_8k(pcm16_16k: bytes, downsampler: "Downsampler16kTo8k | None" = None) -> bytes:
    """Downsample 16kHz 16-bit mono PCM to 8kHz with an anti-aliasing low-pass.

    Pass a per-call ``Downsampler16kTo8k`` so the filter runs smoothly across frames;
    without one, a fresh filter is used for this chunk only.
    """
    if len(pcm16_16k) < 4:
        return b""
    return (downsampler or Downsampler16kTo8k()).process(pcm16_16k)


def transcode_carrier_to_voice_engine(
    raw_audio: bytes,
    encoding: str = "audio/x-l16",
    source_rate: int = 8000,
    target_rate: int = 16000,
) -> bytes:
    """Transcode carrier inbound audio into canonical Voice Engine PCM16 (16kHz).

    Handles both raw 8kHz linear PCM16 (audio/x-l16, slin, 320 bytes per 20ms)
    and G.711 mu-law (160 bytes per 20ms).
    """
    enc_lower = encoding.lower()
    is_explicit_pcm = (
        "l16" in enc_lower
        or "pcm" in enc_lower
        or "slin" in enc_lower
        or "raw" in enc_lower
    )
    is_mulaw = "mulaw" in enc_lower or "ulaw" in enc_lower or "pcmu" in enc_lower

    if is_explicit_pcm:
        pcm = raw_audio
    elif is_mulaw:
        # 320 bytes @ 8kHz is 160 samples of 16-bit PCM (20ms). If length is 320 bytes,
        # it is raw PCM16 from carrier rather than 8-bit mu-law (which would be 160 bytes).
        if len(raw_audio) == 320 and source_rate == 8000:
            pcm = raw_audio
        else:
            pcm = mulaw_to_pcm16(raw_audio)
    else:
        pcm = raw_audio

    if source_rate == 8000 and target_rate == 16000:
        return resample_8k_to_16k(pcm)
    return pcm


def transcode_voice_engine_to_carrier(
    pcm16_16k: bytes,
    target_encoding: str = "audio/x-l16",
    target_rate: int = 8000,
    downsampler: "Downsampler16kTo8k | None" = None,
) -> bytes:
    """Transcode Voice Engine PCM16 (16kHz) audio into target carrier format.

    For Exotel AgentStream Voicebot (audio/x-l16), downsamples 16kHz PCM16 to 8kHz PCM16
    and returns raw signed 16-bit little-endian PCM without mu-law compression.
    """
    enc_lower = target_encoding.lower()
    if target_rate == 8000:
        pcm = resample_16k_to_8k(pcm16_16k, downsampler)
    else:
        pcm = pcm16_16k

    if "mulaw" in enc_lower or "ulaw" in enc_lower or "pcmu" in enc_lower:
        return pcm16_to_mulaw(pcm)
    return pcm
