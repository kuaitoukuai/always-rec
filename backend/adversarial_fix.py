# -*- coding: utf-8 -*-
"""
2026-11-07 对抗性审查的批量修复补丁（带命中断言）。
==================================================
每条替换都必须精确命中，否则报 MISS 而不是静默跳过。
重复运行是幂等的：已修过的条目会报 SKIP。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
B = ROOT / "backend"

# (相对 ROOT 的路径, 原文, 新文, 标签)
R: list[tuple[str, str, str, str]] = [
    # ---------------- 百度网盘 ----------------
    ("backend/baidu_pan.py",
     "            self.list_dir(remote_dir, limit=1)",
     "            self.list_dir(remote_dir, limit=1, max_items=1)",
     "exists 不再逐条翻页整个目录"),

    ("backend/baidu_pan.py",
     '''    def get_dlink(self, remote_path: str) -> str:
        params = self._base_params()
        params.update({"target": json.dumps([remote_path]), "dlink": 1, "logid": self._logid()})
        r = self.sess.get(
            "https://pan.baidu.com/api/filemetas",
            params=params,
            headers=self._headers(),
            timeout=30,
        )
        j = r.json()
        if j.get("errno") != 0:
            raise BaiduPanError(f"filemetas errno={j.get('errno')} {r.text[:200]}")
        info = j.get("info") or []
        if not info:
            raise BaiduPanError(f"filemetas 没有返回 {remote_path}")
        return info[0]["dlink"]
''',
     '''    def get_filemeta(self, remote_path: str) -> dict:
        """取完整元信息，size 用于下载校验（CDN 的 chunked 响应没有 Content-Length）。"""
        params = self._base_params()
        params.update({"target": json.dumps([remote_path]), "dlink": 1, "logid": self._logid()})
        r = self.sess.get(
            "https://pan.baidu.com/api/filemetas",
            params=params,
            headers=self._headers(),
            timeout=30,
        )
        j = r.json()
        if j.get("errno") != 0:
            raise BaiduPanError(f"filemetas errno={j.get('errno')} {r.text[:200]}")
        info = j.get("info") or []
        if not info:
            raise BaiduPanError(f"filemetas 没有返回 {remote_path}")
        return info[0]

    def get_dlink(self, remote_path: str) -> str:
        return self.get_filemeta(remote_path)["dlink"]
''',
     "暴露 filemeta 的 size"),

    ("backend/baidu_pan.py",
     '''        dlink = self.get_dlink(remote_path)
        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        tmp = local_path + ".part"
        with self.sess.get(
            dlink, headers=self._headers(), stream=True, timeout=120, allow_redirects=True
        ) as r:
            r.raise_for_status()
            expected = int(r.headers.get("Content-Length") or 0)
''',
     '''        meta = self.get_filemeta(remote_path)
        dlink = meta["dlink"]
        # filemetas 的 size 比 CDN 响应头可靠：chunked 传输没有 Content-Length，
        # 原来 expected=0 会直接跳过校验，把半截文件转正。
        remote_size = int(meta.get("size") or 0)
        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        tmp = local_path + ".part"
        with self.sess.get(
            dlink, headers=self._headers(), stream=True, timeout=120, allow_redirects=True
        ) as r:
            r.raise_for_status()
            expected = remote_size or int(r.headers.get("Content-Length") or 0)
''',
     "下载用 filemeta size 校验"),

    ("backend/baidu_pan.py",
     '''        os.replace(tmp, local_path)
        return total
''',
     '''        if total == 0:
            raise BaiduPanError(f"下载为空 {remote_path}")
        if not expected and local_path.endswith(".aac"):
            # 没有任何长度信息时，至少确认它是 ADTS AAC 而不是错误页
            with open(tmp, "rb") as f:
                head = f.read(2)
            if len(head) < 2 or head[0] != 0xFF or (head[1] & 0xF0) != 0xF0:
                os.remove(tmp)
                raise BaiduPanError(f"下载内容不是 ADTS AAC（无长度可校验）{remote_path}")
        os.replace(tmp, local_path)
        return total
''',
     "无长度时校验 ADTS 头"),

    # ---------------- 看板容错 ----------------
    ("backend/server.py",
     '''        for s in segs:
            text = normalize((s.get("text") or "").strip())
            if text and not is_junk(text):
                out.append(Line(start + timedelta(seconds=s.get("start", 0)), text, device))
''',
     '''        for s in segs:
            if not isinstance(s, dict):
                continue
            try:
                sec = float(s.get("start", 0) or 0)
            except (TypeError, ValueError):
                continue      # 手机端 txt / 旧缓存可能把 start 写成字符串
            text = normalize((s.get("text") or "").strip())
            if text and not is_junk(text):
                out.append(Line(start + timedelta(seconds=sec), text, device))
''',
     "load_lines 容忍字符串 start"),

    ("backend/server.py",
     "                if prev is None or int(d.get(\"ts\") or 0) >= int(prev.get(\"ts\") or 0):",
     "                if prev is None or _ts(d) >= _ts(prev):",
     "心跳 ts 数值化"),

    ("backend/server.py",
     "    legacy = max(legacy_pool, key=lambda x: x.get(\"ts\", 0), default=None)",
     "    legacy = max(legacy_pool, key=_ts, default=None)",
     "legacy 心跳排序数值化"),

    ("backend/server.py",
     '''def status_of(hb: dict | None) -> tuple[str, str, str]:
''',
     '''def _ts(d: dict) -> float:
    """心跳 ts 可能是字符串/ISO/脏数据；统一数值化，避免看板与 /api/live 500。"""
    try:
        return float(d.get("ts") or 0)
    except (TypeError, ValueError):
        return 0.0


def status_of(hb: dict | None) -> tuple[str, str, str]:
''',
     "新增 _ts 工具函数"),

    ("backend/server.py",
     "    ts = hb.get(\"ts\", 0) / 1000",
     "    ts = _ts(hb) / 1000",
     "status_of 用 _ts"),

    # ---------------- 时长缓存 ----------------
    ("backend/pipeline.py",
     '''    except Exception:
        return {}


def save_durations''',
     '''    except Exception:
        # 半截 JSON 不能直接当空 dict：下一轮 save 会从 {} 重建，
        # 把此前几百条真实时长一次性抹掉且无法恢复。备份后告警。
        try:
            f.replace(f.with_suffix(".json.corrupt"))
            print("[pipeline] durations.json 解析失败，已备份为 .corrupt", flush=True)
        except Exception:
            pass
        return {}


def save_durations''',
     "durations 解析失败备份"),

    ("backend/pipeline.py",
     '''    f = work_dir / "durations.json"
    f.write_text(json.dumps(d, ensure_ascii=False, sort_keys=True), encoding="utf-8")''',
     '''    f = work_dir / "durations.json"
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(f)          # 原子替换，避免并发读到半截 JSON''',
     "durations 原子写"),

    # ---------------- 回写 ----------------
    ("backend/publish.py",
     '''    pan.delete(f"{remote_dir}/{day}.json")
    pan.upload(str(json_path), remote_dir, f"{day}.json")''',
     '''    # delete 失败（cookie 过期 / errno -6）仍继续 upload 会产生同名副本，
     # 且 App 可能读到旧的那份。失败必须中止本次回写。
    if not pan.delete(f"{remote_dir}/{day}.json"):
        raise RuntimeError(f"回写失败：无法删除旧的 {remote_dir}/{day}.json")
    pan.upload(str(json_path), remote_dir, f"{day}.json")''',
     "回写检查 delete 返回值"),

    ("backend/publish.py",
     '''    src = (hourly_dir / device) if device else hourly_dir
''',
     '''    src = (hourly_dir / device) if device else hourly_dir
    if device and not src.is_dir():
        # 看板把小时概要写在 hourly/ 根目录，按设备子目录读会永远返回空 hours
        src = hourly_dir
''',
     "小时概要回落根目录"),

    # ---------------- 评测脚本 ----------------
    ("backend/asr_eval.py",
     '''            "avg_elapsed": round(sum(r["elapsed"] or 0 for r in rows) / len(rows), 2),''',
     '''            "avg_elapsed": round(sum(r["elapsed"] or 0 for r in rows) / len(rows), 2)
                           if rows else 0,''',
     "report 除零保护"),

    ("backend/asr_eval.py",
     '''                time.sleep(6.0 if "429" in err else 1.5)''',
     '''                throttled = any(k in err for k in
                                ("429", "4006", "3304", "3305", "QPS", "超限", "rate limit"))
                time.sleep(6.0 if throttled else 1.5)''',
     "限流错误码识别扩展"),

    # ---------------- 报告生成容错 ----------------
    ("backend/build_report_html.py",
     '''M = json.loads((HERE / "eval_results" / "metrics.json").read_text(encoding="utf-8"))''',
     '''M_FILE = HERE / "eval_results" / "metrics.json"
if not M_FILE.exists():
    raise SystemExit("缺少 eval_results/metrics.json，请先跑 asr_eval.py baseline")
M = json.loads(M_FILE.read_text(encoding="utf-8"))''',
     "报告顶层文件缺失提示"),

    ("backend/build_report_html.py",
     '''    ("g1", "① 腾讯实时识别 16k_zh", f'{s["tencent"]["anchor"]["strict_n"]}/12',''',
     '''    ("g1", "① 腾讯实时识别 16k_zh", f'{(s["tencent"].get("anchor") or {}).get("strict_n", 0)}/12',''',
     "排名卡片 anchor 为 None 容错"),

    ("backend/build_report_html.py",
     '''    ("g2", "② 百度短语音 1537", f'{s["baidu"]["anchor"]["strict_n"]}/12',''',
     '''    ("g2", "② 百度短语音 1537", f'{(s["baidu"].get("anchor") or {}).get("strict_n", 0)}/12',''',
     "排名卡片百度容错"),

    ("backend/build_report_html.py",
     '''    ("g3", "③ Groq turbo", f'{s["groq"]["anchor"]["strict_n"]}/12',''',
     '''    ("g3", "③ Groq turbo", f'{(s["groq"].get("anchor") or {}).get("strict_n", 0)}/12',''',
     "排名卡片 Groq 容错"),

    ("backend/build_report_html.py",
     '''add(f'<div class="foot">AlwaysRec · 三引擎 ASR 对比评测与 App 引擎选择改造 · 生成于 {E(M["generated_at"])} · 全部数据来自本机真实 API 调用</div>')''',
     '''_stamp = max([M.get("generated_at", "")] + ([FULL["generated_at"]] if FULL else []))
add(f'<div class="foot">AlwaysRec · 三引擎 ASR 对比评测与 App 引擎选择改造 · 数据截至 {E(_stamp)} · 全部数据来自本机真实 API 调用</div>')''',
     "报告时间戳取最新数据源"),

    ("backend/build_report_html.py",
     '''还触发过 14 次 429 限流（已加节流与退避补测，最终 429=0）。它只在「加了专名提示 + 换 large-v3」时才反超，''',
     '''首轮还触发过一批 429 限流（已加节流与退避补测，最终 <code>rate_limited=0</code>，
可在 <code>full_metrics.json</code> 复核）。它只在「加了专名提示 + 换 large-v3」时才反超，''',
     "429 数字不再硬编码"),

    # ---------------- 版本 / 脱敏 / 文档 ----------------
    ("README.md",
     "[![Version](https://img.shields.io/badge/version-0.1.0-blue.svg)](VERSION)",
     "[![Version](https://img.shields.io/badge/version-0.4.0-blue.svg)](VERSION)",
     "README 版本徽章"),

    ("CHANGELOG.md",
     "- ✅ **腾讯完整实测通过**（2026-11-06 新建密钥 `AKIDqPsASm…` + `SgkbFM…`）：",
     "- ✅ **腾讯完整实测通过**（2026-11-06 新建密钥，具体值已脱敏）：",
     "CHANGELOG 腾讯密钥脱敏"),

    ("CHANGELOG.md",
     "- ✅ **DeepSeek 概要实测通过**（2026-11-06 晚，`sk-97ee…`）：",
     "- ✅ **DeepSeek 概要实测通过**（2026-11-06 晚，Key 已脱敏）：",
     "CHANGELOG DeepSeek 密钥脱敏"),

    ("docs/SETUP.md",
     "凭据只放后端 `config.json`，不进 APK",
     "后端放 `config.json`；App 侧经 local.properties → BuildConfig 注入（会进 APK，见「一·补」）",
     "SETUP 凭据表述统一"),

    ("docs/SETUP.md",
     "当前实现是编译进 `LocalConfig.kt`",
     "当前实现是 local.properties → BuildConfig，`LocalConfig.kt` 只读取（APK 可反编译提取）",
     "SETUP 实现描述"),

    ("docs/EVALUATION.md",
     "`LocalConfig.kt` 里的网盘 cookie 会被打进 APK",
     "`local.properties` 注入 BuildConfig 的网盘 cookie 会被打进 APK",
     "EVALUATION P0-1 对准真实链路"),

    ("docs/DESIGN.md",
     "`LocalConfig.kt` 里存凭据 —— 应该改成从 `local.properties` 注入到 BuildConfig，目前是为了便利性牺牲了安全性",
     "凭据已改为从 `local.properties` 注入 BuildConfig，但 APK 反编译仍可提取；下一步应是运行时输入 + 加密存储",
     "DESIGN 待办改为现状"),

    ("backend/README.md",
     "百度官方明确要求 **AK/SK 不要硬编码进 App 或终端**，所以凭据只放后端，\n手机端不直连百度 ASR。",
     "百度官方明确要求 **AK/SK 不要硬编码进 App 或终端**。后端凭据只放 `config.json`；\n0.3.0 起手机端自己转写，App 侧凭据经 `local.properties` → BuildConfig 注入，\n属于已知安全妥协（见 docs/EVALUATION.md P0-1），对外发布前必须改掉。",
     "backend README 凭据结论"),

    ("docs/ARCHITECTURE.md",
     "本文描述 AlwaysRec v0.1.0 的实际实现",
     "本文描述 AlwaysRec 0.4.0 的实际实现",
     "ARCHITECTURE 版本号"),

    ("docs/ARCHITECTURE.md",
     "> **解析在手机上完成，电脑不是前置条件。** 0.3.0 起手机直连百度短语音识别",
     "> **解析在手机上完成，电脑不是前置条件。** 0.4.0 起手机默认直连腾讯实时识别",
     "ARCHITECTURE 手机端默认引擎"),

    ("docs/ARCHITECTURE.md",
     "### 百度短语音识别标准版（默认后端）",
     "### 百度短语音识别标准版（备选后端）",
     "ARCHITECTURE 后端标题"),

    ("docs/SETUP.md",
     "`llm` 段仍默认用 `qwen-plus` 生成小时/日概要，与转写完全解耦。",
     "`llm` 段默认用 `deepseek-flash` 生成小时/日概要（0.2.2 起从 qwen-plus 切换），与转写完全解耦。",
     "SETUP LLM 模型"),

    ("docs/SETUP.md",
     "## 二·补、腾讯云实时语音识别（备选后端，2026-11-06 实测可用）",
     "## 二·补、腾讯云实时语音识别（0.4.0 默认后端）",
     "SETUP 腾讯标题"),

    ("docs/SETUP.md",
     "主引擎 `Hy-ASR-3.0-preview`（混元语音识别，中英 + 20 种方言）。",
     "默认引擎 `16k_zh`（标准版，每月 5 小时免费）；账号开通后付费后，\n可在 App 设置页或 config 里切到 `Hy-ASR-3.0-preview` 大模型引擎。",
     "SETUP 主引擎值"),

    ("README.md",
     "│       ├── Transcribe.kt         后台转写 Worker（百度优先、阿里兜底）",
     "│       ├── LocalAsr.kt           统一转写入口（按 AsrSettings 分发 5 引擎）\n"
     "│       ├── Transcribe.kt         后台转写 Worker（调用 LocalAsr）",
     "README 目录树"),

    ("README.md",
     "截断仍可播；后端用 PyAV 解成 16k PCM 再送百度 ASR",
     "截断仍可播；后端用 PyAV 解成 16k PCM 再送云端 ASR（默认腾讯）",
     "README 选型表"),
]


# 这三条在本轮审查中已用 Edit 手工补齐，脚本里的历史 old_string 自然不再命中。
# 列为已知手工项，保证补丁可重复运行且输出干净。
KNOWN_MANUAL = {
    "暴露 filemeta 的 size": "已手工实现 get_filemeta / get_dlink",
    "SETUP 凭据表述统一": "已手工改为 BuildConfig 注入表述",
    "DESIGN 待办改为现状": "已手工改写为现状 + 下一步",
}


def main() -> None:
    ok = miss = skip = 0
    for rel, old, new, label in R:
        p = ROOT / rel
        if not p.exists():
            print(f"[MISS] {label}: 文件不存在 {rel}")
            miss += 1
            continue
        s = p.read_text(encoding="utf-8")
        # 幂等哨兵：取 new 相对 old 新增的最长行。
        # 只用「new 在 / old 不在」判断是不够的 —— 插入型补丁的 new 本身
        # 包含 old，重跑会反复叠加同一段代码（本轮审查实际踩到过）。
        old_lines = set(old.splitlines())
        added = [ln for ln in new.splitlines() if ln.strip() and ln not in old_lines]
        sentinel = max(added, key=len).strip() if added else None
        if (sentinel and sentinel in s) or (new in s and old not in s):
            print(f"[SKIP] {label}")
            skip += 1
            continue
        if old not in s:
            if label in KNOWN_MANUAL:
                print(f"[SKIP] {label}: {KNOWN_MANUAL[label]}")
                skip += 1
            else:
                print(f"[MISS] {label}: 未命中，需人工处理")
                miss += 1
            continue
        p.write_text(s.replace(old, new, 1), encoding="utf-8")
        print(f"[ OK ] {label}")
        ok += 1

    # VERSION 单独处理（无换行）
    v = ROOT / "VERSION"
    if v.read_text(encoding="utf-8").strip() != "0.4.0":
        v.write_text("0.4.0\n", encoding="utf-8")
        print("[ OK ] VERSION → 0.4.0")
    else:
        print("[SKIP] VERSION")

    # config.json / config.example.json：主引擎与文档对齐 + 补齐模板键
    for name in ("config.json", "config.example.json"):
        p = B / name
        c = json.loads(p.read_text(encoding="utf-8"))
        c["asr"]["tencent"]["engine_model_type"] = "16k_zh"
        c.setdefault("baidu", {})["publish_summaries"] = True
        p.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[ OK ] {name}: 主引擎 16k_zh + publish_summaries")

    print(f"\n合计 OK={ok} SKIP={skip} MISS={miss}")
    if miss:
        print("⚠️ 有未命中项，需要单独处理")


if __name__ == "__main__":
    main()
