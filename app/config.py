# -*- coding: utf-8 -*-
"""全局配置：读写项目根目录下的 config.json。

模型接入不写死厂商：providers 是一个可自由增删的字典，
默认内置混元（hy）与通义千问（qwen），随时可以追加任意 OpenAI / Anthropic 兼容的模型接口。
"""
import copy
import json
import os
import re
import threading
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "lead.db")
WEB_DIR = os.path.join(ROOT, "web")

PROVIDER_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,23}$")
API_STYLES = ("openai", "anthropic")

DEFAULTS = {
    # mock=true 时不调用真实模型，用关键词规则生成演示结果，便于先跑通流程
    "mock": True,
    "active": "hy",
    "concurrency": 4,
    "window_chars": 2048,
    "temperature": 0,
    "max_tokens": 3000,
    "timeout": 120,
    "providers": {
        "hy": {
            "label": "腾讯混元",
            "base_url": "http://127.0.0.1:8000/v1",
            "api_key": "",
            "model": "hunyuan-turbos-latest",
            "api_style": "openai",
        },
        "qwen": {
            "label": "通义千问",
            "base_url": "http://127.0.0.1:8001/v1",
            "api_key": "",
            "model": "qwen-plus",
            "api_style": "openai",
        },
    },
}

_lock = threading.Lock()
_cache = None


def _merge(base, over):
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v


def _origin(url):
    """归一化接口地址的来源（协议+主机+端口），用于判断旧密钥是否可以沿用。"""
    try:
        p = urlparse((url or "").strip())
        scheme = (p.scheme or "").lower()
        host = (p.hostname or "").lower()
        port = p.port
    except Exception:
        return ("", "", None)
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


def norm_provider(key, incoming, old):
    """把单个模型配置规范化。

    api_key 传空表示不修改；但仅当接口地址与旧值同源（协议+主机+端口一致）时才沿用旧密钥。
    更换到不同来源的地址后旧密钥即失效，避免已保存的密钥被原样发往新地址。
    """
    key = str(key).strip().lower()
    if not PROVIDER_KEY_RE.match(key):
        raise ValueError("模型标识不合法：%s（需以小写字母开头，仅含小写字母、数字、-、_，长度 2-24）" % key)
    if not isinstance(incoming, dict):
        raise ValueError("模型配置格式不正确：%s" % key)
    old = old or {}

    def pick(name, default=""):
        v = incoming.get(name)
        if v is None:
            v = old.get(name, default)
        return str(v).strip()

    style = (pick("api_style", "openai") or "openai").lower()
    if style not in API_STYLES:
        raise ValueError("不支持的接口协议：%s（可选 %s）" % (style, " / ".join(API_STYLES)))
    label = pick("label")[:30] or key
    api_key = str(incoming.get("api_key") or "").strip()
    if not api_key and old.get("api_key") and _origin(pick("base_url")) == _origin(old.get("base_url")):
        api_key = str(old.get("api_key") or "")
    return {
        "label": label,
        "base_url": pick("base_url")[:300],
        "model": pick("model")[:120],
        "api_style": style,
        "api_key": api_key,
    }


def _norm_providers(raw):
    out = {}
    for k, v in (raw or {}).items():
        out[k] = norm_provider(k, v, None)
    return out


def load(force=False):
    global _cache
    with _lock:
        if _cache is not None and not force:
            return copy.deepcopy(_cache)
        cfg = copy.deepcopy(DEFAULTS)
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    _merge(cfg, json.load(f))
                cfg.pop("gap_minutes", None)  # 旧版字段：已取消沉默切分间隔
            except Exception as e:
                # 不静默回默认值：报清楚错误，避免下次保存把损坏文件里尚可修复的配置（含 API Key）覆盖掉
                raise ValueError("config.json 无法读取或解析（%s）。请修复该文件，或先备份改名后删除再重试" % e)
        # 旧配置文件里的模型项可能缺少 api_style 等字段，读入时补齐
        provs = {}
        for k, v in (cfg.get("providers") or {}).items():
            try:
                provs[k] = norm_provider(k, v or {}, v if isinstance(v, dict) else None)
            except ValueError:
                continue
        cfg["providers"] = provs or _norm_providers(DEFAULTS["providers"])
        if cfg.get("active") not in cfg["providers"]:
            cfg["active"] = next(iter(cfg["providers"]))
        _cache = cfg
        return copy.deepcopy(cfg)


def save(partial):
    global _cache
    # 强制重读磁盘：文件损坏时拒绝保存，不覆盖现场
    cur = load(force=True)
    partial = dict(partial or {})
    incoming_providers = partial.pop("providers", None)
    merged = copy.deepcopy(DEFAULTS)
    _merge(merged, cur)
    _merge(merged, partial)

    if incoming_providers is not None:
        if not isinstance(incoming_providers, dict):
            raise ValueError("providers 必须是对象")
        old = cur.get("providers") or {}
        new = {}
        for k, v in incoming_providers.items():
            new[k] = norm_provider(k, v, old.get(str(k).strip().lower()))
        if not new:
            raise ValueError("至少需要保留一个模型配置")
        merged["providers"] = new
    else:
        merged["providers"] = _norm_providers(cur.get("providers") or DEFAULTS["providers"])

    if merged.get("active") not in merged["providers"]:
        merged["active"] = next(iter(merged["providers"]))

    # 限制数值范围，避免前端传入非法值
    merged["mock"] = bool(merged.get("mock"))
    merged["concurrency"] = max(1, min(16, int(merged.get("concurrency") or 4)))
    merged["window_chars"] = max(600, min(12000, int(merged.get("window_chars") or 2048)))
    merged.pop("gap_minutes", None)  # 旧版字段：已取消沉默切分间隔，不再写入配置
    merged["max_tokens"] = max(256, min(8192, int(merged.get("max_tokens") or 3000)))
    merged["timeout"] = max(10, min(600, int(merged.get("timeout") or 120)))
    merged["temperature"] = max(0.0, min(1.0, float(merged.get("temperature") or 0)))

    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    with _lock:
        _cache = merged
    return copy.deepcopy(merged)


def public(cfg):
    """返回给前端看的配置：api_key 只返回是否已设置，不返回任何密钥片段。"""
    out = copy.deepcopy(cfg)
    for p in (out.get("providers") or {}).values():
        p["api_key_set"] = bool(p.pop("api_key", "") or "")
    return out
