# -*- coding: utf-8 -*-
"""验证“真实模型调用链路”：把模型指向本地 fake_llm_server.py，
检查多模型接入（自定义 provider、OpenAI/Anthropic 两种协议）、提示词、证据校验、落库与人员研判。"""
import json
import os
import sqlite3
import time
import urllib.request

BASE = "http://127.0.0.1:8765"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = "http://127.0.0.1:8899"


def call(path, data=None, raw=False):
    if isinstance(data, dict):
        body = json.dumps(data).encode("utf-8")
        h = {"Content-Type": "application/json"}
    elif isinstance(data, (bytes, bytearray)):
        body, h = data, {"Content-Type": "application/octet-stream"}
    else:
        body, h = None, {}
    req = urllib.request.Request(BASE + path, data=body, headers=h, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_job(jid):
    for _ in range(200):
        j = call("/api/jobs/%d" % jid)
        if j["status"] != "running":
            return j
        time.sleep(0.2)
    raise SystemExit("job timeout")


def main():
    st = call("/api/state")
    provs = {k: {"label": v.get("label", ""), "base_url": v.get("base_url", ""),
                 "model": v.get("model", ""), "api_style": v.get("api_style", "openai")}
             for k, v in st["config"]["providers"].items()}

    # 1) 保留 hy/qwen，同时追加自定义模型（OpenAI 兼容）与 Anthropic 协议模型
    provs["hy"]["base_url"] = FAKE + "/v1"
    provs["hy"]["model"] = "fake-model-1"
    provs["custom"] = {"label": "自定义测试模型", "base_url": FAKE + "/v1", "model": "fake-model-2",
                       "api_style": "openai", "api_key": "sk-test-1234"}
    provs["claude_test"] = {"label": "Anthropic 测试模型", "base_url": FAKE, "model": "fake-claude",
                            "api_style": "anthropic"}
    r = call("/api/config", {"mock": False, "active": "custom", "providers": provs})
    cfg = r["config"]
    assert {"hy", "qwen", "custom", "claude_test"} <= set(cfg["providers"].keys())
    assert cfg["providers"]["custom"]["api_key_set"] and "api_key" not in cfg["providers"]["custom"]
    print("providers:", list(cfg["providers"].keys()))

    # 再次保存时不传 api_key，应保留已设置的值
    again = {k: {f: v.get(f, "") for f in ("label", "base_url", "model", "api_style")}
             for k, v in cfg["providers"].items()}
    cfg2 = call("/api/config", {"providers": again})["config"]
    assert cfg2["providers"]["custom"]["api_key_set"], "留空保存不应清空已有 API Key"
    print("api_key retained when omitted: ok")

    # 非法 provider key 应被拒绝
    try:
        call("/api/config", {"providers": {"Bad Key!": {"base_url": "x", "model": "y"}}})
        raise SystemExit("invalid provider key was accepted")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    print("invalid provider key rejected: ok")

    for p in ("hy", "custom", "claude_test"):
        ping = call("/api/config/test", {"provider": p})
        assert ping["ok"] and ping["provider"] == p, ping
        print("ping %-11s ok in %dms reply=%s" % (p, ping["ms"], ping["reply"][:20]))

    # 2) 按群组ID/用户ID隔离的真实链路研判
    raw = open(os.path.join(ROOT, "sample_data", "示例_群聊导出.csv"), "rb").read()
    cm = call("/api/import/commit?filename=sample.csv&name=realpath-test", raw)
    bid = cm["batch_id"]
    bw = call("/api/batches/%d/build-windows" % bid, {})
    print("build windows:", bw)
    assert bw["streams"] == 22
    an = call("/api/analyze", {"batch_id": bid, "provider": "custom"})
    j = wait_job(an["job_id"])
    print("job:", j["status"], j["message"])
    assert j["status"] == "done"

    fd = call("/api/findings?batch_id=%d" % bid)
    print("findings:", fd["stats"]["total"], "models:", {f["model"] for f in fd["items"]})
    assert fd["stats"]["total"] > 0
    assert {f["model"] for f in fd["items"]} == {"fake-model-2"}
    # 每个窗口 2 条 evidence：1 条真实、1 条杜撰 → 杜撰的必须被剔除（只保留 1 条）
    for f in fd["items"][:3]:
        print("  [%s] %s/%s %s(%s) evidence=%d | %s" % (
            f["severity"], f["group_id"], f["group_name"], f["sender"], f["user_id"], len(f["evidence"]), f["summary"]))
    assert all(len(f["evidence"]) == 1 for f in fd["items"]), "fabricated evidence was not filtered"
    assert all(f["group_id"] and f["user_id"] for f in fd["items"])

    import re
    conn = sqlite3.connect(os.path.join(ROOT, "data", "lead.db"))
    conn.row_factory = sqlite3.Row
    notes = [r[0] for r in conn.execute("select err from windows where batch_id=? and status='done'", (bid,))]
    owner = {r["id"]: (r["group_id"], r["user_id"]) for r in conn.execute(
        "select id, group_id, user_id from messages where batch_id=?", (bid,))}
    mixed = 0
    for w in conn.execute("select * from windows where batch_id=?", (bid,)):
        ids = [int(x) for x in re.findall(r"^\[#(\d+)\]", w["text"], re.M)]
        if not ids or any(owner.get(i) != (w["group_id"], w["user_id"]) for i in ids):
            mixed += 1
    conn.close()
    print("window notes:", set(notes), "mixed windows:", mixed)
    assert all("剔除 1 条" in (n or "") for n in notes)
    assert mixed == 0

    # fake 模型对每个窗口都会报线索：同一用户 u032 在 g004 与 g005 各自成线索，互不混用证据
    by_pair = {}
    for f in fd["items"]:
        by_pair.setdefault((f["group_id"], f["user_id"]), []).append(f)
        for e in f["evidence"]:
            assert owner.get(e["msg_id"]) == (f["group_id"], f["user_id"]), "证据串群或串用户"
    assert ("g004", "u032") in by_pair and ("g005", "u032") in by_pair
    print("same user u032: %d lead(s) in g004, %d lead(s) in g005, evidence isolated" % (
        len(by_pair[("g004", "u032")]), len(by_pair[("g005", "u032")])))

    # 3) 人员研判（仅该群该用户）
    rep = call("/api/user-report", {"batch_id": bid, "group_id": "g004", "user_id": "u032", "provider": "custom"})
    print("user report:", rep["report"]["risk_level"], rep["report"].get("role_guess"), rep["report"]["overview"])
    assert rep["report"]["role_guess"] == "引流" and "测试用人员研判" in rep["report"]["overview"]

    # 4) 恢复演示模式与默认配置（去掉测试用自定义模型）
    call("/api/config", {
        "mock": True, "active": "hy",
        "providers": {
            "hy": {"label": "腾讯混元", "base_url": "http://127.0.0.1:8000/v1", "model": "hunyuan-turbos-latest", "api_style": "openai"},
            "qwen": {"label": "通义千问", "base_url": "http://127.0.0.1:8001/v1", "model": "qwen-plus", "api_style": "openai"},
        },
    })
    print("REAL PATH OK")


if __name__ == "__main__":
    main()
