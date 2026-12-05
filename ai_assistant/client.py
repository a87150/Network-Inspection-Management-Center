"""OpenAI 兼容的最小客户端。

只用两个端点：/embeddings 和 /chat/completions。
用 urllib 不引 openai 包：一个 POST 封装够了，多一个依赖换一行代码不值得。
"""
import json
import urllib.error
import urllib.request

from .config import ai_config


class AiNotConfigured(RuntimeError):
    """AI_BASE_URL 或 AI_API_KEY 没填。调用方据此返回友好提示，不 500。"""


class AiUpstreamError(RuntimeError):
    """上游返回了非 2xx，或响应体不合预期。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """把 30x 当成错误，不跟随。

    urllib 默认跟随重定向：服务地址填的是内网网关，只要它（或被中间人改的
    那一跳）回一个 302 到别处，带 Bearer 的请求就会原样打到新地址上。重定向
    不是模型服务的正常行为，见到就停。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AiUpstreamError(
            "AI 服务返回重定向（%s），已拒绝跟随：%s" % (code, newurl))


_OPENER = urllib.request.build_opener(_NoRedirect())


def _post(path, payload):
    cfg = ai_config()
    if not cfg["BASE_URL"] or not cfg["API_KEY"]:
        raise AiNotConfigured("AI 服务未配置")
    request = urllib.request.Request(
        cfg["BASE_URL"].rstrip("/") + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + cfg["API_KEY"],
        },
    )
    try:
        with _OPENER.open(request, timeout=cfg["TIMEOUT"]) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:200]
        raise AiUpstreamError("上游返回 %s：%s" % (error.code, detail)) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AiUpstreamError("连不上 AI 服务：%s" % error) from error
    try:
        return json.loads(body)
    except ValueError as error:
        raise AiUpstreamError("上游返回的不是 JSON") from error


def embed(texts):
    """把一段或多段文本转成向量，返回 [[float, ...], ...]。"""
    if not texts:
        return []
    data = _post("/embeddings", {
        "model": ai_config()["EMBED_MODEL"],
        "input": list(texts),
    })
    try:
        # 按 index 排序，上游不保证顺序。
        items = sorted(data["data"], key=lambda item: item.get("index", 0))
        return [item["embedding"] for item in items]
    except (KeyError, TypeError) as error:
        raise AiUpstreamError("embedding 响应结构不认识") from error


def chat(messages):
    """发一组消息，返回回答文本。"""
    config = ai_config()
    payload = {
        "model": config["CHAT_MODEL"],
        "messages": messages,
        "temperature": 0.2,
    }
    # 空串表示不传：不是每个 OpenAI 兼容端点都认这个参数，传错值直接 400。
    if config.get("REASONING_EFFORT"):
        payload["reasoning_effort"] = config["REASONING_EFFORT"]
    import time

    started = time.monotonic()
    data = _post("/chat/completions", payload)
    latency_ms = int((time.monotonic() - started) * 1000)
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as error:
        raise AiUpstreamError("chat 响应结构不认识") from error
    # usage 是可选字段：有的兼容端点不返回，页面按 0 处理。
    usage = data.get("usage") or {}
    return text, {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "latency_ms": latency_ms,
    }
