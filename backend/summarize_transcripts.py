# -*- coding: utf-8 -*-
"""汇总全量转写结果：成功率、字数、时长、CER（对带参考文本的片段）。

输出：
  backend/transcripts_all.csv      全部录音的转写表（Excel 可直接打开，UTF-8 BOM）
  backend/transcribe_summary.json  机器可读汇总 + 逐段 CER
"""
from __future__ import annotations

import csv
import json
import os
import re
import statistics
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))

BAIDU = os.path.join(HERE, "transcripts_baidu.jsonl")
LOCAL = os.path.join(HERE, "transcripts_local.jsonl")
OUT_CSV = os.path.join(HERE, "transcripts_all.csv")
OUT_JSON = os.path.join(HERE, "transcribe_summary.json")

_PUNCT = re.compile(r"[\s，。！？、；：「」『』（）()\[\]{}<>《》,.!?;:\"'“”‘’…—\-_/\\|@#$%^&*+=~`]")


def norm(s: str) -> str:
    s = _PUNCT.sub("", s or "").lower()
    return s


def edit_distance(a: str, b: str) -> int:
    """字符级 Levenshtein，O(nm) 但用滚动数组省内存。"""
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(ref: str, hyp: str):
    r, h = norm(ref), norm(hyp)
    if not r:
        return None
    return edit_distance(r, h) / len(r)


def load(path):
    out = {}
    if not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            j = json.loads(line)
            if j.get("ok"):
                out[j["audio"]] = j
        except Exception:
            pass
    return out


def main():
    b = load(BAIDU)
    l = load(LOCAL)
    all_keys = sorted(set(b) | set(l))

    rows = []
    cer_rows = []
    for k in all_keys:
        rb, rl = b.get(k), l.get(k)
        base = rb or rl
        ref = base.get("ref", "")
        row = {
            "音频": k,
            "时长秒": base.get("dur", 0),
            "有参考文本": bool(ref),
            "参考文本": ref,
            "百度文本": (rb or {}).get("text", ""),
            "百度耗时秒": (rb or {}).get("sec", ""),
            "本地Whisper文本": (rl or {}).get("text", ""),
            "本地耗时秒": (rl or {}).get("sec", ""),
        }
        rows.append(row)
        if ref:
            cb = cer(ref, row["百度文本"]) if rb else None
            cl = cer(ref, row["本地Whisper文本"]) if rl else None
            cer_rows.append({"audio": k, "ref_chars": len(norm(ref)),
                             "baidu_cer": cb, "local_cer": cl,
                             "baidu_text": row["百度文本"], "local_text": row["本地Whisper文本"]})

    # CSV（BOM 便于 Excel 中文）
    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["音频"])
        w.writeheader()
        w.writerows(rows)

    def stats(engine_key):
        recs = load(BAIDU if engine_key == "baidu" else LOCAL)
        vals = [r for r in recs.values() if r.get("ok")]
        nonempty = [r for r in vals if r.get("text", "").strip()]
        return {
            "记录数": len(recs),
            "成功": len(vals),
            "有文字": len(nonempty),
            "空文本_噪声段": len(vals) - len(nonempty),
            "总字数": sum(len(r.get("text", "")) for r in vals),
            "音频总时长秒": round(sum(r.get("dur", 0) for r in vals), 1),
            "引擎处理总耗时秒": round(sum(r.get("sec", 0) for r in vals), 1),
        }

    def cer_stats(key):
        xs = [r[key] for r in cer_rows if r.get(key) is not None]
        if not xs:
            return None
        return {"段数": len(xs), "平均CER": round(statistics.mean(xs), 4),
                "中位CER": round(statistics.median(xs), 4),
                "CER<0.3占比": round(sum(1 for x in xs if x < 0.3) / len(xs), 3)}

    summary = {
        "全部录音": {"文件数": len(all_keys),
                 "音频总时长小时": round(sum(r.get("dur", 0) for r in (b or l).values()) / 3600, 2)},
        "百度": stats("baidu"),
        "本地Whisper": stats("local"),
        "带参考文本段数": len(cer_rows),
        "百度CER": cer_stats("baidu_cer"),
        "本地Whisper_CER": cer_stats("local_cer"),
        "逐段CER": cer_rows,
    }
    json.dump(summary, open(OUT_JSON, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    print("=== 汇总 ===")
    for k in ("全部录音", "百度", "本地Whisper", "带参考文本段数", "百度CER", "本地Whisper_CER"):
        print(f"  {k}: {summary[k]}")
    print("输出:", OUT_CSV, OUT_JSON)


if __name__ == "__main__":
    main()
