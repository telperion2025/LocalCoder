# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""llama-server lifecycle management: start, health-wait, stop.

Doctrine applies to the server too: every failure is named in the log,
nothing raises, every wait is bounded. The harness only ever kills
processes it started itself (tracked by the ServerHandle); a server
someone else started is detected, named, and left alone.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.request

# v0.4.16: health probes NEVER go through an env proxy. The 2026-12-03
# CI run (macos-26 arm64) died exactly here: the runner sets http_proxy
# and its env lacks a no_proxy exception for 127.0.0.1, so every probe
# was routed into a dead proxy ("Connection refused") for the whole
# start window while the server was healthy the entire time. A user
# with corporate proxy env vars would hit the same wall. Localhost
# probes always connect directly.
_NO_PROXY = urllib.request.build_opener(
    urllib.request.ProxyHandler({}))

HEALTH_TIMEOUT_S = 2          # per-probe bound
OUT_TAIL_BYTES = 200_000      # server stderr kept (tail) for naming


class ServerHandle:
    """One llama-server process started by this harness."""

    def __init__(self, proc, port, external=False):
        self.proc = proc          # None for an externally-started server
        self.port = port
        self.external = external

    def alive(self):
        if self.external:
            ok, _ = _probe(self.port)
            return ok
        return self.proc is not None and self.proc.poll() is None


def _probe(port):
    """(healthy, message) for GET /v1/models on the port."""
    url = f"http://127.0.0.1:{port}/v1/models"
    try:
        with _NO_PROXY.open(url, timeout=HEALTH_TIMEOUT_S) as r:
            body = json.loads(r.read().decode("utf-8", errors="replace"))
        ids = [i.get("id") for i in body.get("data", [])
               if isinstance(i, dict) and i.get("id")]
        return True, f"healthy: {ids}"
    except Exception as exc:
        return False, str(exc)


