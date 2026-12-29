# -*- coding: utf-8 -*-
"""聊天记录解析：兼容 TXT / CSV / TSV / JSON 几种导出格式。

标准字段（导入模板）：
  group_id 群组ID、group_name 群名称、user_id 用户ID、sender 发送人、ts 时间、content 内容
  phone 用户关联手机、region 所属区域（均为可选的用户属性，仅作展示与筛选）
其中 group_id 与 user_id 是分析口径的主键；缺失时（旧格式文件）会退回用群名称 / 发送人名称代替，并在预览中提示。
"""
import csv
import datetime
import io
import json
import os
import re

TS_FULL = re.compile(
    r"^\s*\[?(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?[\sT]+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\]?\s*"
)
LINE_MSG = re.compile(
    r"^\s*\[?(?P<ts>\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?[\sT]+\d{1,2}:\d{2}(?::\d{2})?)\]?\s*"
    r"(?:\[(?P<uid>[^\]\s]{1,40})\])?\s*"
    r"(?P<who>[^:：\n]{1,28}?)\s*[:：]\s*(?P<text>.*)$"
)
GROUP_ID_LINE = re.compile(
    r"^\s*(?:群组\s*ID|群组编号|群\s*ID|群编号|group_id|groupid)\s*[:：]\s*(?P<id>\S{1,64})\s*$", re.I)
GROUP_NAME_LINE = re.compile(
    r"^\s*(?:群名称|群名|群聊|group_name|groupname)\s*[:：]\s*(?P<name>.{1,48}?)\s*$", re.I)
GROUP_DECOR = [
    re.compile(r"^\s*[=\-*#]{2,}\s*(?P<name>.{1,48}?)\s*[=\-*#]{2,}\s*$"),
    re.compile(r"^\s*【\s*(?P<name>.{1,40}?)\s*】\s*$"),
]
SENDER_SUFFIX = re.compile(r"[（(]\s*[A-Za-z0-9_\-]{3,20}\s*[)）]\s*$")
ID_TOKEN = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")

# 字段名按以下顺序匹配（已做小写、去空格、连字符转下划线归一化）
GROUP_ID_KEYS = ["group_id", "groupid", "gid", "群组id", "群组编号", "群id", "群编号", "room_id", "chat_id", "session_id"]
GROUP_NAME_KEYS = ["group_name", "groupname", "group_title", "群名称", "群名", "群聊", "群", "group", "room", "chat", "title", "conversation"]
USER_ID_KEYS = ["user_id", "userid", "uid", "用户id", "用户编号", "账号id", "账号编号", "成员id", "成员编号", "sender_id", "from_id"]
SENDER_KEYS = ["sender", "sender_name", "nickname", "nick", "name", "display_name", "发送人", "发送者", "昵称", "发言人", "用户", "user"]
CONTENT_KEYS = ["content", "text", "message", "msg", "body", "内容", "消息", "正文", "文本"]
TS_KEYS = ["ts", "time", "timestamp", "datetime", "date", "时间", "发送时间", "日期", "消息时间"]
PHONE_KEYS = ["phone", "user_phone", "mobile", "tel", "用户关联手机", "关联手机", "手机号", "手机", "联系电话", "电话"]
REGION_KEYS = ["region", "user_region", "area", "所属区域", "区域", "地区"]


def decode_bytes(data):
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def norm_ts(s):
    s = (s or "").strip()
    if not s:
        return ""
    m = TS_FULL.match(s)
    if m:
        y, mo, d, h, mi, se = m.groups()
        try:
            return "%04d-%02d-%02d %02d:%02d:%02d" % (int(y), int(mo), int(d), int(h), int(mi), int(se or 0))
        except Exception:
            return s
    if re.fullmatch(r"\d{10}|\d{13}", s):
        v = int(s) / (1000.0 if len(s) == 13 else 1.0)
        try:
            return datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return s
    m = re.match(r"^(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?$", s)
    if m:
        y, mo, d = m.groups()
        return "%04d-%02d-%02d 00:00:00" % (int(y), int(mo), int(d))
    return s


def _clean_name(name):
    name = (name or "").strip().strip("=*#- ")
    for pre in ("群聊", "群名称", "群名", "群", "聊天记录", "导出"):
        if name.startswith(pre) and len(name) > len(pre) + 2:
            name = name[len(pre):].strip(" ：:")
    name = name.strip()
    return name or None


def _clean_sender(who):
    who = (who or "").strip()
    who = SENDER_SUFFIX.sub("", who).strip()
    return who or "未知"


def _split_id_name(text):
    """'g001 星河兼职福利群' → ('g001', '星河兼职福利群')；只有名称时 ID 为 None。"""
    text = (text or "").strip()
    parts = re.split(r"\s*[|｜]\s*|\s+", text, maxsplit=1)
    if len(parts) == 2 and ID_TOKEN.match(parts[0]) and parts[1].strip():
        return parts[0], parts[1].strip()
    return None, text


