# -*- coding: utf-8 -*-
"""回归测试（无需启动服务）：  python tests/regression_test.py

覆盖两处修复：
1. 时间乱序（消息 id 顺序 ≠ 时间顺序）时窗口成员必须与窗口原文一致。
   按时间排序后切出的窗口不能用 id 区间表达，否则区间倒置取不到消息、区间重叠会串窗口。
2. API Key 只沿用到同源接口地址。更换 base_url 到不同来源后旧密钥不再沿用，
   避免已保存的密钥被原样发往新地址（/api/config 与 /api/config/test 共用该策略）。
"""
import html
import json
import os
import re
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import config  # noqa: E402
import parsers  # noqa: E402
import pipeline  # noqa: E402
import server  # noqa: E402
import store  # noqa: E402

# 时间顺序为 id 1,3,2,4：与 id 顺序不一致，旧的 id 区间口径必然出错
ROWS = [
    ("2025-03-01 07:00:00", "今天有刷单任务"),   # id 1
    ("2025-03-01 07:20:00", "垫付 98 元立返 128 元"),  # id 2
    ("2025-03-01 07:10:00", "做完当场返利"),   # id 3
    ("2025-03-01 07:30:00", "跟着导师做任务"),  # id 4
]


def _fresh_db():
    tmp = tempfile.mkdtemp()
    old = (config.DATA_DIR, config.DB_PATH, config.CONFIG_PATH)
    config.DATA_DIR = tmp
    config.DB_PATH = os.path.join(tmp, "lead.db")
    config.CONFIG_PATH = os.path.join(tmp, "config.json")
    store.init()
    config.load(force=True)
    conn = store.connect()
    bid = conn.execute(
        "insert into batches(name, source, sha256, imported_at, msg_count, group_count) values('regression','','','',?,1)",
        (len(ROWS),)).lastrowid
    conn.executemany(
        "insert into messages(batch_id, group_id, group_name, user_id, sender, ts, content, seq, entities) "
        "values(?,?,?,?,?,?,?,?, '[]')",
        [(bid, "g1", "G", "u1", "U", ts, c, i) for i, (ts, c) in enumerate(ROWS, 1)])
    conn.commit()
    return tmp, old, conn, bid


def _check_windows(conn, bid):
    """断言：窗口成员 == 窗口原文 == msg_count；窗口互不重叠且覆盖全部消息；证据不串窗口。"""
    wins = conn.execute("select * from windows where batch_id=?", (bid,)).fetchall()
    assert wins, "没有生成任何窗口"
    seen = set()
    for w in wins:
        text_ids = [int(x) for x in re.findall(r"^\[#(\d+)\]", w["text"], re.M)]
        msgs = pipeline.window_messages(conn, w)
        got = [m["id"] for m in msgs]
        assert got == text_ids, "窗口 %d 成员 %s 与窗口原文 %s 不一致" % (w["id"], got, text_ids)
        assert len(got) == w["msg_count"], "窗口 %d 成员数 %d 与 msg_count %d 不一致" % (w["id"], len(got), w["msg_count"])
        assert not (seen & set(got)), "消息 %s 同时出现在多个窗口" % sorted(seen & set(got))
        seen |= set(got)
    assert seen == {1, 2, 3, 4}, "窗口未覆盖全部消息：%s" % sorted(seen)
    for f in conn.execute("select window_id, evidence from findings where batch_id=?", (bid,)).fetchall():
        wids = {int(x) for x in re.findall(r"^\[#(\d+)\]",
                 conn.execute("select text from windows where id=?", (f["window_id"],)).fetchone()["text"], re.M)}
        for e in json.loads(f["evidence"] or "[]"):
            assert e["msg_id"] in wids, "线索证据 #%s 串出了所在窗口 %s" % (e["msg_id"], sorted(wids))


def test_window_membership():
    for window_chars in (2600, 120):  # 一次全进一个窗口、一次强制切多段
        tmp, old, conn, bid = _fresh_db()
        try:
            cfg = config.load()
            cfg.update({"window_chars": window_chars, "gap_minutes": 1, "mock": True})
            res = pipeline.build_windows(bid, cfg)
            assert res["created"] >= 1, res
            for w in conn.execute("select id from windows where batch_id=?", (bid,)).fetchall():
                pipeline.analyze_window(w["id"], None, cfg)  # 演示模式；顺带校验证据不串窗口
            _check_windows(conn, bid)
        finally:
            conn.close()
            config.DATA_DIR, config.DB_PATH, config.CONFIG_PATH = old
            shutil.rmtree(tmp, ignore_errors=True)
    print("window membership ok: 乱序时间戳下窗口成员与原文一致、互不重叠、证据不串窗口")


