# -*- coding: utf-8 -*-
"""内网单机服务：静态页面 + JSON API（Python 标准库，无第三方依赖）。

启动：  python app/server.py --port 8765
"""
import argparse
import csv
import datetime
import hashlib
import html
import io
import json
import os
import re
import socket
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: E402
import entities  # noqa: E402
import llm  # noqa: E402
import parsers  # noqa: E402
import pipeline  # noqa: E402
import prompts  # noqa: E402
import store  # noqa: E402

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
}


def _like(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ---------------------------------------------------------------- 导入模板
TEMPLATE_HEADER = ["group_id", "group_name", "user_id", "sender", "ts", "content", "phone", "region"]
TEMPLATE_ROWS = [
    ["g001", "示例群A", "u001", "张三", "2025-03-01 09:00:00", "示例消息：导入前请删除模板中的示例行", "13800000001", "华东"],
    ["g001", "示例群A", "u002", "李四", "2025-03-01 09:00:05", "同一群组内不同用户分别使用不同 user_id", "13800000002", "华东"],
    ["g002", "示例群B", "u001", "张三", "2025-03-01 10:00:00", "同一用户出现在不同群组时，两个群组分别分析", "13800000001", "华东"],
    ["g002", "示例群B", "u003", "王五", "2025-03-01 10:01:00", "group_id 相同即同一群组，group_name 仅作展示", "13800000003", "华南"],
]


def build_template(fmt):
    """生成导入模板，返回 (文件名, Content-Type, 字节内容)。"""
    fmt = (fmt or "csv").lower()
    if fmt == "json":
        arr = [dict(zip(TEMPLATE_HEADER, r)) for r in TEMPLATE_ROWS]
        return ("import_template.json", "application/json; charset=utf-8",
                json.dumps(arr, ensure_ascii=False, indent=1).encode("utf-8"))
    if fmt == "txt":
        lines, cur = [], None
        for r in TEMPLATE_ROWS:
            gid, gname, uid, sender, ts, content = r[0], r[1], r[2], r[3], r[4], r[5]
            if gid != cur:
                lines.append("群组ID：%s" % gid)
                lines.append("群名称：%s" % gname)
                cur = gid
            lines.append("%s [%s] %s: %s" % (ts, uid, sender, content))
        return ("import_template.txt", "text/plain; charset=utf-8", ("\n".join(lines) + "\n").encode("utf-8"))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(TEMPLATE_HEADER)
    w.writerows(TEMPLATE_ROWS)
    return ("import_template.csv", "text/csv; charset=utf-8", ("\ufeff" + buf.getvalue()).encode("utf-8"))


def batch_row_to_dict(b):
    return {
        "id": b["id"], "name": b["name"], "source": b["source"], "sha256": b["sha256"],
        "imported_at": b["imported_at"], "msg_count": b["msg_count"], "group_count": b["group_count"],
        "note": b["note"] or "",
        "wins": b["wins"], "done_wins": b["done_wins"], "find_count": b["find_count"], "high_count": b["high_count"],
    }


def build_export_html(conn, batch_id):
    b = conn.execute("select * from batches where id=?", (batch_id,)).fetchone()
    if not b:
        raise ValueError("批次不存在")
    esc = html.escape
    parts = []
    parts.append("""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>聊天线索研判报告 - %s</title>
<style>
body{font-family:"Microsoft YaHei","PingFang SC",sans-serif;max-width:900px;margin:32px auto;padding:0 24px;color:#1a1a1a;line-height:1.7;font-size:14px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px;padding-bottom:6px;border-bottom:2px solid #1f4e8c}
h3{font-size:15px;margin:18px 0 6px}
.meta{border:1px solid #d9dde3;background:#f7f8fa;padding:12px 16px;border-radius:6px;margin:14px 0}
.meta div{margin:2px 0}.muted{color:#666;font-size:12px}
.tag{display:inline-block;border:1px solid #1f4e8c;color:#1f4e8c;border-radius:3px;padding:0 6px;margin-right:6px;font-size:12px}
.sev-高{color:#b3261e;font-weight:bold}.sev-中{color:#8a5a00;font-weight:bold}.sev-低{color:#555}
.card{border:1px solid #d9dde3;border-radius:6px;padding:10px 14px;margin:10px 0;page-break-inside:avoid}
blockquote{margin:6px 0;padding:6px 10px;background:#f4f6f9;border-left:3px solid #8aa4c8;font-size:13px}
table{border-collapse:collapse;width:100%%;font-size:13px}td,th{border:1px solid #d9dde3;padding:4px 8px;text-align:left;vertical-align:top}
.note{color:#8a1c1c;font-size:12px;margin-top:8px}
@page{size:A4;margin:16mm 12mm}
@media print{body{margin:0;max-width:none;padding:0}}
</style></head><body>""" % (esc(b["name"]),))
    parts.append("<h1>聊天记录线索研判报告</h1><div class='muted'>本报告由线索研判台自动生成，仅供办案线索参考</div>")
    parts.append("<div class='meta'><div><b>批次：</b>%s（#%s）</div><div><b>来源文件：</b>%s</div>"
                 "<div><b>文件 SHA-256：</b><span style='font-family:monospace'>%s</span></div>"
                 "<div><b>导入时间：</b>%s　<b>消息数：</b>%s　<b>群组数：</b>%s</div>"
                 "<div><b>报告生成时间：</b>%s</div></div>" % (
                     esc(b["name"]), b["id"], esc(b["source"]), esc(b["sha256"]), esc(b["imported_at"]),
                     b["msg_count"], b["group_count"], store.now()))
    parts.append("<div class='note'>口径说明：分析按 group_id（群组ID）隔离，并在每个群组内按 user_id（用户ID）分别进行；"
                 "同一用户出现在不同群组时分别统计，不跨群组、不跨用户合并。以下内容为模型辅助发现的线索，未经办案人员核实，"
                 "不能直接作为证据使用，线索是否成立须以原始聊天记录、账号身份、资金流水等证据为准。</div>")

    win_cnt = conn.execute("select count(*) c from windows where batch_id=?", (batch_id,)).fetchone()["c"]
    done_cnt = conn.execute("select count(*) c from windows where batch_id=? and status='done'", (batch_id,)).fetchone()["c"]
    parts.append("<p class='muted'>分析窗口（按群组划分）：%d 个，已完成 %d 个。</p>" % (win_cnt, done_cnt))

    groups = conn.execute(
        "select group_id, max(group_name) group_name from messages where batch_id=? group by group_id order by group_id",
        (batch_id,)).fetchall()
    for g in groups:
        gid, gname = g["group_id"], g["group_name"]
        gstat = conn.execute("select count(*) c, count(distinct user_id) u from messages where batch_id=? and group_id=?",
                             (batch_id, gid)).fetchone()
        parts.append("<h2>群组：%s <span class='muted' style='font-size:12px;font-weight:normal'>群组ID：%s ｜ 消息 %d 条 ｜ 成员 %d 人</span></h2>" % (
            esc(gname), esc(gid), gstat["c"], gstat["u"]))
        members = conn.execute(
            "select user_id, max(sender) sender, max(phone) phone, max(region) region, count(*) msgs, min(ts) first_ts, max(ts) last_ts "
            "from messages where batch_id=? and group_id=? group by user_id order by msgs desc, user_id", (batch_id, gid)).fetchall()
        quiet = []
        for m in members:
            uid, sender = m["user_id"], m["sender"]
            rows = conn.execute(
                "select * from findings where batch_id=? and group_id=? and user_id=? "
                "order by case severity when '高' then 0 when '中' then 1 else 2 end, confidence desc, id",
                (batch_id, gid, uid)).fetchall()
            fs = [pipeline.finding_to_dict(r) for r in rows]
            if not fs:
                quiet.append("%s（%s）" % (sender, uid))
                continue
            clues = pipeline.merge_findings_by_label(fs)
            high_n = sum(1 for f in fs if f["severity"] == "高")
            ident = "用户ID：%s" % esc(uid)
            if m["phone"]:
                ident += " ｜ 关联手机：%s" % esc(m["phone"])
            if m["region"]:
                ident += " ｜ 所属区域：%s" % esc(m["region"])
            parts.append("<h3>成员：%s（%s）</h3>" % (esc(sender), ident))
            parts.append("<p class='muted'>该用户在本群发言 %d 条（%s ~ %s），发现线索 %d 条（高危 %d 条，按标签合并为 %d 条）。</p>" % (
                m["msgs"], esc((m["first_ts"] or "-")[:16]), esc((m["last_ts"] or "-")[:16]), len(fs), high_n, len(clues)))
            rep = conn.execute(
                "select content, model, created_at from user_reports where batch_id=? and group_id=? and user_id=? "
                "order by id desc limit 1", (batch_id, gid, uid)).fetchone()
            if rep:
                try:
                    r = json.loads(rep["content"])
                except Exception:
                    r = {}
                if r:
                    parts.append("<div class='card'><div><b>人员研判 · 风险等级：</b>%s"
                                 "　<b>角色初判：</b>%s　<b>证据强度：</b>%s</div><div>%s</div>"
                                 "<div style='margin-top:6px'><b>行为模式：</b>%s</div>"
                                 "<div style='margin-top:6px'><b>下一步核查：</b>%s</div></div>" % (
                                     esc(str(r.get("risk_level", ""))), esc(str(r.get("role_guess", "-"))),
                                     esc(str(r.get("evidence_strength", "-"))), esc(str(r.get("overview", ""))),
                                     esc(str(r.get("behavior", ""))),
                                     esc("；".join(str(x) for x in (r.get("next_steps") or [])))))
            for c in clues:
                parts.append("<div class='card'><div><span class='tag'>%s</span><span class='sev-%s'>[%s]</span> <b>%s</b> "
                             "<span class='muted'>置信度 %.2f · 合并 %d 条窗口线索</span></div>" % (
                                 esc(c["label"]), esc(c["severity"]), esc(c["severity"]), esc(c["summary"]),
                                 c["confidence"], c["count"]))
                parts.append("<div style='margin-top:4px'>%s</div>" % esc(c["reason"]))
                for e in c["evidence"]:
                    parts.append("<blockquote>#%s　%s　<b>%s</b>：%s<span class='muted'>%s</span></blockquote>" % (
                        e.get("msg_id"), esc(str(e.get("time", ""))), esc(str(e.get("sender", ""))), esc(str(e.get("quote", ""))),
                        "（近似引用，需人工比对）" if e.get("fuzzy") else "（原文已核）"))
                if not c["evidence_ok"]:
                    parts.append("<div class='note'>该线索的引用均为近似匹配，证据存疑，须人工核对原文后方可采信。</div>")
                if c["legal_refs"]:
                    parts.append("<div class='muted'>参考法条：%s</div>" % esc("；".join(c["legal_refs"])))
                if c["next_steps"]:
                    parts.append("<div class='muted'>核查建议：%s</div>" % esc("；".join(c["next_steps"])))
                st = {"confirmed": "已确认", "false": "已排除", "pending": "待查"}.get(c["review"], "未审核")
                parts.append("<div class='muted'>审核状态：%s %s</div>" % (esc(st), esc(c["review_note"])))
                parts.append("</div>")
        if quiet:
            parts.append("<p class='muted'>本群其余成员未发现风险线索：%s</p>" % esc("、".join(quiet)))
    parts.append("</body></html>")
    return "".join(parts)


class Handler(BaseHTTPRequestHandler):
    server_version = "ChatLead/1.0"

    def log_message(self, fmt, *args):
        pass

    # ------------------------------------------------------------ 基础输出
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _raw_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return b""
        if n > 200 * 1024 * 1024:
            raise ValueError("文件过大（上限 200MB）")
        return self.rfile.read(n)

    def _json_body(self):
        raw = self._raw_body()
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求体不是合法 JSON")

    # ------------------------------------------------------------ 分发
    def do_GET(self):
        try:
            self._route_get()
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            store.log("服务器错误：%s", e)
            self._json({"error": "服务器错误：%s" % e}, 500)

    def do_POST(self):
        try:
            self._route_post()
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except BrokenPipeError:
            pass
        except Exception as e:
            traceback.print_exc()
            store.log("服务器错误：%s", e)
            self._json({"error": "服务器错误：%s" % e}, 500)

    def _route_get(self):
        u = urllib.parse.urlparse(self.path)
        path = u.path
        q = urllib.parse.parse_qs(u.query)

        def qs(name, default=""):
            v = q.get(name)
            return v[0] if v else default

        if path == "/" or path == "/index.html":
            return self._serve_file("index.html")
        if path.startswith("/assets/"):
            return self._serve_file(path[len("/assets/"):])

        if path == "/api/state":
            return self._json(self._api_state())
        m = re.match(r"^/api/jobs/(\d+)$", path)
        if m:
            conn = store.connect()
            try:
                r = conn.execute("select * from jobs where id=?", (int(m.group(1)),)).fetchone()
                if not r:
                    raise ValueError("任务不存在")
                return self._json(dict(r))
            finally:
                conn.close()
        m = re.match(r"^/api/batches/(\d+)/groups$", path)
        if m:
            return self._json(self._api_batch_groups(int(m.group(1)), qs("label"), qs("user_id")))
        m = re.match(r"^/api/batches/(\d+)/members$", path)
        if m:
            return self._json(self._api_group_members(int(m.group(1)), qs("group_id")))
        m = re.match(r"^/api/batches/(\d+)/windows$", path)
        if m:
            return self._json(self._api_batch_windows(int(m.group(1))))
        if path == "/api/import/template":
            fmt = (qs("format", "csv") or "csv").lower()
            fname, ctype, data = build_template(fmt)
            ext = fname.rsplit(".", 1)[-1]
            disp = "attachment; filename=\"template.%s\"; filename*=UTF-8''%s" % (
                ext, urllib.parse.quote("聊天记录导入模板.%s" % ext))
            return self._send(200, data, ctype, {"Content-Disposition": disp})
        if path == "/api/findings":
            return self._json(self._api_findings(qs))
        m = re.match(r"^/api/findings/(\d+)/context$", path)
        if m:
            return self._json(self._api_finding_context(int(m.group(1))))
        if path == "/api/messages":
            return self._json(self._api_messages(qs))
        if path == "/api/entities":
            return self._json(self._api_entities(qs))
        if path == "/api/user-report":
            return self._json(self._api_get_user_report(int(qs("batch_id", "0") or 0), qs("group_id"), qs("user_id")))
        if path == "/api/export":
            batch_id = int(qs("batch_id", "0") or 0)
            conn = store.connect()
            try:
                html_text = build_export_html(conn, batch_id)
            finally:
                conn.close()
            store.log("导出报告：批次 #%d", batch_id)
            return self._send(200, html_text, "text/html; charset=utf-8")
        self._json({"error": "接口不存在"}, 404)

    def _route_post(self):
        u = urllib.parse.urlparse(self.path)
        path = u.path
        q = urllib.parse.parse_qs(u.query)

        def qs(name, default=""):
            v = q.get(name)
            return v[0] if v else default

        if path == "/api/config":
            body = self._json_body()
            cfg = config.save(body)
            return self._json({"ok": True, "config": config.public(cfg)})
        if path == "/api/config/test":
            body = self._json_body()
            cfg = config.load()
            if body.get("mock") is not None:
                cfg["mock"] = bool(body["mock"])
            prov = body.get("provider")
            pc = body.get("provider_cfg")
            if isinstance(pc, dict) and prov:
                # 与保存配置共用同一套规范化与密钥策略：旧密钥只沿用到同源地址
                provs = dict(cfg.get("providers") or {})
                provs[prov] = config.norm_provider(prov, pc, provs.get(str(prov).strip().lower()))
                cfg["providers"] = provs
            try:
                res = llm.ping(cfg, prov)
            except Exception as e:
                store.log("模型连接测试失败：%s", e)
                raise
            store.log("模型连接测试成功：%s %dms 回复「%s」", res["provider"], res["ms"], res["reply"])
            return self._json(res)
        if path == "/api/import/preview":
            data = self._raw_body()
            filename = qs("filename", "upload.txt")
            parsed = parsers.parse_file(filename, data)
            store.log("导入预览：%s（%s 格式）解析 %d 条消息/%d 个群组，未识别 %d 行",
                      filename, parsed["format"], parsed["total"], len(parsed["groups"]), parsed["bad_lines"])
            return self._json({
                "format": parsed["format"], "total": parsed["total"], "groups": parsed["groups"],
                "speaker_pairs": parsed["speaker_pairs"],
                "warnings": parsed["warnings"], "bad_lines": parsed["bad_lines"],
                "sha256": hashlib.sha256(data).hexdigest(),
                "sample": parsed["rows"][:30],
            })
        if path == "/api/import/commit":
            data = self._raw_body()
            filename = qs("filename", "upload.txt")
            name = (qs("name") or os.path.splitext(os.path.basename(filename))[0]).strip()[:80]
            parsed = parsers.parse_file(filename, data)
            batch_id = self._api_commit(name, filename, data, parsed)
            return self._json({"ok": True, "batch_id": batch_id, "total": parsed["total"]})
        m = re.match(r"^/api/batches/(\d+)/build-windows$", path)
        if m:
            body = self._json_body()
            return self._json(pipeline.build_windows(int(m.group(1)), force=bool(body.get("force"))))
        m = re.match(r"^/api/batches/(\d+)/delete$", path)
        if m:
            return self._json(self._api_batch_delete(int(m.group(1))))
        if path == "/api/analyze":
            body = self._json_body()
            res = pipeline.start_analysis(int(body.get("batch_id") or 0), body.get("provider"), bool(body.get("force")))
            return self._json(res)
        if path == "/api/analyze/stop":
            body = self._json_body()
            return self._json(pipeline.stop_analysis(int(body.get("batch_id") or 0)))
        m = re.match(r"^/api/findings/(\d+)/review$", path)
        if m:
            body = self._json_body()
            fid = int(m.group(1))
            review = str(body.get("review") or "")
            if review not in ("confirmed", "false", "pending", ""):
                raise ValueError("非法的审核状态")
            note = str(body.get("note") or "")[:500]
            conn = store.connect()
            try:
                conn.execute("update findings set review=?, review_note=?, reviewed_at=? where id=?",
                             (review, note, store.now() if review else "", fid))
                conn.commit()
            finally:
                conn.close()
            return self._json({"ok": True})
        if path == "/api/user-report":
            body = self._json_body()
            bid = int(body.get("batch_id") or 0)
            gid = str(body.get("group_id") or "")
            uid = str(body.get("user_id") or "")
            rep = pipeline.build_user_report(bid, gid, uid, body.get("provider"))
            store.log("人员研判：批次 #%d 群 %s 用户 %s 生成完成", bid, gid, uid)
            return self._json({"ok": True, "report": rep})
        self._json({"error": "接口不存在"}, 404)

    # ------------------------------------------------------------ 实现
    def _serve_file(self, rel):
        base = os.path.abspath(config.WEB_DIR)
        target = os.path.abspath(os.path.join(base, rel))
        if not target.startswith(base + os.sep) or not os.path.isfile(target):
            return self._json({"error": "文件不存在"}, 404)
        ext = os.path.splitext(target)[1].lower()
        with open(target, "rb") as f:
            data = f.read()
        self._send(200, data, MIME.get(ext, "application/octet-stream"))

    def _api_state(self):
        cfg = config.load()
        conn = store.connect()
        try:
            rows = conn.execute(
                "select b.*, "
                "(select count(*) from windows w where w.batch_id=b.id) wins, "
                "(select count(*) from windows w where w.batch_id=b.id and w.status='done') done_wins, "
                "(select count(*) from findings f where f.batch_id=b.id) find_count, "
                "(select count(*) from findings f where f.batch_id=b.id and f.severity='高') high_count "
                "from batches b order by b.id desc").fetchall()
            batches = [batch_row_to_dict(r) for r in rows]
            jobs = [dict(r) for r in conn.execute("select * from jobs order by id desc limit 20").fetchall()]
            active = conn.execute("select * from jobs where status='running' order by id desc limit 1").fetchone()
        finally:
            conn.close()
        return {
            "config": config.public(cfg),
            "labels": prompts.LABELS,
            "batches": batches,
            "jobs": jobs,
            "active_job": dict(active) if active else None,
        }

    def _api_commit(self, name, filename, data, parsed):
        sha = hashlib.sha256(data).hexdigest()
        conn = store.connect()
        try:
            cur = conn.execute(
                "insert into batches(name, source, sha256, imported_at, msg_count, group_count) values(?,?,?,?,?,?)",
                (name, os.path.basename(filename), sha, store.now(), parsed["total"], len(parsed["groups"])))
            batch_id = cur.lastrowid
            conn.executemany(
                "insert into messages(batch_id, group_id, group_name, user_id, sender, phone, region, ts, content, seq, entities) "
                "values(?,?,?,?,?,?,?,?,?,?,?)",
                ((batch_id, r["group_id"], r["group_name"], r["user_id"], r["sender"], r.get("phone", ""), r.get("region", ""),
                  r["ts"], r["content"], i,
                  json.dumps(entities.extract(r["content"]), ensure_ascii=False))
                 for i, r in enumerate(parsed["rows"], 1)))
            conn.commit()
            store.log("导入入库：批次 #%d「%s」%d 条消息/%d 个群组（源文件 %s）",
                      batch_id, name, parsed["total"], len(parsed["groups"]), os.path.basename(filename))
            return batch_id
        finally:
            conn.close()

    def _api_batch_groups(self, batch_id, label="", user_id=""):
        label = (label or "").strip()
        user_id = (user_id or "").strip()
        conn = store.connect()
        try:
            b = conn.execute("select name from batches where id=?", (batch_id,)).fetchone()
            if not b:
                raise ValueError("批次不存在")
            fflt = " and f.label=?" if label else ""
            uflt = (" and exists (select 1 from messages u where u.batch_id=m.batch_id and u.group_id=m.group_id and u.user_id=?)"
                    if user_id else "")  # 先选成员时，只列该成员所在的群组
            rows = conn.execute(
                "select m.group_id, max(m.group_name) group_name, count(*) msgs, count(distinct m.user_id) speakers, "
                "min(m.ts) first_ts, max(m.ts) last_ts, "
                "(select count(*) from windows w where w.batch_id=m.batch_id and w.group_id=m.group_id) wins, "
                "(select count(*) from findings f where f.batch_id=m.batch_id and f.group_id=m.group_id" + fflt + ") findings, "
                "(select count(*) from findings f where f.batch_id=m.batch_id and f.group_id=m.group_id and f.severity='高'" + fflt + ") high, "
                "(select count(*) from user_reports g where g.batch_id=m.batch_id and g.group_id=m.group_id) reps "
                "from messages m where m.batch_id=?" + uflt + " group by m.group_id "
                "order by findings desc, high desc, msgs desc, m.group_id",
                ([label, label] if label else []) + [batch_id] + ([user_id] if user_id else [])).fetchall()
            groups = [{
                "group_id": r["group_id"], "group_name": r["group_name"], "msgs": r["msgs"], "speakers": r["speakers"],
                "first_ts": r["first_ts"], "last_ts": r["last_ts"], "wins": r["wins"],
                "findings": r["findings"], "high": r["high"], "reports": r["reps"],
            } for r in rows if not label or r["findings"] > 0]
            return {"batch_name": b["name"], "groups": groups}
        finally:
            conn.close()

    def _api_batch_delete(self, batch_id):
        conn = store.connect()
        try:
            b = conn.execute("select name from batches where id=?", (batch_id,)).fetchone()
            if not b:
                raise ValueError("批次不存在")
            running = conn.execute("select 1 from jobs where batch_id=? and status='running' limit 1",
                                   (batch_id,)).fetchone()
            if running:
                raise ValueError("该批次正在研判中，请等待任务结束后再删除")
            for t in ("findings", "windows", "messages", "user_reports", "jobs"):
                conn.execute("delete from %s where batch_id=?" % t, (batch_id,))
            conn.execute("delete from batches where id=?", (batch_id,))
            conn.commit()
            store.log("删除批次：#%d「%s」，连带消息/窗口/线索/人员研判/任务记录", batch_id, b["name"])
            return {"ok": True, "id": batch_id, "name": b["name"]}
        finally:
            conn.close()

    def _api_group_members(self, batch_id, group_id):
        group_id = (group_id or "").strip()
        conn = store.connect()
        try:
            b = conn.execute("select name from batches where id=?", (batch_id,)).fetchone()
            if not b:
                raise ValueError("批次不存在")
            if group_id:
                g = conn.execute("select max(group_name) n, count(*) c from messages where batch_id=? and group_id=?",
                                 (batch_id, group_id)).fetchone()
                if not g or not g["c"]:
                    raise ValueError("该群组在批次中不存在")
                gname = g["n"]
                rows = conn.execute(
                    "select m.user_id, max(m.sender) sender, max(m.phone) phone, max(m.region) region, count(*) msgs, min(m.ts) first_ts, max(m.ts) last_ts, "
                    "(select count(*) from windows w where w.batch_id=m.batch_id and w.group_id=m.group_id) wins, "
                    "(select count(*) from findings f where f.batch_id=m.batch_id and f.group_id=m.group_id and f.user_id=m.user_id) findings, "
                    "(select count(*) from findings f where f.batch_id=m.batch_id and f.group_id=m.group_id and f.user_id=m.user_id and f.severity='高') high, "
                    "(select count(*) from user_reports r where r.batch_id=m.batch_id and r.group_id=m.group_id and r.user_id=m.user_id) reps "
                    "from messages m where m.batch_id=? and m.group_id=? group by m.user_id "
                    "order by findings desc, high desc, msgs desc, m.user_id", (batch_id, group_id)).fetchall()
            else:
                # 未选群组：列出整个批次的成员（跨群合并到用户），供先选成员再按其所在群组联动过滤
                gname = ""
                rows = conn.execute(
                    "select m.user_id, max(m.sender) sender, max(m.phone) phone, max(m.region) region, count(*) msgs, min(m.ts) first_ts, max(m.ts) last_ts, "
                    "0 wins, "
                    "(select count(*) from findings f where f.batch_id=m.batch_id and f.user_id=m.user_id) findings, "
                    "(select count(*) from findings f where f.batch_id=m.batch_id and f.user_id=m.user_id and f.severity='高') high, "
                    "(select count(*) from user_reports r where r.batch_id=m.batch_id and r.user_id=m.user_id) reps "
                    "from messages m where m.batch_id=? group by m.user_id "
                    "order by findings desc, high desc, msgs desc, m.user_id", (batch_id,)).fetchall()
            members = [{
                "user_id": r["user_id"], "sender": r["sender"], "phone": r["phone"] or "", "region": r["region"] or "",
                "msgs": r["msgs"],
                "first_ts": r["first_ts"], "last_ts": r["last_ts"], "wins": r["wins"],
                "findings": r["findings"], "high": r["high"], "has_report": bool(r["reps"]),
            } for r in rows]
            return {"batch_name": b["name"], "group_id": group_id, "group_name": gname, "members": members}
        finally:
            conn.close()

    def _api_batch_windows(self, batch_id):
        """按群组列出窗口划分情况：群内容字数、窗口字符上限、最小所需窗口数 vs 实际窗口与各窗口概况。"""
        conn = store.connect()
        try:
            b = conn.execute("select id, name from batches where id=?", (batch_id,)).fetchone()
            if not b:
                raise ValueError("批次不存在")
            wc = max(1, int(config.load().get("window_chars") or 2048))
            rows = conn.execute(
                "select * from windows where batch_id=? order by group_id, idx", (batch_id,)).fetchall()
            msg_ts = {r["id"]: r["ts"] for r in conn.execute(
                "select id, ts from messages where batch_id=?", (batch_id,)).fetchall()}
            gstats = conn.execute(
                "select group_id, max(group_name) group_name, count(*) msgs, count(distinct user_id) speakers, "
                "cast(coalesce(sum(min(length(content)+40, 540)), 0) as integer) plan_chars "
                "from messages where batch_id=? group by group_id order by group_id", (batch_id,)).fetchall()
            by_gid = {}
            for w in rows:
                try:
                    ids = [int(x) for x in json.loads(w["msg_ids"] or "[]")]
                except Exception:
                    ids = []
                by_gid.setdefault(w["group_id"], []).append({
                    "id": w["id"], "idx": w["idx"], "total": w["total"],
                    "msg_count": w["msg_count"], "chars": w["chars"] or 0,
                    "start_ts": msg_ts.get(ids[0], "") if ids else "",
                    "end_ts": msg_ts.get(ids[-1], "") if ids else "",
                    "status": w["status"], "err": w["err"] or "", "model": w["model"] or "",
                    "text": w["text"] or "",
                })
            groups = []
            for g in gstats:
                plan = g["plan_chars"] or 0
                need = min(g["msgs"], max(1, -(-plan // wc))) if g["msgs"] else 0
                groups.append({
                    "group_id": g["group_id"], "group_name": g["group_name"] or g["group_id"],
                    "msgs": g["msgs"], "speakers": g["speakers"], "plan_chars": plan,
                    "need_windows": need, "windows": by_gid.get(g["group_id"], []),
                })
            return {"batch_id": batch_id, "batch_name": b["name"], "window_chars": wc,
                    "total_windows": len(rows), "groups": groups}
        finally:
            conn.close()

    @staticmethod
    def _scope_filters(qs, allow_name=False):
        """解析群组/用户筛选条件（均为精确匹配，不接受模糊或跨群合并）。"""
        where, args = [], []
        gid = (qs("group_id") or "").strip()
        if gid:
            where.append("group_id=?")
            args.append(gid)
        uid = (qs("user_id") or "").strip()
        if uid:
            where.append("user_id=?")
            args.append(uid)
        return where, args

    def _api_findings(self, qs):
        batch_id = int(qs("batch_id", "0") or 0)
        if not batch_id:
            raise ValueError("缺少 batch_id")
        scope, scope_args = self._scope_filters(qs)
        reg_scope, reg_args = list(scope), list(scope_args)  # 区域下拉来源只按群组/用户范围统计
        region = (qs("region") or "").strip()
        if region:
            scope.append("exists (select 1 from messages m where m.batch_id=findings.batch_id "
                         "and m.group_id=findings.group_id and m.user_id=findings.user_id and m.region=?)")
            scope_args.append(region)
        where = ["batch_id=?"] + scope
        args = [batch_id] + scope_args
        label = qs("label")
        if label:
            where.append("label=?")
            args.append(label)
        # 统计卡片跟随 批次/标签/群组/区域/成员 范围（含标签筛选）；不含卡片自身的 状态/严重程度/证据存疑 筛选，避免点击卡片后计数自塌缩
        stat_sql = " and ".join(where)
        stat_all = list(args)
        review = qs("review")
        if review == "none":
            where.append("review=''")
        elif review in ("confirmed", "false", "pending"):
            where.append("review=?")
            args.append(review)
        sev = qs("severity")
        if sev in ("高", "中", "低"):
            where.append("severity=?")
            args.append(sev)
        if qs("ev_issue") in ("1", "true"):
            where.append("evidence_ok=0")
        scope_sql = "batch_id=?" + ("".join(" and " + s for s in scope))
        scope_all = [batch_id] + scope_args
        conn = store.connect()
        try:
            rows = conn.execute(
                "select * from findings where " + " and ".join(where) +
                " order by case severity when '高' then 0 when '中' then 1 else 2 end, confidence desc, id",
                args).fetchall()
            items = [pipeline.finding_to_dict(r) for r in rows]
            umap = {(r["group_id"], r["user_id"]): (r["phone"] or "", r["region"] or "")
                    for r in conn.execute(
                        "select group_id, user_id, max(phone) phone, max(region) region from messages "
                        "where batch_id=? group by group_id, user_id", (batch_id,)).fetchall()}
            for it in items:
                it["phone"], it["region"] = umap.get((it["group_id"], it["user_id"]), ("", ""))
            merged = pipeline.group_findings_by_user(items)
            # 统计覆盖当前选定的 批次/标签/群组/区域/成员 范围，避免跨群跨用户混合
            stat = conn.execute(
                "select count(*) total, "
                "sum(case when severity='高' then 1 else 0 end) high, "
                "sum(case when review='' then 1 else 0 end) unreviewed, "
                "sum(case when review='confirmed' then 1 else 0 end) confirmed, "
                "sum(case when review='false' then 1 else 0 end) false_cnt, "
                "sum(case when evidence_ok=0 then 1 else 0 end) ev_issue "
                "from findings where " + stat_sql, stat_all).fetchone()
            stats = {k: (stat[k] or 0) for k in ("total", "high", "unreviewed", "confirmed", "false_cnt", "ev_issue")}
            lab = conn.execute("select label, count(*) c from findings where " + scope_sql + " group by label order by c desc",
                               scope_all).fetchall()
            labels_used = [{"label": r["label"], "count": r["c"]} for r in lab]
            regs = conn.execute(
                "select distinct region from messages where batch_id=? and region != ''" +
                ("".join(" and " + s for s in reg_scope)) + " order by region",
                [batch_id] + reg_args).fetchall()
            regions_used = [r["region"] for r in regs]
        finally:
            conn.close()
        return {"items": items, "merged": merged, "stats": stats, "labels_used": labels_used, "regions_used": regions_used}

    def _api_finding_context(self, fid):
        conn = store.connect()
        try:
            r = conn.execute("select * from findings where id=?", (fid,)).fetchone()
            if not r:
                raise ValueError("线索不存在")
            f = pipeline.finding_to_dict(r)
            w = conn.execute("select * from windows where id=?", (r["window_id"],)).fetchone()
            msgs = []
            if w:
                for m in pipeline.window_messages(conn, w):
                    try:
                        ents = json.loads(m["entities"] or "[]")
                    except Exception:
                        ents = []
                    msgs.append({"id": m["id"], "group_id": m["group_id"], "group_name": m["group_name"],
                                 "user_id": m["user_id"], "sender": m["sender"], "ts": m["ts"],
                                 "content": m["content"], "entities": ents})
            win = None
            if w:
                win = {"id": w["id"], "idx": w["idx"], "total": w["total"], "group_id": w["group_id"],
                       "group_name": w["group_name"], "user_id": w["user_id"], "sender": w["sender"]}
            u = conn.execute("select max(phone) phone, max(region) region from messages "
                             "where batch_id=? and group_id=? and user_id=?",
                             (r["batch_id"], r["group_id"], r["user_id"])).fetchone()
            return {"finding": f, "window": win, "messages": msgs,
                    "user": {"phone": u["phone"] or "", "region": u["region"] or ""}}
        finally:
            conn.close()

    def _api_messages(self, qs):
        batch_id = int(qs("batch_id", "0") or 0)
        if not batch_id:
            raise ValueError("缺少 batch_id")
        scope, scope_args = self._scope_filters(qs)
        where = ["batch_id=?"] + scope
        args = [batch_id] + scope_args
        text = qs("q").strip()
        if text:
            where.append("content like ? escape '\\'")
            args.append(_like(text))
        limit = max(1, min(300, int(qs("limit", "80") or 80)))
        offset = max(0, int(qs("offset", "0") or 0))
        conn = store.connect()
        try:
            total = conn.execute("select count(*) c from messages where " + " and ".join(where), args).fetchone()["c"]
            rows = conn.execute(
                "select id, group_id, group_name, user_id, sender, phone, region, ts, content, entities from messages where " + " and ".join(where) +
                " order by case when ts='' then 1 else 0 end, ts asc, id asc limit ? offset ?",
                args + [limit, offset]).fetchall()
            out = []
            for m in rows:
                try:
                    ents = json.loads(m["entities"] or "[]")
                except Exception:
                    ents = []
                out.append({"id": m["id"], "group_id": m["group_id"], "group_name": m["group_name"],
                            "user_id": m["user_id"], "sender": m["sender"], "phone": m["phone"] or "",
                            "region": m["region"] or "", "ts": m["ts"],
                            "content": m["content"], "entities": ents})
            return {"total": total, "items": out}
        finally:
            conn.close()

    def _api_entities(self, qs):
        batch_id = int(qs("batch_id", "0") or 0)
        if not batch_id:
            raise ValueError("缺少 batch_id")
        scope, scope_args = self._scope_filters(qs)
        sql = "select entities from messages where batch_id=?" + "".join(" and " + s for s in scope)
        args = [batch_id] + scope_args
        agg = {}
        conn = store.connect()
        try:
            for r in conn.execute(sql, args):  # 逐行流式聚合，不整表物化
                try:
                    ents = json.loads(r["entities"] or "[]")
                except Exception:
                    continue
                for label, val in ents:
                    agg.setdefault(label, {}).setdefault(val, 0)
                    agg[label][val] += 1
        finally:
            conn.close()
        out = []
        for label, vals in agg.items():
            top = sorted(vals.items(), key=lambda kv: -kv[1])[:60]
            out.append({"type": label, "total": len(vals), "items": [{"value": k, "count": v} for k, v in top]})
        order = {"手机号": 0, "银行卡号": 1, "身份证号": 2, "虚拟币地址": 3, "QQ号": 4, "微信号": 5, "链接": 6}
        out.sort(key=lambda x: order.get(x["type"], 99))
        return {"types": out}

    def _api_get_user_report(self, batch_id, group_id, user_id):
        if not batch_id or not group_id or not user_id:
            raise ValueError("缺少 batch_id / group_id / user_id")
        conn = store.connect()
        try:
            r = conn.execute(
                "select * from user_reports where batch_id=? and group_id=? and user_id=? order by id desc limit 1",
                (batch_id, group_id, user_id)).fetchone()
            if not r:
                return {"report": None}
            try:
                content = json.loads(r["content"])
            except Exception:
                content = {"overview": r["content"]}
            u = conn.execute("select max(phone) phone, max(region) region from messages "
                             "where batch_id=? and group_id=? and user_id=?",
                             (batch_id, group_id, user_id)).fetchone()
            return {"report": content, "model": r["model"], "created_at": r["created_at"],
                    "group_id": group_id, "group_name": r["group_name"], "user_id": user_id, "sender": r["sender"],
                    "phone": u["phone"] or "", "region": u["region"] or ""}
        finally:
            conn.close()


def _lan_ips():
    """列出本机可能被内网其他机器访问到的 IPv4 地址。"""
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127.") and ip not in ips:
            ips.insert(0, ip)
    except Exception:
        pass
    return ips


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    store.init()
    try:
        config.load()
    except ValueError as e:
        print("启动失败：%s" % e)
        sys.exit(2)
    try:
        srv = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        print("启动失败：无法监听 %s:%d（%s）。端口可能已被占用，请换一个 --port，或先关闭占用该端口的程序。" % (args.host, args.port, e))
        sys.exit(2)
    srv.daemon_threads = True
    print("聊天线索研判台已启动： http://%s:%d" % (args.host, args.port))
    if args.host in ("0.0.0.0", "::"):
        print("本机可访问： http://127.0.0.1:%d" % args.port)
        ips = _lan_ips()
        for ip in ips:
            print("内网其他机器访问： http://%s:%d" % (ip, args.port))
        if not ips:
            print("未能自动识别本机内网 IP（可能未连接局域网或网卡未分配地址）。请运行 ipconfig 查看 IPv4 地址，其他机器访问 http://<该地址>:%d" % args.port)
        print("提示：如其他机器打不开，请在 Windows 防火墙为本程序（或 TCP %d 端口）放行入站，且只对需要的网段开放。" % args.port)
    else:
        print("当前仅本机可访问；如需内网其他机器访问，请加参数 --host 0.0.0.0（或双击 start-intranet.bat）。")
    print("演示模式：%s（在页面“设置”里切换，或修改 config.json）" % ("开启" if config.load().get("mock") else "关闭"))
    print("数据文件：%s" % config.DB_PATH)
    print("日志文件：%s" % store.LOG_PATH)
    print("按 Ctrl+C 停止服务。")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
