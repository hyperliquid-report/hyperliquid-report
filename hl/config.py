#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""地址校验等小工具。

地址簿不再从文件/环境变量初始化：账户全部在页面「地址簿」里添加，存数据库。
这里只保留地址格式校验，供前端提交与 API 共用。
"""

import re

ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def is_address(value):
    return bool(ADDR_RE.match((value or "").strip()))
