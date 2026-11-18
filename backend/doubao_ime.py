# -*- coding: utf-8 -*-
"""豆包输入法 ASR（逆向链路）本地封装。

在 Windows 上无需 opus.dll：用 PyAV 的 libopus 编码、PyAV 解码任意音频。
接口与 asr.py 的 Transcriber 对齐：transcribe(path) -> list[Segment]。

用法：
    python backend/doubao_ime.py <audio.aac> [--json]

注意：非官方接口，仅供研究/自用；协议随版本可能失效。
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from dataclasses import dataclass
from pathlib import Path

import av
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "vendor"))

SR = 16000
CRED = HERE / ".doubao_creds.json"
MAX_CHUNK_SEC = 12.0


# ---------------------------------------------------------------- opus shim
def _install_shims():
    if "opuslib" not in sys.modules:
        m = types.ModuleType("opuslib")
        m.APPLICATION_AUDIO = 2049
        m.APPLICATION_VOIP = 2048

        class _Encoder:
            def __init__(self, sample_rate, channels, application=2049, **kw):
                self.sr, self.ch = int(sample_rate), int(channels)
                self.ctx = av.CodecContext.create("libopus", "w")
                self.ctx.sample_rate = self.sr
                self.ctx.layout = "mono" if self.ch == 1 else "stereo"
                self.ctx.format = "s16"
                self.ctx.bit_rate = 32000
                self._last = b"\x00\x00\x00"

            def encode(self, pcm: bytes, samples_per_frame: int) -> bytes:
                arr = np.frombuffer(pcm, dtype="<i2")
                layout = "mono" if self.ch == 1 else "stereo"
                frame = av.AudioFrame.from_ndarray(arr.reshape(1, -1), format="s16", layout=layout)
                frame.sample_rate = self.sr
                try:
                    pkts = self.ctx.encode(frame)
                except Exception:
                    return self._last
                if pkts:
                    self._last = bytes(pkts[0])
                return self._last

        m.Encoder = _Encoder
        sys.modules["opuslib"] = m

    import websockets

    if not hasattr(websockets, "ClientConnection"):
        from websockets.asyncio.client import ClientConnection, connect as _connect
        websockets.ClientConnection = ClientConnection
        websockets.connect = _connect

    import miniaudio

    class _Decoded:
        def __init__(self, samples):
            self.samples = samples

    def _decode_file(path, output_format=None, nchannels=1, sample_rate=SR, **kw):
        with av.open(str(path)) as c:
            rs = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=sample_rate)
            chunks = []
            for fr in c.decode(audio=0):
                out = rs.resample(fr)
                for f in (out if isinstance(out, list) else [out]):
                    chunks.append(np.frombuffer(bytes(f.to_ndarray()), dtype="<i2"))
            tail = rs.resample(None)
            if tail:
                for f in (tail if isinstance(tail, list) else [tail]):
                    chunks.append(np.frombuffer(bytes(f.to_ndarray()), dtype="<i2"))
        return _Decoded(np.concatenate(chunks) if chunks else np.zeros(0, dtype="<i2"))

    miniaudio.decode_file = _decode_file


_install_shims()

from doubaoime_asr import ASRConfig, ResponseType, transcribe_stream  # noqa: E402


@dataclass
class Segment:
    start: float
    end: float
    text: str


def decode_pcm(path: str) -> np.ndarray:
    with av.open(str(path)) as c:
        rs = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=SR)
        chunks = []
        for fr in c.decode(audio=0):
            out = rs.resample(fr)
            for f in (out if isinstance(out, list) else [out]):
                chunks.append(np.frombuffer(bytes(f.to_ndarray()), dtype="<i2"))
        tail = rs.resample(None)
        if tail:
            for f in (tail if isinstance(tail, list) else [tail]):
                chunks.append(np.frombuffer(bytes(f.to_ndarray()), dtype="<i2"))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.ascontiguousarray(np.concatenate(chunks).astype(np.float32) / 32768.0)


def split_on_silence(x: np.ndarray, max_sec: float = MAX_CHUNK_SEC) -> list[np.ndarray]:
    """Hard-split at the quietest 20 ms frame near each boundary."""
    n, win = len(x), int(0.02 * SR)
    if n <= int(max_sec * SR):
        return [x]
    out, pos = [], 0
    while pos < n:
        end = min(pos + int(max_sec * SR), n)
        if end < n:
            lo, hi = max(pos + int((max_sec - 1.0) * SR), pos + win), min(end + int(0.5 * SR), n)
            best, best_e = end, None
            for p in range(lo, hi, win):
                e = float(np.mean(np.abs(x[p:p + win])))
                if best_e is None or e < best_e:
                    best_e, best = e, p
            end = best
        out.append(x[pos:end])
        pos = end
    return [s for s in out if len(s) >= int(0.3 * SR)]


class DoubaoImeASR:
    """与 asr.py 的 Transcriber 接口一致。"""

    name = "doubao_ime"

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or {}
        self.max_chunk = float(self.cfg.get("max_chunk_sec", MAX_CHUNK_SEC))
        self.interval = float(self.cfg.get("interval_sec", 0.8))
        self.retries = int(self.cfg.get("retries", 4))
        self.dropped: list[tuple[str, str]] = []
        self._acfg = ASRConfig(credential_path=str(CRED))
        self._acfg.ensure_credentials()

    # ---- one chunk
    def _one(self, samples: np.ndarray) -> str:
        tmp = HERE / ".doubao_chunk.wav"
        import soundfile as sf
        sf.write(str(tmp), samples, SR, subtype="PCM_16")
        for i in range(self.retries):
            try:
                return asyncio.run(self._stream(str(tmp)))
            except Exception as e:
                msg = str(e)
                if ("quota" in msg.lower() or "concurrency" in msg.lower()) and i < self.retries - 1:
                    time.sleep(2.5 * (i + 1))
                    continue
                self.dropped.append(("chunk", msg[:80]))
                return ""
        return ""

    async def _stream(self, path: str) -> str:
        parts = []
        async for r in transcribe_stream(path, config=self._acfg, realtime=False):
            if r.type == ResponseType.FINAL_RESULT and r.text.strip():
                parts.append(r.text.strip())
        return "".join(parts)

    def transcribe(self, path: str) -> list[Segment]:
        x = decode_pcm(path)
        dur = len(x) / SR
        if dur <= 0:
            return []
        chunks = split_on_silence(x, self.max_chunk)
        texts = []
        for c in chunks:
            t = self._one(c)
            if t:
                texts.append(t)
            time.sleep(self.interval)
        text = "".join(texts).strip()
        if not text:
            return []
        return [Segment(0.0, dur, text)]


def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    t0 = time.time()
    tr = DoubaoImeASR()
    segs = tr.transcribe(a.audio)
    text = "".join(s.text for s in segs)
    if a.json:
        print(json.dumps({"text": text, "seconds": round(time.time() - t0, 2),
                          "segments": [s.__dict__ for s in segs], "dropped": tr.dropped},
                         ensure_ascii=False))
    else:
        print(text)
        print(f"[{time.time()-t0:.1f}s]")


if __name__ == "__main__":
    _main()
