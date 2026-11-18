# -*- coding: utf-8 -*-
"""
录音后处理管线
==============
    收集片段 → 转写 → 合并成时间线 →（可选）LLM 摘要 → 输出 Markdown

用法：
    python pipeline.py --local D:/some/rec_dir      # 处理本地目录
    python pipeline.py --pan                        # 从百度网盘拉取并处理
    python pipeline.py --pan --date 2026-11-06      # 只处理某一天
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import asr as asr_mod
import db as db_mod
import llm
import publish as publish_mod
import summary
import textclean as tc

ID_RE = re.compile(r"(\d{8})_(\d{6})_(\d{4})")
HERE = Path(__file__).resolve().parent


@dataclass
class Clip:
    path: Path
    clip_id: str
    start: datetime
    duration_ms: int = 0
    # 设备名，对应网盘上的子目录；空字符串表示老布局（所有设备混在一起）
    device: str = ""

    @property
    def seconds(self) -> float:
        return self.duration_ms / 1000.0


def load_config(path: Path) -> dict:
    if not path.exists():
        example = path.with_name("config.example.json")
        raise SystemExit(
            f"缺少 {path.name}\n"
            f"请先复制模板：cp {example.name} {path.name}\n"
            f"再填入你自己的凭据（config.json 已被 .gitignore 忽略，不会提交）"
        )
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def probe_duration_ms(path: Path) -> int:
    """
    没有 .meta 时（网盘上只存了 aac），直接读音频容器拿时长。
    av 的 duration 单位是微秒。
    """
    try:
        import av
        import avcompat  # noqa: F401

        with av.open(str(path)) as c:
            if c.duration:
                return int(c.duration / 1000)
    except Exception:
        pass
    return 0


def parse_clip(path: Path) -> Clip | None:
    m = ID_RE.search(path.name)
    if not m:
        return None
    d, t, _rand = m.groups()
    try:
        start = datetime.strptime(d + t, "%Y%m%d%H%M%S")
    except ValueError:
        return None

    duration = 0
    meta = path.with_suffix(".meta")
    if meta.exists():
        for line in meta.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("durationMs="):
                try:
                    duration = int(line.split("=", 1)[1])
                except ValueError:
                    pass
    if duration == 0:
        duration = probe_duration_ms(path)

    return Clip(path=path, clip_id=path.stem, start=start, duration_ms=duration)


def collect_local(src: str) -> list[Clip]:
    root = Path(src)
    clips = [c for p in sorted(root.rglob("*.aac")) if (c := parse_clip(p))]
    return sorted(clips, key=lambda c: c.start)


def collect_pan(
    cfg: dict,
    work_dir: Path,
    date_filter: str | None = None,
    devices: list[str] | None = None,
) -> list[Clip]:
    from baidu_pan import BaiduPan

    pan = BaiduPan(cfg["baidu"]["cookie_file"])
    remote_root = cfg["baidu"]["remote_dir"].rstrip("/")
    local_root = work_dir / "download"
    local_root.mkdir(parents=True, exist_ok=True)

    days_filter = date_filter
    entries = pan.list_dir(remote_root)

    # 网盘布局有两种，都要兼容：
    #   新：/录音记录/<设备>/2026-11-06/*.aac
    #   旧：/录音记录/2026-11-06/*.aac        （所有设备混在一起）
    device_dirs: list[str] = []
    legacy_days: list[str] = []
    for it in entries:
        if not it.get("isdir"):
            continue
        name = it.get("server_filename", "")
        if name.startswith("_"):  # _状态 之类的辅助目录
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
            legacy_days.append(name)
        else:
            device_dirs.append(name)

    # (设备名, 远程目录, 本地目录)；设备名空字符串代表旧布局
    targets: list[tuple[str, str, Path]] = []
    for dev in sorted(device_dirs):
        if devices and dev not in devices:
            continue
        if days_filter:
            days = [days_filter]
        else:
            try:
                days = [
                    d["server_filename"]
                    for d in pan.list_dir(f"{remote_root}/{dev}")
                    if d.get("isdir") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d["server_filename"])
                ]
            except Exception as e:
                print(f"  [跳过] {dev}: {e}")
                continue
        for day in sorted(days):
            targets.append((dev, f"{remote_root}/{dev}/{day}", local_root / dev / day))

    for day in sorted(legacy_days if not days_filter else [days_filter]):
        # 旧布局（<根>/<日期>/）里的音频其实只可能来自最早那台手机，
        # 用 config 的 legacy_device 认领，否则它会被算成「无主」，按设备统计时凭空消失。
        legacy_dev = (cfg.get("baidu") or {}).get("legacy_device") or ""
        if devices and legacy_dev not in devices:
            break
        targets.append((legacy_dev, f"{remote_root}/{day}", local_root / day))

    clips: list[Clip] = []
    for dev, remote_day, local_day in targets:
        try:
            items = pan.list_dir(remote_day)
        except Exception as e:
            # errno=-9 = 目录不存在。回看窗口里昨天/前天没有目录很正常，不用刷屏
            if "errno=-9" not in str(e):
                print(f"  [跳过] {remote_day}: {e}")
            continue

        local_day.mkdir(parents=True, exist_ok=True)
        tag = dev or "旧数据"

        for it in items:
            name = it.get("server_filename", "")
            if not (name.endswith(".aac") or name.endswith(".txt")):
                continue
            local_file = local_day / name
            if not local_file.exists():
                print(f"  下载 {tag}/{local_day.name}/{name} ...", end="", flush=True)
                try:
                    pan.download(f"{remote_day}/{name}", str(local_file))
                    print(" ok")
                except Exception as e:
                    print(f" 失败: {e}")
                    continue
            if not name.endswith(".aac"):
                continue
            c = parse_clip(local_file)
            if c:
                c.device = dev
                clips.append(c)

    return sorted(clips, key=lambda c: c.start)


def load_cached(
    cache_dir: Path, clip_id: str, device: str = ""
) -> list[asr_mod.Segment] | None:
    # 先找设备子目录，再回落到根目录（老版本的缓存都平铺在根目录）
    candidates = [cache_dir / f"{clip_id}.json"]
    if device:
        candidates.insert(0, cache_dir / device / f"{clip_id}.json")

    for f in candidates:
        if not f.exists():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            return [asr_mod.Segment(s["start"], s["end"], s["text"]) for s in data]
        except Exception:
            return None
    return None


def save_cached(
    cache_dir: Path, clip_id: str, segs: list[asr_mod.Segment], device: str = ""
) -> None:
    target = cache_dir / device if device else cache_dir
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{clip_id}.json").write_text(
        json.dumps([s.__dict__ for s in segs], ensure_ascii=False, indent=1),
        encoding="utf-8",
    )


def read_companion(clip: Clip) -> list[asr_mod.Segment] | None:
    """
    手机端转写完会把同名 .txt 一起传上来。
    有它就直接用，不再调一次 ASR —— 同一段音频花两份钱没有意义。
    空 txt 代表手机侧确认"这段没人说话"，也是有效结论。
    """
    f = clip.path.with_suffix(".txt")
    if not f.exists():
        return None
    try:
        txt = f.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return None
    if not txt:
        return []
    return [asr_mod.Segment(0.0, clip.seconds, txt)]


MAX_ASR_ATTEMPTS = 5
# 第 1..5 次失败后的等待（分钟）：5m / 30m / 2h / 12h / 24h
ASR_BACKOFF_MIN = (5, 30, 120, 720, 1440)


def failed_dir(cache_dir: Path) -> Path:
    """
    ASR 失败记录目录。

    刻意放在 transcripts 的**同级**而不是里面：`collect_cached()` 会
    `rglob("*.json")`，把 _failed 里的记录当成转写缓存解析。
    """
    d = cache_dir.parent / "_failed"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _failed_path(cache_dir: Path, clip: Clip) -> Path:
    stem = f"{clip.clip_id}.{clip.device}" if clip.device else clip.clip_id
    return failed_dir(cache_dir) / f"{stem}.json"


def load_failure(cache_dir: Path, clip: Clip) -> dict:
    p = _failed_path(cache_dir, clip)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def asr_deferred(cache_dir: Path, clip: Clip) -> bool:
    """还没到退避时间、或已经转人工的片段：本轮直接跳过。"""
    rec = load_failure(cache_dir, clip)
    if not rec:
        return False
    if int(rec.get("attempts", 0)) >= MAX_ASR_ATTEMPTS:
        return True
    return time.time() < float(rec.get("next_retry_at", 0) or 0)


def note_asr_failure(cache_dir: Path, clip: Clip, err: Exception) -> dict:
    """
    记一次失败，返回写进文件的记录。

    0.6.1 之前 `except` 分支只 `print + continue`，于是 60 秒一轮的 sync
    会把同一个失败片段无限重跑（每次都重新计费）；写空缓存又会永久丢内容。
    现在记账退避，到上限标 gave_up 转人工，既不丢内容也不烧钱。
    """
    rec = load_failure(cache_dir, clip)
    n = int(rec.get("attempts", 0)) + 1
    wait = ASR_BACKOFF_MIN[min(n, len(ASR_BACKOFF_MIN)) - 1]
    rec.update(
        {
            "clip": clip.clip_id,
            "device": clip.device,
            "attempts": n,
            "last_error": f"{type(err).__name__}: {err}"[:300],
            "next_retry_at": time.time() + wait * 60,
            "next_retry_at_text": (
                datetime.now() + timedelta(minutes=wait)
            ).strftime("%Y-%m-%d %H:%M:%S"),
            "gave_up": n >= MAX_ASR_ATTEMPTS,
        }
    )
    try:
        _failed_path(cache_dir, clip).write_text(
            json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError:
        pass
    return rec


def clear_failure(cache_dir: Path, clip: Clip) -> None:
    try:
        _failed_path(cache_dir, clip).unlink()
    except OSError:
        pass


def count_failed(cache_dir: Path) -> int:
    """转人工（gave_up）的片段数，给看板/日志用。"""
    n = 0
    for f in failed_dir(cache_dir).glob("*.json"):
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("gave_up"):
                n += 1
        except Exception:
            continue
    return n


def build_timeline(
    clips: list[Clip],
    transcriber,
    cache_dir: Path,
    dropped_stats: dict | None = None,
) -> tuple[list[tuple[datetime, str]], int, int]:
    """
    返回 (时间线, 命中缓存数, 实际转写数)。

    转写结果按片段 id 落缓存，重跑不再调 API —— 否则每次调参都要重花钱。

    逐句过一遍 [textclean]：折叠「嗯嗯嗯」、丢掉整句只有语气词的片段。
    判废原因记在 dropped_stats 里，跑完打印一行，方便判断阈值是不是太狠。

    失败不写缓存、也不当成空结论：记在 `_failed/` 里按退避重试（见 [note_asr_failure]）。
    """
    lines: list[tuple[datetime, str]] = []
    hits = news = 0
    stats = dropped_stats if dropped_stats is not None else {}
    stats.setdefault("junk", 0)
    stats.setdefault("by_reason", {})

    print(f"共 {len(clips)} 片")
    deferred = 0
    for i, clip in enumerate(clips, 1):
        # 退避窗口内 / 已转人工的，本轮不碰：60 秒一轮的 sync 否则就是无限重试
        if asr_deferred(cache_dir, clip):
            deferred += 1
            continue
        segs = load_cached(cache_dir, clip.clip_id, clip.device)
        if segs is not None:
            hits += 1
        else:
            segs = read_companion(clip)
            if segs is not None:
                save_cached(cache_dir, clip.clip_id, segs, clip.device)
                clear_failure(cache_dir, clip)
                hits += 1
            else:
                print(f"  [{i}/{len(clips)}] {clip.clip_id} ...", end="", flush=True)
                try:
                    segs = transcriber.transcribe(str(clip.path))
                except Exception as e:
                    rec = note_asr_failure(cache_dir, clip, e)
                    if rec["gave_up"]:
                        print(f" 失败，已转人工（{rec['attempts']} 次）: {e}")
                    else:
                        print(
                            f" 失败（{rec['attempts']}/{MAX_ASR_ATTEMPTS}，"
                            f"下次 {rec['next_retry_at_text']}）: {e}"
                        )
                    continue
                save_cached(cache_dir, clip.clip_id, segs, clip.device)
                clear_failure(cache_dir, clip)
                news += 1
                print(f" {len(segs)} 句" if segs else " 空")

        for s in segs:
            text = (s.text or "").strip()
            if not text:
                continue
            reason = tc.junk_reason(text, clip.seconds)
            if reason:
                stats["junk"] += 1
                key = reason.split("(")[0]
                stats["by_reason"][key] = stats["by_reason"].get(key, 0) + 1
                continue
            lines.append((clip.start + timedelta(seconds=s.start), tc.clean(text)))

    if deferred:
        print(f"跳过 {deferred} 片（退避中或已转人工，见 {failed_dir(cache_dir)}）")
    stuck = count_failed(cache_dir)
    if stuck and (deferred or news):
        print(f"⚠️ 累计 {stuck} 片转人工，需换引擎或人工处理：{failed_dir(cache_dir)}")
    if hits:
        print(f"复用缓存 {hits} 片，新转写 {news} 片")

    lines.sort(key=lambda x: x[0])
    return lines, hits, news


def normalize(text: str) -> str:
    """Whisper 中文偶尔吐繁体，统一转简体，否则检索和阅读都别扭。"""
    try:
        from zhconv import convert

        return convert(text, "zh-cn")
    except Exception:
        return text


_PUNCT_ONLY = re.compile(r"^[\s\W_]+$", re.UNICODE)


def is_punct_only(text: str) -> bool:
    """剔除只有一个句号/省略号这类纯标点输出。"""
    return bool(_PUNCT_ONLY.match(text.strip()))


def collapse_repeats(lines: list[tuple[datetime, str]], threshold: int = 3):
    """
    连续同一句出现 >= threshold 次，判定为重复幻觉，只保留第一条。

    Whisper 在纯噪声段会发生"卡带"，例如把一句无意义的话重复七八遍，
    这类内容 compression_ratio 有时拦不住，必须在句子层面兜一层。
    """
    out: list[tuple[datetime, str]] = []
    i, n = 0, len(lines)
    while i < n:
        j = i
        while j + 1 < n and lines[j + 1][1] == lines[i][1]:
            j += 1
        run = j - i + 1
        out.append(lines[i])
        if run < threshold:
            out.extend(lines[i + 1 : j + 1])
        i = j + 1
    return out


def render_markdown(
    day: str,
    clips: list[Clip],
    lines: list[tuple[datetime, str]],
    ai_summary: str | None = None,
    ai_error: str = "",
    estimated: bool = False,
    device: str = "",
) -> str:
    total = sum(c.seconds for c in clips)
    hours, rem = divmod(int(total), 3600)
    mins = rem // 60
    # 不足 1 分钟时也要给出秒数，否则概览会显示「0 分」
    if hours:
        dur = f"{hours} 小时 {mins} 分"
    elif mins:
        dur = f"{mins} 分 {rem % 60} 秒"
    else:
        dur = f"{int(total)} 秒"

    out = [f"# {day} 录音纪要" + (f"（{device}）" if device else ""), ""]
    out.append("## 一、概览")
    out.append("")
    if device:
        out.append(f"- 设备：{device}")
    out.append(f"- 片段数：{len(clips)}")
    out.append(f"- 录音总时长：{dur}{'（估算）' if estimated else ''}")
    if clips:
        out.append(f"- 时间范围：{clips[0].start:%H:%M:%S} ~ {clips[-1].start:%H:%M:%S}")
    out.append(f"- 有效语句：{len(lines)} 句")
    out.append("")

    out.append("## 二、AI 摘要")
    out.append("")
    if ai_summary:
        out.append(ai_summary.strip())
    elif ai_error:
        out.append(f"（未生成：{ai_error}）")
    else:
        out.append("（未生成：内容太少或 llm.enabled=false）")
    out.append("")

    out.append("## 三、时间线")
    out.append("")

    last_hour = None
    for ts, text in lines:
        h = ts.strftime("%Y-%m-%d %H")
        if h != last_hour:
            out.append(f"### {ts:%H}:00")
            out.append("")
            last_hour = h
        out.append(f"**{ts:%H:%M:%S}**　{text}")
        out.append("")

    out.append("---")
    out.append("")
    out.append(f"*由 AlwaysRec 后处理管线生成 · {datetime.now():%Y-%m-%d %H:%M}*")
    return "\n".join(out)


def clip_time(clip_id: str) -> datetime | None:
    """从 20261106_114547_1466 这样的片段名还原开始时间。"""
    try:
        p = clip_id.split("_")
        return datetime.strptime(p[0] + p[1], "%Y%m%d%H%M%S")
    except Exception:
        return None


def load_durations(work_dir: Path) -> dict[str, int]:
    """data/durations.json：clip_id → 毫秒。音频删了也能保住真实时长。"""
    f = work_dir / "durations.json"
    if not f.exists():
        return {}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        return {str(k): int(v) for k, v in d.items() if v}
    except Exception:
        # 半截 JSON 不能直接当空 dict：下一轮 save 会从 {} 重建，
        # 把此前几百条真实时长一次性抹掉且无法恢复。备份后告警。
        try:
            f.replace(f.with_suffix(".json.corrupt"))
            print("[pipeline] durations.json 解析失败，已备份为 .corrupt", flush=True)
        except Exception:
            pass
        return {}


def save_durations(work_dir: Path, clips: list[Clip]) -> None:
    """把本轮的真实时长并进 durations.json（只增不减）。"""
    if not clips:
        return
    d = load_durations(work_dir)
    changed = False
    for c in clips:
        if c.duration_ms and d.get(c.clip_id) != c.duration_ms:
            d[c.clip_id] = c.duration_ms
            changed = True
    if not changed:
        return
    f = work_dir / "durations.json"
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(f)          # 原子替换，避免并发读到半截 JSON


def collect_cached(
    cache_dir: Path, device: str | None = None
) -> tuple[list[Clip], list[tuple[datetime, str]]]:
    """只读 data/transcripts/*.json 重建 clips 与时间线，不碰音频。

    音频传完就删、或换机器只剩缓存时，靠这个仍能重新生成 Markdown。
    时长优先取 data/durations.json 的真实值，缺失才用「最后一句 end」估算。

    缓存按设备分子目录（data/transcripts/<设备>/）：
        device=None     读全部（含老版本平铺在根目录的）
        device=""       只读根目录（老缓存，没有设备信息）
        device="主力机"  只读该设备目录
    """
    known = load_durations(cache_dir.parent)
    if device is None:
        files = sorted(cache_dir.rglob("*.json"))
    else:
        files = sorted((cache_dir / device).glob("*.json")) if device else sorted(
            cache_dir.glob("*.json")
        )

    clips: list[Clip] = []
    lines: list[tuple[datetime, str]] = []
    for f in files:
        dev = "" if f.parent == cache_dir else f.parent.name
        if device is not None and dev != device:
            continue
        start = clip_time(f.stem)
        if not start:
            continue
        try:
            segs = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(segs, list):
            continue
        end_max = 0.0
        parsed: list[tuple[float, str]] = []
        for s in segs:
            try:
                st = float(s.get("start", 0))
                en = float(s.get("end", 0))
            except Exception:
                continue
            end_max = max(end_max, en)
            t = (s.get("text") or "").strip()
            if t:
                parsed.append((st, t))
        dur = known.get(f.stem) or int(end_max * 1000)
        # 和 build_timeline 用同一套清洗/判废，否则「从缓存重建」会跟正常跑批对不上
        for st, t in parsed:
            if tc.junk_reason(t, dur / 1000.0):
                continue
            lines.append((start + timedelta(seconds=st), tc.clean(t)))
        clips.append(Clip(path=f, clip_id=f.stem, start=start, duration_ms=dur, device=dev))

    clips.sort(key=lambda c: c.start)
    lines.sort(key=lambda x: x[0])
    return clips, lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", help="处理本地目录")
    ap.add_argument("--pan", action="store_true", help="从百度网盘拉取")
    ap.add_argument("--from-cache", action="store_true",
                    help="只用 data/transcripts 缓存重建 Markdown（不转写、不需音频）")
    ap.add_argument("--date", help="只处理某一天，格式 2026-11-06")
    ap.add_argument("--devices", help="只处理这些设备，逗号分隔，如 主力机,备用机")
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 片，用于试跑")
    ap.add_argument("--no-publish", action="store_true",
                    help="只出本地结果，不回写网盘（试跑/部分数据时用，避免手机读到残缺摘要）")
    args = ap.parse_args()
    dev_filter = [d.strip() for d in (args.devices or "").split(",") if d.strip()]

    cfg = load_config(Path(args.config))
    work_dir = Path(cfg["work_dir"]).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir = Path(cfg["output_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = work_dir / "transcripts"
    estimated = False

    if args.from_cache:
        clips, _ = collect_cached(cache_dir)
        if not clips:
            print(f"{cache_dir} 里没有可用缓存")
            return 1
        estimated = not (work_dir / "durations.json").exists()
        print(f"从缓存重建：{len(clips)} 片"
              f"{'（时长按转写末尾估算）' if estimated else '（时长取自 durations.json）'}")
        transcriber = None
    else:
        if args.local:
            clips = collect_local(args.local)
        elif args.pan:
            clips = collect_pan(cfg, work_dir, args.date, dev_filter or None)
        else:
            ap.error("需要 --local <目录>、--pan 或 --from-cache")

        if not clips:
            print("没有找到可处理的录音片段")
            return 1

        if args.limit:
            clips = clips[: args.limit]

        print(f"共 {len(clips)} 片，总时长 {sum(c.seconds for c in clips)/60:.1f} 分钟")

        transcriber = asr_mod.build(cfg["asr"])

    # 按设备分组：两台手机同时录同一个房间，合并统计会把同一段话算两遍，
    # 而且回写时只能有一份 _摘要，谁后写谁覆盖 —— 所以从解析到回写全程分开。
    groups: dict[str, list[Clip]] = {}
    for c in clips:
        groups.setdefault(c.device, []).append(c)
    if dev_filter:
        groups = {k: v for k, v in groups.items() if k in dev_filter}
    if not groups:
        print("没有匹配的设备")
        return 1

    multi = len(groups) > 1

    for dev in sorted(groups):
        dev_clips = groups[dev]
        tag = dev or "（未分设备）"
        if multi:
            print(f"\n===== {tag}：{len(dev_clips)} 片 =====")

        timed_stats: dict = {}
        if args.from_cache:
            _, lines = collect_cached(cache_dir, device=dev)
        else:
            lines, _hits, _news = build_timeline(
                dev_clips, transcriber, cache_dir, timed_stats
            )
            save_durations(work_dir, dev_clips)   # 留住真实时长，日后 --from-cache 不失真
        if timed_stats.get("junk"):
            detail = "、".join(f"{k} {v}" for k, v in timed_stats["by_reason"].items())
            print(f"已丢弃无内容片段 {timed_stats['junk']} 句（{detail}）")

        raw_count = len(lines)
        lines = [(ts, normalize(t)) for ts, t in lines]
        lines = [(ts, t) for ts, t in lines if t and not is_punct_only(t)]
        lines = collapse_repeats(lines)
        if raw_count != len(lines):
            print(f"去除重复幻觉 {raw_count - len(lines)} 条")

        dropped = getattr(transcriber, "dropped", [])
        if dropped:
            print(f"\n已过滤 {len(dropped)} 条幻觉/噪声：")
            for reason, snippet in dropped[:12]:
                print(f"   [{reason}] {snippet}")

        # 按天拆分输出
        by_day: dict[str, list] = {}
        for ts, text in lines:
            by_day.setdefault(ts.strftime("%Y-%m-%d"), []).append((ts, text))
        if not by_day:
            print(f"{tag} 没有有效语句，跳过")
            continue

        for day, day_lines in sorted(by_day.items()):
            day_clips = [c for c in dev_clips if c.start.strftime("%Y-%m-%d") == day]
            # AI 摘要：stamp=0 表示每次跑批都重算（内容可能变），失败不阻塞产出
            ai_summary = summary.daily(day, day_lines, 0, device=dev)
            ai_error = "" if ai_summary else (llm.last_error() or "")
            if ai_summary:
                print(f"{day} AI 摘要：{len(ai_summary)} 字")
            else:
                print(f"{day} AI 摘要未生成：{ai_error or '内容太少'}")
            md = render_markdown(
                day, day_clips, day_lines, ai_summary, ai_error, estimated, device=dev
            )
            target = out_dir / (f"{day}_{dev}.md" if multi else f"{day}.md")
            target.write_text(md, encoding="utf-8")
            print(f"\n已生成 {target}")

            payload = None
            # 回写网盘供 App 读取：失败只提示，不影响本地文件
            if args.no_publish:
                print("（--no-publish：跳过网盘回写）")
            else:
                try:
                    hours = publish_mod.load_hours(day, work_dir / "hourly", dev)
                    payload = publish_mod.build_payload(
                        day,
                        day_clips,
                        day_lines,
                        ai_summary,
                        hours,
                        llm.model_in_use("daily"),
                        device=dev,
                    )
                    remote = publish_mod.publish(cfg, day, payload, md, device=dev)
                    if remote.get("json"):
                        print(f"已回写网盘：{remote['json']}"
                              f"（{len(payload['timeline'])} 条时间线"
                              f"{'，含 ' + str(len(hours)) + ' 个小时概要' if hours else ''}）")
                except Exception as e:                       # 网盘问题不该让跑批失败
                    print(f"回写网盘失败（本地结果不受影响）：{type(e).__name__} {e}")

            # 落库：成稿 + 结构化 payload 一起存，日后换机器/清缓存都能查回原文
            try:
                db_mod.upsert_report(
                    day, dev, md, payload, ai_summary or "",
                    len(day_clips), sum(c.seconds for c in day_clips), len(day_lines),
                    db_path=work_dir / "alwaysrec.db",
                )
                print(f"已写入留档库：{day}{' · ' + dev if dev else ''}")
            except Exception as e:
                print(f"写库失败（本地文件不受影响）：{type(e).__name__} {e}")

    # 收尾：把 data/ 下所有转写缓存与成稿并进库（幂等），并留一份当日快照
    try:
        r = db_mod.import_disk(work_dir, out_dir, db_path=work_dir / "alwaysrec.db")
        print(f"\n留档库同步：{r['clips']} 片 / {r['segments']} 句"
              f"（判废 {r.get('junk', 0)}）/ {r['reports']} 份日报")
        b = db_mod.backup(db_path=work_dir / "alwaysrec.db")
        if b:
            print(f"库快照：{b}")
    except Exception as e:
        print(f"留档库同步失败（不影响本次产出）：{type(e).__name__} {e}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
