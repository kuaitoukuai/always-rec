# -*- coding: utf-8 -*-
"""LLM 调用（OpenAI 兼容接口）。

配置从 config.json 的 "llm" 段读取。推荐写法是 `backends` 数组，
按顺序尝试，前面挂了自动落到下一个（阿里欠费时就是这样救回来的）：

    "llm": {
      "enabled": true,
      "backends": [
        {"name": "groq-qwen", "base_url": "https://api.groq.com/openai/v1",
         "model": "qwen/qwen3.8-27b", "api_key": "gsk_...",
         "proxy": "http://127.0.0.1:7897", "max_tokens": 1200},
        {"name": "groq-oss",  "base_url": "https://api.groq.com/openai/v1",
         "model": "openai/gpt-oss-120b", "api_key": "gsk_...",
         "proxy": "http://127.0.0.1:7897"}
      ]
    }

也兼容老的扁平写法（base_url / model / api_key_env），此时只有一路。

`models` 可按任务指定模型（没配就用各后端自己的 model）：

    "llm": {"models": {"hourly": "deepseek-flash", "daily": "deepseek-v4-pro"}}

`thinking` / `reasoning_effort` / `extra` 会原样并入请求体。DeepSeek 的
`deepseek-flash`、`deepseek-v4-pro` 默认带思维链，`max_tokens` 是「推理+正文」
的总预算——实测 1200 时推理就吃光配额、正文直接空字符串，必须显式
`"thinking": {"type": "disabled"}` 或把 max_tokens 抬到 4000 以上。

历史坑：
  - 阿里百炼欠费 → HTTP 400 `{"type":"Arrearage"}`，qwen-plus 直接不可用
  - 本机环境变量 HTTP_PROXY 指向沙箱代理，会把境外接口挡成 403/超时，
    所以一律 `trust_env=False`，只在显式配了 proxy 时才走代理
  - 原实现遇到非 200 静默返回 None，页面只显示空白，看不出是欠费还是网络问题；
    现在把原因记到 `last_error()`，由 server.py 显示到「今日概要」卡片里
  - 返回 200 但 `content` 为空（推理吃光 token）也算失败，不能当成功写缓存
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import requests

DEFAULT_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL = "qwen-plus"
HERE = Path(__file__).resolve().parent

# 最近一次失败原因，供 UI 展示；成功时清空
_LAST_ERROR = ""


def load_config() -> dict:
    try:
        return json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def llm_cfg() -> dict:
    return load_config().get("llm", {}) or {}


def enabled() -> bool:
    return bool(llm_cfg().get("enabled", True))


def last_error() -> str:
    """最近一次调用失败的原因；成功返回空串。"""
    return _LAST_ERROR


def _env_key(name: str | None) -> str:
    if not name:
        return ""
    return os.environ.get(name, "")


def model_for(task: str) -> str | None:
    """按任务取模型名（hourly / daily）；没配返回 None 表示用后端默认。"""
    models = llm_cfg().get("models") or {}
    if not isinstance(models, dict):
        return None
    return str(models.get(task) or "") or None


def model_in_use(task: str = "daily") -> str:
    """实际会用的模型名：优先 models 映射，否则取第一路后端的 model。"""
    m = model_for(task)
    if m:
        return m
    backends = _backends(llm_cfg())
    return backends[0]["model"] if backends else ""


def _backends(cfg: dict) -> list[dict]:
    """展开成有序候选列表。优先 backends[]，否则回落到扁平字段。"""
    raw = cfg.get("backends") or []
    out: list[dict] = []
    for b in raw:
        if not isinstance(b, dict) or b.get("enabled") is False:
            continue
        out.append(
            {
                "name": str(b.get("name") or b.get("model") or "llm"),
                "base_url": str(b.get("base_url") or cfg.get("base_url") or DEFAULT_BASE),
                "model": str(b.get("model") or cfg.get("model") or DEFAULT_MODEL),
                "api_key": str(
                    b.get("api_key")
                    or _env_key(b.get("api_key_env"))
                    or _env_key("DASHSCOPE_API_KEY")
                    or load_config().get("asr", {}).get("api_key", "")
                ),
                "proxy": str(b.get("proxy") or cfg.get("proxy") or ""),
                "timeout": int(b.get("timeout") or cfg.get("timeout") or 120),
                "max_tokens": b.get("max_tokens") or cfg.get("max_tokens"),
                "thinking": b.get("thinking") or cfg.get("thinking"),
                "reasoning_effort": b.get("reasoning_effort") or cfg.get("reasoning_effort"),
                "extra": b.get("extra") or {},
            }
        )
    if out:
        return out

    # 扁平兼容：base_url / model / api_key_env / proxy
    key = _env_key(cfg.get("api_key_env")) or _env_key("DASHSCOPE_API_KEY")
    if not key:
        key = load_config().get("asr", {}).get("api_key", "")
    return [
        {
            "name": str(cfg.get("model") or DEFAULT_MODEL),
            "base_url": str(cfg.get("base_url") or DEFAULT_BASE),
            "model": str(cfg.get("model") or DEFAULT_MODEL),
            "api_key": key,
            "proxy": str(cfg.get("proxy") or ""),
            "timeout": int(cfg.get("timeout") or 120),
            "max_tokens": cfg.get("max_tokens"),
            "thinking": cfg.get("thinking"),
            "reasoning_effort": cfg.get("reasoning_effort"),
            "extra": {},
        }
    ]


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _call(be: dict, prompt: str, temperature: float) -> str | None:
    """单后端调用；失败返回 None 并把原因写进 _LAST_ERROR。"""
    global _LAST_ERROR

    if not be["api_key"]:
        _LAST_ERROR = f"{be['name']}：没有 api_key"
        return None

    payload: dict = {
        "model": be["model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
    }
    if be.get("max_tokens"):
        payload["max_tokens"] = int(be["max_tokens"])
    if be.get("thinking"):
        payload["thinking"] = be["thinking"]
    if be.get("reasoning_effort"):
        payload["reasoning_effort"] = be["reasoning_effort"]
    if isinstance(be.get("extra"), dict):
        payload.update({k: v for k, v in be["extra"].items() if k not in payload})

    proxies = {"http": be["proxy"], "https": be["proxy"]} if be["proxy"] else None
    s = requests.Session()
    s.trust_env = False       # 忽略环境里的 HTTP_PROXY 沙箱代理
    try:
        r = s.post(
            _endpoint(be["base_url"]),
            headers={
                "Authorization": f"Bearer {be['api_key']}",
                "Content-Type": "application/json",
            },
            json=payload,
            proxies=proxies,
            timeout=be["timeout"],
        )
    except Exception as e:                                  # 网络/代理/DNS
        _LAST_ERROR = f"{be['name']}：{type(e).__name__} {e}"[:200]
        return None

    if r.status_code != 200:
        detail = r.text[:300].replace("\n", " ")
        try:
            j = r.json()
            err = j.get("error") or {}
            code = err.get("code") or err.get("type") or ""
            msg = err.get("message") or j.get("message") or ""
            if code:
                detail = f"{code} {msg}".strip()
        except Exception:
            pass
        _LAST_ERROR = f"{be['name']}：HTTP {r.status_code} {detail}"[:240]
        return None

    try:
        j = r.json()
        choice = j["choices"][0]
        text = (choice["message"]["content"] or "").strip()
    except Exception as e:
        _LAST_ERROR = f"{be['name']}：返回解析失败 {type(e).__name__}"
        return None

    if not text:
        # 典型场景：推理模型把 max_tokens 全用在思维链上，正文是空的
        usage = (j.get("usage") or {}).get("completion_tokens_details") or {}
        reason = choice.get("finish_reason") or "?"
        why = f"finish={reason}"
        if usage.get("reasoning_tokens"):
            why += f"，推理已用 {usage['reasoning_tokens']} tokens，请调大 max_tokens 或关闭思考"
        _LAST_ERROR = f"{be['name']}：返回空内容（{why}）"[:240]
        return None
    return text


def chat(
    prompt: str,
    model: str | None = None,
    temperature: float = 0.3,
    timeout: int | None = None,
) -> str | None:
    """按顺序尝试各后端，第一个成功的直接返回；全挂返回 None。

    失败原因可用 last_error() 取，给 UI 展示，避免「页面空白=不知道为啥」。
    """
    global _LAST_ERROR
    _LAST_ERROR = ""

    cfg = llm_cfg()
    if not cfg.get("enabled", True):
        _LAST_ERROR = "llm.enabled=false，已关闭"
        return None

    backends = _backends(cfg)
    if model:                       # 显式指定模型时只动第一路
        backends = [dict(backends[0], model=model)] + backends[1:]

    errors: list[str] = []
    for be in backends:
        if timeout:
            be = dict(be, timeout=timeout)
        text = _call(be, prompt, temperature)
        if text:
            _LAST_ERROR = ""
            return text
        errors.append(_LAST_ERROR)

    _LAST_ERROR = " | ".join(errors)[:400]
    return None


if __name__ == "__main__":
    # 自检：python llm.py
    import sys

    print(f"enabled：{enabled()}")
    for task in ("hourly", "daily"):
        print(f"  {task:6s} → {model_for(task) or '（用后端默认 model）'}")
    for be in _backends(llm_cfg()):
        p = be["proxy"] or "直连"
        think = (be.get("thinking") or {}).get("type") if isinstance(be.get("thinking"), dict) else ""
        print(f"  - {be['name']:14s} {be['model']:22s} {be['base_url']} （{p}）{(' thinking=' + think) if think else ''}")
    out = chat("用一句话说明你在正常工作，中文回答，不超过 20 字。")
    if out:
        print(f"✅ 可用：{out}")
    else:
        print(f"❌ 全部失败：{last_error()}")
        sys.exit(1)
