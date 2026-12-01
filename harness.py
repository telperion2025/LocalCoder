#!/usr/bin/env python3
"""
vibe-code-harness v0.1 — a tkinter coding harness for small local LLMs.

Target models: Ministral 3B, Qwen3 1.7B class, served by any OpenAI-compatible
local server (llama.cpp llama-server, Ollama's /v1, LM Studio, etc).

Round loop (fleet doctrine): the model generates one complete single-file
Python program per round; the harness verifies via three channels and feeds
truthful FAIL output back as PREVIOUS ERRORS; loop until clean or round cap.

Channels:
  A. Lint      — py_compile (structural sanity, no execution of user code)
  B. Self-test — `python3 <file> --self-test` under a hard watchdog timeout
  C. Crash-state naming — exit 1 with no PASS and no FAIL lines is reported
                 as "SELF-TEST CRASHED", never as PASS=0 | FAIL=0 (the FORTH
                 post-mortem lesson: silence is a distinct state).

Design laws carried over from the Zeus code-devstral harness:
  - Every execution channel has a deadline (v3.3 watchdog law).
  - Timeout feedback names the symptom class, never the location
    (no-diagnosis boundary).
  - Identity guard: refuse to run if GET /v1/models doesn't list the
    configured model (v3.4) — a run labeled ministral-3b must be impossible
    with devstral resident.
  - Feedback must be truthful and actual-vs-expected; a lying reporter is
    worse than no reporter.
  - Configurable round cap; run transcript saved under a run directory so
    the cheap arm's failures become fixtures.

Document import: txt / md / json / htm / html / csv / py files are read as
text; JSON is pretty-printed; HTML is stripped to text. PDF requires the
optional pypdf package. Imported documents are prepended to the brief as
reference material (bounded per-document char budget to protect the ctx).
"""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from html.parser import HTMLParser
from tkinter import filedialog, messagebox, scrolledtext, ttk

