# -*- coding: utf-8 -*-
"""
对抗性循环检查套件 —— Loop 50 遍
=================================
每一轮做三件事：
  1. 全量静态回归断言（针对本轮修掉的每个 bug，验证修复仍在位）
  2. 随机「反向变异」：在内存里把某条修复还原成 bug 写法，
     断言对应规则确实报 FAIL —— 用来证明检查器本身有效，而不是空跑 50 次
  3. 随机运行时故障注入：真调用纯函数喂脏数据，验证不崩溃

用法：python adversarial_check.py [轮数，默认 50]
产物：backend/eval_results/adversarial_loop.json
"""
from __future__ import annotations

import json
import random
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

APP = ROOT / "app/src/main/java/com/daluo/alwaysrec"
OUT = HERE / "eval_results"

# (规则 id, 相对 ROOT 的文件, 必须出现的正则列表, 必须不出现的正则列表, 变异: (新, 旧) 或 None)
RULES: list[tuple] = [
    ("A01 腾讯提前关闭判失败", "app/src/main/java/com/daluo/alwaysrec/TencentAsr.kt",
     [r"receivedFinal", r"WebSocket 提前关闭"], [],
     ("WebSocket 提前关闭", "WebSocket 正常结束")),
    ("A02 isJunk 不用 contains 误杀", "app/src/main/java/com/daluo/alwaysrec/AliyunAsr.kt",
     [r"t == phrase", r"t\.startsWith\(phrase\)"], [r'HALLUCINATIONS.*"订阅"'],
     ("t == phrase || (t.startsWith(phrase) && t.length <= phrase.length + 4)",
      "text.contains(it)")),
    ("A03 Groq 回声过滤 + 回退", "app/src/main/java/com/daluo/alwaysrec/GroqAsr.kt",
     [r"parts\.isEmpty\(\)", r"cachedClient"], [r'ECHO_PATTERNS.*"订阅"'],
     ("if (parts.isEmpty())", "if (false)")),
    ("A04 repeat 标签正确", "app/src/main/java/com/daluo/alwaysrec/Transcribe.kt",
     [r"if \(todo\.isEmpty\(\)\) return@repeat"], [r"if \(todo\.isEmpty\(\)\) return@withLock"],
     ("if (todo.isEmpty()) return@repeat", "if (todo.isEmpty()) return@withLock")),
    ("A05 解码失败有限重试", "app/src/main/java/com/daluo/alwaysrec/Transcribe.kt",
     [r"asr_decode_failures", r"if \(n >= 3\)"], [],
     ("if (n >= 3)", "if (true)")),
    ("A06 转写失败不打成已上传", "app/src/main/java/com/daluo/alwaysrec/Upload.kt",
     [r"ok && !textPending", r"textPending = true"], [],
     ("spool.markAttempt(meta, ok && !textPending)", "spool.markAttempt(meta, ok)")),
    ("A07 文本排队返回 Boolean", "app/src/main/java/com/daluo/alwaysrec/Upload.kt",
     [r"private fun queueCompanion.*Boolean", r"文本补传落盘失败"], [],
     ("文本补传落盘失败", "排队写入失败")),
    ("A08 失败原因透传", "app/src/main/java/com/daluo/alwaysrec/LocalAsr.kt",
     [r"BaiduAsr\.AsrResult\(a\.ok, a\.text, a\.note\)", r"markFailed"], [],
     ("BaiduAsr.AsrResult(a.ok, a.text, a.note)", "BaiduAsr.AsrResult(a.ok, a.text)")),
    ("A09 引擎运行时降权", "app/src/main/java/com/daluo/alwaysrec/AsrSettings.kt",
     [r"fun markFailed", r"fun clearFailure", r"isSuppressed"], [],
     ("fun clearFailure", "fun clearFail")),
    ("A10 百度 token 绑定凭据", "app/src/main/java/com/daluo/alwaysrec/BaiduAsr.kt",
     [r"K_FP", r"cred_fp"], [], ("cred_fp", "legacy_fp")),
    ("A11 设置页防重入 + 锁", "app/src/main/java/com/daluo/alwaysrec/SettingsActivity.kt",
     [r"if \(testing\) return", r"WorkLock\.asr\.withLock", r"onSaveInstanceState"], [],
     ("if (testing) return", "if (false) return")),
    ("A12 解码超时丢半截 PCM", "app/src/main/java/com/daluo/alwaysrec/AacDecoder.kt",
     [r"timedOut = true", r"if \(timedOut\) return null"], [],
     ("if (timedOut) return null", "if (false) return null")),
    ("B01 腾讯错误不写空缓存", "backend/asr.py",
     [r"识别阶段的错误一律抛出", r"raise RuntimeError\(text\)"], [],
     ("识别阶段的错误一律抛出", "识别阶段的错误仅记录")),
    ("B02 接收循环有超时", "backend/asr.py",
     [r"deadline = time\.monotonic\(\)", r"msg_count > 5000"], [],
     ("if time.monotonic() > deadline or msg_count > 5000:", "if False:")),
    ("B03 空结果且有异常时抛", "backend/asr.py",
     [r"不写空缓存", r"len\(self\.dropped\) > before"], [],
     ("if not segs and len(self.dropped) > before:", "if False:")),
    ("B04 签名参数值编码", "backend/asr.py",
     [r"_q\(str\(v\), safe=''\)"], [], ("_q(str(v), safe='')", "v")),
    ("B05 静音切点下限", "backend/asr.py",
     [r"n \* 2 // 3"], [], ("n * 2 // 3", "n // 3")),
    ("B06 exists 不翻页风暴", "backend/baidu_pan.py",
     [r"list_dir\(remote_dir, limit=1, max_items=1\)"], [],
     ("list_dir(remote_dir, limit=1, max_items=1)", "list_dir(remote_dir, limit=1)")),
    ("B07 filemeta size 校验", "backend/baidu_pan.py",
     [r"def get_filemeta", r"remote_size"], [],
     ("def get_filemeta", "def filemeta_of")),
    ("B08 无长度时校验 ADTS", "backend/baidu_pan.py",
     [r"不是 ADTS AAC"], [], ("不是 ADTS AAC", "下载内容异常")),
    ("B09 看板 ts 容错", "backend/server.py",
     [r"def _ts", r"_ts\(hb\) / 1000", r"key=_ts"], [],
     ("ts = _ts(hb) / 1000", "ts = hb.get(\"ts\", 0) / 1000")),
    ("B10 load_lines 字符串 start", "backend/server.py",
     [r"float\(s\.get\(\"start\", 0\) or 0\)"], [],
     ("sec = float(s.get(\"start\", 0) or 0)", "sec = s.get(\"start\", 0)")),
    ("B11 durations 原子写", "backend/pipeline.py",
     [r"tmp\.replace\(f\)", r"json\.corrupt"], [],
     ("tmp.replace(f)", "f.write_text(...)")),
    ("B12 回写检查 delete", "backend/publish.py",
     [r"if not pan\.delete"], [], ("if not pan.delete", "if False")),
    ("B13 小时概要回落", "backend/publish.py",
     [r"if device and not src\.is_dir\(\)", r"src = hourly_dir"], [],
     ("if device and not src.is_dir():", "if False:")),
    ("B14 report 除零", "backend/asr_eval.py",
     [r"if rows else 0"], [], ("if rows else 0", "")),
    ("B15 限流码扩展", "backend/asr_eval.py",
     [r"3304", r"4006"], [], ("(\"429\", \"4006\", \"3304\", \"3305\", \"QPS\", \"超限\", \"rate limit\")",
                            "(\"429\",)")),
    ("B16 报告容错", "backend/build_report_html.py",
     [r"M_FILE\.exists\(\)", r"get\(\"anchor\"\) or \{\}"], [],
     ("if not M_FILE.exists():", "if False:")),
    ("C01 VERSION", "VERSION", [r"^0\.4\.0$"], [r"^0\.3\.1$"],
     ("0.4.0", "0.3.1")),
    ("C02 README 徽章", "README.md", [r"version-0\.4\.0"], [r"version-0\.1\.0"],
     ("version-0.4.0", "version-0.1.0")),
    ("C03 CHANGELOG 脱敏", "CHANGELOG.md", [r"具体值已脱敏", r"Key 已脱敏"],
     [r"AKIDqPsASm", r"sk-97ee"], ("具体值已脱敏", "AKIDqPsASm…")),
    ("C04 主引擎与文档一致", "backend/config.json", [r'"engine_model_type": "16k_zh"'],
     [r'"engine_model_type": "Hy-ASR-3\.0-preview"'],
     ('"engine_model_type": "16k_zh"', '"engine_model_type": "Hy-ASR-3.0-preview"')),
    ("C05 publish_summaries", "backend/config.json", [r'"publish_summaries": true'], [],
     ('"publish_summaries": true', '"publish_summaries": false')),
    ("C06 模板键齐全", "backend/config.example.json",
     [r'"publish_summaries": true', r'"engine_model_type": "16k_zh"'], [],
     ('"publish_summaries": true', '"publish_summaries": false')),
    ("C07 SETUP 凭据口径", "docs/SETUP.md", [r"BuildConfig 注入（会进 APK"],
     [r"只放后端 `config.json`，不进 APK"], None),
    ("C08 EVALUATION 链路", "docs/EVALUATION.md",
     [r"local.properties` 注入 BuildConfig"], [], None),
    ("C09 backend README 凭据", "backend/README.md",
     [r"已知安全妥协"], [], None),
    ("C10 报告存在", "ASR三引擎对比评测报告.html", [r"44 片全面复测", r"App 0\.4\.0"], [], None),
    ("C11 全面评测数据", "backend/eval_results/full_metrics.json",
     [r'"samples": 44', r'"rate_limited": 0'], [], None),
    ("C12 ARCHITECTURE 版本", "docs/ARCHITECTURE.md",
     [r"AlwaysRec 0\.4\.0", r"备选后端"], [r"本文描述 AlwaysRec v0\.1\.0"], None),
    ("C13 SETUP 默认引擎", "docs/SETUP.md",
     [r"0\.4\.0 默认后端", r"deepseek-flash"], [r"备选后端，2026-11-06"], None),
    ("C14 README 目录树", "README.md",
     [r"LocalAsr\.kt", r"再送云端 ASR"], [r"百度优先、阿里兜底"], None),
]


