# -*- coding: utf-8 -*-
"""火山引擎「豆包流式语音识别大模型 / Seed ASR」一句话识别客户端。

用途：给 AlwaysRec 增加一个和豆包输入法同源、但走**公开合规接口**的转写引擎。

协议依据（火山引擎官方文档 6561/1354869）：
  - WebSocket: wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream
  - 鉴权头: X-Api-Key / X-Api-Resource-Id / X-Api-Request-Id / X-Api-Sequence
  - 二进制帧: 4 字节 header + [可选 4 字节 sequence] + 4 字节 payload 长度(大端) + payload
  - 音频: pcm/wav/ogg/mp3，内部 pcm_s16le，16000Hz、16bit、单声道；100~200ms 分包
  - 流式输入模式(nostream)在最后一包(负包)后给出高准确率结果

凭据从 --key / 环境变量 VOLC_ASR_API_KEY / config.json::asr.doubao.api_key 读取，
源码里不含任何密钥。

CLI:
    python doubao_asr.py <片段.wav|.aac> [--key=XXX] [--probe]
    python doubao_asr.py --probe        # 只测握手，不发送音频
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import struct
import sys
import time
import uuid
from pathlib import Path

WS_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
DEFAULT_RESOURCE_ID = "volc.seedasr.sauc.duration"  # 豆包流式语音识别模型 2.0（小时版）

# header bit 布局
V1_HEADER_4B = 0x11          # protocol version=1, header size=1 (=> 4 bytes)
FULL_CLIENT_REQUEST = 0b0001
AUDIO_ONLY_REQUEST = 0b0010
FULL_SERVER_RESPONSE = 0b1001
SERVER_ERROR = 0b1111
FLAG_SEQ_POSITIVE = 0b0001
FLAG_LAST_PACKET = 0b0010    # 最后一包（负包）
SER_JSON = 0b0001
SER_NONE = 0b0000
COMP_GZIP = 0b0001
COMP_NONE = 0b0000

BYTES_PER_SEC = 32_000       # 16000Hz * 16bit * 1ch


class DoubaoError(RuntimeError):
    """调用失败，note 会原样透传到 AlwaysRec 的引擎失败降权逻辑。"""


# --------------------------------------------------------------------------- 帧
def _pack(msg_type: int, flags: int, serialization: int, compression: int,
          payload: bytes, sequence: int | None = None) -> bytes:
    header = bytes([V1_HEADER_4B, (msg_type << 4) | flags,
                    (serialization << 4) | compression, 0x00])
    if flags & FLAG_SEQ_POSITIVE:
        header += struct.pack(">i", sequence or 0)
    body = gzip.compress(payload) if compression == COMP_GZIP else payload
    return header + struct.pack(">I", len(body)) + body


def _unpack(frame: bytes) -> tuple[int, int, bytes, int | None]:
    """返回 (msg_type, flags, payload_bytes, error_code)。"""
    if len(frame) < 8:
        raise DoubaoError("响应帧过短")
    b1, b2 = frame[1], frame[2]
    msg_type, flags = b1 >> 4, b1 & 0x0F
    serialization, compression = b2 >> 4, b2 & 0x0F
    pos = 4
    if flags & FLAG_SEQ_POSITIVE:
        pos += 4  # sequence，客户端不依赖
    code = None
    if msg_type == SERVER_ERROR:
        if len(frame) < pos + 8:
            raise DoubaoError("错误帧不完整")
        code = struct.unpack(">I", frame[pos:pos + 4])[0]
        pos += 4
    size = struct.unpack(">I", frame[pos:pos + 4])[0]
    pos += 4
    body = frame[pos:pos + size]
    if compression == COMP_GZIP:
        body = gzip.decompress(body)
    _ = serialization
    return msg_type, flags, body, code


# --------------------------------------------------------------------------- 音频
def decode_to_pcm(path: str) -> bytes:
    """把 wav / aac / mp3 等统一解成 16k 单声道 s16le PCM。"""
    try:
        import av
        from av.audio.resampler import AudioResampler
    except ImportError as exc:
        raise DoubaoError("缺少 PyAV，请先 pip install av") from exc

    resampler = AudioResampler(format="s16", layout="mono", rate=16000)
    buf = bytearray()
    container = av.open(path)
    try:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                buf.extend(out.to_ndarray().tobytes())
    finally:
        container.close()
    return bytes(buf)


# --------------------------------------------------------------------------- 识别
def recognize_pcm(pcm: bytes, api_key: str, resource_id: str = DEFAULT_RESOURCE_ID,
                  timeout: int = 60, chunk_ms: int = 200,
                  url: str = WS_URL) -> str:
    """把整段 PCM 走一次 nostream 会话，返回最终识别文本。"""
    try:
        import websocket  # websocket-client
    except ImportError as exc:
        raise DoubaoError("缺少 websocket-client，请先 pip install websocket-client") from exc

    if not api_key or api_key == "REPLACE_ME":
        raise DoubaoError("未配置火山 X-Api-Key（控制台 → 语音技术 → API Key 管理）")
    if not pcm:
        return ""

    headers = {
        "X-Api-Key": api_key,
        "X-Api-Resource-Id": resource_id,
        "X-Api-Request-Id": str(uuid.uuid4()),
        "X-Api-Sequence": "-1",
        "X-Api-Connect-Id": str(uuid.uuid4()),
    }
    request = {
        "user": {"uid": "alwaysrec"},
        "audio": {
            "format": "pcm",
            "codec": "raw",
            "rate": 16000,
            "bits": 16,
            "channel": 1,
        },
        "request": {
            "model_name": "bigmodel",
            "enable_punc": True,
            "enable_itn": True,
            "enable_ddc": False,
            "show_utterances": True,
        },
    }

    try:
        ws = websocket.create_connection(url, header=headers, timeout=timeout,
                                         suppress_origin=True)
    except websocket.WebSocketBadStatusException as exc:
        raise DoubaoError(
            f"握手被拒 HTTP {exc.status_code}：检查 X-Api-Key / X-Api-Resource-Id 是否有效、"
            f"该模型是否已开通（{exc.args[0] if exc.args else ''}）"
        ) from exc
    except Exception as exc:
        raise DoubaoError(f"WebSocket 连接失败：{type(exc).__name__} {exc}") from exc

    final_text = ""
    deadline = time.time() + timeout
    try:
        ws.settimeout(timeout)
        # 1) full client request（服务端会回一帧 ack，读掉避免与音频包响应错位）
        ws.send_binary(_pack(FULL_CLIENT_REQUEST, 0b0000, SER_JSON, COMP_GZIP,
                             json.dumps(request, ensure_ascii=False).encode("utf-8")))
        _recv_one(ws, allow_timeout=True)

        # 2) 200ms 一片，逐片发送并逐片收响应，避免服务端缓冲堆积
        step = max(1, chunk_ms) * BYTES_PER_SEC // 1000
        chunks = [pcm[i:i + step] for i in range(0, len(pcm), step)] or [b""]
        for idx, chunk in enumerate(chunks):
            last = idx == len(chunks) - 1
            flags = FLAG_LAST_PACKET if last else 0b0000
            ws.send_binary(_pack(AUDIO_ONLY_REQUEST, flags, SER_NONE, COMP_GZIP, chunk))
            text, is_final = _recv_one(ws, allow_timeout=True)
            if text:
                final_text = text
            if is_final:
                break

        # 3) 服务端没打 final 标记时，再有限等几帧；每帧最多 10 秒，避免挂死
        if not final_text:
            for _ in range(3):
                ws.settimeout(min(10, max(1, int(deadline - time.time()))))
                try:
                    text, is_final = _recv_one(ws, allow_timeout=False)
                except DoubaoError:
                    break
                if text:
                    final_text = text
                if is_final:
                    break
    finally:
        try:
            ws.close()
        except Exception:
            pass
    return final_text.strip()


def _recv_one(ws, allow_timeout: bool = True) -> tuple[str, bool]:
    """读一帧响应，返回 (文本, 是否最终包)。"""
    try:
        raw = ws.recv()
    except Exception as exc:
        if allow_timeout and ("timed out" in str(exc).lower() or "timeout" in type(exc).__name__.lower()):
            return "", False
        raise DoubaoError(f"接收响应失败：{type(exc).__name__} {exc}") from exc
    if not isinstance(raw, (bytes, bytearray)):
        return "", False
    msg_type, flags, body, code = _unpack(bytes(raw))
    if msg_type == SERVER_ERROR:
        raise DoubaoError(f"服务端错误 code={code} {body.decode('utf-8', 'replace')[:200]}")
    try:
        j = json.loads(body.decode("utf-8"))
    except Exception:
        return "", False
    result = j.get("result") or {}
    text = result.get("text") or ""
    # nostream 的最终包：flags 带 0b0010/0b0011，或分句里出现 definite
    is_final = bool(flags & FLAG_LAST_PACKET) or any(
        u.get("definite") for u in (result.get("utterances") or [])
    )
    return text, is_final


def recognize_file(path: str, api_key: str, resource_id: str = DEFAULT_RESOURCE_ID,
                   timeout: int = 60) -> tuple[str, float]:
    """返回 (文本, 音频秒数)，供 backend/asr.py 的 Transcriber 接口包装。"""
    pcm = decode_to_pcm(path)
    return recognize_pcm(pcm, api_key, resource_id, timeout), len(pcm) / BYTES_PER_SEC


# --------------------------------------------------------------------------- CLI
def _load_key(explicit: str) -> str:
    if explicit:
        return explicit
    env = os.environ.get("VOLC_ASR_API_KEY", "")
    if env:
        return env
    cfg = Path(__file__).with_name("config.json")
    if cfg.exists():
        try:
            j = json.loads(cfg.read_text(encoding="utf-8"))
            return (j.get("asr", {}).get("doubao", {}).get("api_key") or "").strip()
        except Exception:
            pass
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="豆包大模型 ASR（火山引擎官方接口）自检")
    ap.add_argument("audio", nargs="?", help="待识别的 .wav/.aac 片段")
    ap.add_argument("--key", default="", help="X-Api-Key（也可环境变量 VOLC_ASR_API_KEY）")
    ap.add_argument("--resource-id", default=DEFAULT_RESOURCE_ID)
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--probe", action="store_true", help="只发握手，不上传音频")
    args = ap.parse_args(argv)

    key = _load_key(args.key)
    if args.probe:
        try:
            import websocket
            headers = {
                "X-Api-Key": key or "invalid",
                "X-Api-Resource-Id": args.resource_id,
                "X-Api-Request-Id": str(uuid.uuid4()),
                "X-Api-Sequence": "-1",
            }
            ws = websocket.create_connection(WS_URL, header=headers, timeout=10,
                                             suppress_origin=True)
            print("握手成功 101，接口可达；凭据有效则可正常转写")
            ws.close()
            return 0
        except Exception as e:
            print(f"握手结果：{type(e).__name__} {str(e)[:200]}")
            print("（无 Key 时预期被拒，说明鉴权生效；填入有效 X-Api-Key 后应为 101）")
            return 1

    if not args.audio:
        ap.print_help()
        return 2
    if not key:
        print("缺少 X-Api-Key：--key / VOLC_ASR_API_KEY / config.json::asr.doubao.api_key")
        print("申请入口：火山引擎控制台 → 语音技术 → API Key 管理（新建控制台只需 X-Api-Key）")
        return 2
    try:
        text, dur = recognize_file(args.audio, key, args.resource_id, args.timeout)
        print(f"音频 {dur:.2f}s")
        print(f"识别：{text or '（无人说话 / 空结果）'}")
        return 0
    except DoubaoError as e:
        print(f"调用失败：{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
