# -*- coding: utf-8 -*-
"""
本地留档库（SQLite）。

为什么要有它：数据原来只有两处 —— `data/transcripts/*.json` 缓存和 `data/publish/*.md`
成稿。缓存会被「重跑覆盖」，成稿只有最终文本，中间过程（哪句被判废、为什么判废）
一旦丢了就找不回来。这里把 **每个片段、每句话、每份日报** 落进一个 SQLite 文件，
并额外存一份原始 JSON 文本，做到「文件没了，库里还有」。

设计约束：
  1. **只增不删**。导入是幂等的，重复跑不会产生重复行，也不会覆盖已有的成稿。
  2. **不动源文件**。所有读写都是单向的：磁盘 → 库，从不反向修改/删除。
  3. **可重建**。库里全是派生数据，删掉库重跑 `--import` 就能从磁盘长回来；
     正因如此，磁盘才是第一现场，库是保险。

用法：
    python db.py --stats              # 看库里有什么
    python db.py --import             # 把 data/ 下的历史数据全量导入（幂等）
    python db.py --day 2026-11-06     # 打印某天的片段与句子
    python db.py --backup             # 手动备份一份（自动保留最近 7 份）
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "data" / "alwaysrec.db"
ID_RE = re.compile(r"(\d{8})_(\d{6})_(\d{4})")
REPORT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:_(.+))?\.(md|json)$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
  clip_id     TEXT PRIMARY KEY,
  device      TEXT NOT NULL DEFAULT '',
  day         TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  seconds     REAL NOT NULL DEFAULT 0,
  audio_path  TEXT NOT NULL DEFAULT '',
  audio_bytes INTEGER NOT NULL DEFAULT 0,
  seg_count   INTEGER NOT NULL DEFAULT 0,
  raw_json    TEXT NOT NULL DEFAULT '',
  source      TEXT NOT NULL DEFAULT 'disk',
  first_seen  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clips_day   ON clips(day, device);
CREATE INDEX IF NOT EXISTS idx_clips_start ON clips(started_at);

CREATE TABLE IF NOT EXISTS segments (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  clip_id     TEXT NOT NULL,
  device      TEXT NOT NULL DEFAULT '',
  day         TEXT NOT NULL,
  seq         INTEGER NOT NULL DEFAULT 0,
  start_s     REAL NOT NULL DEFAULT 0,
  end_s       REAL NOT NULL DEFAULT 0,
  text        TEXT NOT NULL,
  clean_text  TEXT NOT NULL DEFAULT '',
  kept        INTEGER NOT NULL DEFAULT 1,
  drop_reason TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL,
  UNIQUE(clip_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_seg_day ON segments(day, kept);

CREATE TABLE IF NOT EXISTS daily_reports (
  day         TEXT NOT NULL,
  device      TEXT NOT NULL DEFAULT '',
  markdown    TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL DEFAULT '',
  ai_summary  TEXT NOT NULL DEFAULT '',
  clip_count  INTEGER NOT NULL DEFAULT 0,
  seconds     REAL NOT NULL DEFAULT 0,
  line_count  INTEGER NOT NULL DEFAULT 0,
  source_path TEXT NOT NULL DEFAULT '',
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (day, device)
);

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL：看板在读的同时跑批在写，不加这个会「database is locked」
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


# --------------------------------------------------------------- 磁盘 → 数据库

def _clip_start(clip_id: str) -> datetime | None:
    m = ID_RE.search(clip_id)
    if not m:
        return None
    d, t, _ = m.groups()
    try:
        return datetime.strptime(d + t, "%Y%m%d%H%M%S")
    except ValueError:
        return None


def _load_durations(work_dir: Path) -> dict[str, int]:
    f = work_dir / "durations.json"
    if not f.exists():
        return {}
    try:
        return {str(k): int(v) for k, v in json.loads(f.read_text(encoding="utf-8")).items() if v}
    except Exception:
        return {}


def _audio_index(work_dir: Path) -> dict[str, tuple[str, int]]:
    """clip_id → (路径, 字节数)，用来记住「这段音频曾经存在过」。"""
    out: dict[str, tuple[str, int]] = {}
    root = work_dir / "download"
    if not root.exists():
        return out
    for f in root.rglob("*.aac"):
        try:
            out[f.stem] = (str(f), f.stat().st_size)
        except OSError:
            continue
    return out


def _import_transcripts(
    conn: sqlite3.Connection, work_dir: Path, durations: dict[str, int], audio: dict[str, tuple[str, int]]
) -> dict:
    import textclean as tc

    root = work_dir / "transcripts"
    seen = clips = segs = junk = 0
    errors = 0
    if not root.exists():
        return {"clips": 0, "segments": 0, "errors": 0}

    for f in sorted(root.rglob("*.json")):
        seen += 1
        clip_id = f.stem
        start = _clip_start(clip_id)
        if not start:
            continue
        dev = "" if f.parent == root else f.parent.name

        try:
            raw = f.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception:
            errors += 1
            continue
        if not isinstance(data, list):
            continue

        end_max = 0.0
        for s in data:
            try:
                end_max = max(end_max, float(s.get("end", 0)))
            except (TypeError, ValueError):
                pass

        seconds = durations.get(clip_id, 0) / 1000.0 or end_max
        apath, abytes = audio.get(clip_id, ("", 0))

        conn.execute(
            """
            INSERT INTO clips (clip_id, device, day, started_at, seconds, audio_path,
                               audio_bytes, seg_count, raw_json, source, first_seen, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,'disk',?,?)
            ON CONFLICT(clip_id) DO UPDATE SET
                seconds     = MAX(clips.seconds, excluded.seconds),
                audio_path  = CASE WHEN excluded.audio_path <> '' THEN excluded.audio_path ELSE clips.audio_path END,
                audio_bytes = MAX(clips.audio_bytes, excluded.audio_bytes),
                seg_count   = excluded.seg_count,
                raw_json    = CASE WHEN excluded.raw_json <> '' THEN excluded.raw_json ELSE clips.raw_json END,
                updated_at  = excluded.updated_at
            """,
            (clip_id, dev, start.strftime("%Y-%m-%d"), start.isoformat(sep=" "),
             seconds, apath, abytes, len(data), raw, now(), now()),
        )
        clips += 1

        # 片段是派生数据：整段替换，避免重转写后新旧句子混在一起
        conn.execute("DELETE FROM segments WHERE clip_id = ?", (clip_id,))
        for i, s in enumerate(data):
            text = (s.get("text") or "").strip()
            if not text:
                continue
            clean = tc.clean(text)
            reason = tc.junk_reason(text, seconds)
            try:
                st, en = float(s.get("start", 0)), float(s.get("end", 0))
            except (TypeError, ValueError):
                st = en = 0.0
            conn.execute(
                """
                INSERT OR REPLACE INTO segments
                    (clip_id, device, day, seq, start_s, end_s, text, clean_text,
                     kept, drop_reason, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (clip_id, dev, start.strftime("%Y-%m-%d"), i, st, en, text, clean,
                 0 if reason else 1, reason or "", now()),
            )
            segs += 1
            junk += 1 if reason else 0

    return {"clips": clips, "segments": segs, "junk": junk, "errors": errors, "files": seen}


