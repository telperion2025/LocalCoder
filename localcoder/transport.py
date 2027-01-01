# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""HTTP transport to the llama-server / OpenAI-compatible endpoint."""
import json
import urllib.parse
import urllib.request

# v0.4.16: loopback endpoints never go through an env proxy (the
# corporate-proxy user and the CI runner share this failure mode).
# Remote endpoints keep honoring the environment's proxies.
_NO_PROXY = urllib.request.build_opener(
    urllib.request.ProxyHandler({}))

def _is_loopback(url):
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")

def http_json(method, url, payload, api_key, timeout_s):
    req = urllib.request.Request(url, method=method)
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    if _is_loopback(url):
        open_cm = _NO_PROXY.open(req, data=data, timeout=timeout_s)
    else:
        open_cm = urllib.request.urlopen(req, data=data, timeout=timeout_s)
    with open_cm as resp:
        body = resp.read().decode("utf-8", errors="replace")
    return json.loads(body) if body else {}


def list_models(cfg, timeout_s=10):
    """v0.4.9: the model names resident on the endpoint.

    Returns (names, None) on success or (None, error) if the endpoint
    cannot be reached or answers garbage. Shared by the identity guard
    and the GUI's auto-set-model sync, so both see the same truth.
    """
    url = cfg["endpoint"].rstrip("/") + "/models"
    try:
        resp = http_json("GET", url, None, cfg.get("api_key", ""), timeout_s)
    except Exception as exc:
        return None, f"cannot reach model server at {cfg['endpoint']}: {exc}"
    names = []
    data = resp.get("data", []) if isinstance(resp, dict) else []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and item.get("id"):
                names.append(str(item["id"]))
    return names, None

def check_identity(cfg, timeout_s=10):
    """v3.4 identity guard: the configured model must be resident."""
    names, err = list_models(cfg, timeout_s)
    if err is not None:
        return False, err
    want = cfg["model"]
    if want in names:
        return True, f"identity guard OK: server lists '{want}'"
    return False, (f"identity guard REFUSED: configured model '{want}' is not "
                   f"one of the resident models {names}. "
                   "Start the right model or press Check server to "
                   "auto-set the model name.")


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
    # v0.4.22: a server that answers with an error payload (context
    # overflow, model overloaded, bad request) must have its message
    # NAMED, not turned into a bare KeyError: 'choices' the operator
    # cannot act on.
    choices = resp.get("choices")
    if not choices:
        err = resp.get("error")
        detail = (err.get("message") if isinstance(err, dict) else err)
        raise RuntimeError("model server returned no choices: "
                           + str(detail or resp)[:200])
    first = choices[0] if isinstance(choices[0], dict) else {}
    msg = first.get("message") or {}
    if not isinstance(msg, dict):
        msg = {}
    # Malformed/absent usage must not crash callers (2026-12-03 review,
    # cycle 4) — and neither must a usage that is a list/str, nor token
    # counts that arrive as strings: the runner compares them with int
    # thresholds (2026-12-05 review, cycle 1).
    usage = resp.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    for _k in ("prompt_tokens", "completion_tokens"):
        _v = usage.get(_k)
        if not isinstance(_v, int) or isinstance(_v, bool):
            try:
                usage[_k] = int(_v)
            except (TypeError, ValueError):
                usage[_k] = 0
    content = msg.get("content")
    if not isinstance(content, str):
        # a server that returns content as a dict/list (or null) must
        # not leak a non-string into the runner, where .strip() would
        # raise a HARNESS ERROR (2026-12-04 review, cycle 8)
        content = ""
    return content, usage, msg.get("tool_calls") or []

