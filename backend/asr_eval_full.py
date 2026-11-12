# -*- coding: utf-8 -*-
"""
全面评测：跨设备 / 跨日期的大样本三引擎对比
==========================================
样本来自百度网盘真实上传（fetch_eval_samples.py 下载），覆盖：
  备用机 11-06 / 主力机 11-06 / 旧布局 11-06 / 新设备 11-07 / 噪声对照

比第一轮更严谨的主口径：**留一法外部共识召回（leave-one-out）**
  对引擎 e，用另外两家文本的 n-gram **交集**当参考 C_e，
  算 |grams(T_e) ∩ C_e| / |C_e|。
  → 参考里完全不含 e 自己的输出，消除「自己参与构造标准答案」的自利偏差。

辅助口径：
  - 三方 2/3 共识 F1（相对一致度）
  - 与网盘同名 txt（手机端百度 ASR 线上输出）的 CER：⚠️ 偏向百度，只看一致性不参与主排名
  - 空结果率 / 幻觉率 / 时延 / 分层（按来源 tag）

用法：python asr_eval_full.py [run|report]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from asr_eval import (  # noqa: E402
    ENGINES, HALLU, OUT, cer, cover, consensus, grams, lev,
    make_engine, norm, run_one, disable_filters,
)

SAMPLES_DIR = HERE / "eval_samples"
RAW = OUT / "full_raw.json"
REPORT = OUT / "full_metrics.json"


def load_samples() -> list[dict]:
    f = SAMPLES_DIR / "manifest.json"
    if not f.exists():
        raise SystemExit("缺少 eval_samples/manifest.json，请先跑 fetch_eval_samples.py")
    return json.loads(f.read_text(encoding="utf-8"))["items"]


def external_recall(own: str, others: list[str]) -> float | None:
    """另外两家的 n-gram 交集作参考，本家覆盖了多少。参考为空返回 None（不计分）。"""
    sets = [grams(norm(t)) for t in others]
    ref = sets[0] & sets[1]
    if not ref:
        return None
    g = grams(norm(own))
    return len(g & ref) / len(ref)


def run() -> None:
    disable_filters()
    samples = load_samples()
    data = json.loads(RAW.read_text(encoding="utf-8")) if RAW.exists() else {}
    for eng in ENGINES:
        data.setdefault(eng, {})
        print(f"\n=== {eng}（{len(samples)} 片）===", flush=True)
        tr = make_engine(eng)
        for i, item in enumerate(samples, 1):
            key = item["file"]
            if key in data[eng] and not data[eng][key].get("error"):
                continue
            p = SAMPLES_DIR / item["file"]
            if not p.exists():
                continue
            r = run_one(tr, p)
            data[eng][key] = r
            flag = "ERR " + str(r["error"])[:50] if r["error"] else repr(r["text"][:48])
            print(f"  [{i:>2}/{len(samples)}] {item['tag']:<14} {r['elapsed']:>6.2f}s {flag}", flush=True)
            RAW.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            # Groq 免费 tier 有 RPM 限制，串行太快会连片 429
            if eng == "groq":
                time.sleep(1.2)
    report()


def report() -> dict:
    samples = load_samples()
    if not RAW.exists():
        raise SystemExit("还没有 full_raw.json，请先跑 run")
    raw = json.loads(RAW.read_text(encoding="utf-8"))

    per_clip, summary, by_tag = {}, {}, {}
    for item in samples:
        key = item["file"]
        if not all(key in raw.get(e, {}) for e in ENGINES):
            continue
        texts = {e: raw[e][key].get("text", "") for e in ENGINES}
        cons = consensus(list(texts.values()))
        ref = item.get("ref_txt", "")
        row = {"tag": item["tag"], "file": key, "ref_txt": ref, "engines": {}}
        for e in ENGINES:
            t = texts[e]
            others = [texts[x] for x in ENGINES if x != e]
            ext = external_recall(t, others)
            # 跨引擎 CER：分别以另外两家为参考算本家字错率，取均值。
            # 比 n-gram 交集更稳定（几乎每片都能计分），越低说明越贴近别人都听出的内容。
            cross_vals = [cer(t, o) for o in others if norm(o)]
            cross = round(sum(cross_vals) / len(cross_vals), 4) if cross_vals else None
            row["engines"][e] = {
                "text": t,
                "chars": len(norm(t)),
                "ext_recall": None if ext is None else round(ext, 4),
                "cross_cer": cross,
                "cons_f1": cover(t, cons)["f1"],
                "ref_cer": round(cer(t, ref), 4) if ref.strip() else None,
                "empty": not bool(norm(t)),
                "hallucination": [p for p in HALLU if p in t],
                "error": raw[e][key].get("error"),
                "elapsed": raw[e][key].get("elapsed"),
                "engine_used": raw[e][key].get("engine_used"),
            }
        per_clip[key] = row

    def avg(vals: list[float]) -> float:
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    for e in ENGINES:
        rows = [r["engines"][e] for r in per_clip.values()]
        ok = [r for r in rows if not r["error"]]
        summary[e] = {
            "clips": len(rows),
            "success": sum(1 for r in rows if not r["error"]),
            "rate_limited": sum(1 for r in rows if r["error"] and "429" in str(r["error"])),
            "scored": sum(1 for r in ok if r["ext_recall"] is not None),
            "ext_recall": avg([r["ext_recall"] for r in ok if r["ext_recall"] is not None]),
            "cross_cer": avg([r["cross_cer"] for r in ok if r["cross_cer"] is not None]),
            "cons_f1": avg([r["cons_f1"] for r in ok]),
            "ref_cer": avg([r["ref_cer"] for r in ok if r["ref_cer"] is not None]),
            "empty": sum(1 for r in rows if r["empty"]),
            "hallu_clips": sum(1 for r in rows if r["hallucination"]),
            "total_chars": sum(r["chars"] for r in rows),
            "avg_elapsed": avg([r["elapsed"] or 0 for r in rows]),
        }

    # 只看「手机端已转出 ≥8 字」的实质语音片，排除纯噪声/语气词片
    substantive_keys = [k for k, r in per_clip.items() if len(r["ref_txt"].strip()) >= 8]
    substantive = {
        "clips": len(substantive_keys),
        **{e: avg([per_clip[k]["engines"][e]["cross_cer"] for k in substantive_keys
                   if per_clip[k]["engines"][e]["cross_cer"] is not None]) for e in ENGINES},
    }

    for tag in sorted({r["tag"] for r in per_clip.values()}):
        rows = [r for r in per_clip.values() if r["tag"] == tag]
        by_tag[tag] = {
            "clips": len(rows),
            **{e: avg([r["engines"][e]["cross_cer"] for r in rows
                       if r["engines"][e]["cross_cer"] is not None]) for e in ENGINES},
        }

    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "samples": len(per_clip),
        "method": "cross-engine CER (lower is better) + leave-one-out consensus recall",
        "per_clip": per_clip, "summary": summary, "by_tag": by_tag,
        "substantive": substantive,
    }
    REPORT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n========== 全面评测（跨引擎 CER 越低越准 / 外部召回越高越准）==========")
    print(f"{'引擎':<10}{'跨引擎CER':>11}{'外部召回':>10}{'共识F1':>9}{'txtCER*':>9}"
          f"{'空':>5}{'幻觉':>6}{'429':>5}{'总字数':>8}{'均耗时':>8}")
    for e, s in summary.items():
        print(f"{e:<10}{s['cross_cer']:>11}{s['ext_recall']:>10}{s['cons_f1']:>9}"
              f"{s['ref_cer']:>9}{s['empty']:>5}{s['hallu_clips']:>6}"
              f"{s['rate_limited']:>5}{s['total_chars']:>8}{s['avg_elapsed']:>8}")
    print("  * txt CER 以网盘手机端百度 ASR 输出为参考，天然偏向百度，仅观察一致性")
    print(f"\n实质语音片（手机端 txt ≥8 字，共 {substantive['clips']} 片）跨引擎 CER：")
    print("  " + "  ".join(f"{e}={substantive[e]}" for e in ENGINES))
    print("\n========== 按来源分层（跨引擎 CER，越低越准）==========")
    print(f"{'来源':<20}{'片数':>5}{'百度':>9}{'腾讯':>9}{'Groq':>9}")
    for tag, row in by_tag.items():
        print(f"{tag:<20}{row['clips']:>5}{row['baidu']:>9}{row['tencent']:>9}{row['groq']:>9}")
    print(f"\n明细：{REPORT}")
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        run()
    else:
        report()
