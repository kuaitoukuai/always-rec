# -*- coding: utf-8 -*-
"""
三引擎 ASR 同片对比评测：百度短语音 / 腾讯实时识别 / Groq Whisper
================================================================
用同一批真实录音片段，分别调用三家 API，保存**未经过滤的原始输出**，
再用「三方共识 + 外部锚点」两套口径量化准确率。

口径说明（重要）：
  1. 共识基准：三家结果做 2/3 多数投票构造准参考 n-gram 集合，
     衡量的是「相对一致度」，三家一起错时无法发现，所以必须配合 2。
  2. 外部锚点：项目文档里已确认正确的句子（阿里 qwen3-asr-flash 输出，
     EVALUATION.md 记为「远场对话近乎逐字正确」）里的专有名词/术语，
     这是不依赖三家结果的绝对参考。

用法：
  python asr_eval.py baseline     # 三家基础对比
  python asr_eval.py enhance      # 上下文/热词增强实验
  python asr_eval.py report       # 只根据已有结果重算指标
"""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import asr as asr_mod  # noqa: E402
from zhconv import convert  # noqa: E402

OUT = HERE / "eval_results"
OUT.mkdir(exist_ok=True)
CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))

# 10 片，覆盖 5~55 秒、长对话 / 短句 / 噪声段（总 250.9 秒）
SAMPLES = [
    "20261106_094653_8292.aac",   # 14.7s
    "20261106_094746_3100.aac",   #  5.2s
    "20261106_095207_8347.aac",   #  8.7s
    "20261106_095230_4783.aac",   # 15.8s
    "20261106_095251_2797.aac",   # 54.9s
    "20261106_095356_2374.aac",   # 50.8s  ← 锚点片
    "20261106_095507_5516.aac",   # 28.9s
    "20261106_095608_1943.aac",   # 19.7s
    "20261106_095801_4853.aac",   # 28.9s
    "20261106_095852_2581.aac",   # 23.3s
]
DURATIONS = {
    "20261106_094653_8292.aac": 14.7,
    "20261106_094746_3100.aac": 5.2,
    "20261106_095207_8347.aac": 8.7,
    "20261106_095230_4783.aac": 15.8,
    "20261106_095251_2797.aac": 54.9,
    "20261106_095356_2374.aac": 50.94,
    "20261106_095507_5516.aac": 28.9,
    "20261106_095608_1943.aac": 19.7,
    "20261106_095801_4853.aac": 28.9,
    "20261106_095852_2581.aac": 23.3,
}

# 外部锚点：README.md:227 / asr.py:266 / EVALUATION.md:44 确认过的正确内容
ANCHOR_CLIP = "20261106_095356_2374.aac"
ANCHORS = [
    "余总", "公众号", "档案管理系统", "上线", "推文",
    "项目性质", "业务系统", "流程", "提取", "文档附件",
    "审核抽查", "后续",
]
# 常见同音错字，用于「近似命中」判定（只用于辅助观察，不计入严格命中）
ANCHOR_NEAR = {
    "余总": ["一种", "宇宙", "于总", "余种", "鱼总"],
    "文档附件": ["问他父亲", "问答复件", "文档复件", "问他附件"],
    "业务系统": ["业务系同", "业务系桶"],
    "流程": ["六寸", "留程"],
    "审核抽查": ["深合抽查", "审合抽查"],
    "档案管理系统": ["档案管理系统", "档案管路系统"],
}

# Whisper 幻觉短语（与 asr.py 一致），用于统计幻觉，不做过滤
HALLU = (
    "请不吝点赞", "订阅", "转发", "打赏", "明镜", "点点栏目",
    "字幕由", "字幕组", "中文字幕", "字幕志愿者", "感谢观看", "谢谢观看",
    "未完待续", "Amara", "amara.org", "MING PAO", "下集再见",
)

ENGINES = ["baidu", "tencent", "groq"]

# --------------------------------------------------------------------------
# 文本归一化与指标
# --------------------------------------------------------------------------
KEEP = re.compile(r"[^\u4e00-\u9fff0-9a-zA-Z]")


def norm(s: str) -> str:
    s = convert(s or "", "zh-cn")
    s = unicodedata.normalize("NFKC", s).lower()
    return KEEP.sub("", s)


