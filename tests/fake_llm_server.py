# -*- coding: utf-8 -*-
"""模拟内网大模型接口（同时支持 OpenAI /chat/completions 与 Anthropic /messages），
用于验证真实调用链路（协议适配、提示词、JSON 抽取、证据校验、落库）。"""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LINE = re.compile(r"^\[#(\d+)\] \S+ (.+?): (.+)$")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n).decode("utf-8"))
        user = ""
        for m in reversed(req.get("messages", [])):
            if m.get("role") == "user":
                c = m.get("content", "")
                user = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
                break
        is_anthropic = self.path.rstrip("/").endswith("/messages")
        if "【该用户在本群被发现的线索】" in user:
            content = json.dumps({
                "overview": "测试用人员研判：该用户在本群存在刷单返利类话术。",
                "risk_level": "高", "role_guess": "引流", "behavior": "发布任务并引导垫付",
                "evidence_strength": "中", "timeline": [],
                "next_steps": ["核实该用户身份"], "limitations": "测试数据"}, ensure_ascii=False)
        else:
            first = None
            for ln in user.splitlines():
                m = LINE.match(ln.strip())
                if m:
                    first = m
                    break
            if first:
                mid = int(first.group(1))
                quote = first.group(3).strip()[:14]
                payload = {"has_risk": True, "summary": "测试线索", "findings": [
                    {"label": "电信网络诈骗", "sub_label": "刷单返利", "severity": "高", "confidence": 0.86,
                     "summary": "疑似刷单返利诈骗", "reason": "出现垫付返利话术",
                     "elements": {"subject": "该用户", "conduct": "发布任务", "object": "群成员", "modus": "垫付返利"},
                     "evidence": [{"msg_id": mid, "quote": quote},
                                  {"msg_id": mid, "quote": "这句话在原文中根本不存在"}],
                     "legal_refs": ["刑法第266条"], "next_steps": ["核实身份"], "roles": [{"name": "该用户", "role": "组织者"}]}
                ]}
                content = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
            else:
                content = json.dumps({"has_risk": False, "summary": "无", "findings": []}, ensure_ascii=False)
        if is_anthropic:
            resp = {"id": "fake", "type": "message", "role": "assistant", "model": req.get("model"),
                    "content": [{"type": "text", "text": content}], "stop_reason": "end_turn"}
        else:
            resp = {"id": "fake", "object": "chat.completion", "model": req.get("model"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}}
        body = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
