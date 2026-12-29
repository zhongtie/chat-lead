# -*- coding: utf-8 -*-
"""规则实体抽取：手机号、身份证、银行卡、虚拟币地址、链接、QQ、微信号。"""
import re

PATTERNS = [
    ("身份证号", re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")),
    ("银行卡号", re.compile(r"(?<!\d)(?:62\d{14,17}|[45]\d{15})(?!\d)")),
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("虚拟币地址", re.compile(r"(?<![A-Za-z0-9])(?:T[1-9A-HJ-NP-Za-km-z]{33}|0x[a-fA-F0-9]{40})(?![A-Za-z0-9])")),
    ("链接", re.compile(r"(?:https?://|www\.)[^\s，。、；）)】\"'<>]+", re.I)),
    ("QQ号", re.compile(r"(?:QQ|qq|扣扣|企鹅)\s*[:：号]?\s*(\d{5,11})")),
    ("微信号", re.compile(r"(?:微信|V信|VX|vx|wx|weixin|wechat)\s*[:：号]?\s*([A-Za-z][-_A-Za-z0-9]{5,19})")),
]


def extract(text):
    """返回 [[类型, 值], ...]，同一位置重叠的只保留优先级高的。"""
    text = text or ""
    taken = []
    out = []
    for label, pat in PATTERNS:
        for m in pat.finditer(text):
            s, e = m.start(), m.end()
            if any(not (e <= a or s >= b) for a, b in taken):
                continue
            val = m.group(1) if pat.groups else m.group(0)
            val = (val or "").strip()
            if not val or len(val) < 5:
                continue
            taken.append((s, e))
            out.append([label, val])
    # 去重
    seen = set()
    uniq = []
    for label, val in out:
        if (label, val) in seen:
            continue
        seen.add((label, val))
        uniq.append([label, val])
    return uniq
