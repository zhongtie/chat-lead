# -*- coding: utf-8 -*-
"""研判流水线：按群组切窗口 → 调模型 → 校验证据 → 存线索 → 个人研判。

口径：
- 按群组划分窗口：整群聊天不足一窗则归并一窗，超限则按最小所需窗口数平均切分；
- 窗口内可能包含多位成员的发言，模型按 user_id 分别评价每位发言人，线索归属到具体用户；
- 不同群组之间不混合，不跨群组切窗。
"""
import datetime
import difflib
import json
import re
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed

import config
import llm
import prompts
import store

FALLBACK_LABEL_LEGAL = {it["label"]: it["legal"] for it in prompts.LABELS}

MOCK_RULES = [
    ("电信网络诈骗", "刷单返利", ["刷单", "返利", "垫付", "做任务", "导师", "带单", "提现失败", "解冻", "保证金", "安全账户", "稳赚"]),
    ("网络赌博", "棋牌下注", ["下注", "上分", "下分", "赔率", "返水", "庄家", "开奖", "百家乐", "买码"]),
    ("毒品犯罪", "疑似毒品交易", ["冰毒", "K粉", "麻古", "叶子", "纯度高", "埋包", "货到了"]),
    ("洗钱与两卡跑分", "跑分/收卡", ["跑分", "收卡", "卖卡", "四件套", "码商", "代收", "公户"]),
    ("侵犯公民个人信息", "数据买卖", ["快递数据", "股民", "按条卖", "一手料", "名单打包", "料子"]),
    ("色情与招嫖引流", "", ["包夜", "上门服务", "全套", "加V看片"]),
]
# 演示模式下用于粗略区分"发布/引导口吻"与"受骗/投诉口吻"，避免把受害人直接当成嫌疑人
VICTIM_HINTS = ("被骗", "骗子", "报警", "退钱", "退给我", "还我", "怎么办", "是不是", "借了", "没钱", "输了", "冻结",
                "提不了", "别再", "没到账", "根本", "审核", "怎么还在", "提现失败")
PROMO_HINTS = ("加我", "私聊", "联系我", "找我", "带你", "跟着", "稳赚", "赶紧", "名额", "统一", "规定", "再补",
               "再做", "抓紧", "先做", "找我拿", "私聊我", "秒到", "包更新", "长期")


# ---------------------------------------------------------------- 工具函数

