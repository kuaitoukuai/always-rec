# -*- coding: utf-8 -*-
"""豆包网页版 ASR 探针：用 App 完全相同的参数/凭据直连 samantha，验证通道是否可用。

用法（在 backend 目录）：
    python probe_doubao_web.py [audio.wav]

返回码含义：
    710022002 / message "block" → 服务端风控拦截，与音频、与客户端实现无关；
    正常情况会连续回 result 事件并给出 Text。
凭据从 ../local.properties 的 doubao.cookie / doubao.device_id / doubao.web_id 读取，不落盘。
"""
import asyncio, json, sys, time, uuid, urllib.parse, wave
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
LP = HERE.parent / "local.properties"
CFG = {}
for line in LP.read_text(encoding="utf-8", errors="replace").splitlines():
    if "=" in line and not line.strip().startswith("#"):
        k, v = line.split("=", 1)
        CFG[k.strip()] = v.strip()

COOKIE = CFG["doubao.cookie"]
DID = CFG["doubao.device_id"]
WID = CFG["doubao.web_id"]

WS_BASE = "wss://ws-samantha.doubao.com/samantha/audio/asr"
UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/154.0.0.0 Mobile Safari/537.36")


def build_url(extra=None):
    q = {
        "version_code": "20800", "language": "zh",
        "device_platform": "web", "doubao_device_platform": "web",
        "aid": "497858", "real_aid": "497858",
        "pkg_type": "release_version",
        "pc_version": "3.45.5", "doubao_pc_version": "3.45.5",
        "device_id": DID, "web_id": WID, "tea_uuid": WID,
        "web_tab_id": str(uuid.uuid4()),
        "region": "CN", "sys_region": "CN",
        "samantha_web": "1", "web_platform": "browser",
        "use-olympus-account": "1", "format": "pcm",
    }
    if extra:
        q.update(extra)
    qs = "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in q.items())
    return f"{WS_BASE}?{qs}"


def read_pcm(path):
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes())


async def run(wav: str, pace=0.06, label=""):
    pcm = read_pcm(wav)
    print(f"\n===== {label} | {len(pcm)/32000:.1f}s audio =====")
    url = build_url()
    t0 = time.time()
    msgs = []
    try:
        async with websockets.connect(
            url, extra_headers={"Cookie": COOKIE, "Origin": "https://www.doubao.com",
                                "User-Agent": UA},
            open_timeout=10, close_timeout=3, max_size=None,
        ) as ws:
            print(f"[{time.time()-t0:5.2f}s] open OK")

            async def reader():
                async for m in ws:
                    el = time.time() - t0
                    if isinstance(m, bytes):
                        print(f"[{el:5.2f}s] BIN {len(m)}B")
                        continue
                    try:
                        j = json.loads(m)
                    except Exception:
                        print(f"[{el:5.2f}s] TXT(non-json) {m[:120]!r}")
                        continue
                    code = j.get("code", 0)
                    ev = j.get("event", "")
                    txt = (j.get("result") or {}).get("Text", "") if isinstance(j.get("result"), dict) else ""
                    if code:
                        print(f"[{el:5.2f}s] !! code={code} msg={j.get('message')!r} raw={m[:300]}")
                    else:
                        print(f"[{el:5.2f}s] ev={ev} text={txt!r}")
                    msgs.append(j)

            rt = asyncio.create_task(reader())
            await ws.send(b"\x00" * 6400)
            step = 8192
            for i in range(0, len(pcm), step):
                await ws.send(pcm[i:i + step])
                await asyncio.sleep(pace)
            print(f"[{time.time()-t0:5.2f}s] send done")
            try:
                await asyncio.wait_for(rt, timeout=12)
            except asyncio.TimeoutError:
                print(f"[{time.time()-t0:5.2f}s] reader timeout")
            try:
                await ws.close()
                print(f"[{time.time()-t0:5.2f}s] closed by client")
            except Exception as e:
                print("close err", e)
    except Exception as e:
        print(f"EXC {type(e).__name__}: {e}")
    errs = [m for m in msgs if m.get("code")]
    print(f"---- summary: {len(msgs)} msgs, {len(errs)} with code ----")
    return errs


if __name__ == "__main__":
    wav = sys.argv[1] if len(sys.argv) > 1 else str(HERE / ".doubao_chunk.wav")
    asyncio.run(run(wav, label="APP-PARAMS"))