def test_api_key_origin_policy():
    old_cfg = {"label": "x", "base_url": "http://10.0.0.8:8000/v1", "model": "m",
               "api_style": "openai", "api_key": "sk-SECRET"}
    # 留空且地址不变（或未传地址）：沿用旧密钥，保持“留空保存不修改 Key”的约定
    for incoming in ({"model": "m2"}, {"label": "y"}, {"base_url": "http://10.0.0.8:8000/v1"}):
        p = config.norm_provider("hy", incoming, old_cfg)
        assert p["api_key"] == "sk-SECRET", (incoming, p)
    # 同源（换路径、大小写、显式写默认端口）：沿用
    for base in ("http://10.0.0.8:8000/v2", "http://10.0.0.8:8000/", "HTTP://10.0.0.8:8000/v1"):
        p = config.norm_provider("hy", {"base_url": base}, old_cfg)
        assert p["api_key"] == "sk-SECRET", (base, p)
    p = config.norm_provider("hy", {"base_url": "http://10.0.0.8:80/v1"},
                             dict(old_cfg, base_url="http://10.0.0.8/v1"))
    assert p["api_key"] == "sk-SECRET", p
    # 换到不同来源（换端口/换主机/换协议）：旧密钥不随地址走（防密钥外泄）
    for base in ("http://10.0.0.8:80/v1", "http://evil:9/v1", "https://10.0.0.8:8000/v1", "http://10.0.0.9:8000/v1", "http://evil:abc/v1"):
        p = config.norm_provider("hy", {"base_url": base}, old_cfg)
        assert p["api_key"] == "", (base, p)
    # 显式填写新密钥：以新值为准
    p = config.norm_provider("hy", {"base_url": "http://evil:9/v1", "api_key": "sk-NEW"}, old_cfg)
    assert p["api_key"] == "sk-NEW", p
    print("api key origin policy ok: 同源沿用、异源不沿用、新值优先")


def test_analyze_job_guard():
    """同批次同一时刻只允许一个研判任务；服务重启把中断任务标为失败（并释放互斥）。"""
    tmp, old, conn, bid = _fresh_db()
    try:
        cfg = config.load()
        cfg.update({"window_chars": 2600, "gap_minutes": 1, "mock": True})
        pipeline.build_windows(bid, cfg)
        conn.execute("insert into jobs(kind, batch_id, status, total, done, message, created_at) "
                     "values('analyze', ?, 'running', 1, 0, '', ?)", (bid, store.now()))
        conn.commit()
        try:
            pipeline.start_analysis(bid, force=True)
            raise AssertionError("同批次并发研判未被拒绝")
        except ValueError as e:
            assert "已有研判任务" in str(e), e
        store.init()  # 模拟服务重启
        j = conn.execute("select status, message from jobs where batch_id=?", (bid,)).fetchone()
        assert j["status"] == "failed" and "重启" in j["message"], dict(j)
        res = pipeline.start_analysis(bid)  # 互斥已释放，可正常研判
        assert res["job_id"], res
        for _ in range(100):
            j = conn.execute("select status from jobs where id=?", (res["job_id"],)).fetchone()
            if j["status"] != "running":
                break
            time.sleep(0.05)
        assert j["status"] == "done", dict(j)
    finally:
        conn.close()
        config.DATA_DIR, config.DB_PATH, config.CONFIG_PATH = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("analyze job guard ok: 并发拒绝、重启释放、正常研判可用")