def _row(group_id, group_name, user_id, sender, ts, content, phone="", region="", flags=None):
    """统一构造一条消息；缺失的 ID 退回名称，并在 flags 中记录。"""
    gid = "" if group_id in (None, "") else str(group_id).strip()
    gname = "" if group_name in (None, "") else str(group_name).strip()
    uid = "" if user_id in (None, "") else str(user_id).strip()
    snd = _clean_sender(str(sender)) if sender not in (None, "") else ""
    ph = "" if phone in (None, "") else str(phone).strip()
    rg = "" if region in (None, "") else str(region).strip()
    if not gid:
        if flags is not None:
            flags.add("no_gid")
        gid = gname or "未分组"
    if not gname:
        gname = gid
    if not uid:
        if flags is not None:
            flags.add("no_uid")
        uid = snd or "未知用户"
    if not snd:
        snd = uid
    return {
        "group_id": gid, "group_name": gname,
        "user_id": uid, "sender": snd,
        "ts": ts, "content": content,
        "phone": ph, "region": rg,
    }


def parse_txt(text, default_group):
    rows = []
    flags = set()
    bad = 0
    cur_gid, cur_gname = None, default_group
    last = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = GROUP_ID_LINE.match(line)
        if m:
            cur_gid = m.group("id").strip()
            cur_gname = None
            last = None
            continue
        m = GROUP_NAME_LINE.match(line)
        if m:
            gid, name = _split_id_name(m.group("name"))
            if gid:
                cur_gid = gid
            cur_gname = _clean_name(name) or cur_gname
            last = None
            continue
        if len(line) <= 80:
            hit = False
            for pat in GROUP_DECOR:
                m = pat.match(line)
                if m:
                    cur_gid = None
                    cur_gname = _clean_name(m.group("name")) or default_group
                    last = None
                    hit = True
                    break
            if hit:
                continue
        m = LINE_MSG.match(line)
        if m and TS_FULL.match(m.group("ts")):
            ts = norm_ts(m.group("ts"))
            last = _row(cur_gid, cur_gname, m.group("uid"), m.group("who"), ts,
                        m.group("text").strip(), flags=flags)
            rows.append(last)
            continue
        if last is not None:
            last["content"] = (last["content"] + "\n" + line.strip()).strip()
        else:
            bad += 1
    rows = [r for r in rows if r["content"]]
    return rows, bad, flags


def _norm_key(k):
    return str(k).strip().lstrip("\ufeff").lower().replace("-", "_").replace(" ", "")


def _find_key(d, keys):
    low = {_norm_key(k): k for k in d.keys()}
    for k in keys:
        if k in low:
            return d[low[k]]
    return None


def parse_json_text(text, default_group):
    obj = json.loads(text)
    if isinstance(obj, dict):
        for k in ("messages", "data", "rows", "records", "items", "list"):
            if isinstance(obj.get(k), list):
                obj = obj[k]
                break
        else:
            raise ValueError("JSON 顶层是对象，但找不到消息数组（支持 messages/data/rows/records/items）")
    if not isinstance(obj, list) or not obj:
        raise ValueError("JSON 中没有消息数组")
    if not isinstance(obj[0], dict):
        raise ValueError("JSON 数组元素必须是对象")
    rows = []
    flags = set()
    missing = set()
    for it in obj:
        content = _find_key(it, CONTENT_KEYS)
        if content is None:
            missing.add("content")
            continue
        c = str(content).strip()
        if not c:
            continue
        gid = _find_key(it, GROUP_ID_KEYS)
        gname = _find_key(it, GROUP_NAME_KEYS)
        uid = _find_key(it, USER_ID_KEYS)
        sender = _find_key(it, SENDER_KEYS)
        ts = _find_key(it, TS_KEYS)
        phone = _find_key(it, PHONE_KEYS)
        region = _find_key(it, REGION_KEYS)
        for nm, val in (("group_id", gid), ("user_id", uid), ("sender", sender), ("ts", ts)):
            if val in (None, ""):
                missing.add(nm)
        if gid in (None, "") and gname in (None, ""):
            gname = default_group
        rows.append(_row(gid, gname, uid, sender, norm_ts(str(ts)) if ts is not None else "", c, phone, region, flags))
    if not rows:
        raise ValueError("未能从 JSON 中解析出任何消息，字段名需包含 content 以及 group_id/group_name/user_id/sender/ts")
    warn = []
    if missing:
        warn.append("以下字段有缺失，已用默认值或名称补全：%s" % "/".join(sorted(missing)))
    return rows, warn, flags


