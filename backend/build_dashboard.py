# -*- coding: utf-8 -*-
"""
全天录音数据大屏生成器。

读 data/alwaysrec.db（clips / segments / daily_reports），算出一整套指标，
把 JSON 数据灌进 dashboard_template.html，产出一个**单文件、离线可开**的
数据大屏。

用法：
    python build_dashboard.py                 # 生成 ../全天录音数据大屏.html
    python build_dashboard.py --out x.html    # 自定义输出
    python build_dashboard.py --json-only     # 只导出 JSON（给别的程序用）

口径说明：
  - 片段 = 一次 VAD 切出来的音频（clips 表一行）
  - 句子 = ASR 返回的一段文本（segments 表一行，可能被判废）
  - 空结果 = 片段存在但 ASR 一个字都没返回（segments 里没有对应行）
  - 有效时长 = 片段秒数之和（音频实际长度，不是「有说话的时长」）
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB = HERE / "data" / "alwaysrec.db"
TPL = HERE / "dashboard_template.html"

# 词频停用词：这些词在任何一段口语里都高频，放进词云只会占地儿
STOP = set("""
的 了 是 我 你 他 她 它 我们 你们 他们 就 也 都 很 有 没有 在 和 跟 与 这 那 这个 那个 这样 那样
然后 但是 因为 所以 如果 就是说 一个 一下 一点 一些 什么 怎么 怎么样 现在 时候 可以 可能 应该
还是 就是 不是 没有 知道 觉得 其实 反正 而且 或者 还有 只是 已经 自己 大家 人家 东西
啊 嗯 哦 吧 呢 呗 呀 吗 嘛 的话 这种 那种 一样 这么 那么 多少 几个 一次 一直 一定 不要 不会
是不是 哪里 好像 看到 起来 感觉 为什么 这里 那里 随便 今天 一起 之前 看看 有没有 不能 问题
那些 这些 之后 以后 出来 进去 过来 回去 一下 两个 三个 这边 那边 怎么样 什么样 好多 好多
对的 是的 对啊 是吧 对吧 好吧 行吧 那就 那么 这么 怎么办 怎么回事 有点 一点 一直 还要
哎呀 唉 哎 咦 欸 小时 不想 意思 比较 重新 喜欢 地方 出去 大概 有用 下面 上面 里面 后面 前面
真的 真是 好多 不是 这样 那样 那些 这些 之后 以后
""".split())

# 话题规则：命中即归入该话题（一段话可以命中多个话题）
TOPICS = {
    "权限与角色": ["权限", "角色", "离职", "全国服务店", "离职人员", "菜单", "账号", "历史数据"],
    "打印机采购": ["打印机", "采购", "报价", "费用", "种植构", "耗材", "多少钱"],
    "表格与AI": ["魔方", "空白格", "曲线图", "表格", "AI", "优化", "梁老师", "函数"],
    "提醒与日程": ["提醒", "日历", "闹钟", "定时", "通知", "事项", "设置"],
    "智能家居": ["米家", "小米", "智能家居", "灯", "窗帘", "空调", "传感器", "网关"],
    "手环与健康": ["手环", "华为", "久坐", "运动健康", "心率", "睡眠", "活力三环"],
    "吃住与生活": ["吃", "烧烤", "啤酒", "宿舍", "饭", "外卖", "买菜", "减肥", "喝"],
    "日语与学习": ["日语", "学习", "考试", "单词", "老师"],
}

DAY_LABELS = ["00", "01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11",
              "12", "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23"]


def fmt_hms(sec: float) -> str:
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def load(db_path: Path) -> tuple[sqlite3.Connection, list[str]]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM clips ORDER BY day")]
    return conn, days


def analyze(day: str, db_path: Path = DB, device: str | None = None) -> dict:
    conn, _ = load(db_path)
    try:
        where_dev = " AND device=?" if device is not None else ""
        args = (day, device) if device is not None else (day,)
        clips = [dict(r) for r in conn.execute(
            "SELECT clip_id, device, day, started_at, seconds, audio_path, audio_bytes,"
            " seg_count, raw_json FROM clips WHERE day=?" + where_dev +
            " ORDER BY started_at", args)]
        segs = [dict(r) for r in conn.execute(
            "SELECT clip_id, seq, start_s, end_s, text, clean_text, kept, drop_reason"
            " FROM segments WHERE day=?" + where_dev + " ORDER BY clip_id, seq", args)]
        # 先找该设备自己的成稿，没有再用不分设备的那份兜底
        rep = None
        if device is not None:
            rep = conn.execute(
                "SELECT * FROM daily_reports WHERE day=? AND device=?", (day, device)).fetchone()
        if rep is None:
            rep = conn.execute(
                "SELECT * FROM daily_reports WHERE day=? AND device=''", (day,)).fetchone()
        rep_dev = conn.execute(
            "SELECT * FROM daily_reports WHERE day=? AND device<>''", (day,)).fetchone()
        n_devices = conn.execute(
            "SELECT COUNT(DISTINCT device) FROM clips WHERE day=?", (day,)).fetchone()[0]
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM meta")}
    finally:
        conn.close()

    by_clip: dict[str, list[dict]] = defaultdict(list)
    for s in segs:
        by_clip[s["clip_id"]].append(s)

    # ---------------------------------------------------------------- 逐片整理
    rows = []
    for c in clips:
        ss = by_clip.get(c["clip_id"], [])
        kept = [s for s in ss if s["kept"]]
        junk = [s for s in ss if not s["kept"]]
        # 展示文本：优先保留句的清洗文本，没有保留句就退回最长的原始句
        if kept:
            body = " ".join((s["clean_text"] or s["text"]).strip() for s in kept)
        elif junk:
            body = max((s["text"] for s in junk), key=len).strip()
        else:
            body = ""
        if not ss:
            status = "empty"
        elif kept:
            status = "kept"
        else:
            status = "junk"
        reasons = sorted({s["drop_reason"] for s in junk if s["drop_reason"]})
        rows.append({
            "id": c["clip_id"],
            "t": c["started_at"][11:],
            "hour": int(c["started_at"][11:13]),
            "sec": round(c["seconds"] or 0, 2),
            "bytes": c["audio_bytes"] or 0,
            "segs": len(ss),
            "kept": len(kept),
            "junk": len(junk),
            "status": status,
            "reasons": reasons,
            "text": body,
            "chars": len(re.sub(r"\s", "", body)),
            "dev": c["device"],
            "audio": c["audio_path"],
            "seglist": [{
                "offset": round(s["start_s"] or 0, 1),
                "dur": round((s["end_s"] or 0) - (s["start_s"] or 0), 1),
                "text": s["text"],
                "clean": s["clean_text"],
                "kept": bool(s["kept"]),
                "reason": s["drop_reason"] or "",
            } for s in ss],
        })

    # ------------------------------------------------------------------ 汇总量
    n_clips = len(rows)
    n_empty = sum(1 for r in rows if r["status"] == "empty")
    n_junk = sum(1 for r in rows if r["status"] == "junk")
    n_kept = sum(1 for r in rows if r["status"] == "kept")
    seconds = sum(r["sec"] for r in rows)
    audio_bytes = sum(r["bytes"] for r in rows)
    n_audio_files = sum(1 for r in rows if r["bytes"] > 0)
    n_segs = len(segs)
    n_kept_segs = sum(1 for s in segs if s["kept"])
    n_junk_segs = n_segs - n_kept_segs
    kept_chars = sum(r["chars"] for r in rows)
    raw_chars = sum(len(re.sub(r"\s", "", s["text"])) for s in segs)

    # 时间跨度与覆盖
    t0 = rows[0]["t"] if rows else "00:00:00"
    t1 = rows[-1]["t"] if rows else "00:00:00"
    first_s = _hms(t0)
    last_s = _hms(t1) + (rows[-1]["sec"] if rows else 0)
    span = max(last_s - first_s, 1)
    coverage = seconds / span

    # 时长分布
    buckets = [(0, 10), (10, 20), (20, 30), (30, 40), (40, 60), (60, 90), (90, 120), (120, 10**9)]
    hist = []
    for lo, hi in buckets:
        n = sum(1 for r in rows if lo <= r["sec"] < hi)
        hist.append({"label": f"{lo}-{hi}" if hi < 10**9 else f"{lo}+", "count": n})
    secs_sorted = sorted(r["sec"] for r in rows)
    median = secs_sorted[len(secs_sorted) // 2] if secs_sorted else 0
    p90 = secs_sorted[int(len(secs_sorted) * 0.9) - 1] if secs_sorted else 0

    # 按小时
    hours = []
    for h in range(24):
        hs = [r for r in rows if r["hour"] == h]
        if not hs:
            continue
        hours.append({
            "h": h,
            "clips": len(hs),
            "sec": round(sum(r["sec"] for r in hs), 1),
            "kept": sum(1 for r in hs if r["status"] == "kept"),
            "empty": sum(1 for r in hs if r["status"] == "empty"),
            "chars": sum(r["chars"] for r in hs),
        })

    # 静默缺口：相邻片段之间「上一片结束 → 下一片开始」
    gaps = []
    for a, b in zip(rows, rows[1:]):
        g = _hms(b["t"]) - (_hms(a["t"]) + a["sec"])
        if g > 60:
            gaps.append({"from": _hmsr(a["t"], a["sec"]), "to": b["t"],
                         "min": round(g / 60, 1), "sec": round(g, 1)})
    gaps.sort(key=lambda x: -x["sec"])
    total_gap = sum(g["sec"] for g in gaps)

    # 连续会话：间隔 ≤60s 的片段归为一段「一直在录」的窗口
    sessions = []
    cur = [rows[0]] if rows else []
    for a, b in zip(rows, rows[1:]):
        if _hms(b["t"]) - (_hms(a["t"]) + a["sec"]) <= 60:
            cur.append(b)
        else:
            sessions.append(cur)
            cur = [b]
    if cur:
        sessions.append(cur)
    sess_stat = {
        "count": len(sessions),
        "max_clips": max((len(s) for s in sessions), default=0),
        "max_min": round(max((( _hms(s[-1]["t"]) + s[-1]["sec"]) - _hms(s[0]["t"]))
                             for s in sessions) / 60, 1) if sessions else 0,
        "avg_clips": round(n_clips / len(sessions), 1) if sessions else 0,
        "list": [{"start": s[0]["t"], "end": s[-1]["t"], "clips": len(s),
                  "min": round(((_hms(s[-1]["t"]) + s[-1]["sec"]) - _hms(s[0]["t"])) / 60, 1)}
                 for s in sessions],
    }

    # 判废原因（按括号前的类别聚合，括号里的细节留作明细）
    reason_counter = Counter()
    reason_detail = Counter()
    for s in segs:
        if not s["drop_reason"]:
            continue
        head = s["drop_reason"].split("(")[0].strip()
        reason_counter[head] += 1
        reason_detail[s["drop_reason"]] += 1
    drop = [{"name": k, "count": v} for k, v in reason_counter.most_common()]
    drop_detail = [{"name": k, "count": v} for k, v in reason_detail.most_common()]

    # 码率只统计「音频文件还在」的片段，否则分母偏大
    a_bytes = sum(r["bytes"] for r in rows)
    a_secs = sum(r["sec"] for r in rows if r["bytes"] > 0)
    bitrate = round(a_bytes * 8 / a_secs / 1000, 1) if a_secs else 0

    # 词频
    words = Counter()
    text_all = " ".join((s["clean_text"] or s["text"]) for s in segs if s["kept"])
    try:
        import jieba
        toks = jieba.lcut(text_all)
    except Exception:
        toks = re.findall(r"[\u4e00-\u9fff]{2,4}", text_all)
    for w in toks:
        w = w.strip()
        if len(w) < 2 or w in STOP or not re.search(r"[\u4e00-\u9fffA-Za-z]", w):
            continue
        if re.fullmatch(r"[a-zA-Z]", w):
            continue
        words[w] += 1
    top_words = [{"w": w, "n": n} for w, n in words.most_common(30) if n >= 2]

    # 话题
    topics = []
    for name, kws in TOPICS.items():
        hit_ids, hits = [], 0
        for r in rows:
            if not r["text"]:
                continue
            c = sum(r["text"].count(k) for k in kws)
            if c:
                hits += c
                hit_ids.append(r["id"])
        if hit_ids:
            topics.append({"name": name, "clips": len(hit_ids), "hits": hits,
                           "ids": hit_ids, "kw": kws})
    topics.sort(key=lambda x: -x["hits"])

    # AI 摘要 / 小时摘要
    payload = {}
    if rep and rep["payload_json"]:
        try:
            payload = json.loads(rep["payload_json"])
        except Exception:
            payload = {}
    summary = (payload.get("summary") or (rep["ai_summary"] if rep else "") or "").strip()
    hour_ai = payload.get("hours") or []
    if isinstance(hour_ai, str):
        try:
            hour_ai = json.loads(hour_ai.replace("'", '"'))
        except Exception:
            hour_ai = []
    hour_ai = [h for h in hour_ai if isinstance(h, dict)]
    if not hour_ai:
        hour_ai = _hour_ai_from_disk(db_path, day, device, allow_root=(n_devices <= 1))

    return {
        "meta": {
            "day": day,
            "device": device or (rows[0]["dev"] if rows else ""),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "db": str(db_path),
            "db_updated": meta.get("last_import", ""),
            "model": payload.get("model", ""),
            "range": f"{t0} ~ {t1}",
            "report_path": (rep["source_path"] if rep else "") or (rep_dev["source_path"] if rep_dev else ""),
        },
        "kpi": {
            "clips": n_clips,
            "seconds": round(seconds, 1),
            "duration": fmt_hms(seconds),
            "audio_bytes": audio_bytes,
            "audio_files": n_audio_files,
            "audio_missing": n_clips - n_audio_files,
            "audio_keep": round(n_audio_files / n_clips * 100, 1) if n_clips else 0,
            "audio_mb": round(audio_bytes / 1048576, 2),
            "bitrate": bitrate,
            "segs": n_segs,
            "kept_segs": n_kept_segs,
            "junk_segs": n_junk_segs,
            "keep_rate": round(n_kept_segs / n_segs * 100, 1) if n_segs else 0,
            "clip_kept": n_kept,
            "clip_junk": n_junk,
            "clip_empty": n_empty,
            "empty_rate": round(n_empty / n_clips * 100, 1) if n_clips else 0,
            "junk_rate": round(n_junk / n_clips * 100, 1) if n_clips else 0,
            "chars": kept_chars,
            "raw_chars": raw_chars,
            "span_sec": int(span),
            "span": fmt_hms(span),
            "coverage": round(coverage * 100, 1),
            "median_sec": round(median, 1),
            "p90_sec": round(p90, 1),
            "max_sec": round(max(secs_sorted) if secs_sorted else 0, 1),
            "min_sec": round(min(secs_sorted) if secs_sorted else 0, 1),
            "gap_sec": round(total_gap, 1),
            "gap_min": round(total_gap / 60, 1),
            "gap_count": len(gaps),
            "avg_gap": round(sum(g["sec"] for g in gaps) / len(gaps) / 60, 1) if gaps else 0,
            "chars_per_min": round(kept_chars / (seconds / 60), 1) if seconds else 0,
            "avg_line": round(kept_chars / n_kept_segs, 1) if n_kept_segs else 0,
            "noise_rate": round(n_junk_segs / n_segs * 100, 1) if n_segs else 0,
        },
        "hours": hours,
        "hist": hist,
        "gaps": gaps[:8],
        "drop": drop,
        "drop_detail": drop_detail,
        "words": top_words,
        "topics": topics,
        "clips": rows,
        "sessions": sess_stat,
        "summary": summary,
        "hour_ai": hour_ai,
    }


def _hour_ai_from_disk(db_path: Path, day: str, device: str | None,
                       allow_root: bool = True) -> list[dict]:
    """跑批只写全天摘要，小时纪要在 data/hourly/<设备>/<day>_<HH>.md。

    换设备看板时如果 payload 里没有 hours，就从这些文件补，别让面板空着。
    """
    root = db_path.parent / "hourly"
    if device:
        dirs = [root / device]
        # 根目录是「分设备隔离」之前的旧缓存，只有这天仅一台设备时才敢认领
        if allow_root:
            dirs.append(root)
    else:
        dirs = [root]
    found: dict[int, str] = {}
    for d in dirs:
        if not d.exists():
            continue
        for f in sorted(d.glob(f"{day}_*.md")):
            m = re.match(rf"{re.escape(day)}_(\d{{2}})\.md$", f.name)
            if not m:
                continue
            h = int(m.group(1))
            try:
                txt = f.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if txt and h not in found:
                found[h] = txt
    return [{"hour": h, "summary": found[h]} for h in sorted(found)]


def _hms(t: str) -> float:
    try:
        h, m, s = t.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except Exception:
        return 0.0


def _hmsr(t: str, sec: float) -> str:
    v = _hms(t) + sec
    return f"{int(v // 3600) % 24:02d}:{int(v % 3600 // 60):02d}:{int(v % 60):02d}"


def devices_for(day: str, db: Path = DB) -> list[str]:
    conn, _ = load(db)
    try:
        devs = [r[0] for r in conn.execute(
            "SELECT DISTINCT device FROM clips WHERE day=? AND device<>'' ORDER BY device", (day,))]
    finally:
        conn.close()
    order = {"主力机": 0, "备用机": 1}
    return sorted(devs, key=lambda d: (order.get(d, 9), d))


def build(out: Path, db: Path = DB, tpl: Path = TPL, day: str | None = None,
          only_device: str | None = None) -> Path:
    conn, days = load(db)
    day = day or (days[-1] if days else datetime.now().strftime("%Y-%m-%d"))
    conn.close()

    devs = devices_for(day, db)
    if only_device:
        devs = [d for d in devs if d == only_device]
    if not devs:
        devs = [""]

    items = [{"name": d or "默认", "data": analyze(day, db, d or None)} for d in devs]
    compare = []
    for it in items:
        k = it["data"]["kpi"]
        m = it["data"]["meta"]
        compare.append({
            "name": it["name"], "clips": k["clips"], "duration": k["duration"],
            "seconds": k["seconds"], "span": k["span"], "coverage": k["coverage"],
            "kept_segs": k["kept_segs"], "segs": k["segs"], "keep_rate": k["keep_rate"],
            "empty_rate": k["empty_rate"], "chars": k["chars"],
            "audio_mb": k["audio_mb"], "bitrate": k["bitrate"],
            "range": m["range"], "device": m["device"],
        })
    data = {
        "schema": 2,
        "day": day,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "db": str(db),
        "devices": items,
        "compare": compare,
    }

    html = tpl.read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # 文本里万一出现 </script> 会截断脚本块，转义掉
    payload = payload.replace("</", "<\\/")
    html = html.replace("__DATA_JSON__", payload)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")

    # 附带一份纯 JSON，方便别的程序/以后的数据库接入复用
    out.with_suffix(".json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE.parent / "全天录音数据大屏.html"))
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--tpl", default=str(TPL))
    ap.add_argument("--day", help="只分析某一天，默认取库里最近一天")
    ap.add_argument("--device", help="只生成某台设备（默认全部）")
    ap.add_argument("--json-only", action="store_true")
    args = ap.parse_args()

    if args.json_only:
        conn, days = load(Path(args.db))
        day = args.day or (days[-1] if days else datetime.now().strftime("%Y-%m-%d"))
        conn.close()
        d = analyze(day, Path(args.db), args.device)
        p = Path(args.out).with_suffix(".json")
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已导出 {p}")
        return 0

    p = build(Path(args.out), Path(args.db), Path(args.tpl), args.day, args.device)
    d = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
    print(f"已生成 {p}  ({p.stat().st_size/1024:.0f} KB)")
    for it in d["devices"]:
        k = it["data"]["kpi"]
        print(f"  {it['name']}：{k['clips']} 片 / {k['duration']} / {k['segs']} 句"
              f"（保留 {k['kept_segs']}）/ 空结果 {k['clip_empty']} / 覆盖 {k['coverage']}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