def _ai_summary(md: str) -> str:
    """从成稿里抠出「## 二、AI 摘要」这一节，方便库里直接查。"""
    m = re.search(r"##\s*二、AI 摘要\s*(.*?)(?=\n##\s)", md, re.S)
    return m.group(1).strip() if m else ""


def _import_reports(conn: sqlite3.Connection, work_dir: Path, out_dir: Path | None) -> int:
    n = 0
    dirs: list[Path] = [work_dir / "publish"]
    if out_dir and out_dir.exists():
        dirs.append(out_dir)
    for d in dirs:
        if not d.exists():
            continue
        for f in sorted(d.iterdir()):
            m = REPORT_RE.match(f.name)
            if not m:
                continue
            day, dev = m.group(1), (m.group(2) or "")
            try:
                body = f.read_text(encoding="utf-8")
            except Exception:
                continue

            md = body if f.suffix == ".md" else ""
            payload = body if f.suffix == ".json" else ""
            ai = _ai_summary(md) if md else ""
            if payload:
                try:
                    j = json.loads(payload)
                    ai = ai or str(j.get("summary") or j.get("ai_summary") or "")
                except Exception:
                    pass
            exec_ = conn.execute(
                "SELECT markdown, payload_json, ai_summary, updated_at FROM daily_reports"
                " WHERE day=? AND device=?",
                (day, dev),
            ).fetchone()

            # 库里的这份比文件新，说明是刚跑批写进去的成稿，不能让盘上的旧文件覆盖回去。
            # 反面教材：2026-11-06_备用机.md 只有 9 字节的空壳，一导入就把完整成稿盖没了。
            try:
                mtime = datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            except OSError:
                mtime = ""
            if exec_ and exec_["updated_at"] and mtime and exec_["updated_at"] > mtime:
                continue

            # 已有成稿不覆盖成空串：# md 与 # json 是两条记录合并写入
            keep_md = (exec_["markdown"] if exec_ else "") if not md else md
            keep_payload = (exec_["payload_json"] if exec_ else "") if not payload else payload
            keep_ai = ai or (exec_["ai_summary"] if exec_ else "")

            conn.execute(
                """
                INSERT INTO daily_reports
                    (day, device, markdown, payload_json, ai_summary,
                     clip_count, seconds, line_count, source_path, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(day, device) DO UPDATE SET
                    markdown     = excluded.markdown,
                    payload_json = excluded.payload_json,
                    ai_summary   = excluded.ai_summary,
                    source_path  = excluded.source_path,
                    updated_at   = excluded.updated_at
                """,
                (day, dev, keep_md, keep_payload, keep_ai, 0, 0.0, 0, str(f), now()),
            )
            n += 1

    # 用 clips/segments 回填统计，保证日报上的「片段数/时长/句数」和明细一致
    conn.execute(
        """
        UPDATE daily_reports SET
          clip_count = (SELECT COUNT(*) FROM clips WHERE day = daily_reports.day
                        AND (daily_reports.device = '' OR device = daily_reports.device)),
          seconds    = (SELECT COALESCE(SUM(seconds),0) FROM clips WHERE day = daily_reports.day
                        AND (daily_reports.device = '' OR device = daily_reports.device)),
          line_count = (SELECT COUNT(*) FROM segments WHERE day = daily_reports.day AND kept = 1
                        AND (daily_reports.device = '' OR device = daily_reports.device))
        """
    )
    return n


