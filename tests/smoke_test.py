# -*- coding: utf-8 -*-
"""端到端冒烟测试：需先启动 server.py，然后运行  python tests/smoke_test.py"""
import csv
import io
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

BASE = os.environ.get("LEAD_BASE", "http://127.0.0.1:8765")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(ROOT, "sample_data", "示例_群聊导出.csv")


def call(path, data=None, raw=False, headers=None):
    url = BASE + path
    if isinstance(data, (dict,)):
        body = json.dumps(data).encode("utf-8")
        h = {"Content-Type": "application/json"}
    elif isinstance(data, (bytes, bytearray)):
        body = data
        h = {"Content-Type": "application/octet-stream"}
    else:
        body = None
        h = {}
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            content = r.read()
            ct = r.headers.get("Content-Type", "")
            return json.loads(content.decode("utf-8")) if "json" in ct else content.decode("utf-8")
    except urllib.error.HTTPError as e:
        raise SystemExit("HTTP %s on %s: %s" % (e.code, path, e.read().decode("utf-8", "replace")[:300]))


def main():
    st = call("/api/state")
    assert "labels" in st and "config" in st, st
    print("state ok: mock=%s batches=%d labels=%d" % (st["config"]["mock"], len(st["batches"]), len(st["labels"])))

    # ---- 1) 导入模板下载 ----
    csv_tpl = call("/api/import/template?format=csv").lstrip("\ufeff")
    txt_tpl = call("/api/import/template?format=txt")
    json_tpl = call("/api/import/template?format=json")  # Content-Type 为 json，已解析为数组
    assert len(csv_tpl) > 20 and len(txt_tpl) > 20 and isinstance(json_tpl, list) and len(json_tpl) == 4
    head = next(csv.reader(io.StringIO(csv_tpl)))
    print("template csv header:", head)
    assert head == ["group_id", "group_name", "user_id", "sender", "ts", "content", "phone", "region"], head
    # 模板本身能被解析器正确读回
    sys.path.insert(0, os.path.join(ROOT, "app"))
    import parsers
    parsed_tpl = parsers.parse_file("template.csv", csv_tpl.encode("utf-8"))
    assert parsed_tpl["total"] == 4 and parsed_tpl["warnings"] == [], parsed_tpl["warnings"]
    assert all(r["group_id"] and r["user_id"] for r in parsed_tpl["rows"])
    parsed_txt = parsers.parse_file("template.txt", txt_tpl.encode("utf-8"))
    assert parsed_txt["total"] == 4 and parsed_txt["warnings"] == [], parsed_txt["warnings"]
    parsed_json = parsers.parse_file("template.json", json.dumps(json_tpl, ensure_ascii=False).encode("utf-8"))
    assert parsed_json["total"] == 4 and parsed_json["warnings"] == [], parsed_json["warnings"]
    print("templates round-trip ok (csv/json/txt)")

    # ---- 2) 导入带 group_id / user_id 的数据 ----
    with open(SAMPLE, "rb") as f:
        raw = f.read()
    name = urllib.parse.quote("示例_群聊导出.csv")
    pv = call("/api/import/preview?filename=" + name, raw)
    print("preview:", pv["format"], "total=%d" % pv["total"], "groups=%d" % len(pv["groups"]),
          "pairs=%d" % pv["speaker_pairs"], "bad=%d" % pv["bad_lines"], "warnings=%s" % pv["warnings"])
    assert pv["total"] > 100 and pv["bad_lines"] == 0 and not pv["warnings"]
    assert len(pv["groups"]) == 5 and pv["speaker_pairs"] == 22
    assert {"group_id": "g004", "group_name": "资源对接群", "messages": 31, "users": 4} in pv["groups"]

    cm = call("/api/import/commit?filename=" + name + "&name=" + urllib.parse.quote("冒烟测试批次"), raw)
    bid = cm["batch_id"]
    print("commit: batch_id=%d total=%d" % (bid, cm["total"]))

    groups = call("/api/batches/%d/groups" % bid)
    for g in groups["groups"]:
        print("  group: %s %-12s msgs=%-3d members=%-2d wins=%d" % (
            g["group_id"], g["group_name"], g["msgs"], g["speakers"], g["wins"]))
    gids = {g["group_id"] for g in groups["groups"]}
    assert gids == {"g001", "g002", "g003", "g004", "g005"}

    # 同一个用户 跑分-阿坤(u032) 同时出现在 g004 与 g005，两个群各自列出该成员
    m4 = call("/api/batches/%d/members?group_id=g004" % bid)
    m5 = call("/api/batches/%d/members?group_id=g005" % bid)
    assert any(m["user_id"] == "u032" for m in m4["members"]) and any(m["user_id"] == "u032" for m in m5["members"])
    print("member u032 in g004 msgs=%d, in g005 msgs=%d" % (
        [m["msgs"] for m in m4["members"] if m["user_id"] == "u032"][0],
        [m["msgs"] for m in m5["members"] if m["user_id"] == "u032"][0]))

    bw = call("/api/batches/%d/build-windows" % bid, {})
    print("build windows:", bw)
    assert bw["streams"] == 5 and bw["created"] >= 5

    # ---- 3) 校验窗口按群组划分：不跨群组，消息全覆盖且不重叠 ----
    import re
    conn = sqlite3.connect(os.path.join(ROOT, "data", "lead.db"))
    conn.row_factory = sqlite3.Row
    msg_group = {r["id"]: r["group_id"] for r in conn.execute(
        "select id, group_id from messages where batch_id=?", (bid,))}
    bad_wins = []
    for w in conn.execute("select * from windows where batch_id=?", (bid,)):
        ids = [int(x) for x in re.findall(r"^\[#(\d+)\]", w["text"], re.M)]
        if not ids or any(msg_group.get(i) != w["group_id"] for i in ids) or len(ids) != w["msg_count"]:
            bad_wins.append(w["id"])
    assert not bad_wins, "窗口内混入了其他群组的消息：%s" % bad_wins[:5]
    pairs = {r[0]: r[1] for r in conn.execute(
        "select group_id, sum(msg_count) from windows where batch_id=? group by group_id", (bid,))}
    msg_pairs = {r[0]: r[1] for r in conn.execute(
        "select group_id, count(*) from messages where batch_id=? group by group_id", (bid,))}
    assert pairs == msg_pairs, "窗口消息数与源消息不一致"
    conn.close()
    print("windows split per group: 0 mixed, %d groups covered" % len(pairs))

    an = call("/api/analyze", {"batch_id": bid})
    print("analyze:", an)
    jid = an["job_id"]
    for _ in range(120):
        j = call("/api/jobs/%d" % jid)
        if j["status"] != "running":
            break
        time.sleep(0.3)
    print("job:", j["status"], j["done"], "/", j["total"], j["message"])
    assert j["status"] == "done", j

    fd = call("/api/findings?batch_id=%d" % bid)
    print("findings stats:", fd["stats"])
    for f in fd["items"]:
        print("  [%s] %-10s %s/%s %s(%s) | %s" % (
            f["severity"], f["label"], f["group_id"], f["group_name"], f["sender"], f["user_id"], f["summary"][:42]))
    assert fd["stats"]["total"] > 0
    assert all(f["group_id"] and f["user_id"] and f["sender"] for f in fd["items"])

    # 合并视图：按 (group_id, user_id) 分组，与底层原始线索一致
    assert "merged" in fd and isinstance(fd["merged"], list)
    merged_pairs = [(g["group_id"], g["user_id"]) for g in fd["merged"]]
    assert len(merged_pairs) == len(set(merged_pairs)), "merged 存在重复的 (group_id, user_id)"
    assert sum(g["raw_count"] for g in fd["merged"]) == len(fd["items"])
    for g in fd["merged"]:
        assert g["labels"] == [c["label"] for c in g["clues"]], g["labels"]
        for c in g["clues"]:
            assert c["count"] == len(c["children"]), c
            assert c["finding_ids"] == [x["id"] for x in c["children"]], c
    print("merged findings ok: %d user groups / %d raw findings" % (len(fd["merged"]), len(fd["items"])))

    # 线索只落在真正有风险发言的群组：g004 的 u032 有线索，同一用户在正常群 g005 不应有线索
    by_pair = {}
    for f in fd["items"]:
        by_pair.setdefault((f["group_id"], f["user_id"]), []).append(f)
    assert ("g004", "u032") in by_pair, "资源对接群的跑分-阿坤应有线索"
    assert not any(g == "g005" for g, _ in by_pair), "正常群老乡互助群不应产生线索"
    assert not any(u == "u032" and g != "g004" for g, u in by_pair)
    # 同一群内的不同用户分别成线索，不互相混入
    g1_users = {u for g, u in by_pair if g == "g001"}
    assert len(g1_users) >= 2, "g001 中应分别识别出多个用户"
    print("same user u032: leads in g004=%d, leads in g005=0; g001 users with leads=%s" % (
        len(by_pair[("g004", "u032")]), sorted(g1_users)))

    # 按群组 / 成员筛选时统计随之收敛
    f_g1 = call("/api/findings?batch_id=%d&group_id=g001" % bid)
    f_g1_u = call("/api/findings?batch_id=%d&group_id=g001&user_id=u002" % bid)
    assert all(x["group_id"] == "g001" for x in f_g1["items"]) and f_g1["stats"]["total"] == len(f_g1["items"])
    assert all(x["user_id"] == "u002" for x in f_g1_u["items"]) and f_g1_u["stats"]["total"] == len(f_g1_u["items"])
    assert f_g1["stats"]["total"] > f_g1_u["stats"]["total"] > 0
    print("scoped stats ok: g001=%d, g001/u002=%d" % (f_g1["stats"]["total"], f_g1_u["stats"]["total"]))

    # 单条线索的上下文是所在窗口的群级原文：只含该群消息，线索归属用户在其间有发言
    f = by_pair[("g001", "u002")][0]
    ctx = call("/api/findings/%d/context" % f["id"])
    assert ctx["messages"] and all(m["group_id"] == "g001" for m in ctx["messages"])
    assert any(m["user_id"] == "u002" and m["group_id"] == "g001" for m in ctx["messages"])
    assert ctx["window"]["group_id"] == "g001" and ctx["window"]["user_id"] == ""
    print("context: window group=%s idx=%s/%s msgs=%d (group window)" % (
        ctx["window"]["group_id"], ctx["window"]["idx"], ctx["window"]["total"], len(ctx["messages"])))

    fid = fd["items"][0]["id"]
    rv = call("/api/findings/%d/review" % fid, {"review": "confirmed", "note": "冒烟测试"})
    fd2 = call("/api/findings?batch_id=%d&review=confirmed" % bid)
    assert fd2["stats"]["confirmed"] == 1
    print("review:", rv)

    msg = call("/api/messages?batch_id=%d&group_id=g005&user_id=u032" % bid)
    assert msg["total"] > 0 and all(m["user_id"] == "u032" and m["group_id"] == "g005" for m in msg["items"])
    print("search g005/u032: total=%d (only this user's messages in this group)" % msg["total"])

    msg2 = call("/api/messages?batch_id=%d&group_id=g004&user_id=u032&q=%s" % (bid, urllib.parse.quote("收卡")))
    print("search g004/u032 '收卡': total=%d" % msg2["total"])
    assert msg2["total"] >= 1
    # 同一关键词在正常群 g005 的同一用户下查不到（不跨群混查）
    msg3 = call("/api/messages?batch_id=%d&group_id=g005&user_id=u032&q=%s" % (bid, urllib.parse.quote("收卡")))
    assert msg3["total"] == 0, msg3
    print("search g005/u032 '收卡': total=0 (isolated from g004)")

    ent = call("/api/entities?batch_id=%d&group_id=g001" % bid)
    for t in ent["types"]:
        print("  entity %-6s total=%-2d top=%s" % (t["type"], t["total"], [x["value"] for x in t["items"][:3]]))

    # ---- 4) 人员研判（群内单个用户） ----
    rep = call("/api/user-report", {"batch_id": bid, "group_id": "g001", "user_id": "u002"})
    print("user report: level=%s role=%s overview=%s" % (
        rep["report"]["risk_level"], rep["report"].get("role_guess"), rep["report"]["overview"][:50]))
    got = call("/api/user-report?batch_id=%d&group_id=g001&user_id=u002" % bid)
    assert got["report"] and got["group_id"] == "g001" and got["user_id"] == "u002"

    exp = call("/api/export?batch_id=%d" % bid)
    print("export html chars:", len(exp))
    assert "聊天记录线索研判报告" in exp and "g001" in exp and "用户ID：u002" in exp and "g005" in exp

    print("\nALL SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