def _drain_tail(pipe, box):
    """Keep the tail of the server's output so a startup death can be
    named with its actual last words (bounded, like the channels)."""
    try:
        raw = getattr(pipe, "buffer", pipe)
        while True:
            piece = raw.read1(65536)
            if not piece:
                break
            text = (piece.decode("utf-8", errors="replace")
                    if isinstance(piece, bytes) else piece)
            box["buf"] = (box.get("buf", "") + text)[-OUT_TAIL_BYTES:]
    except Exception:
        pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def start_server(cfg, log_fn):
    """Start llama-server per cfg and wait for health. Returns a
    ServerHandle, or None (named in the log) on failure. Never raises.

    cfg keys: server_binary, server_model_path, server_port,
    server_cpu_only, server_start_timeout_s, server_ctx (optional).
    """
    log = log_fn or (lambda m: None)

    binary = cfg.get("server_binary", "llama-server")
    resolved = shutil.which(binary) if not os.path.isabs(binary) else binary
    if not resolved or (os.path.isabs(binary) and not os.path.exists(binary)):
        log(f"SERVER NOT STARTED: '{binary}' not found — install "
            "llama.cpp or set server_binary to the llama-server path.")
        return None
    if resolved and not os.path.exists(resolved):
        log(f"SERVER NOT STARTED: '{resolved}' does not exist.")
        return None

    model = (cfg.get("server_model_path") or "").strip()
    if not model:
        log("SERVER NOT STARTED: no model file set — pick the .gguf in "
            "the Server row.")
        return None
    if not os.path.exists(model):
        log(f"SERVER NOT STARTED: model file {model!r} does not exist.")
        return None

    try:
        port = int(cfg.get("server_port", 8080))
    except (TypeError, ValueError):
        log(f"SERVER NOT STARTED: port {cfg.get('server_port')!r} is "
            "not a number.")
        return None
    if not 1 <= port <= 65535:
        log(f"SERVER NOT STARTED: port {port} out of range.")
        return None

    # If a server already answers on the port, use it and say so —
    # never start a second one on top of it, and never kill it.
    ok, msg = _probe(port)
    if ok:
        log(f"a server is already answering on port {port} ({msg}) — "
            "using it; LocalCoder will not manage or stop it. Press "
            "Check server to sync the model name.")
        return ServerHandle(None, port, external=True)

    cmd = [resolved, "-m", model,
           "--host", "127.0.0.1", "--port", str(port)]
    if cfg.get("server_ctx"):
        try:
            cmd += ["--ctx-size", str(int(cfg["server_ctx"]))]
        except (TypeError, ValueError):
            # v0.6.2 (no-silent-failures): a junk ctx from a
            # hand-edited config used to be silently skipped — the
            # server started without the requested context size and
            # nobody was told. Name it and start anyway (the operator
            # sees the remedy; same doctrine as the GUI's named
            # junk-setting warnings, v0.4.25).
            log(f"WARNING: server_ctx {cfg.get('server_ctx')!r} is "
                "not a number — starting WITHOUT --ctx-size; the "
                "server uses its own default context size.")
    if cfg.get("server_cpu_only", True):
        # explicit CPU-only: zero GPU layers, no matter what
        # llama.cpp would auto-detect (the user's requirement: the
        # option must exist and default to on)
        cmd += ["--n-gpu-layers", "0"]
    log("starting: " + " ".join(cmd))

    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        log(f"SERVER NOT STARTED: cannot run {resolved!r}: {exc}")
        return None

    box = {"buf": ""}
    for pipe in (proc.stdout, proc.stderr):
        threading.Thread(target=_drain_tail, args=(pipe, box),
                         daemon=True).start()

    try:
        timeout = max(3, int(cfg.get("server_start_timeout_s", 180)))
    except (TypeError, ValueError):
        timeout = 180
    t0 = time.time()
    first_err = None  # v0.4.16: a blind "not healthy" hides the cause
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            tail = box.get("buf", "").strip()[-1500:]
            log(f"SERVER DIED DURING STARTUP (exit {proc.returncode}). "
                f"Last output:\n{tail or '(none)'}")
            return None
        ok, _msg = _probe(port)
        if ok:
            log(f"server healthy on port {port} after "
                f"{time.time() - t0:.0f}s"
                + (" (CPU-only)" if cfg.get("server_cpu_only", True)
                   else ""))
            return ServerHandle(proc, port)
        if first_err is None:
            first_err = _msg
        time.sleep(1)
    # bounded wait exceeded: kill what we started, name it
    stop_server(ServerHandle(proc, port), log_fn=log)
    # v0.4.17: urllib said refused while the port was provably held
    # (macos-26 arm64 CI) — a raw TCP connect distinguishes a urllib
    # problem from a kernel-level one. Never silent; always named.
    try:
        with socket.create_connection(("127.0.0.1", port), 1):
            raw = "raw TCP connect OK"
    except OSError as exc:
        raw = f"raw TCP connect: {exc}"
    log(f"SERVER NOT STARTED: not healthy after {timeout}s — killed. "
        f"First probe error: {first_err or '(probe never ran)'}. "
        f"Raw probe: {raw}. "
        f"Last output:\n{box.get('buf', '').strip()[-1500:] or '(none)'}")
    return None


def _post_stop_probe(handle, log):
    """v0.4.10: after stopping OUR server, verify the port actually
    went quiet. If something still answers there, name it — a stop
    must never imply silence while another server (an orphan, or one
    started by hand in a terminal) is listening on the same port.
    That gap hid a live server during the 2026-12-06 live session."""
    ok, _msg = _probe(handle.port)
    if ok:
        log(f"NOTE: port {handle.port} is still answering after our "
            "server stopped — another server we did not start is "
            "listening there (an orphaned llama-server? stop it "
            "manually, e.g. 'pkill -f llama-server').")


def stop_server(handle, log_fn=None, timeout_s=10):
    """Stop a server WE started. External servers are refused loudly.
    Returns True if the process is gone (or was never ours)."""
    log = log_fn or (lambda m: None)
    if handle is None:
        return True
    if handle.external:
        log(f"server on port {handle.port} was not started by "
            "LocalCoder — leaving it alone.")
        return False
    proc = handle.proc
    if proc is None or proc.poll() is not None:
        # v0.4.10: our process is already gone, but if the port still
        # answers, a foreign/orphaned server owns it — say so
        _post_stop_probe(handle, log)
        return True
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=timeout_s)
        log(f"server on port {handle.port} stopped "
            f"(exit {proc.returncode}).")
        _post_stop_probe(handle, log)
        return True
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log(f"server on port {handle.port} refused to die even "
                "after SIGKILL — check it manually.")
            return False
        log(f"server on port {handle.port} killed after refusing "
            f"SIGTERM within {timeout_s}s.")
        _post_stop_probe(handle, log)
        return True