def _import_daily_summaries(conn: sqlite3.Connection, work_dir: Path) -> int:
    """把 data/daily/**/*.md（AI 摘要缓存）也并进库。

    它是成稿之外的独立副本：万一 publish 目录被清掉，摘要还能从这儿找回来。
    只填空位，不覆盖已有内容。
    """
    root = work_dir / "daily"
    if not root.exists():
        return 0
    n = 0
    for f in sorted(root.rglob("*.md")):
        m = REPORT_RE.match(f.name)
        if not m:
            continue
        day = m.group(1)
        dev = "" if f.parent == root else f.parent.name
        try:
            body = f.read_text(encoding="utf-8").strip()
        except Exception:
            continue
        if not body:
            continue
        row = conn.execute(
            "SELECT ai_summary FROM daily_reports WHERE day=? AND device=?", (day, dev)
        ).fetchone()
        if row and (row["ai_summary"] or "").strip():
            continue
        conn.execute(
            """
            INSERT INTO daily_reports (day, device, markdown, payload_json, ai_summary,
                                       clip_count, seconds, line_count, source_path, updated_at)
            VALUES (?,?,?,?,?,0,0,0,?,?)
            ON CONFLICT(day, device) DO UPDATE SET
                ai_summary = excluded.ai_summary, updated_at = excluded.updated_at
            """,
            (day, dev, "", "", body, str(f), now()),
        )
        n += 1
    return n


def import_disk(work_dir: Path | str = HERE / "data", out_dir: Path | str | None = None,
                db_path: Path | str = DEFAULT_DB) -> dict:
    """把 data/ 下的转写缓存、音频清单、成稿全量并进库。幂等，可反复跑。"""
    work_dir = Path(work_dir)
    out_dir = Path(out_dir) if out_dir else work_dir.parent / "output"
    durations = _load_durations(work_dir)
    audio = _audio_index(work_dir)

    conn = connect(db_path)
    try:
        with conn:
            seg = _import_transcripts(conn, work_dir, durations, audio)
            rep = _import_reports(conn, work_dir, out_dir)
            _import_daily_summaries(conn, work_dir)
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('last_import', ?)", (now(),)
            )
        seg["reports"] = rep
        return seg
    finally:
        conn.close()


# ------------------------------------------------------------------- 写入接口

