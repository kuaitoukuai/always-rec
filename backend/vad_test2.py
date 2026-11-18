# -*- coding: utf-8 -*-
"""小批量 VAD 对照：6 段原本空输出但参考文本是中文的片段。结果写文件。"""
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

import avcompat  # noqa
from faster_whisper import WhisperModel  # noqa

MODEL = (r"C:/Users/admin/.cache/huggingface/hub/"
         r"models--Systran--faster-whisper-small/snapshots/"
         r"5d893ce2670a964008e985702b2a0d63972fe5dc")
PUNCT = re.compile(r"[\s，。！？、；：「」（）()\[\]{}<>《》,.!?;:\"'“”‘’…—\-_/\\|@#$%^&*+=~`]")
OUT = r"C:/temp/dbre/vad_test2.json"


def norm(s):
    return PUNCT.sub("", s or "").lower()


def main():
    rows = [json.loads(l) for l in open(os.path.join(HERE, "transcripts_local.jsonl"),
                                        encoding="utf-8") if l.strip()]
    cand = [r for r in rows
            if not r["text"].strip()
            and any("\u4e00" <= c <= "\u9fff" for c in r["ref"])
            and len(norm(r["ref"])) >= 8]
    cand = sorted(cand, key=lambda r: r["dur"])[:6]

    m = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=4)
    res = []
    for r in cand:
        p = os.path.join(ROOT, r["audio"])
        rec = {"audio": r["audio"], "dur": r["dur"], "ref": r["ref"][:50]}
        for mode, kw in (
            ("A_vad05", dict(vad_filter=True, vad_parameters={"min_silence_duration_ms": 500, "threshold": 0.5})),
            ("B_novad", dict(vad_filter=False)),
            ("C_vad02", dict(vad_filter=True, vad_parameters={"min_silence_duration_ms": 300, "threshold": 0.2})),
        ):
            try:
                segs, _ = m.transcribe(p, language="zh", beam_size=1,
                                       condition_on_previous_text=False, **kw)
                rec[mode] = "".join(s.text for s in segs).strip()[:100]
            except Exception as e:
                rec[mode] = f"ERR {type(e).__name__}"
        res.append(rec)
        json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    summary = {k: sum(1 for r in res if r.get(k, "").strip() and not r[k].startswith("ERR"))
               for k in ("A_vad05", "B_novad", "C_vad02")}
    json.dump({"summary": summary, "rows": res}, open(OUT, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("出字率", summary)


if __name__ == "__main__":
    main()