def _parse_dt(ts):
    ts = (ts or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(ts[:19], fmt)
        except Exception:
            continue
    return None


def _most_common(values):
    cnt = {}
    for v in values:
        v = (v or "").strip()
        if not v:
            continue
        cnt[v] = cnt.get(v, 0) + 1
    if not cnt:
        return ""
    return sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def extract_json(text):
    """从模型输出里抠出第一个完整 JSON 对象。"""
    if not text or not text.strip():
        raise ValueError("模型返回为空")
    t = text.strip()
    t = re.sub(r"^```(?:json|JSON)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t).strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    start = t.find("{")
    if start < 0:
        raise ValueError("模型输出中没有 JSON 对象")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(t[start:i + 1])
                except Exception as e:
                    raise ValueError("JSON 解析失败：%s" % e)
    raise ValueError("JSON 不完整（可能被截断）")


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def _to_int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else None


def _norm_severity(v):
    s = str(v or "").strip()
    if s in ("高", "中", "低"):
        return s
    if any(k in s for k in ("高", "严重", "high", "High")):
        return "高"
    if any(k in s for k in ("低", "low", "Low", "弱")):
        return "低"
    return "中"


def _as_list(v):
    if isinstance(v, list):
        return v
    if v in (None, ""):
        return []
    return [v]


def finding_to_dict(r):
    def loads(v, default):
        try:
            return json.loads(v) if v else default
        except Exception:
            return default

    return {
        "id": r["id"],
        "window_id": r["window_id"],
        "batch_id": r["batch_id"],
        "group_id": r["group_id"] or "",
        "group_name": r["group_name"] or "",
        "user_id": r["user_id"] or "",
        "sender": r["sender"] or "",
        "label": r["label"],
        "sub_label": r["sub_label"] or "",
        "severity": r["severity"] or "中",
        "confidence": r["confidence"] or 0,
        "summary": r["summary"] or "",
        "reason": r["reason"] or "",
        "elements": loads(r["elements"], {}),
        "evidence": loads(r["evidence"], []),
        "legal_refs": loads(r["legal_refs"], []),
        "next_steps": loads(r["next_steps"], []),
        "roles": loads(r["roles"], []),
        "model": r["model"] or "",
        "created_at": r["created_at"] or "",
        "evidence_ok": r["evidence_ok"],
        "review": r["review"] or "",
        "review_note": r["review_note"] or "",
        "reviewed_at": r["reviewed_at"] or "",
    }


# ---------------------------------------------------------------- 线索合并

SEVERITY_RANK = {"高": 0, "中": 1, "低": 2}
_SEVERITY_BY_RANK = {0: "高", 1: "中", 2: "低"}


def _dedup(seq):
    """去空、保序去重。"""
    out = []
    for x in seq or []:
        if x in (None, ""):
            continue
        x = str(x)
        if x not in out:
            out.append(x)
    return out


def _agg_review(fs):
    """聚合审阅状态：全空→''；全 confirmed/false→对应值；其余（混合或部分未审）→pending。"""
    if not fs:
        return ""
    rs = [f.get("review") or "" for f in fs]
    if all(r == "" for r in rs):
        return ""
    if all(r == "confirmed" for r in rs):
        return "confirmed"
    if all(r == "false" for r in rs):
        return "false"
    return "pending"


def _evidence_sort_key(e):
    mid = e.get("msg_id") if isinstance(e, dict) else None
    if mid is None:
        return (1, 0, 0)
    try:
        return (0, 0, int(mid))
    except (TypeError, ValueError):
        return (0, 1, str(mid))


def merge_findings_by_label(fs):
    """同一 (group_id, user_id) 的原始线索 dict 列表 → 按 label 合并的线索列表。"""
    buckets = OrderedDict()
    for f in fs or []:
        if not isinstance(f, dict):
            continue
        label = f.get("label") or ""
        buckets.setdefault(label, []).append(f)
    out = []
    for label, bucket in buckets.items():
        first = bucket[0]
        sev_rank = min(SEVERITY_RANK.get(f.get("severity") or "", 1) for f in bucket)
        ev_seen = {}
        for f in bucket:
            for e in f.get("evidence") or []:
                mid = e.get("msg_id") if isinstance(e, dict) else None
                if mid not in ev_seen:
                    ev_seen[mid] = e
        evidence = sorted(ev_seen.values(), key=_evidence_sort_key)
        evidence_ok = 0 if evidence and all(
            isinstance(e, dict) and e.get("fuzzy") for e in evidence) else 1
        role_seen = set()
        roles = []
        for f in bucket:
            for r in f.get("roles") or []:
                key = (r.get("name"), r.get("role")) if isinstance(r, dict) else r
                if key not in role_seen:
                    role_seen.add(key)
                    roles.append(r)
        out.append({
            "label": label,
            "sub_label": "、".join(_dedup(f.get("sub_label") for f in bucket)),
            "severity": _SEVERITY_BY_RANK[sev_rank],
            "confidence": max(float(f.get("confidence") or 0) for f in bucket),
            "summary": "；".join(_dedup(f.get("summary") for f in bucket)),
            "reason": "；".join(_dedup(f.get("reason") for f in bucket)),
            "elements": first.get("elements") if isinstance(first.get("elements"), dict) else {},
            "evidence": evidence,
            "evidence_ok": evidence_ok,
            "legal_refs": _dedup(x for f in bucket for x in (f.get("legal_refs") or [])),
            "next_steps": _dedup(x for f in bucket for x in (f.get("next_steps") or [])),
            "roles": roles,
            "review": _agg_review(bucket),
            "review_note": "；".join(_dedup(f.get("review_note") for f in bucket)),
            "reviewed_at": max((str(f.get("reviewed_at") or "") for f in bucket), default=""),
            "model": "、".join(_dedup(f.get("model") for f in bucket)),
            "created_at": max((str(f.get("created_at") or "") for f in bucket), default=""),
            "finding_ids": [f.get("id") for f in bucket],
            "count": len(bucket),
            "children": list(bucket),
        })
    return out


def group_findings_by_user(fs):
    """原始线索 dict 列表 → 按 (group_id, user_id) 分组并合并的用户组列表。"""
    if not fs:
        return []
    buckets = OrderedDict()
    for f in fs:
        if not isinstance(f, dict):
            continue
        key = (f.get("group_id") or "", f.get("user_id") or "")
        buckets.setdefault(key, []).append(f)
    out = []
    for (gid, uid), bucket in buckets.items():
        clues = merge_findings_by_label(bucket)
        group_name = next((f.get("group_name") for f in bucket if f.get("group_name")), "")
        sender = next((f.get("sender") for f in bucket if f.get("sender")), "")
        phone = next((f.get("phone") for f in bucket if f.get("phone")), "")
        region = next((f.get("region") for f in bucket if f.get("region")), "")
        out.append({
            "group_id": gid,
            "group_name": group_name or "",
            "user_id": uid,
            "sender": sender or "",
            "phone": phone or "",
            "region": region or "",
            "labels": [c["label"] for c in clues],
            "review": _agg_review(bucket),
            "raw_count": len(bucket),
            "clues": clues,
        })
    return out


# ---------------------------------------------------------------- 切窗口

def _render_window(meta, msgs):
    head = "【群：%s（群组ID：%s）】本段 %d 条，%d 位成员，时间 %s ~ %s\n" % (
        meta["group_name"], meta["group_id"], len(msgs), len({m["user_id"] for m in msgs}),
        (msgs[0]["ts"] or "-")[:16], (msgs[-1]["ts"] or "-")[:16])
    lines = []
    for m in msgs:
        c = (m["content"] or "").replace("\n", " ")
        if len(c) > 500:
            c = c[:500] + "…"
        ts = (m["ts"] or "")[5:16] or "--"
        lines.append("[#%d] %s %s(%s): %s" % (m["id"], ts, m["sender"], m["user_id"], c))
    return head + "\n".join(lines)


def _line_len(m):
    """一条消息在窗口里占的字符数（与渲染行一致的口径，单条封顶 540）。"""
    return min(len(m["content"] or "") + 40, 540)


def _split_group_msgs(msgs, cfg):
    """切分同一群组的消息：整群不足一窗则一窗；超限按最小所需窗口数平均切分（不再按沉默间隔切分）。"""
    limit = max(1, int(cfg.get("window_chars") or 2048))
    total = sum(_line_len(m) for m in msgs)
    n = max(1, -(-total // limit))          # 最小所需窗口数 = ceil(总字数 / 窗口字符)
    n = min(n, len(msgs))
    if n <= 1:
        return [msgs]
    wins, cur, cur_chars, remain = [], [], 0, total
    for i, m in enumerate(msgs):
        left_msgs = len(msgs) - i
        left_wins = n - len(wins)
        cur.append(m)
        cur_chars += _line_len(m)
        # 剩余消息刚好只够每个待建窗口 1 条，或本窗已达到剩余平均字数就收口
        if left_wins > 1 and (cur_chars >= remain / left_wins or left_msgs == left_wins):
            wins.append(cur)
            remain -= cur_chars
            cur, cur_chars = [], 0
    if cur:
        wins.append(cur)
    return wins


def build_windows(batch_id, cfg=None, force=False):
    """按群组切窗口：群组内聊天不足一窗则整群一窗，超限按最小所需窗口数平均切分；不跨群组。

    force=True：清空该批次已有窗口、线索、人员研判与任务记录后按当前参数重新生成（研判中拒绝）。
    """
    cfg = cfg or config.load()
    conn = store.connect()
    try:
        b = conn.execute("select * from batches where id=?", (batch_id,)).fetchone()
        if not b:
            raise ValueError("批次不存在")
        ex = conn.execute("select count(*) c from windows where batch_id=?", (batch_id,)).fetchone()["c"]
        if ex and not force:
            return {"created": 0, "existing": ex, "message": "该批次已有 %d 个分析窗口" % ex}
        if ex:
            running = conn.execute("select 1 from jobs where batch_id=? and status='running' limit 1",
                                   (batch_id,)).fetchone()
            if running:
                raise ValueError("该批次正在研判中，请先停止研判后再重新生成窗口")
            for t in ("findings", "windows", "user_reports", "jobs"):
                conn.execute("delete from %s where batch_id=?" % t, (batch_id,))
        rows = conn.execute(
            "select id, group_id, group_name, user_id, sender, ts, content from messages where batch_id=? order by id",
            (batch_id,)).fetchall()
        if not rows:
            raise ValueError("该批次没有消息")
        groups = OrderedDict()
        for r in rows:
            groups.setdefault(r["group_id"], []).append(dict(r))
        created = 0
        for gid, msgs in groups.items():
            meta = {"group_id": gid, "group_name": _most_common([m["group_name"] for m in msgs]) or gid}
            valid_ts = sum(1 for m in msgs if _parse_dt(m["ts"]))
            if valid_ts >= len(msgs) * 0.5:
                msgs.sort(key=lambda m: (m["ts"], m["id"]))
            wins = _split_group_msgs(msgs, cfg)
            total = len(wins)
            for i, wm in enumerate(wins, 1):
                text = _render_window(meta, wm)
                conn.execute(
                    "insert into windows(batch_id, group_id, group_name, user_id, sender, idx, total, start_id, end_id, "
                    "msg_ids, msg_count, chars, text, status) values(?,?,?,'','',?,?,?,?,?,?,?,?, 'pending')",
                    (batch_id, gid, meta["group_name"], i, total,
                     wm[0]["id"], wm[-1]["id"], json.dumps([m["id"] for m in wm]), len(wm), len(text), text))
                created += 1
        conn.execute("update batches set note='' where id=?", (batch_id,))  # 已按新规则重生成，清除迁移提示
        conn.commit()
        store.log("%s窗口：批次 #%d %s %d 个分析窗口（%d 个群组）",
                  "重新生成" if ex else "生成", batch_id, "重建" if ex else "新建", created, len(groups))
        return {"created": created, "streams": len(groups), "rebuilt": bool(ex),
                "message": ("已按当前参数重新生成 %d 个分析窗口（%d 个群组）" if ex
                            else "已按群组生成 %d 个分析窗口（%d 个群组）") % (created, len(groups))}
    finally:
        conn.close()


# ---------------------------------------------------------------- 证据校验

def verify_findings(raw_findings, msgs):
    """校验每条线索的引用是否真实存在：只在本窗口的原文里核对，对不上就剔除；按 user_id 归属发言人。"""
    by_id = {m["id"]: m for m in msgs}
    senders = {uid: _most_common([m["sender"] for m in msgs if (m.get("user_id") or "") == uid]) or uid
               for uid in {(m.get("user_id") or "") for m in msgs}}
    kept, dropped, rejected = [], 0, 0
    for f in raw_findings:
        if not isinstance(f, dict):
            dropped += 1
            continue
        label = prompts.canonical_label(f.get("label"))  # 「网络赌博（刑法第303条）」等带法条后缀的标签归并到规范标签名
        if not label:
            dropped += 1
            continue
        # 窗口内可能有多位发言成员：线索必须归属本窗口内真实存在的用户；只有一位发言人时允许省略
        uid = str(f.get("user_id") or "").strip()
        if uid not in senders:
            if len(senders) == 1:
                uid = next(iter(senders))
            else:
                dropped += 1
                continue
        f["user_id"] = uid
        f["sender"] = senders[uid]
        evs = []
        for e in _as_list(f.get("evidence")):
            if isinstance(e, str):
                e = {"msg_id": None, "quote": e}
            if not isinstance(e, dict):
                continue
            quote = str(e.get("quote") or "").strip().strip("“”\"'‘’「」")
            nq = _norm(quote)
            if len(nq) < 2:
                continue
            mid = _to_int(e.get("msg_id"))
            m = by_id.get(mid) if mid is not None else None
            matched = None
            fuzzy = False
            if m is not None and nq in _norm(m["content"]):
                matched = m
            if matched is None:
                # 编号给错但原文存在于本窗口：自动按原文回找编号
                for cand in msgs:
                    if nq in _norm(cand["content"]):
                        matched = cand
                        break
            if matched is None:
                # 允许轻微改写：相似度 >= 0.8 视为近似引用
                best, best_r = None, 0.0
                for cand in msgs:
                    r = difflib.SequenceMatcher(None, nq, _norm(cand["content"])).ratio()
                    if r > best_r:
                        best, best_r = cand, r
                if best is not None and best_r >= 0.8:
                    matched, fuzzy = best, True
            if matched is None:
                rejected += 1
                continue
            evs.append({
                "msg_id": matched["id"],
                "quote": quote[:80],
                "verified": True,
                "fuzzy": fuzzy,
                "time": matched["ts"],
                "sender": matched["sender"],
                "content": matched["content"][:200],
            })
        if not evs:
            dropped += 1
            continue
        evs.sort(key=lambda x: x["msg_id"])
        f["evidence"] = evs
        # 全部引用都只是近似匹配时标记“证据存疑”，杜撰式引用不允许静默当成已核证据
        f["evidence_ok"] = 0 if all(e["fuzzy"] for e in evs) else 1
        f["label"] = label
        f["sub_label"] = str(f.get("sub_label") or "").strip()
        f["severity"] = _norm_severity(f.get("severity"))
        try:
            conf = float(f.get("confidence") or 0)
        except Exception:
            conf = 0.0
        f["confidence"] = max(0.0, min(1.0, conf if conf <= 1 else conf / 100.0))
        f["legal_refs"] = [str(x) for x in _as_list(f.get("legal_refs"))][:5]
        f["next_steps"] = [str(x) for x in _as_list(f.get("next_steps"))][:6]
        roles = []
        for r in _as_list(f.get("roles")):
            if isinstance(r, dict):
                roles.append({"name": str(r.get("name") or ""), "role": str(r.get("role") or "")})
        f["roles"] = roles[:8]
        kept.append(f)
    return kept, dropped, rejected


# ---------------------------------------------------------------- 演示模式

def _mock_quote(content, kw):
    idx = content.find(kw)
    if idx < 0:
        return content[:40]
    start = max(0, idx - 8)
    end = min(len(content), idx + len(kw) + 20)
    return content[start:end].replace("\n", " ")


def mock_analyze(win, msgs):
    """不调用真实模型时的演示研判：对窗口内每位发言成员分别做关键词命中。"""
    findings = []
    order = []
    for m in msgs:
        if m["user_id"] not in order:
            order.append(m["user_id"])
    for uid in order:
        umsgs = [m for m in msgs if m["user_id"] == uid]
        sender = _most_common([m["sender"] for m in umsgs]) or uid
        findings.extend(_mock_user_findings(win, umsgs, uid, sender))
    return {
        "has_risk": bool(findings),
        "summary": ("本段发现 %d 类风险线索。" % len(findings)) if findings else "未发现明显风险线索。",
        "findings": findings,
    }


def _mock_user_findings(win, msgs, uid, sender):
    """针对窗口内某一位用户本人的消息做关键词命中（演示规则）。"""
    findings = []
    contents = [(m["content"] or "") for m in msgs]
    victim_n = sum(1 for c in contents if any(h in c for h in VICTIM_HINTS))
    promo_n = sum(1 for c in contents if any(h in c for h in PROMO_HINTS))
    victim_like = victim_n >= 2 and victim_n >= promo_n

    for label, sub, kws in MOCK_RULES:
        hits = []
        for m in msgs:
            for kw in kws:
                if kw in (m["content"] or ""):
                    hits.append((m, kw))
                    break
        if len(hits) < 3:
            continue
        sev = "高" if len(hits) >= 5 else "中"
        kws_hit = []
        for _, kw in hits:
            if kw not in kws_hit:
                kws_hit.append(kw)
        ev = []
        for m, kw in hits[:3]:
            ev.append({
                "msg_id": m["id"], "quote": _mock_quote(m["content"], kw),
                "verified": True, "fuzzy": False,
                "time": m["ts"], "sender": m["sender"], "content": m["content"][:200],
            })
        if victim_like:
            sev = "低"
            sub_label = "疑似受害/关联发言"
            summary = "用户「%s」在本群 %d 条发言出现「%s」等表述，口吻以询问、质疑或投诉为主，疑似与%s相关的受害方或关联人员，需核实角色。" % (
                sender, len(hits), "、".join(kws_hit[:4]), label)
            reason = "命中特征词：%s；发言中受骗/投诉类表述 %d 条、引导类表述 %d 条，倾向受害或不知情参与。" % (
                "、".join(kws_hit[:6]), victim_n, promo_n)
            next_steps = ["核实该用户是否已向对方转账及金额", "核对是否为受骗一方，避免将其作为嫌疑人处理", "收集其保存的聊天与转账记录"]
            role = "疑似受害者"
        else:
            sub_label = sub
            summary = "用户「%s」在本群 %d 条发言出现「%s」等表述，疑似%s相关线索。" % (
                sender, len(hits), "、".join(kws_hit[:4]), label)
            reason = "命中话术特征词：%s；发言账号：%s。" % ("、".join(kws_hit[:6]), sender)
            next_steps = ["核实该用户在本群的角色及真实身份", "调取该账号注册信息与资金流水", "核查群内是否已有成员向其转账或充值"]
            role = "参与者"
        findings.append({
            "label": label,
            "user_id": uid,
            "sender": sender,
            "sub_label": sub_label,
            "severity": sev,
            "confidence": round(min(0.92, 0.55 + 0.08 * len(hits)), 2),
            "summary": summary,
            "reason": reason,
            "elements": {
                "subject": sender,
                "conduct": "在群「%s」中发布疑似%s相关信息" % (win["group_name"], label),
                "object": "群内不特定成员",
                "modus": "利用群聊发布信息、引导添加好友或转账",
            },
            "evidence": ev,
            "legal_refs": [FALLBACK_LABEL_LEGAL.get(label, "")],
            "next_steps": next_steps,
            "roles": [{"name": sender, "role": role}],
        })
    return findings


# ---------------------------------------------------------------- 单窗口研判

def window_messages(conn, win):
    """窗口的成员消息，按窗口顺序返回（生成窗口时固化在 msg_ids 里）。

    时间乱序的导出文件中消息 id 顺序与时间顺序不一致，按时间排出来的窗口不能用
    id 区间表达：区间倒置会取不到消息，区间重叠会让窗口互相串消息。
    """
    try:
        ids = [int(x) for x in json.loads(win["msg_ids"] or "[]")]
    except Exception:
        ids = []
    if not ids:
        raise ValueError("窗口缺少成员消息清单（旧版本生成的窗口已被迁移清空，请重新生成窗口）")
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        "select id, batch_id, group_id, group_name, user_id, sender, ts, content, entities "
        "from messages where batch_id=? and id in (%s)" % marks, [win["batch_id"]] + ids).fetchall()
    by_id = {r["id"]: dict(r) for r in rows}
    return [by_id[i] for i in ids if i in by_id]


def _add_usage(dst, src):
    for k, v in (src or {}).items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            dst[k] = dst.get(k, 0) + int(v)


def _fmt_usage(usage):
    parts = []
    if usage.get("input_tokens") is not None:
        parts.append("输入 %d tokens" % usage["input_tokens"])
    if usage.get("output_tokens") is not None:
        parts.append("输出 %d tokens" % usage["output_tokens"])
    return ("（%s）" % "，".join(parts)) if parts else ""


def _log_window_reply(win_id, trace):
    """把模型返回的完整输出（含推理模型的思考内容）与输入/输出 token 数量写入执行日志。"""
    tok = _fmt_usage(trace)
    if trace.get("reasoning"):
        store.log("窗口 #%d 模型思考过程%s：\n%s", win_id, tok, trace["reasoning"])
    if trace.get("content"):
        store.log("窗口 #%d 模型输出%s：\n%s", win_id, tok, trace["content"])
    elif trace:
        store.log("窗口 #%d 模型输出为空%s", win_id, tok)


def analyze_window(win_id, provider, cfg, usage_out=None):
    usage = {}
    conn = store.connect()
    try:
        win = conn.execute("select * from windows where id=?", (win_id,)).fetchone()
        if not win:
            raise ValueError("窗口不存在")
        # 窗口成员在生成窗口时固化（msg_ids），只取这些消息，天然不跨群组
        msgs = window_messages(conn, win)
        if not msgs:
            raise ValueError("窗口内没有消息")
        if cfg.get("mock"):
            result = mock_analyze(dict(win), msgs)
            model_name = "mock-rule"
        else:
            prov = provider or cfg.get("active")
            model_name = ((cfg.get("providers") or {}).get(prov) or {}).get("model", "")
            taxonomy = prompts.taxonomy_text()
            messages = [
                {"role": "system", "content": prompts.SYSTEM_PROMPT},
                {"role": "user", "content": prompts.build_window_prompt(dict(win), msgs, taxonomy)},
            ]
            u = {}
            try:
                text = llm.chat(messages, cfg, prov, trace=u)
            finally:
                _add_usage(usage, u)  # 失败/截断时也保留已发生的 token 用量，供日志分析
                _log_window_reply(win_id, u)
            try:
                result = extract_json(text)
            except Exception:
                retry = messages + [
                    {"role": "assistant", "content": (text or "")[:1500]},
                    {"role": "user", "content": "上面的输出不是合法 JSON。请只输出一个符合要求的 JSON 对象，不要输出任何其它文字。"},
                ]
                u = {}
                try:
                    result = extract_json(llm.chat(retry, cfg, prov, trace=u))
                finally:
                    _add_usage(usage, u)
                    _log_window_reply(win_id, u)
            if not isinstance(result, dict):
                raise ValueError("模型返回的不是 JSON 对象")
        raw = result.get("findings")
        raw = raw if isinstance(raw, list) else []
        verified, dropped, rejected = verify_findings(raw, msgs)
        now = store.now()
        conn.execute("delete from findings where window_id=?", (win_id,))
        for f in verified:
            conn.execute(
                "insert into findings(window_id, batch_id, group_id, group_name, user_id, sender, label, sub_label, severity, "
                "confidence, summary, reason, elements, evidence, legal_refs, next_steps, roles, model, created_at, evidence_ok) "
                "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (win_id, win["batch_id"], win["group_id"], win["group_name"], f["user_id"], f["sender"],
                 f["label"], f["sub_label"], f["severity"], f["confidence"],
                 str(f.get("summary") or ""), str(f.get("reason") or ""),
                 json.dumps(f.get("elements") or {}, ensure_ascii=False),
                 json.dumps(f["evidence"], ensure_ascii=False),
                 json.dumps(f["legal_refs"], ensure_ascii=False),
                 json.dumps(f["next_steps"], ensure_ascii=False),
                 json.dumps(f["roles"], ensure_ascii=False),
                 model_name, now, f["evidence_ok"]))
        notes = []
        if dropped:
            notes.append("丢弃 %d 条无原文依据的线索" % dropped)
        if rejected:
            notes.append("剔除 %d 条未通过原文核验的引用" % rejected)
        note = "；".join(notes)
        conn.execute("update windows set status='done', model=?, err=?, analyzed_at=? where id=?",
                     (model_name, note, now, win_id))
        conn.commit()
    except Exception as e:
        try:
            conn.execute("update windows set status='error', err=? where id=?", (str(e)[:300], win_id))
            conn.commit()
        except Exception:
            pass
        raise
    finally:
        if usage_out is not None:
            usage_out.clear()
            usage_out.update(usage)
        conn.close()


_job_lock = threading.Lock()   # 串行化 start/stop 与任务注册表，消除启动-停止竞态
_job_events = {}               # job_id -> threading.Event：停止指令的传递通道


def _run_job(job_id, targets, provider, cfg, stop_event):
    def work(wid):
        if stop_event.is_set():
            return wid, None, "", True, {}  # 已停止：还没开始的窗口不再研判
        usage = {}
        try:
            analyze_window(wid, provider, cfg, usage)
            return wid, True, "", False, usage
        except Exception as e:
            return wid, False, str(e)[:200], False, usage

    total = len(targets)
    done, fails, last_err = 0, 0, ""
    status, msg = "failed", "研判线程异常终止"
    workers = max(1, int(cfg.get("concurrency") or 4))
    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(work, wid) for wid in targets]
            for fut in as_completed(futs):
                wid, ok, err, skipped, usage = fut.result()
                if skipped:
                    continue
                done += 1
                if not ok:
                    fails += 1
                    last_err = err
                store.log("研判任务 #%d：%d/%d 窗口 #%d %s%s", job_id, done, total, wid,
                          "失败：" + err if not ok else "完成", _fmt_usage(usage))
                conn = store.connect()
                try:
                    conn.execute("update jobs set done=?, message=? where id=?",
                                 (done, "停止中…（%d/%d）" % (done, total) if stop_event.is_set()
                                  else "研判中 %d/%d" % (done, total), job_id))
                    conn.commit()
                finally:
                    conn.close()
        if stop_event.is_set():
            status, msg = "stopped", "已研判 %d/%d 个窗口" % (done, total)  # 前端任务栏按 status 自带“已停止：”前缀
        elif fails == 0:
            status, msg = "done", "研判完成：%d/%d 个窗口" % (done, total)
        elif done > fails:
            status, msg = "partial", "完成 %d 个，失败 %d 个：%s" % (done - fails, fails, last_err)
        else:
            status, msg = "failed", "全部失败：%s" % last_err
    finally:
        conn = store.connect()
        try:
            conn.execute("update jobs set status=?, done=?, message=?, finished_at=? where id=?",
                         (status, done, msg[:300], store.now(), job_id))
            conn.commit()
        finally:
            conn.close()
        store.log("研判任务 #%d 结束：%s", job_id, msg)
        with _job_lock:
            _job_events.pop(job_id, None)


def start_analysis(batch_id, provider=None, force=False):
    cfg = config.load()
    conn = store.connect()
    try:
        b = conn.execute("select * from batches where id=?", (batch_id,)).fetchone()
        if not b:
            raise ValueError("批次不存在")
        wc = conn.execute("select count(*) c from windows where batch_id=?", (batch_id,)).fetchone()["c"]
        if wc == 0:
            raise ValueError("该批次还没有生成分析窗口，请先点击“生成窗口”")
        q = "select id from windows where batch_id=?"
        if not force:
            q += " and status != 'done'"
        targets = [r["id"] for r in conn.execute(q, (batch_id,)).fetchall()]
        if not targets:
            return {"job_id": None, "total": 0, "message": "全部窗口已经研判完成；如需重跑请勾选“强制重跑”"}
        msg = "演示规则" if cfg.get("mock") else ("模型：" + str(provider or cfg.get("active")))
        stop_event = threading.Event()
        with _job_lock:
            # 全局同一时刻只允许一个研判任务：条件插入即互斥，避免并发重复研判、任务条互相覆盖
            cur = conn.execute(
                "insert into jobs(kind, batch_id, status, total, done, message, created_at) "
                "select 'analyze', ?, 'running', ?, 0, ?, ? "
                "where not exists (select 1 from jobs where status='running')",
                (batch_id, len(targets), msg, store.now()))
            if cur.rowcount == 0:
                raise ValueError("已有研判任务正在运行，请先停止或等它结束后再试")
            job_id = cur.lastrowid
            _job_events[job_id] = stop_event
            conn.commit()
    finally:
        conn.close()
    store.log("开始研判：批次 #%d，%d 个窗口，%s", batch_id, len(targets), msg)
    threading.Thread(target=_run_job, args=(job_id, targets, provider, cfg, stop_event), daemon=True).start()
    return {"job_id": job_id, "total": len(targets), "message": "已开始研判"}


def stop_analysis(batch_id):
    """停止研判：进行中的窗口跑完即停，还没开始的不再研判；幂等，可并发调用。"""
    if not batch_id:
        raise ValueError("缺少 batch_id")
    conn = store.connect()
    try:
        row = conn.execute("select id from jobs where batch_id=? and status='running' order by id desc limit 1",
                           (batch_id,)).fetchone()
        if not row:
            return {"ok": True, "job_id": None, "message": "该批次没有正在运行的研判任务"}
        job_id = row["id"]
        with _job_lock:
            ev = _job_events.get(job_id)
            if ev is None:
                # 没有工作线程的残留任务（服务中断过），直接落终态
                conn.execute("update jobs set status='stopped', message='服务中断，任务已终止', finished_at=? "
                             "where id=? and status='running'", (store.now(), job_id))
                conn.commit()
                store.log("停止指令：任务 #%d（批次 #%d）为中断残留，直接标记停止", job_id, batch_id)
                return {"ok": True, "job_id": job_id, "message": "该任务已中断，已标记为停止"}
            ev.set()
        cur = conn.execute("update jobs set message='停止中…' where id=? and status='running'", (job_id,))
        conn.commit()
        if cur.rowcount == 0:
            return {"ok": True, "job_id": job_id, "message": "任务刚好已结束，无需停止"}
        store.log("停止指令：批次 #%d 任务 #%d，进行中的窗口跑完即停", batch_id, job_id)
        return {"ok": True, "job_id": job_id, "message": "已发送停止指令：进行中的窗口跑完即停"}
    finally:
        conn.close()


# ---------------------------------------------------------------- 人员研判（群内单个用户）

def _mock_user_report(meta, findings, stat):
    labels = []
    for f in findings:
        if f["label"] not in labels:
            labels.append(f["label"])
    high = [f for f in findings if f["severity"] == "高"]
    medium = [f for f in findings if f["severity"] == "中"]
    low = [f for f in findings if f["severity"] == "低"]
    all_low = bool(findings) and not high and not medium and len(low) == len(findings)
    timeline = []
    seen_ev = set()
    for f in findings:
        for e in f["evidence"]:
            if e["msg_id"] in seen_ev:
                continue
            seen_ev.add(e["msg_id"])
            timeline.append({"time": e.get("time") or "", "event": "%s：%s" % (f["label"], e.get("quote", "")), "msg_ids": [e["msg_id"]]})
    timeline.sort(key=lambda x: x["time"])
    steps = []
    for f in findings:
        for s in f["next_steps"]:
            if s not in steps:
                steps.append(s)
    roles = []
    for f in findings:
        for r in f.get("roles") or []:
            if r.get("role") and r["role"] not in roles:
                roles.append(r["role"])
    if all_low:
        level, role_guess, strength = "低", "疑似受害者/关联人员", "弱"
        behavior = "该用户在本群的发言以询问进度、质疑对方或催促退款为主，话术特征词多为复述对方说法，主动引导、招募或收款类表述较少，倾向于受骗或不知情参与一方。"
        overview = "用户「%s」（用户ID：%s）在群「%s」（群组ID：%s）内共发言 %d 条，涉及 %d 条低风险线索，均为受骗/投诉口吻，建议以核实受害情况为主。" % (
            meta["sender"], meta["user_id"], meta["group_name"], meta["group_id"], stat["msgs"], len(findings))
    else:
        level = "高" if high else "中"
        role_guess = "、".join(roles[:2]) if roles else "待核实"
        strength = "强" if len(high) >= 2 else ("中" if high or len(medium) >= 2 else "弱")
        behavior = "该用户在本群中围绕%s等话题多次发言，存在发布规则、引导操作或撮合交易类表述，需结合资金流水判断其是组织者、协助者还是一般参与者。" % "、".join(labels[:3])
        overview = "用户「%s」（用户ID：%s）在群「%s」（群组ID：%s）内共发言 %d 条，发现 %d 条风险线索（高危 %d 条），涉及%s。" % (
            meta["sender"], meta["user_id"], meta["group_name"], meta["group_id"], stat["msgs"], len(findings),
            len(high), "、".join(labels[:4]))
    return {
        "overview": overview,
        "risk_level": level,
        "role_guess": role_guess,
        "behavior": behavior,
        "evidence_strength": strength,
        "timeline": timeline[:20],
        "next_steps": steps[:8] or ["核实该用户真实身份", "调取该账号注册信息与资金流水"],
        "limitations": "本结果为规则自动生成的演示报告，仅针对该用户在本群的发言，不含其他群组或其他用户信息；角色与金额需落地核查。",
    }


def build_user_report(batch_id, group_id, user_id, provider=None):
    """针对"某一个群组内的某一位用户"生成个人研判；不混入其他群组或其他用户的数据。"""
    cfg = config.load()
    conn = store.connect()
    try:
        b = conn.execute("select * from batches where id=?", (batch_id,)).fetchone()
        if not b:
            raise ValueError("批次不存在")
        if not group_id or not user_id:
            raise ValueError("缺少群组ID或用户ID")
        rows = conn.execute(
            "select * from findings where batch_id=? and group_id=? and user_id=? "
            "order by case severity when '高' then 0 when '中' then 1 else 2 end, confidence desc",
            (batch_id, group_id, user_id)).fetchall()
        if not rows:
            raise ValueError("该用户在该群暂无线索，请先完成研判")
        fs = [finding_to_dict(r) for r in rows]
        stat = conn.execute(
            "select count(*) msgs, min(ts) first_ts, max(ts) last_ts, "
            "max(sender) sender, max(group_name) group_name from messages where batch_id=? and group_id=? and user_id=?",
            (batch_id, group_id, user_id)).fetchone()
        meta = {
            "group_id": group_id, "user_id": user_id,
            "group_name": _most_common([r["group_name"] for r in conn.execute(
                "select group_name from messages where batch_id=? and group_id=?", (batch_id, group_id)).fetchall()]) or group_id,
            "sender": _most_common([r["sender"] for r in conn.execute(
                "select sender from messages where batch_id=? and group_id=? and user_id=?", (batch_id, group_id, user_id)).fetchall()]) or user_id,
        }
        stat_d = {"msgs": stat["msgs"] or 0, "first_ts": stat["first_ts"] or "", "last_ts": stat["last_ts"] or ""}
        if cfg.get("mock"):
            report = _mock_user_report(meta, fs, stat_d)
            model_name = "mock-rule"
        else:
            prov = provider or cfg.get("active")
            model_name = ((cfg.get("providers") or {}).get(prov) or {}).get("model", "")
            lines = [
                "【群组】%s（群组ID：%s）" % (meta["group_name"], meta["group_id"]),
                "【用户】%s（用户ID：%s）" % (meta["sender"], meta["user_id"]),
                "【该用户在本群的发言】共 %d 条，时间 %s ~ %s" % (stat_d["msgs"], stat_d["first_ts"] or "-", stat_d["last_ts"] or "-"),
                "【该用户在本群被发现的线索】",
            ]
            for i, f in enumerate(fs[:40], 1):
                lines.append("%d. [%s|%s] %s：%s" % (i, f["label"], f["severity"], f["summary"], f["reason"]))
                for e in f["evidence"][:3]:
                    lines.append("   证据 #%s %s(%s): %s" % (e["msg_id"], e.get("time", ""), e.get("sender", ""), e.get("quote", "")))
            lines.append("\n【任务】综合以上信息，仅对该用户在本群的行为作出研判，输出 JSON。")
            text = llm.chat([{"role": "system", "content": prompts.REPORT_SYSTEM},
                             {"role": "user", "content": "\n".join(lines)}], cfg, prov)
            report = extract_json(text)
            if not isinstance(report, dict):
                raise ValueError("模型返回的不是 JSON 对象")
        conn.execute(
            "insert into user_reports(batch_id, group_id, group_name, user_id, sender, content, model, created_at) values(?,?,?,?,?,?,?,?)",
            (batch_id, group_id, meta["group_name"], user_id, meta["sender"], json.dumps(report, ensure_ascii=False), model_name, store.now()))
        conn.commit()
        return report
    finally:
        conn.close()
