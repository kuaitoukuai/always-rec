# -*- coding: utf-8 -*-
"""批量转写全部录音，带断点续跑与并发。

用法：
  python backend/transcribe_all.py --engine baidu --subset all  --workers 4
  python backend/transcribe_all.py --engine local --subset ref  --workers 2

输出 JSONL：每行 {audio, engine, text, dur, sec, ref, ok, error}
已有记录会跳过，中断后直接重跑同一命令即可续跑。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

# 本地模型必须走离线，否则 huggingface_hub 会经沙箱代理联网校验并 502
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
    os.environ.pop(k, None)
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

WHISPER_LOCAL = (
    r"C:/Users/admin/.cache/huggingface/hub/"
    r"models--Systran--faster-whisper-small/snapshots/"
    r"5d893ce2670a964008e985702b2a0d63972fe5dc"
)

CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))["asr"]
CLIPS = json.load(open(r"C:/temp/dbre/all_clips.json", encoding="utf-8"))

_write_lock = threading.Lock()
_done_lock = threading.Lock()
_state = {"n": 0, "ok": 0, "fail": 0, "t0": time.time()}


OPT = {"device": "cpu", "compute_type": "int8", "cpu_threads": 2, "beam_size": 5}


def make_engine(engine: str):
    import asr

    if engine == "baidu":
        c = dict(CFG)
        c["backend"] = "baidu"
        return asr.build(c)
    if engine == "local":
        c = dict(CFG)
        c["backend"] = "local"
        c["model_local"] = WHISPER_LOCAL
        c["device"] = OPT["device"]
        c["compute_type"] = OPT["compute_type"]
        c["beam_size"] = OPT["beam_size"]
        # 每个 worker 独立实例，避免共享模型的并发问题
        import faster_whisper

        eng = asr.LocalWhisper.__new__(asr.LocalWhisper)
        eng.language = c.get("language", "zh")
        eng.beam_size = c["beam_size"]
        # 不用 initial_prompt：实测它会被 whisper 在静音段整句复读，
        # 反而制造幻觉；繁简问题改由下游 zhconv 后处理解决。
        eng.initial_prompt = c.get("initial_prompt") or None
        eng.vad_threshold = float(c.get("vad_threshold", 0.5))
        eng.dropped = []
        eng.name = "small"
        eng.model = faster_whisper.WhisperModel(
            WHISPER_LOCAL, device=OPT["device"],
            compute_type=OPT["compute_type"],
            cpu_threads=OPT["cpu_threads"],
        )
        return eng
    raise ValueError(engine)


def clean_text(t: str) -> str:
    """繁转简 + 复读幻觉过滤。"""
    t = (t or "").strip()
    if not t:
        return ""
    try:
        import zhconv
        t = zhconv.convert(t, "zh-cn")
    except Exception:
        pass
    # 复读检测：按标点切句，若只有 1~2 种句子且重复出现，判为幻觉
    parts = [p for p in __import__("re").split(r"[，。！？,\.\!\?；;、\s]+", t) if len(p) >= 5]
    if len(parts) >= 2:
        from collections import Counter
        c = Counter(parts)
        top = c.most_common(1)[0]
        if top[1] >= 2 and len(c) <= 2:
            return ""
    # 字符去重率过低也是复读
    n = len(t)
    if n >= 16 and len(set(t)) / n < 0.28:
        return ""
    return t


def one(row, engine, tl):
    audio = row["audio"]
    path = os.path.join(ROOT, audio)
    ref_path = path[:-4] + ".txt"
    ref = ""
    if os.path.exists(ref_path):
        ref = open(ref_path, encoding="utf-8", errors="replace").read().strip()

    eng = tl.engine
    t0 = time.time()
    try:
        segs = eng.transcribe(path)
        text = clean_text("".join(s.text for s in segs))
        rec = {"audio": audio, "engine": engine, "text": text,
               "dur": row["dur"], "sec": round(time.time() - t0, 2),
               "ref": ref, "ok": True, "error": ""}
    except Exception as e:
        rec = {"audio": audio, "engine": engine, "text": "",
               "dur": row["dur"], "sec": round(time.time() - t0, 2),
               "ref": ref, "ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
    return rec


def worker_init(engine):
    tl = threading.local()
    tl.engine = make_engine(engine)
    return tl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["baidu", "local"], required=True)
    ap.add_argument("--subset", choices=["all", "ref"], default="all")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--compute-type", default="int8")
    ap.add_argument("--cpu-threads", type=int, default=2)
    ap.add_argument("--beam-size", type=int, default=5)
    args = ap.parse_args()
    OPT.update(device=args.device, compute_type=args.compute_type,
               cpu_threads=args.cpu_threads, beam_size=args.beam_size)

    out = args.out or os.path.join(HERE, f"transcripts_{args.engine}.jsonl")
    rows = [r for r in CLIPS if r["dur"] > 0]
    if args.subset == "ref":
        rows = [r for r in rows
                if os.path.exists(os.path.join(ROOT, r["audio"][:-4] + ".txt"))
                and open(os.path.join(ROOT, r["audio"][:-4] + ".txt"),
                         encoding="utf-8", errors="replace").read().strip()]
    rows.sort(key=lambda r: r["audio"])
    if args.limit:
        rows = rows[: args.limit]

    done = set()
    if os.path.exists(out):
        for line in open(out, encoding="utf-8", errors="replace"):
            try:
                j = json.loads(line)
                if j.get("ok"):
                    done.add(j["audio"])
            except Exception:
                pass
    todo = [r for r in rows if r["audio"] not in done]
    print(f"[{args.engine}/{args.subset}] 目标 {len(rows)} 段，已完成 {len(done)}，"
          f"待跑 {len(todo)}，并发 {args.workers}，输出 {out}", flush=True)
    if not todo:
        return

    tl_map = {}
    fout = open(out, "a", encoding="utf-8")

    def task(row):
        tid = threading.get_ident()
        with _done_lock:
            if tid not in tl_map:
                tl_map[tid] = worker_init(args.engine)
        return one(row, args.engine, tl_map[tid])

    try:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(task, r): r for r in todo}
            for fut in as_completed(futs):
                rec = fut.result()
                with _write_lock:
                    fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fout.flush()
                    _state["n"] += 1
                    _state["ok" if rec["ok"] else "fail"] += 1
                    if _state["n"] % 25 == 0 or _state["n"] == len(todo):
                        el = time.time() - _state["t0"]
                        rate = _state["n"] / max(1, el)
                        eta = (len(todo) - _state["n"]) / max(0.01, rate)
                        print(f"  {_state['n']}/{len(todo)} ok={_state['ok']} "
                              f"fail={_state['fail']} {rate:.1f} 段/s ETA {eta/60:.1f} min",
                              flush=True)
    finally:
        fout.close()
    print(f"[{args.engine}] 完成：ok={_state['ok']} fail={_state['fail']}，"
          f"耗时 {(time.time()-_state['t0'])/60:.1f} min", flush=True)


if __name__ == "__main__":
    main()
