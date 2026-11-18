# -*- coding: utf-8 -*-
"""验证「空输出是否由 VAD 误杀导致」：对已判空但参考文本是中文的片段，
用 3 种 VAD 配置重跑，比较出字率。

A 当前配置：vad_filter=True, threshold=0.5
B 关闭 VAD：vad_filter=False
C 宽松 VAD：vad_filter=True, threshold=0.2, min_silence=300ms
"""
from __future__ import annotations

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)
os.environ["HF_HUB_OFFLINE"] = "1"

import avcompat  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402

MODEL = (
    r"C:/Users/admin/.cache/huggingface/hub/"
    r"models--Systran--faster-whisper-small/snapshots/"
    r"5d893ce2670a964008e985702b2a0d63972fe5dc"
)
PUNCT = re.compile(r"[\s，。！？、；：「」『』（）()\[\]{}<>《》,.!?;:\"'“”‘’…—\-_/\\|@#$%^&*+=~`]")


def norm(s):
    return PUNCT.sub("", s or "").lower()


def is_cn(s):
    return any("\u4e00" <= c <= "\u9fff" for c in s)


def is_repeat(t):
    parts = [p for p in re.split(r"[，。！？,\.\!\?；;、\s]+", t) if len(p) >= 5]
    if len(parts) >= 2:
        from collections import Counter
        c = Counter(parts)
        top = c.most_common(1)[0]
        if top[1] >= 3 and len(c) <= 2:
            return True
    return len(t) >= 16 and len(set(t)) / len(t) < 0.28


def run(model, path, mode):
    kw = dict(language="zh", beam_size=1, condition_on_previous_text=False,
              without_timestamps=False)
    if mode == "A":
        kw.update(vad_filter=True, vad_parameters={"min_silence_duration_ms": 500, "threshold": 0.5})
    elif mode == "B":
        kw.update(vad_filter=False)
    else:
        kw.update(vad_filter=True, vad_parameters={"min_silence_duration_ms": 300, "threshold": 0.2})
    segs, _ = model.transcribe(path, **kw)
    return "".join(s.text for s in segs).strip()


def main():
    rows = [json.loads(l) for l in open(os.path.join(HERE, "transcripts_local.jsonl"),
                                        encoding="utf-8") if l.strip()]
    cand = [r for r in rows
            if not r["text"].strip() and is_cn(r["ref"]) and len(norm(r["ref"])) >= 8]
    cand.sort(key=lambda r: -r["dur"])
    cand = cand[:20]
    print(f"候选（空输出+中文参考）{len(cand)} 段", flush=True)

    m = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=6)
    stats = {"A": 0, "B": 0, "C": 0}
    silent = {"A": 0, "B": 0, "C": 0}
    out = []
    for i, r in enumerate(cand, 1):
        path = os.path.join(ROOT, r["audio"])
        rec = {"audio": r["audio"], "ref": r["ref"][:60], "dur": r["dur"]}
        for mode in ("A", "B", "C"):
            try:
                t = run(m, path, mode)
            except Exception as e:
                t = ""
                rec[f"{mode}_err"] = str(e)[:80]
            rec[mode] = t[:120]
            if t:
                stats[mode] += 1
                if is_repeat(t):
                    silent[mode] += 1
        out.append(rec)
        print(f"  {i}/{len(cand)} {r['dur']:.0f}s ok A={bool(rec['A'])} "
              f"B={bool(rec['B'])} C={bool(rec['C'])}", flush=True)

    print("\n=== 出字率（20 段原本全空） ===")
    for mode, label in (("A", "当前 VAD 0.5"), ("B", "关闭 VAD"), ("C", "宽松 VAD 0.2")):
        print(f"  {mode} {label:14s}: 出字 {stats[mode]}/{len(cand)}  "
              f"其中疑似复读 {silent[mode]}")
    json.dump(out, open(r"C:/temp/dbre/vad_experiment.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("写入 C:/temp/dbre/vad_experiment.json")


if __name__ == "__main__":
    main()
