# -*- coding: utf-8 -*-
"""单引擎可用性探针：对同一段真实录音跑一个后端，输出结果与耗时。

用法：python backend/engine_matrix.py local
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

CLIP = os.path.join(HERE, "eval_samples", "legacy1106__20261106_114234_8368.aac")
REF = CLIP[:-4] + ".txt"


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "local"
    import asr

    cfg = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))["asr"]
    cfg = dict(cfg)
    cfg["backend"] = name
    ref = open(REF, encoding="utf-8", errors="replace").read().strip()

    t0 = time.time()
    tr = asr.build(cfg)
    segs = tr.transcribe(CLIP)
    dt = time.time() - t0
    text = "".join(s.text for s in segs).strip()

    print(json.dumps({
        "engine": name,
        "impl": type(tr).__name__,
        "ok": bool(text),
        "seconds": round(dt, 2),
        "segments": len(segs),
        "chars": len(text),
        "text": text[:300],
        "ref": ref[:120],
    }, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        print(json.dumps({
            "engine": sys.argv[1] if len(sys.argv) > 1 else "?",
            "ok": False,
            "error": f"{type(e).__name__}: {e}",
            "trace": traceback.format_exc()[-400:],
        }, ensure_ascii=False))
        sys.exit(1)