def lev(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(hyp: str, ref: str) -> float:
    h, r = norm(hyp), norm(ref)
    if not r:
        return 1.0 if h else 0.0
    return lev(h, r) / len(r)


def grams(s: str) -> set:
    out = set()
    for k in (2, 3, 4):
        out |= {s[i:i + k] for i in range(len(s) - k + 1)}
    return out


def consensus(texts: list[str]) -> set:
    """2/3 多数投票的准参考 n-gram 集合。"""
    c = Counter()
    for t in texts:
        for g in grams(norm(t)):
            c[g] += 1
    return {g for g, n in c.items() if n >= 2}


def cover(text: str, cons: set) -> dict:
    g = grams(norm(text))
    hit = len(g & cons)
    prec = hit / len(g) if g else 0.0
    rec = hit / len(cons) if cons else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    return {"precision": round(prec, 4), "recall": round(rec, 4), "f1": round(f1, 4)}


def anchor_hits(text: str) -> dict:
    n = norm(text)
    strict = [w for w in ANCHORS if norm(w) in n]
    near = [w for w, alts in ANCHOR_NEAR.items()
            if norm(w) not in n and any(norm(a) in n for a in alts)]
    return {
        "strict": strict,
        "strict_n": len(strict),
        "near": near,
        "rate": round(len(strict) / len(ANCHORS), 4),
    }


# --------------------------------------------------------------------------
# 引擎构造与调用
# --------------------------------------------------------------------------
def make_engine(name: str, overrides: dict | None = None):
    cfg = json.loads(json.dumps(CFG["asr"], ensure_ascii=False))
    cfg["backend"] = name
    if overrides:
        cfg.setdefault(name, {}).update(overrides)
    return asr_mod.build(cfg)


def disable_filters():
    """三家都不做幻觉/垃圾过滤，拿原始输出比较模型本身，幻觉另行统计。"""
    asr_mod._is_junk = lambda text, seg: None
    asr_mod.HALLUCINATION_PATTERNS = ()


def run_one(tr, clip: Path) -> dict:
    t0 = time.time()
    err = None
    segs = []
    for attempt in range(2):
        try:
            segs = tr.transcribe(str(clip))
            err = None
            break
        except Exception as e:                       # noqa: BLE001
            err = f"{type(e).__name__}: {e}"[:300]
            if attempt == 0:
                # 429 是速率限制，1.5 秒后重试大概率还是 429；等久一点
                throttled = any(k in err for k in
                                ("429", "4006", "3304", "3305", "QPS", "超限", "rate limit"))
                time.sleep(6.0 if throttled else 1.5)
    text = "".join(s.text.strip() for s in segs).strip()
    return {
        "text": text,
        "segments": [{"start": s.start, "end": s.end, "text": s.text} for s in segs],
        "elapsed": round(time.time() - t0, 2),
        "error": err,
        "engine_used": getattr(tr, "engine_used", None),
        "engine_note": getattr(tr, "engine_note", ""),
        "dropped": list(getattr(tr, "dropped", []))[-10:],
    }


def load(name: str) -> dict:
    f = OUT / f"raw_{name}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def save(name: str, data: dict):
    (OUT / f"raw_{name}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def run_baseline():
    disable_filters()
    data = load("baseline")
    for eng in ENGINES:
        data.setdefault(eng, {})
        print(f"\n=== {eng} ===", flush=True)
        tr = make_engine(eng)
        for clip in SAMPLES:
            if clip in data[eng] and not data[eng][clip].get("error"):
                print(f"  {clip} 复用缓存", flush=True)
                continue
            p = HERE / "test_clips" / clip
            r = run_one(tr, p)
            data[eng][clip] = r
            print(
                f"  {clip} {r['elapsed']:>6.2f}s "
                f"{'ERR ' + str(r['error'])[:60] if r['error'] else repr(r['text'][:70])}",
                flush=True,
            )
            save("baseline", data)
    return data


# --------------------------------------------------------------------------
# 增强实验
# --------------------------------------------------------------------------
ENHANCE_CLIPS = [
    "20261106_095356_2374.aac",   # 锚点片
    "20261106_095251_2797.aac",
    "20261106_095507_5516.aac",
    "20261106_095608_1943.aac",
]

# Groq 官方：prompt ≤224 tokens，只引导风格/上下文/拼写，不是指令。
# 分三组，用来区分「风格提示」「专名提示」「跨片段上下文」各自的效果。
GROQ_STYLE = (
    "以下是一段中文办公室日常对话录音，请用简体中文转写，带标点，"
    "不要添加字幕、解说或补充内容。"
)
GROQ_TERMS = (
    "以下是一段中文办公室业务对话录音。可能提到这些词：余总、公众号、"
    "档案管理系统、上线、推文、项目性质、业务系统、流程、提取、文档附件、"
    "审核抽查、招投标、报价、无系统调研。请用简体中文转写，带标点。"
)
GROQ_ROLL = (
    "以下是一段中文办公室业务对话录音，请用简体中文转写，带标点。"
    "上一段对话的内容是："
)
HOTWORDS = "档案管理系统|11,公众号|10,推文|10,文档附件|11,项目性质|10,业务系统|10,审核抽查|10,余总|10,招投标|10,报价|10"


def run_enhance():
    disable_filters()
    data = load("enhanced")
    # (标签, 引擎, 覆盖配置, 片段列表, 是否启用跨片段上下文)
    plans = [
        ("groq_style", "groq", {"prompt": GROQ_STYLE}, ENHANCE_CLIPS, False),
        ("groq_terms", "groq", {"prompt": GROQ_TERMS}, ENHANCE_CLIPS, False),
        ("groq_context", "groq", {"prompt": GROQ_ROLL}, ENHANCE_CLIPS, True),
        ("groq_largev3", "groq", {"model": "whisper-large-v3", "prompt": GROQ_TERMS},
         ENHANCE_CLIPS, False),
        # 控制组：只换模型、不给任何提示词，用来拆分「模型」与「提示词」的贡献
        ("groq_largev3_plain", "groq", {"model": "whisper-large-v3", "prompt": ""},
         [ANCHOR_CLIP], False),
        ("tencent_hotword", "tencent", {"extra_params": {"hotword_list": HOTWORDS}},
         ENHANCE_CLIPS, False),
        ("tencent_domain", "tencent", {"extra_params": {"domain": 1}},
         ENHANCE_CLIPS, False),
    ]
    for tag, eng, ov, clips, rolling in plans:
        data.setdefault(tag, {})
        print(f"\n=== {tag} ===", flush=True)
        try:
            tr = make_engine(eng, ov)
        except Exception as e:                       # noqa: BLE001
            print(f"  构造失败：{e}", flush=True)
            continue
        base_prompt = ov.get("prompt", "")
        prev_text = ""
        for clip in clips:
            if clip in data[tag] and not data[tag][clip].get("error"):
                print(f"  {clip} 复用缓存", flush=True)
                prev_text = data[tag][clip].get("text", "")
                continue
            # 跨片段上下文：把上一片已经转出来的文本接在 prompt 后面
            if rolling and prev_text:
                tr.prompt = base_prompt + norm(prev_text)[-80:] + "。"
            elif rolling:
                tr.prompt = base_prompt + "（这是当天第一段录音。）"
            p = HERE / "test_clips" / clip
            r = run_one(tr, p)
            r["prompt_used"] = tr.prompt if tag.startswith("groq") else None
            data[tag][clip] = r
            prev_text = r.get("text", "")
            print(
                f"  {clip} {r['elapsed']:>6.2f}s "
                f"{'ERR ' + str(r['error'])[:70] if r['error'] else repr(r['text'][:70])}",
                flush=True,
            )
            save("enhanced", data)
    data["_groq_style"] = GROQ_STYLE
    data["_groq_terms"] = GROQ_TERMS
    data["_groq_roll"] = GROQ_ROLL
    data["_hotwords"] = HOTWORDS
    save("enhanced", data)
    return data


# --------------------------------------------------------------------------
# 指标汇总
# --------------------------------------------------------------------------
def build_report():
    base = load("baseline")
    enh = load("enhanced")
    if not base:
        raise SystemExit("还没有 baseline 结果")

    per_clip = {}
    for clip in SAMPLES:
        if not all(clip in base.get(e, {}) for e in ENGINES):
            continue
        texts = [base[e][clip].get("text", "") for e in ENGINES]
        cons = consensus(texts)
        row = {"duration": DURATIONS.get(clip), "engines": {}}
        for eng, txt in zip(ENGINES, texts):
            n = norm(txt)
            cov = cover(txt, cons)
            row["engines"][eng] = {
                "text": txt,
                "chars": len(n),
                "chars_per_sec": round(len(n) / DURATIONS[clip], 2) if DURATIONS.get(clip) else None,
                "anchor": anchor_hits(txt) if clip == ANCHOR_CLIP else None,
                "cover": cov,
                "hallucination": [p for p in HALLU if p in txt],
                "empty": not bool(n),
                "error": base[eng][clip].get("error"),
                "elapsed": base[eng][clip].get("elapsed"),
                "engine_used": base[eng][clip].get("engine_used"),
                "engine_note": base[eng][clip].get("engine_note"),
            }
        # 两两 CER 矩阵
        row["pair_cer"] = {
            f"{a}_vs_{b}": round(cer(base[a][clip].get("text", ""),
                                     base[b][clip].get("text", "")), 4)
            for a in ENGINES for b in ENGINES if a != b
        }
        row["consensus_size"] = len(cons)
        per_clip[clip] = row

    summary = {}
    for eng in ENGINES:
        rows = [r["engines"][eng] for r in per_clip.values()]
        ok = [r for r in rows if not r["error"]]
        summary[eng] = {
            "clips": len(rows),
            "success": sum(1 for r in rows if not r["error"]),
            "empty": sum(1 for r in rows if r["empty"]),
            "hallu_clips": sum(1 for r in rows if r["hallucination"]),
            "avg_cover_f1": round(sum(r["cover"]["f1"] for r in ok) / len(ok), 4) if ok else 0,
            "avg_cover_recall": round(sum(r["cover"]["recall"] for r in ok) / len(ok), 4) if ok else 0,
            "avg_cover_precision": round(sum(r["cover"]["precision"] for r in ok) / len(ok), 4) if ok else 0,
            "total_chars": sum(r["chars"] for r in rows),
            "avg_elapsed": round(sum(r["elapsed"] or 0 for r in rows) / len(rows), 2)
                           if rows else 0,
            "anchor": next((r["engines"][eng]["anchor"] for c, r in per_clip.items()
                            if c == ANCHOR_CLIP), None),
        }

    # 增强实验对比
    enhance = {}
    for tag in [k for k in enh if not k.startswith("_")]:
        parent = "groq" if tag.startswith("groq") else "tencent"
        rows = []
        for clip in ENHANCE_CLIPS:
            b = base.get(parent, {}).get(clip, {})
            e = enh[tag].get(clip, {})
            if not e:
                continue
            rows.append({
                "clip": clip,
                "base_text": b.get("text", ""),
                "enh_text": e.get("text", ""),
                "base_error": b.get("error"),
                "enh_error": e.get("error"),
                "base_anchor": anchor_hits(b.get("text", "")) if clip == ANCHOR_CLIP else None,
                "enh_anchor": anchor_hits(e.get("text", "")) if clip == ANCHOR_CLIP else None,
                "base_chars": len(norm(b.get("text", ""))),
                "enh_chars": len(norm(e.get("text", ""))),
                "edit_distance": lev(norm(b.get("text", "")), norm(e.get("text", ""))),
                "base_elapsed": b.get("elapsed"),
                "enh_elapsed": e.get("elapsed"),
                "engine_used": e.get("engine_used"),
            })
        enhance[tag] = rows

    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "samples": SAMPLES, "anchors": ANCHORS, "anchor_clip": ANCHOR_CLIP,
        "per_clip": per_clip, "summary": summary, "enhance": enhance,
        "prompts": {k[1:]: v for k, v in enh.items() if k.startswith("_")},
    }
    (OUT / "metrics.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 控制台简报
    print("\n========== 基础对比 ==========")
    print(f"{'引擎':<10}{'成功':>6}{'空':>5}{'幻觉片':>8}{'共识F1':>10}{'共识召回':>10}{'总字数':>9}{'均耗时':>9}")
    for e, s in summary.items():
        print(f"{e:<10}{s['success']:>6}{s['empty']:>5}{s['hallu_clips']:>8}"
              f"{s['avg_cover_f1']:>10}{s['avg_cover_recall']:>10}"
              f"{s['total_chars']:>9}{s['avg_elapsed']:>9}")
    print("\n锚点片（50.94s 业务对话）严格命中 / 共 12 词：")
    for e, s in summary.items():
        a = s["anchor"] or {}
        print(f"  {e:<10} {a.get('strict_n', 0):>2}/12  {a.get('strict', [])}"
              f"  近似命中={a.get('near', [])}")
    if enhance:
        print("\n========== 增强实验（锚点词命中） ==========")
        for tag, rows in enhance.items():
            a = next((r["enh_anchor"] for r in rows if r["enh_anchor"]), None)
            b = next((r["base_anchor"] for r in rows if r["base_anchor"]), None)
            errs = [r["enh_error"] for r in rows if r["enh_error"]]
            bs = (b or {}).get("strict_n", "-")
            es = (a or {}).get("strict_n", "-")
            chg = sum(r["edit_distance"] for r in rows)
            print(f"  {tag:<20} 基础={bs}/12 → 增强={es}/12  "
                  f"与基础输出编辑距离合计={chg}  错误={len(errs)} {errs[:1]}")
    print(f"\n明细：{OUT / 'metrics.json'}")
    return report


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    if cmd == "baseline":
        run_baseline()
        build_report()
    elif cmd == "enhance":
        run_enhance()
        build_report()
    elif cmd == "report":
        build_report()
    else:
        raise SystemExit("用法：python asr_eval.py baseline|enhance|report")