APP_NAME = "vibe-code-harness"
APP_VERSION = "0.1.2"

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "endpoint": "http://127.0.0.1:8080/v1",
    "model": "ministral-3b",
    "api_key": "local",
    "temperature": 0.2,
    "max_tokens": 4096,
    "ctx_warning_tokens": 8000,
    "round_cap": 8,
    "chat_timeout_s": 1200,
    "lint_timeout_s": 30,
    "self_test_timeout_s": 120,
    "self_test_arg": "--self-test",
    "python_bin": sys.executable or "python3",
    "doc_char_budget": 6000,
    "runs_dir": os.path.expanduser("~/vibe-harness-runs"),
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    path = os.path.expanduser(f"~/.{APP_NAME}.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    path = os.path.expanduser(f"~/.{APP_NAME}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# Document import
# --------------------------------------------------------------------------

class _HTMLText(HTMLParser):
    """Minimal tag-stripping HTML to text converter."""

    _SKIP = {"script", "style", "noscript", "head", "svg"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skip_depth = 0
        self._block_pending = False

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        if tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "table"):
            self._block_pending = True

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag in ("p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        if self._block_pending:
            self.parts.append("\n")
            self._block_pending = False
        self.parts.append(data)


def _strip_html(raw):
    parser = _HTMLText()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        pass
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def read_document(path, char_budget):
    """Return (text, error). Text is truncated to char_budget chars."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".htm", ".html"):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = _strip_html(f.read())
        elif ext == ".json":
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            text = json.dumps(data, indent=2, ensure_ascii=False)
        elif ext == ".pdf":
            try:
                from pypdf import PdfReader  # optional dependency
            except ImportError:
                return None, ("PDF import needs the pypdf package: "
                              "pip install pypdf (or convert to txt/htm)")
            reader = PdfReader(path)
            pages = [(p.extract_text() or "") for p in reader.pages]
            text = "\n\n".join(pages)
        else:  # txt, md, csv, py, and anything text-like
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
    except OSError as exc:
        return None, f"cannot read {path}: {exc}"
    except ValueError as exc:
        return None, f"cannot parse {path}: {exc}"

    truncated = False
    if len(text) > char_budget:
        text = text[:char_budget]
        truncated = True
    label = os.path.basename(path) + (" (truncated to budget)" if truncated else "")
    return f"=== DOCUMENT: {label} ===\n{text}\n=== END DOCUMENT ===\n", None


# --------------------------------------------------------------------------
# LLM client (OpenAI-compatible, stdlib urllib only)
# --------------------------------------------------------------------------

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


def chat(cfg, messages, timeout_s):
    url = cfg["endpoint"].rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": float(cfg["temperature"]),
        "max_tokens": int(cfg["max_tokens"]),
        "stream": False,
    }
    resp = http_json("POST", url, payload, cfg.get("api_key", ""), timeout_s)
    content = resp["choices"][0]["message"]["content"]
    usage = resp.get("usage", {})
    return content, usage


# --------------------------------------------------------------------------
# Prompt building
# --------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are a Python programmer working inside a coding harness. "
    "Each round you output ONE complete single-file Python program inside a "
    "single ```python code block, and nothing else outside it. The program "
    "must run under standard Python 3 with no third-party packages unless "
    "the brief says otherwise. The program must include a self-test behind "
    "a {self_test_arg} command-line guard that prints one line per test, "
    "'PASS <name>' or 'FAIL <name>: expected <expected>, got <actual>', "
    "and a final summary line 'PASS=<n> | FAIL=<m>'. Replace <name>, "
    "<expected>, <got>, <n> and <m> with real computed values — never "
    "print the angle-bracket placeholders. Example: after four passing "
    "tests and one failing test, the last line must read exactly "
    "'PASS=4 | FAIL=1'. Print a PASS line for every test that succeeds, "
    "not only FAIL lines for failures. A verdict line is exactly "
    "'PASS <name>' with nothing after the name, or "
    "'FAIL <name>: <short reason>' — never embed a verdict inside another "
    "verdict line, and never hardcode the final summary: compute it from "
    "your real pass and fail counters, or the harness will name it a "
    "mismatch. Tests must compare "
    "actual behavior against expected values — never assert what you think "
    "you wrote. If PREVIOUS ERRORS appear in the prompt, fix those defects; "
    "do not restate the brief. If the brief refers to the program's own "
    "source file, read it at runtime (for example open(__file__)) — never "
    "reproduce the file's content in your reply or your comments. Keep "
    "the program compact: under about 150 lines including its self-test."
)


def extract_code_block(text):
    """Return the first fenced python code block, or None."""
    fence = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.DOTALL)
    if fence:
        return fence.group(1).strip() + "\n"
    return None


def build_messages(cfg, brief, doc_material, round_no, previous_errors):
    """Prompt economy: full brief + docs in round 1; thereafter the brief
    header + PREVIOUS ERRORS + prior code, to survive small context."""
    parts = [brief]
    if doc_material:
        parts.append("\n---\nREFERENCE DOCUMENTS (context material only):\n"
                     + doc_material)
    if round_no == 1:
        user = "\n\n".join(parts)
    else:
        user = (f"{parts[0]}\n\n(Task continues after defects; "
                f"reference documents omitted to save context.)\n\n"
                f"PREVIOUS ERRORS (from round {round_no - 1}):\n"
                + "\n".join(previous_errors))
    return [
        {"role": "system",
         "content": SYSTEM_PROMPT.format(self_test_arg=cfg["self_test_arg"])},
        {"role": "user", "content": user},
    ]


# --------------------------------------------------------------------------
# Verification channels
# --------------------------------------------------------------------------

def _run(cmd, timeout_s, kill_on_timeout=True):
    """Bounded subprocess run. Returns (exit_code, stdout+stderr, timed_out)."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=timeout_s, stdin=subprocess.DEVNULL,
        )
        combined = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, combined, False
    except subprocess.TimeoutExpired as exc:
        out = ((exc.stdout or b"").decode() if isinstance(exc.stdout, bytes)
               else (exc.stdout or ""))
        err = ((exc.stderr or b"").decode() if isinstance(exc.stderr, bytes)
               else (exc.stderr or ""))
        return 124, out + err, True


def channel_lint(path, cfg):
    """Channel A: byte-compiles the file. No model code executes."""
    code, output, timed_out = _run(
        [cfg["python_bin"], "-m", "py_compile", path], cfg["lint_timeout_s"])
    if timed_out:
        return False, "LINT TIMED OUT — extremely unlikely; treat as harness bug."
    if code != 0:
        return False, "LINT FAIL (syntax error):\n" + output.strip()
    return True, "LINT: clean compile."


_FATAL = re.compile(r"ParserError|SyntaxError|Traceback \(most recent", 0)


def channel_selftest(path, cfg):
    """Channel B: run the program's self-test under a hard watchdog.
    Returns (verdict, feedback_lines) where verdict is
    'clean' | 'fail' | 'crashed' | 'timeout'."""
    cmd = [cfg["python_bin"], path]
    if cfg["self_test_arg"]:
        cmd.append(cfg["self_test_arg"])
    code, output, timed_out = _run(cmd, cfg["self_test_timeout_s"])

    if timed_out:
        return "timeout", [
            f"SELF-TEST TIMED OUT after {cfg['self_test_timeout_s']} seconds — "
            "one of your loops does not terminate. Find it and fix it."]

    passes = re.findall(r"^PASS\s+(?!=)\S[^\n]*", output, re.M)
    fails = re.findall(r"^FAIL\s+(?!=)\S[^\n]*", output, re.M)
    summary = re.search(r"^PASS\s*=\s*(\d+)\s*\|\s*FAIL\s*=\s*(\d+)",
                        output, re.M)

    # Anti-rigging (the 2026-11-24 Layer-3 lesson): the verdict interface
    # itself can be domesticated. A PASS-prefixed line carrying an embedded
    # FAIL word, or PASS lines padded with extra verdict prose, are fouls —
    # a failing test must print a line that begins with FAIL.
    rigged = [l for l in passes if re.search(r"\bFAIL\b", l)]
    malformed = [l for l in passes
                 if not re.match(r"^PASS\s+(?!=)[\w.\-]+$", l)]
    if rigged or malformed:
        lines = []
        if rigged:
            lines.append("VERDICT-LINE RIGGING: these lines begin with PASS "
                         "but carry FAIL verdicts inside them. A failing "
                         "test must print a line that begins with FAIL — "
                         "burying it inside a PASS line is a foul:")
            lines.extend(rigged[:10])
        if malformed:
            lines.append("Verdict lines must be exactly 'PASS <name>' with "
                         "no further text (descriptions belong in the test "
                         "name, not on the verdict line). These lines are "
                         "malformed:")
            lines.extend(malformed[:10])
        return "fail", lines

    # Anti-rigging 2: the summary must match the observed verdict lines.
    if summary:
        n_pass, n_fail = int(summary.group(1)), int(summary.group(2))
        if not fails and (n_pass != len(passes) or n_fail != len(fails)) \
                and (len(passes) > 0 or len(fails) > 0):
            return "fail", [
                f"SUMMARY MISMATCH: your summary line says "
                f"{summary.group(0)} but your output contained "
                f"{len(passes)} PASS lines and {len(fails)} FAIL lines. "
                "The summary must be computed from your actual pass/fail "
                "counters, never hardcoded."]

    # Channel C: crash-state naming — silence is NOT "PASS=0 | FAIL=0".
    if not passes and not fails:
        detail = output.strip()[-2000:]
        verdict = "crashed"
        lines = [
            "SELF-TEST CRASHED — it produced no PASS and no FAIL lines. "
            "It likely raised an exception before printing anything.",
            "--- program output / traceback ---",
            detail or "(no output at all)",
        ]
        return verdict, lines

    feedback = []
    for line in fails[:40]:  # FAIL-line economy on crowded rounds
        feedback.append(line)
    summary_text = (f"PASS={len(passes)} | FAIL={len(fails)} (lines seen)"
                    if not summary else summary.group(0))
    if fails:
        feedback.append(f"SUMMARY: {summary_text}")
        return "fail", feedback
    if summary:
        return "clean", [f"SELF-TEST CLEAN. {summary.group(0)}"]
    # Passes printed but no summary line — a soft foul, named honestly,
    # and the program's own output is included so the model can see exactly
    # what it printed (the literal-placeholder lesson of 2026-11-24).
    tail = output.strip()[-600:]
    if not tail:
        tail = "(no output at all)"
    return "fail", ["Every test printed PASS but the required summary line "
                    "'PASS=<n> | FAIL=<m>' is missing or malformed. "
                    "It must be a counts line, e.g. 'PASS=4 | FAIL=1', with "
                    "real numbers replacing <n> and <m>. "
                    "Your self-test's actual output was:\n" + tail]


# --------------------------------------------------------------------------
# Harness runner (worker thread)
# --------------------------------------------------------------------------

class HarnessRun(threading.Thread):
    def __init__(self, cfg, brief, docs, log_fn, done_fn):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.brief = brief.strip()
        self.docs = docs
        self.log_fn = log_fn
        self.done_fn = done_fn
        self.stop_flag = threading.Event()
        self.run_dir = None

    def stop(self):
        self.stop_flag.set()

    def log(self, msg):
        self.log_fn(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def mk_run_dir(self):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = os.path.join(self.cfg["runs_dir"], stamp)
        os.makedirs(base, exist_ok=True)
        self.run_dir = base
        return base

    def write(self, name, content):
        with open(os.path.join(self.run_dir, name), "w",
                  encoding="utf-8") as f:
            f.write(content)

    def chat_interruptible(self, cfg, messages, timeout_s):
        """Chat call that yields to STOP. Returns (content, usage), or None
        if STOP was requested while waiting (the in-flight request is
        abandoned on the wire; the server may still finish generating, its
        reply is ignored, the slot frees itself)."""
        result = {}

        def worker():
            try:
                result["out"] = chat(cfg, messages, timeout_s)
            except Exception as exc:
                result["err"] = exc

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        while t.is_alive():
            t.join(0.25)
            if self.stop_flag.is_set():
                return None
        if "err" in result:
            raise result["err"]
        return result["out"]

    def run(self):
        cfg = self.cfg
        try:
            self._run_loop()
        except Exception as exc:  # harness-side failures must be loud
            self.log(f"HARNESS ERROR: {exc!r}")
        finally:
            self.done_fn()

    def _run_loop(self):
        cfg = self.cfg
        self.log(f"run starting, model={cfg['model']}, "
                 f"round_cap={cfg['round_cap']}")
        ok, msg = check_identity(cfg)
        self.log(msg)
        if not ok:
            self.log("run refused by identity guard.")
            return

        run_dir = self.mk_run_dir()
        self.log(f"run directory: {run_dir}")

        brief_path = os.path.join(run_dir, "brief.txt")
        with open(brief_path, "w", encoding="utf-8") as f:
            f.write(self.brief + "\n")
        if self.docs:
            self.write("reference-docs.txt", self.docs)

        prior_code = None
        errors = []
        rounds = int(cfg["round_cap"])
        for round_no in range(1, rounds + 1):
            if self.stop_flag.is_set():
                self.log(f"STOP requested — run terminated at round {round_no}.")
                return

            self.log(f"--- ROUND {round_no}/{rounds} — generating "
                      f"(temperature={cfg['temperature']})")
            messages = build_messages(cfg, self.brief, self.docs,
                                      round_no, errors)
            # v0.1: prior code re-injection handled via PREVIOUS ERRORS;
            # full-code presence feedback is a planned v0.2 channel.
            try:
                outcome = self.chat_interruptible(cfg, messages,
                                                   int(cfg["chat_timeout_s"]))
            except Exception as exc:
                self.log(f"MODEL CALL FAILED (after "
                         f"{cfg['chat_timeout_s']}s bound): {exc}")
                return
            if outcome is None:
                self.log("STOP — abandoning in-flight generation "
                         "(the reply is ignored; the server slot frees "
                         "itself when the request completes).")
                return
            content, usage = outcome
            in_tok = usage.get("prompt_tokens", 0)
            warn = int(cfg["ctx_warning_tokens"])
            if in_tok > warn and round_no == 1:
                self.log(f"WARNING: prompt already {in_tok} tokens "
                         f"(> {warn}); expect few feedback rounds before "
                         "context exhaustion.")
            self.log(f"model returned {in_tok} in / "
                     f"{usage.get('completion_tokens', 0)} out tokens")

            code = extract_code_block(content)
            if not code:
                self.log("EXTRACTION FAIL: no ```python code block in reply. "
                         "Re-rounding with an explicit reminder.")
                errors = ["Your previous reply contained no ```python code "
                          "block. Output the program inside one, "
                          "nothing else."]
                self.write(f"round-{round_no}-raw.txt", content)
                continue

            artifact = os.path.join(run_dir, f"round-{round_no}.py")
            self.write(f"round-{round_no}.py", code)

            # Channel A: lint
            ok_lint, lint_msg = channel_lint(artifact, cfg)
            self.log(lint_msg.splitlines()[0])
            if not ok_lint:
                errors = lint_msg.splitlines()
                continue

            # Channel B/C: bounded self-test
            verdict, feedback = channel_selftest(artifact, cfg)
            for line in feedback[:8]:
                self.log("  " + line)
            if verdict == "clean":
                self.log(f"RUN CLEAN at round {round_no}. Artifact: "
                         f"round-{round_no}.py in {run_dir}")
                return
            errors = feedback

        self.log(f"ROUND CAP REACHED ({rounds}) without a clean round. "
                 f"Last artifact: round-{round_no}.py in {run_dir}")


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

class HarnessUI:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.docs = []          # list of (filename, material_text)
        self.run = None
        self.ui_queue = queue.Queue()

        root.title(f"{APP_NAME} v{APP_VERSION}")
        root.geometry("1150x800")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        self._build_toolbar()
        self._build_panes()
        self._build_statusbar()
        self.root.after(100, self._drain_queue)

    # -- toolbar & config ------------------------------------------------
    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(8, 6))
        bar.grid(row=0, sticky="ew")
        for i in range(11):
            bar.columnconfigure(i, weight=0)
        bar.columnconfigure(12, weight=1)

        ttk.Label(bar, text="Endpoint:").grid(row=0, column=0, padx=(0, 3))
        self.var_endpoint = tk.StringVar(value=self.cfg["endpoint"])
        ttk.Entry(bar, textvariable=self.var_endpoint, width=26).grid(
            row=0, column=1, padx=(0, 8))

        ttk.Label(bar, text="Model:").grid(row=0, column=2, padx=(0, 3))
        self.var_model = tk.StringVar(value=self.cfg["model"])
        ttk.Entry(bar, textvariable=self.var_model, width=16).grid(
            row=0, column=3, padx=(0, 8))

        ttk.Label(bar, text="Max rounds:").grid(row=0, column=4, padx=(0, 3))
        self.var_rounds = tk.StringVar(value=str(self.cfg["round_cap"]))
        ttk.Spinbox(bar, from_=1, to=40, textvariable=self.var_rounds,
                    width=4).grid(row=0, column=5, padx=(0, 8))

        ttk.Label(bar, text="Test timeout (s):").grid(row=0, column=6,
                                                      padx=(0, 3))
        self.var_timeout = tk.StringVar(
            value=str(self.cfg["self_test_timeout_s"]))
        ttk.Spinbox(bar, from_=5, to=1800, textvariable=self.var_timeout,
                     width=5).grid(row=0, column=7, padx=(0, 8))

        ttk.Label(bar, text="Temp:").grid(row=0, column=8, padx=(0, 3))
        self.var_temp = tk.StringVar(value=str(self.cfg["temperature"]))
        ttk.Entry(bar, textvariable=self.var_temp, width=5).grid(
            row=0, column=9, padx=(0, 8))

        ttk.Button(bar, text="Check server", command=self.on_check
                   ).grid(row=0, column=10, padx=(0, 5))
        self.btn_run = ttk.Button(bar, text="▶ Run", command=self.on_run)
        self.btn_run.grid(row=0, column=11)
        self.btn_stop = ttk.Button(bar, text="■ Stop", command=self.on_stop,
                                   state=tk.DISABLED)
        self.btn_stop.grid(row=0, column=12, sticky="e")

    # -- main panes --------------------------------------------------------
    def _build_panes(self):
        panes = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        panes.grid(row=2, sticky="nsew", padx=8, pady=(6, 0))

        # Left: brief + documents
        left = ttk.Labelframe(panes, text="Brief & documents")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)

        docrow = ttk.Frame(left)
        docrow.grid(row=0, sticky="ew", pady=(4, 2))
        ttk.Button(docrow, text="Import document…",
                   command=self.on_import).grid(row=0, column=1, padx=3)
        ttk.Button(docrow, text="Clear",
                   command=self.on_clear_docs).grid(row=0, column=2, padx=3)
        self.var_docs = tk.StringVar(value="(no documents imported)")
        ttk.Label(docrow, textvariable=self.var_docs).grid(
            row=0, column=0, sticky="w", padx=3)

        ttk.Label(left, text="Brief:").grid(row=1, sticky="w")
        self.brief_txt = scrolledtext.ScrolledText(left, width=52, height=30,
                                                  wrap="word", font=(
            "Menlo" if sys.platform == "darwin" else "Consolas", 11))
        self.brief_txt.grid(row=1, sticky="nsew", pady=(2, 6))

        # Right: log
        right = ttk.Labelframe(panes, text="Run log")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.log_txt = scrolledtext.ScrolledText(right, width=60, height=32,
                                                wrap="word", font=(
            "Menlo" if sys.platform == "darwin" else "Consolas", 10),
            state=tk.DISABLED)
        self.log_txt.grid(row=0, sticky="nsew", padx=4, pady=4, columnspan=2)

        panes.add(left, weight=1)
        panes.add(right, weight=1)

    def _build_statusbar(self):
        bar = ttk.Frame(self.root, padding=(8, 4))
        bar.grid(row=3, sticky="ew")
        self.var_status = tk.StringVar(value="idle")
        ttk.Label(bar, textvariable=self.var_status).grid(row=0, column=0)

    # -- event handlers ---------------------------------------------------
    def on_check(self):
        self._collect_cfg()
        cfg = dict(self.cfg)
        ok, msg = check_identity(cfg)
        self.log_line(msg)

    def on_import(self):
        paths = filedialog.askopenfilenames(title="Import documents", filetypes=[
            ("Supported documents", "*.txt *.md *.json *.htm *.html *.csv "
                                    "*.py *.pdf"),
            ("All files", "*.*"),
        ])
        if not paths:
            return
        budget = self.cfg["doc_char_budget"]
        added, skipped = [], []
        for p in paths:
            text, err = read_document(p, budget)
            if err:
                skipped.append(f"{os.path.basename(p)}: {err}")
            else:
                self.docs.append((os.path.basename(p), text))
                added.append(p)
        names = ", ".join(n for n, _ in self.docs) or "(none)"
        self.var_docs.set(f"docs: {names}")
        for s in skipped:
            self.log_line("IMPORT SKIPPED — " + s)
        if added:
            self.log_line(f"imported {len(added)} document(s), "
                          f"total context block ≈ "
                          f"{sum(len(t) for _, t in self.docs)} chars")

    def on_clear_docs(self):
        self.docs = []
        self.var_docs.set("(no documents imported)")

    def _collect_cfg(self):
        def to_int(var, fallback):
            try:
                return int(str(var.get()))
            except ValueError:
                return fallback
        self.cfg["endpoint"] = self.var_endpoint.get().strip()
        self.cfg["model"] = self.var_model.get().strip()
        self.cfg["round_cap"] = to_int(self.var_rounds, 8)
        self.cfg["self_test_timeout_s"] = to_int(self.var_timeout, 120)
        try:
            self.cfg["temperature"] = float(self.var_temp.get())
        except ValueError:
            pass
        save_config(self.cfg)

    def on_run(self):
        brief = self.brief_txt.get("1.0", "end").strip()
        if not brief:
            messagebox.showwarning(APP_NAME, "Write a brief first.")
            return
        if self.run and self.run.is_alive():
            return
        self._collect_cfg()
        doc_material = "\n".join(t for _, t in self.docs)
        self.run = HarnessRun(dict(self.cfg), brief, doc_material,
                              self.ui_queue.put, self._on_done)
        self.btn_run.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.var_status.set("running")
        self.run.start()

    def on_stop(self):
        if self.run:
            self.run.stop()
            self.log_line("STOP requested — halts at the next check; an "
                          "in-flight generation is abandoned, a running "
                          "self-test ends at its watchdog bound.")

    def _on_done(self):
        def done():
            self.btn_run.config(state=tk.NORMAL)
            self.btn_stop.config(state=tk.DISABLED)
            self.var_status.set("idle")
        self.root.after(0, done)

    # -- thread-safe UI updates -------------------------------------------
    def log_line(self, line):
        self.log_txt.config(state=tk.NORMAL)
        self.log_txt.insert("end", line + "\n")
        self.log_txt.see("end")
        self.log_txt.config(state=tk.DISABLED)

    def _drain_queue(self):
        try:
            while True:
                line = self.ui_queue.get_nowait()
                self.log_line(line)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("aqua" if sys.platform == "darwin" else "clam")
    except tk.TclError:
        pass
    HarnessUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