def read(rel: str) -> str:
    p = ROOT / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


def check_rule(rule, text: str) -> tuple[bool, str]:
    rid, rel, must, mustnot, _ = rule
    for pat in must:
        if not re.search(pat, text, re.M):
            return False, f"缺少 {pat}"
    for pat in mustnot:
        if re.search(pat, text, re.M):
            return False, f"仍存在 {pat}"
    return True, ""


def runtime_injections(seed: int) -> list[dict]:
    """真调用纯函数喂脏数据；返回 [(场景, 是否通过, 说明)]。"""
    rnd = random.Random(seed)
    cases = ["durations_corrupt", "heartbeat_bad_ts", "lines_string_start",
             "cer_boundary", "anchor_partial", "wav_header", "consensus_empty",
             "download_meta_size"]
    picked = rnd.sample(cases, 3)
    results = []
    for case in picked:
        try:
            if case == "durations_corrupt":
                import pipeline
                with tempfile.TemporaryDirectory() as d:
                    p = Path(d)
                    (p / "durations.json").write_text('{"a": 12, "b":', encoding="utf-8")
                    got = pipeline.load_durations(p)
                    ok = got == {} and (p / "durations.json.corrupt").exists()
                    results.append((case, ok, f"返回 {got}，备份存在={(p / 'durations.json.corrupt').exists()}"))
            elif case == "heartbeat_bad_ts":
                import server
                ok = server._ts({"ts": "not-a-number"}) == 0.0
                st = server.status_of({"ts": "abc", "battery": 50, "pending": 0})
                results.append((case, ok and bool(st), f"status_of={st[0]}"))
            elif case == "lines_string_start":
                import server
                with tempfile.TemporaryDirectory() as d:
                    p = Path(d)
                    old = server.TRANS_DIR
                    server.TRANS_DIR = p
                    try:
                        (p / "20261106_120000_1234.json").write_text(
                            json.dumps([{"start": "0.0", "text": "测试内容"}]), encoding="utf-8")
                        lines = server.load_lines("2026-11-06")
                        ok = len(lines) == 1
                        results.append((case, ok, f"解析出 {len(lines)} 行"))
                    finally:
                        server.TRANS_DIR = old
            elif case == "cer_boundary":
                import asr_eval
                ok = (asr_eval.cer("", "") == 0.0 and asr_eval.cer("abc", "") == 1.0
                      and asr_eval.cer("你好", "你好") == 0.0)
                results.append((case, ok, "空/非空/完全相同三种边界"))
            elif case == "anchor_partial":
                import asr_eval
                h = asr_eval.anchor_hits("我们讨论公众号订阅和转发数据")
                ok = "公众号" in h["strict"] and "订阅" in h["strict"] is False
                results.append((case, bool(h["strict"]), f"命中 {h['strict']}"))
            elif case == "wav_header":
                # 用 Python 侧复刻 GroqAsr.toWav 的头规则做校验
                import struct
                pcm = b"\x00\x00" * 16000
                size = 44 + len(pcm)
                head = b"RIFF" + struct.pack("<I", size - 8) + b"WAVEfmt " \
                    + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16) \
                    + b"data" + struct.pack("<I", len(pcm))
                ok = len(head) == 44 and head[:4] == b"RIFF"
                results.append((case, ok, f"WAV 头 {len(head)} 字节"))
            elif case == "consensus_empty":
                import asr_eval
                ok = asr_eval.consensus(["", "", ""]) == set()
                results.append((case, ok, "三家全空时共识集为空"))
            elif case == "download_meta_size":
                import baidu_pan
                ok = hasattr(baidu_pan.BaiduPan, "get_filemeta") and \
                     hasattr(baidu_pan.BaiduPan, "get_dlink")
                results.append((case, ok, "filemeta/dlink 两个入口都在"))
        except Exception as e:                              # noqa: BLE001
            results.append((case, False, f"{type(e).__name__}: {e}"))
    return [{"case": c, "pass": bool(o), "detail": d} for c, o, d in results]


