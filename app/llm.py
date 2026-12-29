# -*- coding: utf-8 -*-
"""大模型客户端（仅用标准库，方便内网部署）。

支持两种常见接口协议，均按 provider 配置里的 api_style 选择：
- openai    ：/chat/completions（OpenAI 兼容，混元、通义千问、DeepSeek、GLM、vLLM、Ollama、One-API 等内网网关）
- anthropic ：/messages（Anthropic Messages 协议，Claude 及兼容网关）
新增一个模型只需在 config.json 的 providers 里加一项，不需要改代码。
"""
import json
import socket
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    pass


class LLMEmptyContent(LLMError):
    """200 正常返回但正文为空，网关偶发，可重试的瞬态。"""
    pass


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
    if style == "anthropic":
        blocks = data.get("content") if isinstance(data, dict) else None
        if isinstance(blocks, list):
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            if not text.strip():
                raise LLMEmptyContent("模型返回空内容")
            return text
        raise LLMError("响应缺少 content 字段：%s" % raw[:200])
    choices = data.get("choices") if isinstance(data, dict) else None
    if choices:
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        if isinstance(content, (dict, list)):
            # 少数网关会直接返回 JSON 对象而不是字符串
            return json.dumps(content, ensure_ascii=False)
        if not content:
            raise LLMEmptyContent("模型返回空内容")
        return content
    raise LLMError("响应缺少 choices 字段：%s" % raw[:200])


def chat(messages, cfg, provider=None, temperature=None, max_tokens=None):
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
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            return _parse_response(raw, style)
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
            last_err = str(e)
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
        except LLMError as e:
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
    raise LLMError(last_err or "模型调用失败")


def ping(cfg, provider=None):
    """连通性测试。"""
    prov_name = provider or cfg.get("active") or "hy"
    t0 = time.time()
    # 不压小 max_tokens：推理型模型的 reasoning_content 与正文共享生成预算，预算过小会把可用模型误判成空回复
    text = chat([{"role": "user", "content": "回复两个字：正常"}], cfg, prov_name, temperature=0)
    return {"ok": True, "provider": prov_name, "ms": int((time.time() - t0) * 1000), "reply": text.strip()[:40]}
