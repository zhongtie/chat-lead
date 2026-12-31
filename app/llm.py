# -*- coding: utf-8 -*-
"""大模型客户端（仅用标准库，方便内网部署）。

支持两种常见接口协议，均按 provider 配置里的 api_style 选择：
- openai    ：/chat/completions（OpenAI 兼容，混元、通义千问、DeepSeek、GLM、vLLM、Ollama、One-API 等内网网关）
- anthropic ：/messages（Anthropic Messages 协议，Claude 及兼容网关）
新增一个模型只需在 config.json 的 providers 里加一项，不需要改代码。
"""
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager


class LLMError(Exception):
    pass


# 全局并发模型请求上限：同一时刻所有模型请求（窗口研判、人员研判、连接测试）共享 cfg["concurrency"] 个槽位。
_conc_cond = threading.Condition()
_conc_active = 0


@contextmanager
def _concurrency_slot(cfg):
    global _conc_active
    limit = max(1, min(16, int(cfg.get("concurrency") or 4)))
    with _conc_cond:
        while _conc_active >= limit:
            _conc_cond.wait()
        _conc_active += 1
    try:
        yield
    finally:
        with _conc_cond:
            _conc_active -= 1
            _conc_cond.notify_all()


class LLMEmptyContent(LLMError):
    """200 正常返回但正文为空，网关偶发，可重试的瞬态。"""
    def __init__(self, message, trace=None):
        super().__init__(message)
        self.trace = trace or {}


class LLMTruncated(LLMError):
    """模型输出达到 max_tokens 上限被截断（finish_reason=length / stop_reason=max_tokens）。"""
    def __init__(self, message, trace=None):
        super().__init__(message)
        self.trace = trace or {}


def _build_trace(usage, text, reasoning=""):
    """整理一次模型调用的可观测信息：token 用量 + 输出正文 + 推理内容（如有）。"""
    info = dict(usage)
    info["content"] = text or ""
    if isinstance(reasoning, str) and reasoning.strip():
        info["reasoning"] = reasoning
    return info


def _extract_usage(usage):
    """统一提取输入/输出 token（兼容 OpenAI 的 prompt/completion_tokens 与 Anthropic 的 input/output_tokens）。"""
    if not isinstance(usage, dict):
        return {}
    out = {}
    inp = usage.get("prompt_tokens", usage.get("input_tokens"))
    if isinstance(inp, (int, float)) and not isinstance(inp, bool):
        out["input_tokens"] = int(inp)
    out_tok = usage.get("completion_tokens", usage.get("output_tokens"))
    if isinstance(out_tok, (int, float)) and not isinstance(out_tok, bool):
        out["output_tokens"] = int(out_tok)
    return out


def _base(base_url):
    return (base_url or "").strip().rstrip("/")


def _endpoint(base_url, style):
    base = _base(base_url)
    if not base:
        return ""
    if style == "anthropic":
        if base.endswith("/messages"):
            return base
        if base.endswith("/v1"):
            return base + "/messages"
        return base + "/v1/messages"
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _build_request(messages, prov, cfg, temperature, max_tokens):
    """按协议构造请求头与请求体。"""
    style = (prov.get("api_style") or "openai").lower()
    model = (prov.get("model") or "").strip()
    temp = cfg.get("temperature", 0) if temperature is None else temperature
    mt = int(max_tokens or cfg.get("max_tokens") or 3000)
    key = (prov.get("api_key") or "").strip()

    if style == "anthropic":
        system_parts = [m.get("content", "") for m in messages if m.get("role") == "system"]
        convo = [{"role": m.get("role"), "content": m.get("content", "")} for m in messages if m.get("role") != "system"]
        payload = {"model": model, "max_tokens": mt, "messages": convo, "temperature": temp}
        if system_parts:
            payload["system"] = "\n\n".join(str(x) for x in system_parts)
        headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
        if key:
            headers["x-api-key"] = key
    else:
        payload = {"model": model, "messages": messages, "temperature": temp, "max_tokens": mt, "stream": False}
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key
    return payload, headers