def upsert_report(
    day: str,
    device: str,
    markdown: str,
    payload: dict | None = None,
    ai_summary: str = "",
    clip_count: int = 0,
    seconds: float = 0.0,
    line_count: int = 0,
    db_path: Path | str = DEFAULT_DB,
) -> None:
    """跑批生成日报后立刻写库，不依赖下一次 --import。"""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO daily_reports
                    (day, device, markdown, payload_json, ai_summary,
                     clip_count, seconds, line_count, source_path, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(day, device) DO UPDATE SET
                    markdown=excluded.markdown, payload_json=excluded.payload_json,
                    ai_summary=excluded.ai_summary, clip_count=excluded.clip_count,
                    seconds=excluded.seconds, line_count=excluded.line_count,
                    updated_at=excluded.updated_at
                """,
                (day, device, markdown,
                 json.dumps(payload, ensure_ascii=False) if payload else "",
                 ai_summary, clip_count, seconds, line_count, "", now()),
            )
    finally:
        conn.close()


def backup(keep: int = 7, db_path: Path | str = DEFAULT_DB) -> Path | None:
    """每天留一份快照，只保留最近 keep 份。库本身坏了还能回到昨天。"""
    p = Path(db_path)
    if not p.exists():
        return None
    bdir = p.parent / "db_backup"
    bdir.mkdir(parents=True, exist_ok=True)
    target = bdir / f"alwaysrec-{datetime.now():%Y%m%d}.db"
    if target.exists():
        return target
    conn = sqlite3.connect(str(p))
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()
    olds = sorted(bdir.glob("alwaysrec-*.db"))
    for f in olds[:-keep]:
        try:
            f.unlink()
        except OSError:
            pass
    return target


# --------------------------------------------------------------------- 查询

def stats(db_path: Path | str = DEFAULT_DB) -> dict:
    conn = connect(db_path)
    try:
        q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
        return {
            "clips": q("SELECT COUNT(*) FROM clips"),
            "seconds": q("SELECT COALESCE(SUM(seconds),0) FROM clips"),
            "segments": q("SELECT COUNT(*) FROM segments"),
            "kept": q("SELECT COUNT(*) FROM segments WHERE kept=1"),
            "junk": q("SELECT COUNT(*) FROM segments WHERE kept=0"),
            "days": q("SELECT COUNT(DISTINCT day) FROM clips"),
            "reports": q("SELECT COUNT(*) FROM daily_reports"),
            "first_day": q("SELECT MIN(day) FROM clips") or "",
            "last_day": q("SELECT MAX(day) FROM clips") or "",
            "last_import": q("SELECT value FROM meta WHERE key='last_import'") or "",
        }
    finally:
        conn.close()


def day_detail(day: str, db_path: Path | str = DEFAULT_DB) -> list[sqlite3.Row]:
    conn = connect(db_path)
    try:
        return conn.execute(
            """
            SELECT s.day, s.device, s.start_s, s.text, s.clean_text, s.kept, s.drop_reason, c.started_at
            FROM segments s JOIN clips c ON c.clip_id = s.clip_id
            WHERE s.day = ? ORDER BY c.started_at, s.seq
            """,
            (day,),
        ).fetchall()
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--day")
    ap.add_argument("--work-dir", default=str(HERE / "data"))
    ap.add_argument("--out-dir", default=str(HERE / "output"))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()

    if args.do_import:
        r = import_disk(args.work_dir, args.out_dir, args.db)
        print(f"导入完成：{r['clips']} 片 / {r['segments']} 句"
              f"（判废 {r.get('junk', 0)}）/ {r['reports']} 份日报"
              f"{'，解析失败 ' + str(r['errors']) + ' 个' if r.get('errors') else ''}")
        b = backup(db_path=args.db)
        if b:
            print(f"已备份：{b}")

    if args.backup:
        b = backup(db_path=args.db)
        print(f"已备份：{b}" if b else "库还不存在，跳过")

    if args.day:
        rows = day_detail(args.day, args.db)
        keep = [r for r in rows if r["kept"]]
        print(f"{args.day}：{len(rows)} 句，保留 {len(keep)}，判废 {len(rows) - len(keep)}")
        for r in keep:
            # 库里存的是「片段开始时间 + 句内偏移」，直接打印会整片一个时间戳
            try:
                ts = datetime.fromisoformat(r["started_at"]) + timedelta(seconds=r["start_s"] or 0)
                stamp = ts.strftime("%H:%M:%S")
            except (ValueError, TypeError):
                stamp = (r["started_at"] or "")[11:]
            print(f"  {stamp}  {r['clean_text'] or r['text']}")

    if args.stats or not (args.do_import or args.backup or args.day):
        s = stats(args.db)
        mins = s["seconds"] / 60
        print(f"库：{args.db}")
        print(f"  片段 {s['clips']} 个，共 {mins:.1f} 分钟（{s['first_day']} ~ {s['last_day']}）")
        print(f"  句子 {s['segments']} 条：保留 {s['kept']}，判废 {s['junk']}")
        print(f"  日报 {s['reports']} 份，覆盖 {s['days']} 天")
        print(f"  上次导入：{s['last_import'] or '（还没导入过）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
