# -*- coding: utf-8 -*-
"""把当天的解析结果回写到百度网盘，供手机 App 读取。

为什么走网盘而不是 HTTP：App 与后端之间没有公网地址，手机也不一定和电脑同网；
音频本来就是经网盘上传的，把结果放回同一条链路最省事，还能天然跨设备。

产物：
    <remote_dir>/_摘要/<day>.json   给 App 用的结构化数据（摘要 + 时间线 + 统计）
    <remote_dir>/_摘要/<day>.md     给人看的备份，和 output/ 里那份一致

JSON 结构（App 端按这个解析，改字段要同步改 SummaryActivity）：
    {
      "schema": 1,
      "day": "2026-11-06",
      "generated_at": "2026-11-06T17:50:12",
      "model": "deepseek-flash",
      "stats": {"clips": 288, "duration_sec": 4740, "duration_text": "1 小时 19 分",
                "lines": 197, "range": "11:45:47 ~ 16:53:42"},
      "summary": "1. ...\n2. ...",
      "hours": [{"hour": 11, "summary": "..."}],
      "timeline": [{"t": "11:45:47", "text": "哦。"}]
    }
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

SCHEMA = 1
SUMMARY_DIR = "_摘要"


def _digest(payload: dict) -> str:
    """内容指纹：排除生成时间，否则每次算出来都不同，去重就失效了。"""
    body = {k: v for k, v in payload.items() if k != "generated_at"}
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _duration_text(total_sec: float) -> str:
    """和 pipeline.render_markdown 的口径保持一致。"""
    total = int(total_sec)
    hours, rem = divmod(total, 3600)
    mins = rem // 60
    if hours:
        return f"{hours} 小时 {mins} 分"
    if mins:
        return f"{mins} 分 {rem % 60} 秒"
    return f"{total} 秒"


def load_hours(day: str, hourly_dir: Path, device: str = "") -> list[dict]:
    """把看板已经生成的每小时概要收进来；没有就返回空列表。

    device 非空时只取 data/hourly/<device>/ 下的，避免把另一台手机的
    小时概要混进这份里。
    """
    out: list[dict] = []
    src = (hourly_dir / device) if device else hourly_dir
    if device and not src.is_dir():
        # 看板把小时概要写在 hourly/ 根目录，按设备子目录读会永远返回空 hours
        src = hourly_dir
    for f in sorted(src.glob(f"{day}_*.md")):
        try:
            hour = int(f.stem.rsplit("_", 1)[-1])
        except ValueError:
            continue
        text = f.read_text(encoding="utf-8").strip()
        if text:
            out.append({"hour": hour, "summary": text})
    return out


def build_payload(
    day: str,
    clips: list,
    lines: list[tuple[datetime, str]],
    summary_text: str | None,
    hours: list[dict] | None = None,
    model: str = "",
    device: str = "",
) -> dict:
    total = sum(getattr(c, "seconds", 0) for c in clips)
    rng = ""
    if clips:
        rng = f"{clips[0].start:%H:%M:%S} ~ {clips[-1].start:%H:%M:%S}"
    return {
        "schema": SCHEMA,
        "day": day,
        "device": device,
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "model": model,
        "stats": {
            "clips": len(clips),
            "duration_sec": int(total),
            "duration_text": _duration_text(total),
            "lines": len(lines),
            "range": rng,
        },
        "summary": (summary_text or "").strip(),
        "hours": hours or [],
        "timeline": [
            {"t": ts.strftime("%H:%M:%S"), "text": text} for ts, text in lines
        ],
    }


def publish(
    cfg: dict, day: str, payload: dict, md_text: str | None = None, device: str = ""
) -> dict:
    """上传 json（和可选的 md）到网盘 _摘要 目录，返回远端路径。

    device 非空时上传到 `<根目录>/<设备>/_摘要/`，两台手机各读自己那份；
    两台都往 `<根目录>/_摘要/` 写会互相覆盖，主力机就会看到备用机的数据。

    没配网盘或显式关掉就静默跳过 —— 回写失败不该影响本地产出。
    """
    baidu = cfg.get("baidu") or {}
    if not baidu.get("cookie_file"):
        return {}
    if baidu.get("publish_summaries", True) is False:
        return {}

    from baidu_pan import BaiduPan

    work_dir = Path(cfg["work_dir"]).resolve()
    local_dir = work_dir / "publish"
    local_dir.mkdir(parents=True, exist_ok=True)

    remote_dir = baidu["remote_dir"].rstrip("/")
    if device:
        remote_dir += "/" + device
    remote_dir += "/" + SUMMARY_DIR
    pan = BaiduPan(baidu["cookie_file"])
    pan.ensure_dir(remote_dir)

    # 本地文件名带上设备，避免两台手机的 json 在 data/publish 里互相覆盖
    stem = f"{day}_{device}" if device else day
    json_path = local_dir / f"{stem}.json"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # 百度 /api/create 遇到同名文件会新建副本（`<day>_20261106_175555.json`），
    # 不去重的话每回写一次云端就多一份垃圾，App 里还会读到旧的。先删再传才是覆盖。
    # delete 失败（cookie 过期 / errno -6）仍继续 upload 会产生同名副本，
     # 且 App 可能读到旧的那份。失败必须中止本次回写。
    if not pan.delete(f"{remote_dir}/{day}.json"):
        raise RuntimeError(f"回写失败：无法删除旧的 {remote_dir}/{day}.json")
    pan.upload(str(json_path), remote_dir, f"{day}.json")

    # 记下内容指纹，服务端定时回写时据此跳过重复上传
    (local_dir / f".{stem}.sha").write_text(_digest(payload), encoding="utf-8")

    out = {"json": f"{remote_dir}/{day}.json", "md": ""}
    if md_text:
        md_path = local_dir / f"{stem}.md"
        md_path.write_text(md_text, encoding="utf-8")
        pan.delete(f"{remote_dir}/{day}.md")
        pan.upload(str(md_path), remote_dir, f"{day}.md")
        out["md"] = f"{remote_dir}/{day}.md"
    return out


def publish_day_from_cache(
    cfg: dict, day: str, summary_text: str, model: str = "", device: str = ""
) -> dict | None:
    """从 data/transcripts 缓存重建 payload 并回写。

    给服务端同步线程用：看板生成概要后 5 分钟内就会同步到网盘，
    App 下次打开即可看到，不必等手工跑 pipeline。
    内容没变（哈希一致）就跳过，避免每 5 分钟传一次同样 28KB。

    device 非空时只取该设备的缓存，并写进 `<根>/<设备>/_摘要/`。
    """
    if not summary_text or not summary_text.strip():
        return None                       # 还没摘要就先不回写，App 继续显示旧的

    from pipeline import collect_cached

    work_dir = Path(cfg["work_dir"]).resolve()
    clips, lines = collect_cached(work_dir / "transcripts", device=device or None)
    clips = [c for c in clips if c.start.strftime("%Y-%m-%d") == day]
    lines = [(ts, t) for ts, t in lines if ts.strftime("%Y-%m-%d") == day]
    if not lines:
        return None

    payload = build_payload(
        day,
        clips,
        lines,
        summary_text,
        load_hours(day, work_dir / "hourly", device),
        model,
        device=device,
    )

    stem = f"{day}_{device}" if device else day
    stamp = work_dir / "publish" / f".{stem}.sha"
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == _digest(payload):
        return None

    return publish(cfg, day, payload, device=device) or None


if __name__ == "__main__":
    # 自检：只打印将要上传的路径与体积，不真的上传
    import sys

    here = Path(__file__).resolve().parent
    cfg = json.loads((here / "config.json").read_text(encoding="utf-8"))
    baidu = cfg.get("baidu") or {}
    remote = (baidu.get("remote_dir") or "").rstrip("/") + "/" + SUMMARY_DIR
    print(f"cookie_file：{baidu.get('cookie_file') or '（未配置，回写会跳过）'}")
    print(f"远端目录：{remote or '（未配置 remote_dir）'}")
    sample = build_payload("2026-11-06", [], [], "示例摘要", [{"hour": 11, "summary": "示例"}], "deepseek-flash")
    print(f"JSON 体积：{len(json.dumps(sample, ensure_ascii=False))} 字节（空数据）")
    sys.exit(0)