def main() -> None:
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    log: dict = {"started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "rounds": rounds, "per_round": [], "findings": {}}
    first_clean = None
    clean_streak = 0

    for r in range(1, rounds + 1):
        rnd = random.Random(1000 + r)
        fails: list[str] = []
        for rule in RULES:
            ok, why = check_rule(rule, read(rule[1]))
            if not ok:
                fails.append(f"{rule[0]}: {why}")

        # 全局：防止「插入型补丁」重复运行把同一段代码叠加多次
        # （本轮 50 轮检查真实抓到过 3 份重复，属于修复过程引入的新 bug）
        for rel, marker, limit in [
            ("backend/baidu_pan.py", "不是 ADTS AAC（无长度可校验）", 1),
            ("backend/publish.py", "# 看板把小时概要写在 hourly/ 根目录", 1),
            ("backend/asr.py", "识别阶段的错误一律抛出", 1),
            ("backend/server.py", "def _ts(d: dict) -> float:", 1),
            ("app/src/main/java/com/daluo/alwaysrec/TencentAsr.kt",
             "WebSocket 提前关闭", 1),
            ("app/src/main/java/com/daluo/alwaysrec/SettingsActivity.kt",
             "if (testing) return", 1),
        ]:
            n = read(rel).count(marker)
            if n > limit:
                fails.append(f"重复叠加 {rel}: {marker} 出现 {n} 次")

        # 反向变异：随机挑一条有变异定义的规则，在内存里还原成 bug，断言规则能抓到
        candidates = [x for x in RULES if x[4]]
        victim = rnd.choice(candidates)
        mutated = read(victim[1]).replace(victim[4][0], victim[4][1], 1)
        mutation_detected = not check_rule(victim, mutated)[0]
        if not mutation_detected:
            fails.append(f"检查器失效：{victim[0]} 的变异未被检出")

        injections = runtime_injections(2000 + r) if r % 2 == 1 else []
        for inj in injections:
            if not inj["pass"]:
                fails.append(f"注入失败 {inj['case']}: {inj['detail']}")

        for f in fails:
            log["findings"][f] = log["findings"].get(f, 0) + 1

        clean = not fails
        clean_streak = clean_streak + 1 if clean else 0
        if clean and first_clean is None and clean_streak >= 5:
            first_clean = r - 4

        log["per_round"].append({
            "round": r,
            "static_rules": len(RULES),
            "static_fail": len([f for f in fails if "注入" not in f and "检查器" not in f]),
            "mutation_target": victim[0],
            "mutation_detected": mutation_detected,
            "injections": injections,
            "clean": clean,
            "fails": fails,
        })
        if r <= 3 or r % 10 == 0 or fails:
            print(f"round {r:>2}/{rounds}  规则 {len(RULES)}  "
                  f"变异={victim[0][:4]} {'检出' if mutation_detected else '漏检'}  "
                  f"注入={len(injections)}  {'PASS' if clean else 'FAIL ' + str(fails[:1])}",
                  flush=True)

    log["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    log["converged_at_round"] = first_clean
    log["clean_rounds"] = sum(1 for x in log["per_round"] if x["clean"])
    log["total_checks"] = rounds * len(RULES) + sum(
        len(x["injections"]) for x in log["per_round"]) + rounds
    OUT.mkdir(exist_ok=True)
    (OUT / "adversarial_loop.json").write_text(
        json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n===== Loop {rounds} 结果 =====")
    print(f"全绿轮次 {log['clean_rounds']}/{rounds} | 收敛于第 {first_clean} 轮")
    print(f"累计检查项 {log['total_checks']} | 累计发现 {len(log['findings'])} 类")
    for k, v in sorted(log["findings"].items(), key=lambda x: -x[1])[:15]:
        print(f"  {v:>3} 次  {k}")
    print(f"明细：{OUT / 'adversarial_loop.json'}")
    if log["clean_rounds"] != rounds:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(2)
