# -*- coding: utf-8 -*-
"""
并行下载网盘录音（只下不转写）。

为什么单独写：pipeline 的 collect_pan 是串行的，百度网盘非会员单连接被限到
30KB/s，一天 100MB 要一个多小时。这里开 8 个连接各下一部分，实测能到
1MB/s 以上；下完再跑 `pipeline.py --pan`，它会跳过已存在的文件只做转写。

用法：
    python fetch_pan_fast.py --date 2026-11-06
    python fetch_pan_fast.py --date 2026-11-06 --workers 12
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from baidu_pan import BaiduPan

HERE = Path(__file__).resolve().parent
_local = threading.local()
_lock = threading.Lock()


def cfg_load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def worker_pan(cookie: str) -> BaiduPan:
    pan = getattr(_local, "pan", None)
    if pan is None:
        pan = BaiduPan(cookie)
        _local.pan = pan
    return pan


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    cfg = cfg_load(Path(args.config))
    cookie = cfg["baidu"]["cookie_file"]
    root = cfg["baidu"]["remote_dir"].rstrip("/")
    legacy_dev = cfg["baidu"].get("legacy_device") or ""
    local_root = Path(cfg["work_dir"]).resolve() / "download"

    pan = BaiduPan(cookie)
    targets: list[tuple[str, Path, int]] = []

    entries = pan.list_dir(root)
    for it in entries:
        if not it.get("isdir"):
            continue
        name = it.get("server_filename", "")
        if name.startswith("_"):
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
            if name != args.date:
                continue
            remote, local = f"{root}/{name}", local_root / name
            dev = legacy_dev
        else:
            remote, local = f"{root}/{name}/{args.date}", local_root / name / args.date
            dev = name
        try:
            items = pan.list_dir(remote)
        except Exception as e:
            print(f"[跳过] {remote}: {e}")
            continue
        n = 0
        for f in items:
            fn = f.get("server_filename", "")
            if f.get("isdir") or not (fn.endswith(".aac") or fn.endswith(".txt")):
                continue
            size = int(f.get("size") or 0)
            dst = local / fn
            if dst.exists() and dst.stat().st_size == size and size > 0:
                continue
            targets.append((f"{remote}/{fn}", dst, size))
            n += 1
        print(f"{dev or '旧布局'}/{args.date}: 待下载 {n} 个")

    total_bytes = sum(t[2] for t in targets)
    print(f"共 {len(targets)} 个文件，{total_bytes/1048576:.1f} MB，{args.workers} 线程")
    if not targets:
        return 0

    done = [0, 0]  # 文件数, 字节
    t0 = time.time()
    errors: list[str] = []

    def fetch(item):
        remote, dst, size = item
        p = worker_pan(cookie)
        for attempt in (1, 2):
            try:
                got = p.download(remote, str(dst))
                return got
            except Exception as e:
                if attempt == 2:
                    raise
                time.sleep(0.8)

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch, t): t for t in targets}
        for fut in as_completed(futs):
            remote, dst, size = futs[fut]
            try:
                got = fut.result()
                with _lock:
                    done[0] += 1
                    done[1] += got
                    if done[0] % 20 == 0 or done[0] == len(targets):
                        sp = done[1] / 1048576 / max(time.time() - t0, 0.1)
                        print(f"  {done[0]}/{len(targets)}  {done[1]/1048576:.1f} MB  {sp:.2f} MB/s", flush=True)
            except Exception as e:
                errors.append(f"{remote}: {e}")
                with _lock:
                    done[0] += 1
                print(f"  失败 {remote}: {e}", flush=True)

    print(f"完成：{done[0] - len(errors)} 成功 / {len(errors)} 失败，"
          f"{done[1]/1048576:.1f} MB，{time.time()-t0:.0f}s")
    for e in errors[:10]:
        print("  ", e)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
