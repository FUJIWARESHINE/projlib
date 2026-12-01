# -*- coding: utf-8 -*-
"""生成 / 查看 / 重置 WPS 插件对接用的 API Key。

用法（在仓库根目录，或容器里）：

    python tools/sync_key.py            # 有就显示，没有就生成
    python tools/sync_key.py --rotate   # 强制换一个新的（旧的立刻失效）
    python tools/sync_key.py --show     # 只显示（没有就生成一个）

Docker 里执行：
    docker exec -it projlib python tools/sync_key.py

指定数据目录（起临时验证实例时用）：
    PROJLIB_DATA_DIR=D:\\xxx\\data python tools/sync_key.py
"""
from __future__ import annotations

import os
import secrets
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import db  # noqa: E402


def main(argv) -> int:
    rotate = "--rotate" in argv
    key = str(db.get_settings().get("sync_api_key") or "").strip()

    if rotate or not key:
        key = "qsk_" + secrets.token_hex(16)
        db.update_settings({"sync_api_key": key})
        print("已生成新的同步密钥（旧密钥立即失效）" if rotate else "已生成同步密钥")
    else:
        print("当前同步密钥")

    print("")
    print("  " + key)
    print("")
    print("把这个 key 填进 WPS 插件「同步到库」的首次设置里。")
    print("数据目录：" + db.get_data_dir())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
