# -*- coding: utf-8 -*-
"""
从百度网盘抽取「全面评测」样本集。
==================================
覆盖 4 个来源（两台设备 × 两天 + 旧布局），优先挑手机端已转出 txt 的片段
（说明 VAD 判定有人声），并保留少量无 txt 的作噪声对照。

产物：
  backend/eval_samples/<tag>__<name>.aac / .txt
  backend/eval_samples/manifest.json
"""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from baidu_pan import BaiduPan  # noqa: E402

OUT = HERE / "eval_samples"
OUT.mkdir(exist_ok=True)
CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
PAN = BaiduPan(CFG["baidu"]["cookie_file"])

# (来源标签, 网盘目录, 目标片数, 是否要求有 txt)
SOURCES = [
    ("backup1106", "/录音记录/备用机/2026-11-06", 10, True),
    ("main1106", "/录音记录/主力机/2026-11-06", 10, True),
    ("legacy1106", "/录音记录/2026-11-06", 5, True),
    ("today1107", "/录音记录/25060RK16C-b02132/2026-11-07", 15, True),
]
NOISE_EXTRA = 4  # 额外取几片没有 txt 的，作为噪声/空转对照


def pick(items: list[dict], need_txt: bool, n: int, seed: int) -> list[dict]:
    files = [x for x in items if str(x.get("server_filename", "")).endswith(".aac")]
    txts = {str(x["server_filename"])[:-4] for x in items
            if str(x.get("server_filename", "")).endswith(".txt")}
    if need_txt:
        files = [x for x in files if str(x["server_filename"])[:-4] in txts]
    else:
        files = [x for x in files if str(x["server_filename"])[:-4] not in txts]
    files.sort(key=lambda x: x.get("server_filename", ""))
    if not files:
        return []
    rnd = random.Random(seed)
    # 按时间轴均匀分段，每段随机取一片，避免全挤在某一小时
    buckets: list[list[dict]] = [[] for _ in range(n)]
    for i, f in enumerate(files):
        buckets[min(n - 1, i * n // len(files))].append(f)
    return [rnd.choice(b) for b in buckets if b][:n]


def main() -> None:
    manifest: list[dict] = []
    noise_pool: list[tuple[str, str, dict]] = []
    for si, (tag, remote, n, need_txt) in enumerate(SOURCES):
        print(f"\n=== {tag} {remote} ===", flush=True)
        items = PAN.list_dir(remote)
        chosen = pick(items, need_txt, n, seed=1107 + si)
        # 记录无 txt 的候选，稍后单独挑噪声对照（每个来源各 1 片）
        no_txt = pick(items, False, NOISE_EXTRA, seed=900 + si)
        for x in no_txt[:1]:
            noise_pool.append((tag, remote, x))

        for x in chosen:
            name = str(x["server_filename"])
            local = OUT / f"{tag}__{name}"
            txt_local = OUT / f"{tag}__{name[:-4]}.txt"
            if not local.exists():
                try:
                    PAN.download(f"{remote}/{name}", str(local))
                except Exception as e:  # noqa: BLE001
                    print(f"  下载失败 {name}: {str(e)[:80]}", flush=True)
                    continue
            remote_txt = f"{remote}/{name[:-4]}.txt"
            if not txt_local.exists():
                try:
                    PAN.download(remote_txt, str(txt_local))
                except Exception:  # noqa: BLE001
                    pass
            ref = txt_local.read_text(encoding="utf-8", errors="ignore").strip() if txt_local.exists() else ""
            manifest.append({
                "tag": tag, "remote": remote, "name": name,
                "file": local.name, "bytes": local.stat().st_size,
                "ref_txt": ref,
            })
            print(f"  {name} {local.stat().st_size:>7}B  txt={len(ref):>3}字  {ref[:36]}", flush=True)

    # 噪声对照：从不同来源各取一片无 txt 的
    for tag, remote, x in noise_pool[:NOISE_EXTRA]:
        name = str(x["server_filename"])
        local = OUT / f"{tag}__noise__{name}"
        if not local.exists():
            try:
                PAN.download(f"{remote}/{name}", str(local))
            except Exception as e:  # noqa: BLE001
                print(f"  噪声片下载失败 {name}: {str(e)[:80]}", flush=True)
                continue
        manifest.append({
            "tag": tag + "_noise", "remote": remote, "name": name,
            "file": local.name, "bytes": local.stat().st_size, "ref_txt": "",
        })
        print(f"  [噪声] {name} {local.stat().st_size}B", flush=True)

    (OUT / "manifest.json").write_text(
        json.dumps({"fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "items": manifest}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n共 {len(manifest)} 片，清单：{OUT / 'manifest.json'}", flush=True)


if __name__ == "__main__":
    main()
