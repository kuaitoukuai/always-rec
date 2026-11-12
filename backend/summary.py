# -*- coding: utf-8 -*-
"""按小时 / 按天的 AI 概要生成（带磁盘缓存）。

原来只有 server.py 里能生成概要，pipeline.py 产出的 Markdown 里没有，
而且 LLM 一挂就静默空白。现在两处共用这一份实现：

    data/hourly/<day>_<HH>.md    每小时概要
    data/daily/<day>.md          全天纪要

缓存策略交给调用方传 stamp：
    stamp=0            → 总是重新生成（pipeline 单次跑批，一天一次，成本可忽略）
    stamp=<时间戳>      → 缓存文件比 stamp 新就直接复用（看板每次刷新不重复计费）
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import llm

HERE = Path(__file__).resolve().parent
WORK = HERE / "data"
HOURLY_DIR = WORK / "hourly"
DAILY_DIR = WORK / "daily"

MIN_HOURLY_CHARS = 20      # 太短的时段不值得调模型
MIN_DAILY_CHARS = 30


def _pairs(lines) -> list[tuple[datetime, str]]:
    """兼容 pipeline 的 (ts, text) 元组和 server 的 Line 对象。"""
    out: list[tuple[datetime, str]] = []
    for x in lines:
        if isinstance(x, (tuple, list)):
            out.append((x[0], str(x[1])))
        else:
            out.append((x.ts, str(x.text)))
    return out


def _cached(path: Path, stamp: float) -> str | None:
    if path.exists() and (stamp <= 0 or path.stat().st_mtime >= stamp):
        return path.read_text(encoding="utf-8")
    return None


def _save(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _path(base: Path, name: str, device: str = "") -> Path:
    """按设备分目录：data/hourly/主力机/2026-11-06_11.md。

    两台手机同时录音时，各自的概要必须分开存，否则谁后生成谁覆盖，
    手机端又会读到别人那一份。device 为空表示老的单设备布局。
    """
    return (base / device / name) if device else (base / name)


def hourly(day: str, hour: int, lines, stamp: float = 0.0, device: str = "") -> str | None:
    """某一小时的 3-5 句概要；内容太少返回 None。"""
    pairs = _pairs(lines)
    joined = "\n".join(t for _, t in pairs)
    if len(joined.strip()) < MIN_HOURLY_CHARS:
        return None

    f = _path(HOURLY_DIR, f"{day}_{hour:02d}.md", device)
    hit = _cached(f, stamp)
    if hit is not None:
        return hit

    prompt = (
        f"下面是 {day} {hour:02d}:00-{hour:02d}:59 这一小时的语音转写片段。"
        "请用 3-5 句话概括这一小时实际发生了什么，要求：\n"
        "1. 只保留工作、决策、约定、待办等有信息量的内容；"
        "吃喝闲聊、电视短视频、背景音、语气词一律不写\n"
        "2. 如果有明确的待办、约定、决策，单独点出来\n"
        "3. 如果整段都没有实质内容，只回「无有效内容」四个字\n"
        "4. 不要加标题，直接给正文\n\n"
        f"转写内容：\n{joined[:12000]}"
    )
    text = llm.chat(prompt, model=llm.model_for("hourly"))
    if not text:
        return None
    _save(f, text)
    return text


def daily(day: str, lines, stamp: float = 0.0, device: str = "") -> str | None:
    """全天纪要；内容太少返回 None。"""
    pairs = _pairs(lines)
    joined = "\n".join(f"{ts:%H:%M} {t}" for ts, t in pairs)
    if len(joined.strip()) < MIN_DAILY_CHARS:
        return None

    f = _path(DAILY_DIR, f"{day}.md", device)
    hit = _cached(f, stamp)
    if hit is not None:
        return hit

    prompt = (
        f"下面是 {day} 全天的语音转写时间线。请整理成一份当日纪要，格式：\n"
        "1. 先用 3-5 条要点概括今天主要发生了什么\n"
        "2. 再列「待办 / 需跟进」，没有就写「无」\n"
        "3. 只保留工作、决策、约定、待办等有信息量的内容；"
        "吃喝闲聊、电视短视频、背景音、语气词一律不写\n"
        "4. 每条要点要具体（谁、什么事、什么结论），"
        "不要写「讨论了某事」「沟通了进展」这类空话\n"
        "5. 总长度 400 字以内，不要用 Markdown 星号，不要加日期标题\n\n"
        f"时间线：\n{joined[:20000]}"
    )
    text = llm.chat(prompt, model=llm.model_for("daily"))
    if not text:
        return None
    _save(f, text)
    return text


if __name__ == "__main__":
    # 自检：python summary.py
    import sys

    print(f"llm.enabled：{llm.enabled()}")
    backends = llm._backends(llm.llm_cfg())
    default_model = backends[0]["model"] if backends else "（无）"
    for task in ("hourly", "daily"):
        print(f"  {task:6s} → {llm.model_for(task) or default_model + '（后端默认）'}")
    for be in backends:
        print(f"  - {be['name']:12s} {be['model']:22s} {be['proxy'] or '直连'}")
    print(f"缓存目录：{DAILY_DIR}（已有 {len(list(DAILY_DIR.glob('*.md'))) if DAILY_DIR.exists() else 0} 份日纪要）")
    out = llm.chat("用一句话说明你在正常工作，中文，20 字以内。")
    if not out:
        print(f"❌ 不可用：{llm.last_error()}")
        sys.exit(1)
    print(f"✅ 可用：{out}")