def parse_table(text, default_group):
    first = text.splitlines()[0] if text else ""
    delim = "\t" if first.count("\t") >= first.count(",") else ","
    # 流式逐行解析，不在内存里物化整个表格（大文件导入的峰值内存）
    it = (r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(str(c).strip() for c in r))
    head = next(it, None)
    second = next(it, None) if head is not None else None
    if head is None or second is None:
        raise ValueError("表格行数不足")

    def body_rows(with_head):
        if with_head:
            yield head
        yield second
        yield from it

    header = [_norm_key(c) for c in head]

    def col_of(keys, exclude=()):
        for k in keys:
            if k in header and header.index(k) not in exclude:
                return header.index(k)
        return -1

    ci = col_of(CONTENT_KEYS)
    warn = []
    flags = set()
    rows = []
    if ci < 0:
        # 没有表头时按常见顺序猜：时间, 发送人, 内容, 群?
        # 日期嗅探用原始首格：_norm_key 会把 - 换成 _，归一化后的文本无法再识别 ISO 日期
        head0 = head[0] if head else ""
        if TS_FULL.match(head0 or "") or re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", head0 or ""):
            ncol = 0
            warn.append("未识别到表头，已按 [时间, 发送人, 内容, 群?] 解析（无用户ID/群组ID，已用名称代替）")
            for r in body_rows(True):
                ncol = max(ncol, len(r))
                cell = lambda i: (str(r[i]).strip() if 0 <= i < len(r) else "")
                if not cell(2):
                    continue
                rows.append(_row(None, cell(3) or default_group, None, cell(1), norm_ts(cell(0)), cell(2), flags))
            if ncol < 3:
                raise ValueError("无表头 CSV 至少需要 3 列：时间, 发送人, 内容")
        else:
            raise ValueError("CSV 表头缺少内容列（content/内容/消息/text）")
    else:
        gi = col_of(GROUP_ID_KEYS)
        gn = col_of(GROUP_NAME_KEYS)
        ui = col_of(USER_ID_KEYS)
        si = col_of(SENDER_KEYS)
        ti = col_of(TS_KEYS)
        pi = col_of(PHONE_KEYS)
        ri = col_of(REGION_KEYS)
        for r in body_rows(False):
            def cell(i):
                return (str(r[i]).strip() if 0 <= i < len(r) else "")
            content = cell(ci)
            if not content:
                continue
            gid, gname = cell(gi), cell(gn)
            if not gid and not gname:
                gname = default_group
            rows.append(_row(gid, gname, cell(ui), cell(si), norm_ts(cell(ti)) if ti >= 0 else "", content,
                             cell(pi), cell(ri), flags))
    if not rows:
        raise ValueError("表格中没有解析出有效消息")
    return rows, warn, flags


def _id_warnings(flags, rows):
    warn = []
    n = len(rows)
    if "no_gid" in flags:
        warn.append("%d 条消息未提供群组ID（group_id），已用群名称代替；建议按导入模板补充群组ID" % n)
    if "no_uid" in flags:
        warn.append("%d 条消息未提供用户ID（user_id），已用发送人名称代替；建议按导入模板补充用户ID" % n)
    return warn


def summarize_groups(rows):
    agg = {}
    for r in rows:
        g = agg.setdefault(r["group_id"], {"group_id": r["group_id"], "group_name": r["group_name"], "messages": 0, "_users": set()})
        g["messages"] += 1
        g["_users"].add(r["user_id"])
    out = []
    for g in agg.values():
        out.append({"group_id": g["group_id"], "group_name": g["group_name"], "messages": g["messages"], "users": len(g["_users"])})
    out.sort(key=lambda x: (-x["messages"], x["group_id"]))
    return out


def parse_file(filename, data):
    """解析上传文件，返回 {rows, format, warnings, bad_lines, total, groups, member_pairs}。"""
    name = os.path.basename(filename or "upload.txt")
    stem = os.path.splitext(name)[0]
    text = decode_bytes(data)
    if not text.strip():
        raise ValueError("文件内容为空")
    ext = os.path.splitext(name)[1].lower()
    warnings = []
    bad = 0
    flags = set()
    stripped = text.lstrip()

    if ext in (".json", ".jsonl") or stripped[:1] in ("{", "["):
        rows, w, flags = parse_json_text(text, stem)
        fmt = "JSON"
        warnings.extend(w)
    elif ext in (".csv", ".tsv") or ("\t" in text.splitlines()[0] and "," not in text.splitlines()[0]):
        rows, w, flags = parse_table(text, stem)
        fmt = "CSV/TSV"
        warnings.extend(w)
    else:
        rows, bad, flags = parse_txt(text, stem)
        fmt = "TXT"
        if not rows:
            try:
                rows, w, flags = parse_table(text, stem)
                fmt = "CSV/TSV"
                warnings.extend(w)
                bad = 0
            except Exception:
                raise ValueError(
                    "未能识别 TXT 格式。支持形如 “2025-03-01 09:00:00 [u001] 张三: 内容” 的行，"
                    "群组用 “群组ID：g001 / 群名称：xxx” 声明；或改用 CSV（表头：group_id,group_name,user_id,sender,ts,content）。"
                )
    warnings.extend(_id_warnings(flags, rows))
    groups = summarize_groups(rows)
    return {
        "rows": rows,
        "format": fmt,
        "warnings": warnings,
        "bad_lines": bad,
        "total": len(rows),
        "groups": groups,
        "speaker_pairs": len({(r["group_id"], r["user_id"]) for r in rows}),
    }
