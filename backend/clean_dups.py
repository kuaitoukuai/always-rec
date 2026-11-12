# -*- coding: utf-8 -*-
"""清理百度网盘 `_摘要` / `_状态` 里被 /api/create 自动改名产生的副本。

背景：百度 `/api/create` 遇到同名文件默认**新建副本**，文件名会被改成
`<原名>_<日期>_<时分秒>.json`。0.2.x 每回写一次就多一份，
实测 `_摘要` 5 份、`_状态` 83 份，`2026-11-06.json` 这个名字里存的其实是最早那份。

0.3.1 起 `publish.py` 改成「先删再传」，不会再产生新的；
这个脚本用来清历史垃圾。

用法：
    python clean_dups.py            # 只列出，不删（默认）
    python clean_dups.py --apply    # 真的删

判定：文件名匹配 `^<主名>_\\d{8}_\\d{6}\\.json$`，且同目录下存在主名文件。
只删这种「带时间戳的副本」，其它文件一律不动。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, ".")
from baidu_pan import BaiduPan  # noqa: E402
from pipeline import load_config  # noqa: E402

CFG = load_config(Path(__file__).with_name("config.json"))
ROOT = CFG["baidu"]["remote_dir"].rstrip("/")

DIRS = [f"{ROOT}/_摘要", f"{ROOT}/_状态"]
DUP = re.compile(r"^(?P<base>.+)_(\d{8})_(\d{6})\.json$")


def main() -> int:
    apply = "--apply" in sys.argv
    pan = BaiduPan(CFG["baidu"]["cookie_file"])

    total = 0
    for d in DIRS:
        try:
            items = pan.list_dir(d)
        except Exception as e:
            print(f"跳过 {d}: {e}")
            continue
        names = {i["server_filename"] for i in items if not i.get("isdir")}
        dups = []
        for name in sorted(names):
            m = DUP.match(name)
            if not m:
                continue
            # 主名存在才删；主名不在说明这可能是唯一一份，别动
            if m.group("base") + ".json" in names:
                dups.append(name)

        print(f"\n{d}：共 {len(names)} 个文件，可清理副本 {len(dups)} 个")
        for name in dups:
            size = next((i.get("size", 0) for i in items if i["server_filename"] == name), 0)
            print(f"  - {name}  ({size} B)")
            total += 1
            if apply:
                ok = pan.delete(f"{d}/{name}")
                if not ok:
                    print("    删除失败")

    print(f"\n{'已删除' if apply else '待删除'} {total} 个文件")
    if not apply and total:
        print("确认无误后执行：python clean_dups.py --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