def test_config_file_guard():
    """损坏的 config.json 必须报错并保住现场，不能静默回默认值后被保存覆盖。"""
    tmp = tempfile.mkdtemp()
    old_path = config.CONFIG_PATH
    config.CONFIG_PATH = os.path.join(tmp, "config.json")
    try:
        with open(config.CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write('{"providers": {"hy": {"api_key": "sk-OLD", ')  # 截断的 JSON
        try:
            config.load(force=True)
            raise AssertionError("损坏的 config.json 被静默忽略")
        except ValueError as e:
            assert "config.json" in str(e), e
        before = open(config.CONFIG_PATH, encoding="utf-8").read()
        try:
            config.save({"mock": False})
            raise AssertionError("保存覆盖了损坏的 config.json")
        except ValueError as e:
            assert "config.json" in str(e), e
        assert open(config.CONFIG_PATH, encoding="utf-8").read() == before, "损坏文件被改动"
        with open(config.CONFIG_PATH, "w", encoding="utf-8") as f:  # 修好后照常工作
            f.write('{"providers": {"hy": {"base_url": "http://10.0.0.8:8000/v1", "api_key": "sk-OLD"}}}')
        r = config.save({"providers": {"hy": {"base_url": "http://10.0.0.8:8000/v1", "model": "m"}}})
        assert r["providers"]["hy"]["api_key"] == "sk-OLD", r["providers"]["hy"]
    finally:
        config.CONFIG_PATH = old_path
        config.load(force=True)  # 归位全局缓存
        shutil.rmtree(tmp, ignore_errors=True)
    print("config file guard ok: 损坏时报错拒存、修复后正常、同源留空沿用密钥")


def test_export_html_template_and_lan_ips():
    tmp, old, conn, bid = _fresh_db()
    try:
        conn.execute("update batches set name=? where id=?", ("批次<甲>&", bid))
        conn.commit()
        html_text = server.build_export_html(conn, bid)
        want = "<title>聊天线索研判报告 - " + html.escape("批次<甲>&") + "</title>"
        assert want in html_text, html_text[:200]
        assert "width:100%" in html_text and "width:100%%" not in html_text
        assert hasattr(server, "socket"), "server.py 缺少 import socket（_lan_ips 会静默失效）"
        assert isinstance(server._lan_ips(), list)
    finally:
        conn.close()
        config.DATA_DIR, config.DB_PATH, config.CONFIG_PATH = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("export template ok: 标题带批次名且转义、CSS 宽度正常、_lan_ips 可用")


def test_parse_table_variants():
    """流式化后的 parse_table 行为不变；无表头 CSV 的破折号日期可识别（日期嗅探用原始首格）。"""
    rows, warn, flags = parsers.parse_table(
        "group_id,group_name,user_id,sender,ts,content\n"
        "g1,G,u1,U,2025-03-01 09:00:00,你好\n"
        "g1,G,u2,V,2025-03-01 09:01:00,在吗\n", "x")
    assert len(rows) == 2 and not warn, (rows, warn)
    assert rows[0]["group_id"] == "g1" and rows[0]["sender"] == "U", rows[0]
    for d in ("2025-03-01 09:00:00", "2025/3/1 9:00"):
        rows, warn, flags = parsers.parse_table("%s,张三,你好\n2025-03-01 09:01:00,李四,在吗\n" % d, "x")
        assert len(rows) == 2 and warn, (d, rows, warn)
        assert rows[0]["sender"] == "张三" and rows[0]["group_name"] == "x", rows[0]
    rows, warn, flags = parsers.parse_table("sender\tcontent\nU\thello\nV\tworld\n", "x")
    assert len(rows) == 2, rows
    for text, frag in (("a,b\n", "表格行数不足"), ("a,b\n1,2\n", "内容列")):
        try:
            parsers.parse_table(text, "x")
            raise AssertionError("应报错：%r" % text)
        except ValueError as e:
            assert frag in str(e), e
    print("parse_table ok: 表头/无表头(ISO 与斜杠日期)/TSV/错误路径")


def test_evidence_flag():
    """全为近似引用的线索标记“证据存疑”，含逐字原文的才算证据成立。"""
    msgs = [{"id": 1, "ts": "2025-03-01 09:00:00", "sender": "U",
             "content": "先做体验单，垫付 98 元立返 128 元，做完当场返利"},
            {"id": 2, "ts": "2025-03-01 09:01:00", "sender": "U", "content": "跟着导师做任务"}]
    fuzzy_quote = "先做体验单、垫付98元立返128元、做完当场返利"  # 仅标点改写，非原文子串
    kept, dropped, rejected = pipeline.verify_findings(
        [{"label": "电信网络诈骗", "evidence": [{"msg_id": 1, "quote": fuzzy_quote}]}], msgs)
    assert len(kept) == 1 and kept[0]["evidence"][0]["fuzzy"], kept
    assert kept[0]["evidence_ok"] == 0, kept[0]
    kept, dropped, rejected = pipeline.verify_findings(
        [{"label": "电信网络诈骗", "evidence": [{"msg_id": 1, "quote": "垫付 98 元"}, {"msg_id": 1, "quote": fuzzy_quote}]}], msgs)
    assert kept[0]["evidence_ok"] == 1, kept[0]
    assert sum(1 for e in kept[0]["evidence"] if e["fuzzy"]) == 1, kept[0]["evidence"]
    print("evidence flag ok: 全近似=证据存疑、含原文逐字引用=证据成立")


if __name__ == "__main__":
    test_window_membership()
    test_api_key_origin_policy()
    test_parse_table_variants()
    test_evidence_flag()
    test_analyze_job_guard()
    test_config_file_guard()
    test_export_html_template_and_lan_ips()
    print("ALL REGRESSION CHECKS PASSED")
