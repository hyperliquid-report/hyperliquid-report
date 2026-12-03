#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""界面双语（中文 / English）。

设计
----
1. 中文是源语言：模板与前端 JS 里写的都是中文，`t()` / JS 的 `L()` 查词典翻译成英文，
   查不到就原样返回中文 —— 词典漏了某条最多是那一条显示中文，不会报错；
2. 语言选择记在 Cookie `hl_lang`（一年），没 Cookie 时用 `HL_DEFAULT_LANG`（默认 zh）；
3. 词典只有 zh → en 一个方向：中文页面永远直接显示原文，不查表；
4. 带 {n} 这类占位符的句子用 `LF()`（前端）/ 模板拼接翻译。

覆盖范围：五个页面模板 + app.js 动态文案 + 忘记密码页内联脚本 + 常见服务端报错。
不翻译：邮件报告正文、日志（保持中文，见 README「界面语言」一节）。
"""

import json
import os

LANGS = ("zh", "en")
COOKIE = "hl_lang"


def default_lang():
    v = (os.getenv("HL_DEFAULT_LANG") or "zh").strip().lower()
    return v if v in LANGS else "zh"


def lang_from_request():
    """Cookie 优先，其次 HL_DEFAULT_LANG。"""
    try:
        from flask import request
        v = (request.cookies.get(COOKIE) or "").strip().lower()
        return v if v in LANGS else default_lang()
    except Exception:  # noqa: BLE001  # Flask 上下文外（脚本 / 测试）
        return default_lang()


# ---------------------------------------------------------------------------
# 词典：中文 → English（键必须与源码里的中文完全一致）
# ---------------------------------------------------------------------------
EN = {
    # ---- 通用 / 导航 ----
    "Hyperliquid 交易分析看板": "Hyperliquid Trading Analytics",
    "Hyperliquid 交易分析": "Hyperliquid Trading ",
    "看板": "Analytics",
    "分析": "Analyze",
    "登录": "Sign in",
    "退出": "Sign out",
    "退出登录": "Sign out",
    "账号": "Username",
    "密码": "Password",
    "保存设置": "Save settings",
    "保存资料": "Save profile",
    "修改密码": "Change password",
    "刷新列表": "Refresh",
    "删除": "Delete",
    "同步": "Sync",
    "添加账户": "Add account",
    "新增用户": "Add user",
    "重置密码": "Reset password",
    "返回登录": "Back to sign in",
    "地址簿": "Address Book",
    "系统设置": "Settings",
    "邮件报告": "Email Report",
    "起始日期": "Start date",
    "当前登录账号": "Signed in as",
    "切换界面语言": "Switch interface language",
    "English": "English",
    "中文": "中文",
    # ---- 查询区 ----
    "0x… 或 主力=0x…（多个用空格分隔）": "0x… or main=0x… (separate multiple with spaces)",
    "管理账户与增量同步": "Manage accounts & incremental sync",
    "定时把报告发到邮箱": "Email the report to you on a schedule",
    "个人资料 / 密码 / 用户管理": "Profile / password / user management",
    # ---- 邮件报告面板 ----
    "邮件报告设置": "Email report settings",
    "启用定时发送": "Enable scheduled sending",
    "频率": "Frequency",
    "每天定时": "Daily at fixed time",
    "每隔 N 小时": "Every N hours",
    "发送时间": "Send time",
    "间隔（小时）": "Interval (hours)",
    "收件邮箱（多个用逗号或空格分隔）": "Recipients (separate with commas or spaces)",
    "报告起始日期": "Report start date",
    "报告地址": "Report addresses",
    "留空 = 地址簿全部账户；也可自定义，空格分隔":
        "Empty = all address-book accounts; or customize, space separated",
    "发送测试邮件": "Send test email",
    "立即发送报告": "Send report now",
    "未加载": "Not loaded",
    "发件 SMTP 在服务器上的 config.env 里统一配置（本页不提供修改入口）；收件邮箱是每个用户自己的邮箱。":
        "Outgoing SMTP is configured in config.env on the server (not editable here); "
        "recipients are each user's own email.",
    "测试邮件": "Test email",
    "报告发送": "Report delivery",
    # ---- 系统设置面板 ----
    "系统设置（个人资料 / 密码 / 注销账号 / 用户管理 / 运行状态）":
        "Settings (profile / password / account deletion / user management / status)",
    "我的显示名": "My display name",
    "显示名": "Display name",
    "我的邮箱（收报告 + 找回密码验证码）": "My email (reports + password reset codes)",
    "原密码": "Current password",
    "新密码（至少 8 位）": "New password (min 8 characters)",
    "再输一次": "Repeat password",
    "想换自己的密码就在这里改；忘记密码用登录页的「忘记密码」。":
        "Change your password here; use “Forgot password” on the sign-in page if forgotten.",
    "注销账号（输入登录密码确认）": "Delete account (confirm with your password)",
    "输入密码后点「注销并清除数据」": "Enter password, then click “Delete account & data”",
    "注销并清除数据": "Delete account & data",
    "注销后你的账号、邮箱设置、地址归属等一切痕迹都会清除；\n        地址数据只有在所有用户都不再持有时才会彻底删除。操作不可恢复，请谨慎。":
        "Deleting your account removes your login, email settings, address ownership and "
        "all other traces; address data is only fully deleted when no user holds it "
        "anymore. This cannot be undone.",
    "发件 SMTP（只读）：只在服务器上的 config.env 里配置，本页不提供修改入口。":
        "Outgoing SMTP (read-only): configured only in config.env on the server; "
        "not editable on this page.",
    "用户管理（管理员）：每个用户用自己的邮箱收报告、找回密码，地址簿各管各的。":
        "User management (admin): each user gets reports and reset codes at their own "
        "email; address books are per-user.",
    "新用户名": "New username",
    "邮箱": "Email",
    "初始密码（至少 8 位）": "Initial password (min 8 characters)",
    "角色": "Role",
    "普通用户": "User",
    "管理员": "Admin",
    "未加载。限速只读，值来自 config.env 的 HL_API_RATE_MIN_MS。":
        "Not loaded. The rate limit is read-only, set via HL_API_RATE_MIN_MS in config.env.",
    "缓存 / 消息队列状态：未加载。": "Cache / message queue status: not loaded.",
    # ---- 地址簿面板 ----
    "账户与增量同步": "Accounts & incremental sync",
    "钱包地址": "Wallet address",
    "0x…（0x 开头共 42 位）": "0x… (starts with 0x, 42 characters)",
    "别名": "Label",
    "如：主账户": "e.g. Main account",
    "如 ops": "e.g. ops",
    "全部增量同步": "Sync all",
    "成交、资金费、账户快照与挂单都存在外部 PostgreSQL。首次同步拉起始日期之后的全量，\n        之后每次只补「上次同步 − 2 小时」到现在的增量；主键去重，重复同步不会产生重复行。":
        "Fills, funding, snapshots and open orders are stored in an external database. "
        "The first sync pulls everything after the start date; later syncs only fetch "
        "“last sync − 2h” to now. Primary-key dedup keeps re-syncing idempotent.",
    "还没有账户：点右上角「地址簿」添加钱包地址，保存后会自动同步入库":
        "No accounts yet: click “Address Book” at the top right to add a wallet; "
        "it syncs automatically after saving",
    "全部": "All",
    "个账户": "accounts",
    # ---- 空态 / 页脚 ----
    "粘贴一个 Hyperliquid 合约账户地址开始。": "Paste a Hyperliquid account address to begin.",
    "还没有地址可以点右上角「地址簿」添加，保存后会自动同步入库。":
        "No address yet? Click “Address Book” at the top right to add one; "
        "it syncs automatically after saving.",
    "多账户：": "Multiple accounts: ",
    "用空格分隔，会自动汇总并给出相关性判断。":
        "separate with spaces; results are aggregated with a correlation check.",
    "数据来自 Hyperliquid 公开 info 接口（": "Data comes from Hyperliquid's public ",
    " 接口": " endpoint (",
    "），仅供个人复盘参考，不构成投资建议。": "), for personal review only; not investment advice.",
    "成交与资金费入库后按需增量同步，服务端缓存": "Fills and funding sync incrementally; "
    "server-side cache",
    "秒；": "s;",
    "存储：": "Storage:",
    "未配置数据库": "database not configured",
    "服务端缓存": "server-side cache",
    # ---- 登录 / 注册 / 初始化 / 忘记密码 ----
    "登录 · Hyperliquid 交易分析": "Sign in · Hyperliquid Trading Analytics",
    "注册账号 · Hyperliquid 交易分析": "Create account · Hyperliquid Trading Analytics",
    "初始化 · Hyperliquid 交易分析": "Setup · Hyperliquid Trading Analytics",
    "找回密码 · Hyperliquid 交易分析": "Forgot password · Hyperliquid Trading Analytics",
    "注册": "Create ",
    "自己的账号": "your account",
    "账号（用户名）": "Username",
    "字母、数字、_ . @ -": "letters, digits, _ . @ -",
    "显示名（可选）": "Display name (optional)",
    "想在报告里显示的名字": "Name shown in reports",
    "邮箱（必填）": "Email (required)",
    "用来收报告邮件和找回密码验证码": "for report emails and password reset codes",
    "确认密码": "Confirm password",
    "创建账号": "Create account",
    "已有账号？": "Already have an account?",
    "忘记密码？": "Forgot your password?",
    "用邮箱验证码重置": "Reset with an email code",
    "还没有账号？": "No account yet?",
    "注册自己的账号": "Create your own account",
    "初始化 Hyperliquid 看板": "Initialize Hyperliquid ",
    "第一次打开需要创建管理员账号（存在数据库里），之后就用它登录。":
        "First run: create the admin account (stored in the database) and sign in with it.",
    "数据库、缓存、队列、发件邮箱等基础设施配置全部写在 config.env 里，本页面不提供配置入口。":
        "Infrastructure (database, cache, queue, SMTP) is configured in config.env; "
        "this page has no config inputs.",
    "管理员账号": "Admin username",
    "邮箱（必填：接收报告邮件、找回密码的验证码）":
        "Email (required: for report emails and password reset codes)",
    "如：赵雪青": "e.g. Alex",
    "发件 SMTP 不在本页面配置：请在服务器上的 config.env 里写":
        "Outgoing SMTP is not configured here: set",
    "等，": "etc. in config.env on the server, then",
    "重启服务": "restart the service",
    "（当前已配置，页面上只能看到「已配置」）": " (currently configured; the page only "
    "shows “configured”)",
    "（当前尚未配置，邮件报告与验证码暂不可用）":
        " (not configured yet; email reports and reset codes are unavailable)",
    "创建管理员并进入": "Create admin & sign in",
    "数据库尚未连接：请先在服务器上配置 HL_DATABASE_URL 或项目根目录的 config.env，然后重启服务。":
        "Database not connected: set HL_DATABASE_URL (or config.env in the project root) "
        "on the server, then restart.",
    "密码只存 PBKDF2 哈希；邮箱、地址簿、邮件设置都存在数据库，之后随时可改。":
        "Passwords are stored as PBKDF2 hashes; email, address book and email settings "
        "live in the database and can be changed anytime.",
    "找回密码 · 邮箱验证码": "Forgot password · email code",
    "第一步：填用户名或注册邮箱，我们会往该账号绑定的邮箱发 6 位验证码（10 分钟内有效）。":
        "Step 1: enter your username or email; we'll send a 6-digit code to the bound "
        "email (valid 10 minutes).",
    "第二步：用验证码设置新密码。": "Step 2: set a new password with the code.",
    "用户名或邮箱": "Username or email",
    "发送验证码": "Send code",
    "邮箱里收到的验证码": "Code from your email",
    "6 位数字": "6 digits",
    # ---- 忘记密码页内联脚本 ----
    "请求失败：": "Request failed: ",
    "先填用户名或邮箱": "Enter your username or email first",
    "验证码已发送，请查收邮箱（含垃圾箱）": "Code sent; check your inbox (and spam)",
    "发送失败": "Send failed",
    "用户名、验证码和新密码都要填": "Username, code and new password are all required",
    "两次输入的新密码不一致": "The two new passwords don't match",
    "新密码至少 8 位": "New password must be at least 8 characters",
    "密码已重置": "Password reset",
    "，3 秒后回登录页…": " — back to sign-in in 3s…",
    "重置失败": "Reset failed",
    # ---- 登录 / 注册 / 初始化的服务端报错（模板里 t(error) 会查到） ----
    "账号或密码不正确": "Incorrect username or password",
    "数据库还没连接，请先配置 HL_DATABASE_URL 再刷新。":
        "Database not connected: set HL_DATABASE_URL and reload.",
    "本系统未开放自助注册，请联系管理员创建账号。":
        "Self-registration is disabled; ask an admin to create your account.",
    # ---- KPI / 报表标题（app.js render） ----
    "净盈亏": "Net PnL",
    "已实现 − 手续费 + 资金费": "Realized − fees + funding",
    "毛已实现盈亏": "Gross realized PnL",
    "不含费用": "before fees",
    "手续费": "Fees",
    "资金费": "Funding",
    "正=收取 负=支付": "positive = received, negative = paid",
    "成交额": "Volume",
    "名义金额合计": "total notional",
    "成交笔数": "Trades",
    "胜率": "Win rate",
    "盈亏比(PF)": "Profit factor (PF)",
    "总盈利 ÷ 总亏损": "gross profit ÷ gross loss",
    "均单笔盈亏比": "Avg win / avg loss",
    "均盈利 ÷ 均亏损": "avg win ÷ avg loss",
    "总资产": "Total assets",
    "可用余额": "Available",
    "合约权益": "Perp equity",
    "含未实现盈亏": "incl. unrealized PnL",
    "占用保证金": "Margin used",
    "持仓占用": "held by positions",
    "合约可提": "Withdrawable",
    "合约账户可提取额": "withdrawable from the perp account",
    "总余额": "total balance",
    "（{n} 个子账户合计）": " (sum of {n} sub-accounts)",
    "子账户对比": "Sub-account comparison",
    "合计": "Total",
    "账户": "Account",
    "总资产（总余额）": "Total assets",
    "仓位价值": "Position value",
    "毛盈亏": "Gross PnL",
    "笔数": "Trades",
    "持仓": "Positions",
    "当前持仓与风险": "Current positions & risk",
    "当前无持仓": "No open positions",
    "币种": "Coin",
    "数量": "Size",
    "开仓价": "Entry",
    "标记价": "Mark",
    "名义价值": "Notional",
    "未实现盈亏": "Unrealized PnL",
    "收益率": "Return",
    "杠杆": "Leverage",
    "强平价": "Liq. price",
    "距强平": "To liq.",
    "当前挂单": "Open orders",
    "未成交的限价单 / 触发单，按名义金额从大到小": "unfilled limit / trigger orders, by notional",
    "挂单总数": "Open orders",
    "买入 / 卖出": "Buy / sell",
    "挂单名义金额": "Order notional",
    "条件单 / 只减仓": "Trigger / reduce-only",
    "（买 {b} / 卖 {s}）": " (buy {b} / sell {s})",
    "{n} 单": "{n} order(s)",
    "笔": "",
    "挂单接口这次没返回数据，无法确认是否有挂单（不代表没有挂单）。":
        "The order endpoint returned nothing this time, so open orders can't be "
    "confirmed (there may still be some).",
    "当前没有未成交的挂单。": "No unfilled open orders right now.",
    "方向": "Direction",
    "类型": "Type",
    "剩余数量": "Remaining",
    "原始数量": "Original size",
    "委托价": "Order price",
    "触发价": "Trigger price",
    "标记": "Flags",
    "下单时间": "Placed at",
    "只减仓": "Reduce only",
    "持仓保护": "TP/SL",
    "市价": "Market",
    "已成交 {v}": "filled {v}",
    "币种表现明细": "Coin breakdown",
    "时间": "Time",
    "盈亏": "PnL",
    "单笔表现": "Trade extremes",
    "最大盈利": "Best trades",
    "最大亏损": "Worst trades",
    "累计净盈亏曲线": "Cumulative net PnL",
    "已实现净盈亏（含手续费与资金费）": "realized net PnL (incl. fees and funding)",
    "总资产曲线": "Total assets curve",
    "按当前总资产与每日累计净盈亏反推，未剔除出入金":
        "backed out from current assets minus cumulative PnL; transfers not excluded",
    "终点为当前总资产 ": "Endpoint is current total assets ",
    "；历史点为「当前总资产 − 其后累计净盈亏」，因此转入/转出当天会跳变":
        "; historical points are “current assets − subsequent PnL”, so days with "
    "deposits/withdrawals jump",
    "每日净盈亏": "Daily net PnL",
    "盈亏归因": "PnL attribution",
    "按币种净盈亏": "Net PnL by coin",
    "按交易方向": "By direction",
    "已实现盈亏": "Realized PnL",
    "数据区间 ": "Period ",
    "生成于 ": "generated ",
    "个子账户汇总": "sub-accounts combined",
    "单账户": "single account",
    "笔成交": "trades",
    "缓存 ": "cached ",
    "数据提示 ": "data notes ",
    "条": "",
    "增量 +": "incremental +",
    "条资金费": "funding records",
    "库内 ": "stored ",
    "个账户同步失败": "account(s) failed to sync",
    "正在拉取数据并计算…首次分析大账户可能需要几十秒（分页抓全量成交）。":
        "Fetching data and computing… first analysis of a big account can take tens "
    "of seconds (paged full-history pull).",
    "取数失败：": "Fetch failed: ",
    "秒内服务器没有返回。请查看 web 容器日志，或稍后重试。":
        "s with no server response. Check the web container logs or retry later.",
    "先填一个钱包地址，或点右上角「地址簿」添加。":
        "Enter a wallet address first, or add one via “Address Book” at the top right.",
    # ---- 邮件报告 / 设置 / 用户管理（app.js 状态消息） ----
    "SMTP 已配置（": "SMTP configured (",
    "SMTP 未配置（在 config.env 的 HL_SMTP_* 里配）": "SMTP not configured (set it in "
    "config.env HL_SMTP_*)",
    "上次发送 ": "last sent ",
    "下次发送 ": "next send ",
    "上次错误：": "last error: ",
    "加载失败": "Load failed",
    "加载失败：": "Load failed: ",
    "已保存。": "Saved.",
    "保存失败": "Save failed",
    "保存失败：": "Save failed: ",
    "{label}中…": "{label}…",
    "{label}成功：": "{label} succeeded: ",
    "{label}失败：": "{label} failed: ",
    "已配置（来自配置文件）：": "Configured (from config file): ",
    "。要修改请改 config.env 的 HL_SMTP_* 后重启服务。":
        ". To change it, edit HL_SMTP_* in config.env and restart.",
    "尚未配置。请在 config.env 里写 HL_SMTP_HOST / HL_SMTP_USER / HL_SMTP_PASS 等后重启服务；未配置时邮件报告与验证码不可用。":
        "Not configured. Set HL_SMTP_HOST / HL_SMTP_USER / HL_SMTP_PASS in config.env "
    "and restart; until then email reports and reset codes are unavailable.",
    "密码已更新": "Password updated",
    "修改失败": "Change failed",
    "当前账号 {u}（{r}，地址簿 {n} 个账户）": "Signed in as {u} ({r}, {n} accounts in book)",
    "最近登录 ": "last login ",
    "还没有其他用户。": "No other users yet.",
    "共 {n} 个用户。": "{n} user(s) in total.",
    "共 {n} 个账户，库内 {m} 笔成交。": "{n} account(s), {m} stored trades.",
    "加载中…": "Loading…",
    "保存中…": "Saving…",
    "创建中…": "Creating…",
    "删除中…": "Deleting…",
    "重置中…": "Resetting…",
    "注销中…": "Deleting account…",
    "同步「{label}」中…": "Syncing “{label}”…",
    "同步全部账户中…": "Syncing all accounts…",
    "用户名和初始密码必填": "Username and initial password are required",
    "已创建。把用户名和初始密码告诉对方，首次登录后可自行改密码。":
        "Created. Share the username and initial password; they can change it after "
    "first sign-in.",
    "创建失败": "Create failed",
    "创建失败：": "Create failed: ",
    "给 {user} 设置新密码（至少 8 位）：": "Set a new password for {user} (min 8 characters):",
    "密码至少 8 位": "Password must be at least 8 characters",
    "已重置 {user} 的密码。": "Password reset for {user}.",
    "重置失败：": "Reset failed: ",
    "确定删除用户 {user}？其个人邮件设置会一并清掉（历史数据保留）。":
        "Delete user {user}? Their email settings are removed too (history is kept).",
    "已删除 {user}。": "Deleted {user}.",
    "删除失败": "Delete failed",
    "删除失败：": "Delete failed: ",
    "请先输入登录密码确认。": "Enter your password to confirm.",
    "确定注销账号？\n你的账号、邮箱设置、地址归属等一切痕迹都会清除；地址数据只有在所有用户都不再持有时才会彻底删除。\n操作不可恢复。":
        "Delete your account?\nYour login, email settings, address ownership and all "
    "other traces are removed; address data is only fully deleted when no user holds "
    "it.\nThis cannot be undone.",
    "账号已注销": "Account deleted",
    "注销失败": "Delete failed",
    "注销失败：": "Delete failed: ",
    "当前限速（只读）：相邻请求最小间隔 {ms} ms（约 {m}）。要修改请改 config.env 的 HL_API_RATE_MIN_MS 后重启服务。":
        "Rate limit (read-only): min {ms} ms between requests (≈ {m}). To change it, "
    "edit HL_API_RATE_MIN_MS in config.env and restart.",
    "不限速": "no limit",
    "{n} 次/秒": "{n} req/s",
    "已启用 {driver}": "enabled: {driver}",
    "未配置（只用进程内缓存）": "not configured (in-process cache only)",
    "未配置（同步在请求内原地执行）": "not configured (sync runs in-request)",
    "worker 已处理 {n} 个任务": "worker processed {n} jobs",
    "，失败 {n}": ", {n} failed",
    "缓存：": "Cache: ",
    "；消息队列：": "; queue: ",
    "地址簿是空的，在上面填地址添加一个。": "The address book is empty; add an address above.",
    "同步失败": "Sync failed",
    "已同步": "Synced",
    "未同步": "Not synced",
    "笔成交": "trades",
    "条资金费": "funding records",
    "全部 {n} 个账户": "All {n} accounts",
    "先填钱包地址": "Enter a wallet address first",
    "已添加。该地址同时被 {n} 个用户持有：数据只存一份，各自管各自的别名。":
        "Added. {n} user(s) hold this address: data is stored once, labels are per-user.",
    "已添加，点「同步」或直接「分析」拉取数据。":
        "Added; click “Sync” or “Analyze” to pull data.",
    "已更新别名。": "Label updated.",
    "从地址簿移除「{label}」？该地址的交易数据只有在所有用户都不再持有时才会彻底清除，其他人还持有时会继续保留（对你是彻底移除）。":
        "Remove “{label}” from your address book? Its data is only fully deleted when "
    "no user holds it; others still holding it keeps the data (removed for you).",
    "已移除：该地址无人持有，历史数据已彻底清除。":
        "Removed: no one holds this address anymore; history fully deleted.",
    "已移除你的地址簿；该地址还有其他用户持有，数据继续保留。":
        "Removed from your book; other users still hold it, data kept.",
    "已加入同步队列 {n} 个任务。": "{n} job(s) queued for sync.",
    "已加入同步队列，后台 worker 会按限速节奏逐个同步":
        "Queued; the background worker will sync them one by one under the rate limit",
    "新增成交 {f} 笔、资金费 {g} 条{err}。": "Added {f} trades and {g} funding records{err}.",
    "，失败 {n} 个账户": ", {n} account(s) failed",
    "同步失败：": "Sync failed: ",
    "平仓类 {n} 笔": "{n} closing",
    "占毛盈亏 {v}%": "{v}% of gross PnL",
    "{w} 胜 / {l} 负": "{w} wins / {l} losses",
    "界面「总余额」": "UI “total balance”",
    "取数超时：": "Fetch timed out: ",
    # ---- 常见服务端 API 报错（前端 L() 兜底翻译） ----
    "未登录或会话已过期": "Not signed in or session expired",
    "数据库未连接": "Database not connected",
    "地址格式不对：应为 0x 开头、共 42 位": "Invalid address: expected 0x-prefixed, 42 characters",
    "地址格式不对": "Invalid address",
    "该地址不在你的地址簿里": "That address is not in your address book",
    "地址簿是空的，先添加一个账户": "Your address book is empty; add an account first",
    "保存失败：": "Save failed: ",
    "请填写有效的邮箱（用来接收报告和找回密码验证码）": "Enter a valid email (for reports "
    "and password reset codes)",
    "该邮箱已被其他账号使用": "That email is already used by another account",
    "显示名太长（最多 60 字）": "Display name too long (max 60 characters)",
    "别名太长（最多 60 字）": "Label too long (max 60 characters)",
    "未配置数据库：请设置 HL_DATABASE_URL 后重启服务": "Database not configured: set "
    "HL_DATABASE_URL and restart",
    "只有管理员可以管理登录用户": "Only admins can manage users",
    "用户不存在": "User not found",
    "不能删除当前登录的账号": "Cannot delete the account you're signed in with",
    "至少要保留一个管理员账号": "At least one admin account must remain",
    "未登录或会话已过期，请重新登录": "Not signed in or session expired; sign in again",
}



EN.update({
    "总余额 − 合约抵押": "total balance − perp margin",
    "只下载库里没有的那一段": "only fetches the part not yet stored",
})


def t(text, lang=None):
    """中文 → 目标语言；zh 或查不到时原样返回。"""
    if lang is None:
        lang = lang_from_request()
    if lang != "en":
        return text
    return EN.get(text, text)


def js_dict(lang):
    """给前端 window.HL_I18N 的词典（zh 时给空对象，省流量）。"""
    return dict(EN) if lang == "en" else {}


def js_json(lang):
    return json.dumps(js_dict(lang), ensure_ascii=False, sort_keys=True)
