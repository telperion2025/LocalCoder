"""HTTP transport to the llama-server / OpenAI-compatible endpoint."""
import json
import urllib.request

def http_json(method, url, payload, api_key, timeout_s):
    req = urllib.request.Request(url, method=method)
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    with urllib.request.urlopen(req, data=data, timeout=timeout_s) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    return json.loads(body) if body else {}


def check_identity(cfg, timeout_s=10):
    """v3.4 identity guard: the configured model must be resident."""
    url = cfg["endpoint"].rstrip("/") + "/models"
    try:
        resp = http_json("GET", url, None, cfg.get("api_key", ""), timeout_s)
    except Exception as exc:
        return False, f"cannot reach model server at {cfg['endpoint']}: {exc}"
    names = []
    for item in resp.get("data", []):
        if isinstance(item, dict) and item.get("id"):
            names.append(item["id"])
    want = cfg["model"]
    if want in names:
        return True, f"identity guard OK: server lists '{want}'"
    return False, (f"identity guard REFUSED: configured model '{want}' is not "
                   f"one of the resident models {names}. "
                   "Load the right model or fix the Model field.")


def chat(cfg, messages, timeout_s, tools=None):
    url = cfg["endpoint"].rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": float(cfg["temperature"]),
        "max_tokens": int(cfg["max_tokens"]),
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    resp = http_json("POST", url, payload, cfg.get("api_key", ""),
                     timeout_s)
    msg = resp["choices"][0]["message"]
    usage = resp.get("usage") or {}  # malformed/absent usage must not
    # crash callers with AttributeError (2026-12-03 review, cycle 4)
    content = msg.get("content")
    if not isinstance(content, str):
        # a server that returns content as a dict/list (or null) must
        # not leak a non-string into the runner, where .strip() would
        # raise a HARNESS ERROR (2026-12-04 review, cycle 8)
        content = ""
    return content, usage, msg.get("tool_calls") or []

