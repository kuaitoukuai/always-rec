# -*- coding: utf-8 -*-
"""用 SenseVoiceSmall（纯本地，无任何 API）批量转写全部录音。

- 多进程：每进程独立加载 936MB 模型
- 断点续跑：读已有 transcripts_sensevoice.jsonl，跳过已完成
- 输出：backend/transcripts_sensevoice.jsonl

用法：python backend/transcribe_all_sv.py --workers 3
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "transcripts_sensevoice.jsonl")
CLIPS = r"C:/temp/dbre/all_clips.json"
TAG = re.compile(r"<\|[^|]*\|>")
PUNCT = re.compile(r"[\s，。！？、；：「」（）()\[\]{}<>《》,.!?;:\"'“”‘’…—\-_/\\|@#$%^&*+=~`]")

_G = {}


def _init():
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        os.environ.pop(k, None)
    os.environ.setdefault("MODELSCOPE_CACHE", r"C:/Users/admin/.cache/modelscope")
    import av  # noqa
    import numpy  # noqa
    from funasr import AutoModel
    _G["model"] = AutoModel(
        model="iic/SenseVoiceSmall",
        trust_remote_code=False,
        disable_update=True,
        device="cpu",
        disable_pbar=True,
        disable_log=True,
    )


def _decode(path):
    import av
    import numpy as np
    from av.audio.resampler import AudioResampler
    rs = AudioResampler(format="s16", layout="mono", rate=16000)
    parts = []
    with av.open(path) as c:
        for f in c.decode(audio=0):
            for r in rs.resample(f):
                parts.append(r.to_ndarray().tobytes())
    return np.frombuffer(b"".join(parts), dtype="<i2").astype("float32") / 32768.0


def _clean(t):
    t = TAG.sub("", t or "").strip()
    if len(PUNCT.sub("", t)) <= 1:
        return ""
    try:
        import zhconv
        t = zhconv.convert(t, "zh-cn")
    except Exception:
        pass
    parts = [p for p in re.split(r"[，。！？,\.\!\?；;、\s]+", t) if len(p) >= 5]
    if len(parts) >= 2:
        from collections import Counter
        c = Counter(parts)
        top = c.most_common(1)[0]
        if top[1] >= 3 and len(c) <= 2:
            return ""
    return t


def _work(row):
    audio = row["audio"]
    path = os.path.join(ROOT, audio)
    ref_path = path[:-4] + ".txt"
    ref = ""
    if os.path.exists(ref_path):
        ref = open(ref_path, encoding="utf-8", errors="replace").read().strip()
    t0 = time.time()
    try:
        arr = _decode(path)
        out = _G["model"].generate(input=arr, fs=16000, language="zh",
                                   use_itn=True, batch_size_s=300)
        raw = out[0]["text"] if out else ""
        text, err = _clean(raw), ""
    except Exception as e:
        text, err = "", f"{type(e).__name__}: {e}"[:200]
    return {"audio": audio, "engine": "sensevoice", "text": text,
            "dur": row["dur"], "sec": round(time.time() - t0, 2),
            "ref": ref, "ok": not err, "error": err}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    rows = [r for r in json.load(open(CLIPS, encoding="utf-8")) if r["dur"] > 0]
    rows.sort(key=lambda r: r["audio"])
    if args.limit:
        rows = rows[: args.limit]

    done = set()
    if os.path.exists(OUT):
        for line in open(OUT, encoding="utf-8", errors="replace"):
            try:
                j = json.loads(line)
                if j.get("ok"):
                    done.add(j["audio"])
            except Exception:
                pass
    todo = [r for r in rows if r["audio"] not in done]
    print(f"目标 {len(rows)}，已完成 {len(done)}，待跑 {len(todo)}，进程 {args.workers}", flush=True)
    if not todo:
        return

    t0 = time.time()
    n = ok = fail = 0
    with open(OUT, "a", encoding="utf-8") as f, mp.Pool(args.workers, initializer=_init) as pool:
        for rec in pool.imap_unordered(_work, todo, chunksize=1):
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            n += 1
            ok += rec["ok"]
            fail += (not rec["ok"])
            if n % 25 == 0 or n == len(todo):
                el = time.time() - t0
                print(f"  {n}/{len(todo)} ok={ok} fail={fail} "
                      f"{n/el:.2f} 段/s ETA {(len(todo)-n)/max(0.01,n/el)/60:.1f} min", flush=True)
    print(f"完成 {n} 段，耗时 {(time.time()-t0)/60:.1f} 分钟", flush=True)


if __name__ == "__main__":
    main()