def _parse_response(raw, style):
    data = json.loads(raw)
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        if isinstance(err, dict):
            err = err.get("message") or err.get("msg") or err
        raise LLMError("接口返回错误：%s" % str(err)[:300])
    usage = _extract_usage(data.get("usage") if isinstance(data, dict) else None)
    if style == "anthropic":
        blocks = data.get("content") if isinstance(data, dict) else None
        if isinstance(blocks, list):
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            reasoning = "".join(b.get("thinking", "") for b in blocks if isinstance(b, dict) and b.get("type") == "thinking")
            trace = _build_trace(usage, text, reasoning)
            if str(data.get("stop_reason") or "").lower() == "max_tokens":
                raise LLMTruncated(
                    "模型输出达到 max_tokens 上限被截断（stop_reason=max_tokens），请减小单群聊窗口字符数或调大 max_tokens", trace)
            if not text.strip():
                raise LLMEmptyContent("模型返回空内容", trace)
            return text, trace
        raise LLMError("响应缺少 content 字段：%s" % raw[:200])
    choices = data.get("choices") if isinstance(data, dict) else None
    if choices:
        ch = choices[0] or {}
        msg = ch.get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        if isinstance(content, (dict, list)):
            # 少数网关会直接返回 JSON 对象而不是字符串
            content = json.dumps(content, ensure_ascii=False)
        text = content or ""
        trace = _build_trace(usage, text, msg.get("reasoning_content") or msg.get("reasoning") or "")
        if str(ch.get("finish_reason") or "").lower() == "length":
            raise LLMTruncated(
                "模型输出达到 max_tokens 上限被截断（finish_reason=length），请减小单群聊窗口字符数或调大 max_tokens", trace)
        if not text:
            raise LLMEmptyContent("模型返回空内容", trace)
        return text, trace
    raise LLMError("响应缺少 choices 字段：%s" % raw[:200])


def chat(messages, cfg, provider=None, temperature=None, max_tokens=None, trace=None):
    prov_name = provider or cfg.get("active") or "hy"
    prov = (cfg.get("providers") or {}).get(prov_name)
    if not prov:
        raise LLMError("未找到模型配置：%s" % prov_name)
    style = (prov.get("api_style") or "openai").lower()
    url = _endpoint(prov.get("base_url"), style)
    if not url:
        raise LLMError("模型 %s 未填写 base_url" % prov_name)
    model = (prov.get("model") or "").strip()
    if not model:
        raise LLMError("模型 %s 未填写 model 名称" % prov_name)

    payload, headers = _build_request(messages, prov, cfg, temperature, max_tokens)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    timeout = int(cfg.get("timeout") or 120)

    last_err = ""
    for attempt in range(3):
        raw = ""
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with _concurrency_slot(cfg):
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
            if trace is not None:
                trace.clear()
            text, info = _parse_response(raw, style)
            if trace is not None:
                trace.update(info)
            return text
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            last_err = "HTTP %s %s" % (e.code, detail)
            if e.code in (401, 403, 404):
                break  # 鉴权/路径错误，重试无意义
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            break
        except LLMEmptyContent as e:
            if trace is not None:
                trace.clear()
                trace.update(e.trace)
            last_err = str(e)
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
        except LLMError as e:
            if isinstance(e, LLMTruncated) and trace is not None:
                trace.clear()
                trace.update(e.trace)
            last_err = str(e)
            break
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
            last_err = "连接失败：%s" % e
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
        except (ValueError, KeyError, IndexError, TypeError) as e:
            last_err = "响应解析失败：%s | %s" % (e, raw[:200])
            break
    raise LLMError("%s（模型 %s：%s）" % (last_err or "模型调用失败", prov_name, url))


def ping(cfg, provider=None):
    """连通性测试。"""
    prov_name = provider or cfg.get("active") or "hy"
    t0 = time.time()
    # 不压小 max_tokens：推理型模型的 reasoning_content 与正文共享生成预算，预算过小会把可用模型误判成空回复
    text = chat([{"role": "user", "content": "回复两个字：正常"}], cfg, prov_name, temperature=0)
    return {"ok": True, "provider": prov_name, "ms": int((time.time() - t0) * 1000), "reply": text.strip()[:40]}
