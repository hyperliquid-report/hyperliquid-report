#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 hl/schema.py 里的建表语句导出成 db/schema.sql（给 DBA 单独建表用）。

    python3 tools/dump_schema.py            # 写到 db/schema.sql
    python3 tools/dump_schema.py --check    # 只校验文件是否与代码一致（测试用）

测试会跑 --check：改了 schema.py 忘了重新导出会直接失败，避免线上建表与代码不一致。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hl.schema import SCHEMA_VERSION, STATEMENTS, TABLES  # noqa: E402

OUT = os.path.join(ROOT, "db", "schema.sql")


def render():
    lines = [
        "-- Hyperliquid 交易分析看板 · 数据库表结构（PostgreSQL）",
        "-- 由 tools/dump_schema.py 从 hl/schema.py 生成，请勿手改；改表请改 schema.py 后重新导出。",
        "-- schema 版本：v%d" % SCHEMA_VERSION,
        "--",
        "-- 用法（需要建表权限；服务启动时也会自动执行同样的语句）：",
        "--   psql \"postgresql://user:pass@host:5432/hyperliquid\" -f db/schema.sql",
        "",
    ]
    for st in STATEMENTS:
        lines.append(st.strip() + ";")
        lines.append("")
    lines.append("-- 表清单：%s" % ", ".join(TABLES))
    return "\n".join(lines) + "\n"


def main(argv):
    text = render()
    if "--check" in argv:
        try:
            with open(OUT, encoding="utf-8") as fh:
                cur = fh.read()
        except OSError:
            print("缺少 db/schema.sql：先运行 python3 tools/dump_schema.py")
            return 1
        if cur != text:
            print("db/schema.sql 与 hl/schema.py 不一致：请重新运行 tools/dump_schema.py")
            return 1
        print("db/schema.sql 与 hl/schema.py 一致（v%d）" % SCHEMA_VERSION)
        return 0
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(text)
    print("已写入 %s（%d 条语句，v%d）" % (OUT, len(STATEMENTS), SCHEMA_VERSION))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))