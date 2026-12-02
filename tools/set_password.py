#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创建/重置看板登录账号（写数据库，密码不回显、不落明文）。

用法
----
    export HL_DATABASE_URL=postgresql://user:pass@host:5432/hyperliquid
    python3 tools/set_password.py --list              # 看有哪些账号
    python3 tools/set_password.py admin               # 新建或重置 admin 的密码
    python3 tools/set_password.py admin --label 管理员 --email you@x.com
    python3 tools/set_password.py admin --delete      # 删除账号
    printf '%s\n' "$PASS" | python3 tools/set_password.py admin --stdin

页面首次打开（库里没有账号）也能直接创建管理员；这个脚本用于忘记密码/批量维护。
存入 hl_users 的只有 PBKDF2-HMAC-SHA256 哈希（20 万轮 + 每账号随机盐）。
"""

import argparse
import getpass
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hl import db as hldb  # noqa: E402
from hl import store as hlst  # noqa: E402
from hl.auth import USERNAME_RE, hash_password  # noqa: E402


def connect():
    dsn = hldb.dsn_from_env()
    if not dsn:
        sys.exit("未配置数据库：请设 HL_DATABASE_URL（如 postgresql://user:pass@host:5432/hyperliquid）")
    db = hldb.Database(dsn)
    db.init_schema()
    return hlst.ReportStore(db)


def read_password(args, username):
    if args.stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass("为 %s 设置密码（至少 8 位，输入不回显）：" % username)
        again = getpass.getpass("再输入一次：")
        if pw != again:
            sys.exit("两次输入不一致，未修改任何东西")
    if len(pw) < 8:
        sys.exit("密码至少 8 位")
    return pw


def main():
    ap = argparse.ArgumentParser(description="看板登录账号维护（数据库）")
    ap.add_argument("username", nargs="?", help="账号名（字母/数字/_.@-）")
    ap.add_argument("--label", default="", help="显示名，默认与账号相同")
    ap.add_argument("--email", default="", help="邮箱（收报告与找回密码验证码）")
    ap.add_argument("--delete", action="store_true", help="删除该账号")
    ap.add_argument("--list", action="store_true", help="只列出已有账号")
    ap.add_argument("--stdin", action="store_true", help="从标准输入读密码（不做二次确认）")
    args = ap.parse_args()

    store = connect()
    users = store.list_users()

    if args.list:
        if not users:
            print("数据库里还没有账号：打开页面会进入初始化。")
        for u in users:
            print("  %-20s %-16s %-24s 最近登录 %s" % (u["username"], u.get("display_name") or "",
                                                   u.get("email") or "（未设邮箱）",
                                                   u.get("last_login_at") or "—"))
        return 0

    if not args.username:
        ap.error("需要账号名，或用 --list 查看已有账号")
    name = args.username.strip()
    if not USERNAME_RE.match(name):
        sys.exit("账号名只能用字母、数字和 _ . @ - ，长度 1~64")

    if args.delete:
        if not store.get_user(name):
            sys.exit("账号不存在：%s" % name)
        store.delete_user(name)
        print("已删除账号 %s" % name)
        return 0

    pw = read_password(args, name)
    if store.get_user(name):
        store.update_user_password(name, hash_password(pw))
        if args.label:
            store.set_user_display(name, args.label)
        if args.email:
            store.set_user_email(name, args.email)
        print("已重置账号 %s 的密码。" % name)
    else:
        store.create_user(name, hash_password(pw), args.label or name,
                          args.email or None)
        print("已创建账号 %s。" % name)
    print("刷新页面即可用新密码登录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
