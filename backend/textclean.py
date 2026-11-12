# -*- coding: utf-8 -*-
"""
转写文本清洗：折叠重复、去掉语气词、判定废句。

为什么单独一层：ASR 是逐字转写，人说了 274 个「嗯」它就写 274 个。
2026-11-12 用 288 片真实数据统计，语气词占全部字符 8.7%，纯语气词片段占 25%，
不清理的话时间线一半是噪声，AI 摘要还要为这些 token 付钱。

原则：只在**独立成词**的位置删语气词，贴着实词的一律保留。
「好啊」的「啊」是语气，删了只剩「好」；「啊呀」是感叹，也不该动。
"""
from __future__ import annotations

import re

# 只收纯感叹/填充音，不收「呀、嘛、吧、呢」这类语气助词 —— 它们改的是语气，不是废话
FILLERS = "嗯啊哦噢呃额唉哎唔诶欸咦"

# 中文和英文标点都算分隔符；清洗时按它们切句
_SEP_CHARS = "，。！？、；：,.!?;:…—～~"
_SEP_CLASS = r"[，。！？、；：,.!?;:…—～~\s]+"

_SEP_RE = re.compile(f"({_SEP_CLASS})")
_FILLER_RE = re.compile(f"[{FILLERS}]")
# 只折叠汉字的三连以上重复：数字「1000」和标点「。。。」不能碰
_REPEAT_RE = re.compile(r"([\u4e00-\u9fff])\1{2,}")
_PUNCT_ANY_RE = re.compile("[" + _SEP_CHARS + r"\s]")

# 一个片段短于这个时长，就不按「信息密度」判废了 —— 短回复本来就短
MIN_SECONDS_FOR_DENSITY = 10.0


def collapse_repeats(text: str) -> str:
    """「嗯嗯嗯嗯」→「嗯」，「呵呵呵呵」→「呵」。

    只处理 3 个以上连续相同汉字。两个的（「看看」「谢谢」）是正常叠词，不动。
    """
    return _REPEAT_RE.sub(r"\1", text)


def strip_fillers(text: str) -> str:
    """只留实词，用来算「这段话到底有没有内容」，不用于展示。"""
    return _PUNCT_ANY_RE.sub("", _FILLER_RE.sub("", text))


def _trim_clause(clause: str) -> str:
    """去掉句首/句尾的语气词，但至少给实词留 2 个字。"""
    s = clause
    while s and s[0] in FILLERS and len(strip_fillers(s)) >= 2:
        s = s[1:]
    while s and s[-1] in FILLERS and len(strip_fillers(s)) >= 2:
        s = s[:-1]
    return s


def clean(text: str) -> str:
    """给时间线展示用的清洗：折叠重复 → 整句都是语气词的丢掉 → 掐头去尾。

    「嗯嗯嗯，就是嗯。」→「就是。」
    「好啊」→「好啊」（删了就只剩一个字，保留语气）
    """
    if not text:
        return ""
    t = collapse_repeats(text.strip())

    parts = _SEP_RE.split(t)
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        if _SEP_RE.fullmatch(part):
            out.append(part)
            continue
        # 这一段全是语气词/标点，整段丢掉
        if not strip_fillers(part):
            continue
        out.append(_trim_clause(part))

    s = "".join(out)
    # 清掉因为删词多出来的连续标点和句首标点
    s = re.sub(f"({_SEP_CLASS})+", lambda m: m.group(0)[0], s)
    s = s.lstrip(_SEP_CHARS + " \t\n").rstrip(" \t\n")
    # 句末保留句号：时间线里每行读起来才像一句话，不是一串断句
    if s and s[-1] in "，、；：,;:":
        s = s[:-1] + "。"
    return s


def junk_reason(text: str, seconds: float = 0.0) -> str | None:
    """返回判废原因，None 表示保留。

    两条规则都基于实测：
      1. 去语气词后一个字都不剩 → 这段除了「嗯」没别的（71/288 片属于这类）
      2. 只剩 ≤2 个字、片段却不短于 10 秒 → 十几秒音频只蹦出「对呀」，
         说明 VAD 收进来的绝大部分是静音和环境噪声
    """
    content = strip_fillers(clean(text))
    if not content:
        return "仅语气词"
    if len(content) <= 2 and seconds >= MIN_SECONDS_FOR_DENSITY:
        return f"低信息密度({len(content)}字/{seconds:.0f}s)"
    return None


if __name__ == "__main__":
    samples = [
        "嗯嗯嗯，就是嗯。",
        "啊啊啊啊嗯。",
        "好啊",
        "嗯，好。",
        "我不知道嗯。",
        "我觉得那个意思我们去学校那个人车子锁了的，然后就是说说感觉我感觉是好多大学生。",
        "呵呵呵呵呵呵呵呵呵呵。",
        "不能不能不能唉。",
        "1000 块钱",
        "对呀，是这样的。",
        "哦。",
    ]
    for s in samples:
        print(
            f"{s!r:60} → {clean(s)!r:50} junk={junk_reason(s, 15.0)}"
        )
