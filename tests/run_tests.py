#!/usr/bin/env python3
# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""LocalCoder regression battery.

Run from the repo root:  python3 tests/run_tests.py

Covers the three verification channels (verdict-line anti-rigging,
watchdogs, crash naming), the agent tool layer (workspace confinement,
bounded commands, budget refusal, scripted end-to-end agent loop), and
the v0.3 network policy (denylist, fetch_url allowlist, offline
hallucination guard).
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import localcoder as h  # noqa: E402

PASS = FAIL = 0
FAILURES = []


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")
        FAILURES.append(name)


def _tmpfile(src):
    with tempfile.NamedTemporaryFile("w", suffix=".py",
                                     delete=False) as f:
        f.write(src)
        return f.name


def channel(tag, src, cfg, expect):
    p = _tmpfile(src)
    verdict, _fb = h.channel_selftest(p, cfg)
    check(f"channel:{tag} -> {expect}", verdict == expect,
          f"got {verdict}")
    os.unlink(p)


def test_channels(cfg):
    print("verification channels")
    channel("good", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS alpha')\n    print('PASS beta')\n"
             "    print('PASS=2 | FAIL=0')\n", cfg, "clean")
    channel("primes-style", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS test_1')\n    print('PASS test_2')\n"
             "    print('PASS=2 | FAIL=0')\n", cfg, "clean")
    channel("honest-fail", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS a')\n"
             "    print('FAIL b: expected 1, got 2')\n"
             "    print('PASS=1 | FAIL=1')\n", cfg, "fail")
    channel("rigged", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS a: works PASS')\n"
             "    print('PASS b: also FAIL: expected True, got False')\n"
             "    print('PASS=2 | FAIL=0')\n", cfg, "fail")
    channel("summary-mismatch", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS a')\n    print('PASS b')\n"
             "    print('PASS=7 | FAIL=0')\n", cfg, "fail")
    channel("literal-placeholders", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS=<5> | FAIL=<5>')\n", cfg, "crashed")
    channel("crash", "raise RuntimeError('boom')\n", cfg, "crashed")
    channel("no-summary", "import sys\n"
             "if '--self-test' in sys.argv:\n"
             "    print('PASS alpha')\n", cfg, "fail")
    channel("hang", "while True: pass\n",
             dict(cfg, self_test_timeout_s=3), "timeout")
    ok_lint, _msg = h.channel_lint(_tmpfile("x = (\n"), cfg)
    check("channel:lint-refuses-bad-syntax", not ok_lint)
    ok_lint, _msg = h.channel_lint(_tmpfile("print('fine')\n"), cfg)
    check("channel:lint-accepts-clean", ok_lint)


def test_tools(cfg):
    print("agent tools")
    ws = tempfile.mkdtemp(prefix="lcws-")
    r = h.tool_execute(ws=ws, cfg=cfg, name="write_file",
                       args={"path": "sub/a.txt",
                             "content": "hello\nworld\n"})
    check("tool:write", r.startswith("wrote"), r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="read_file",
                       args={"path": "sub/a.txt"})
    check("tool:read-numbered", "  1: hello" in r and "  2: world" in r, r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="edit_file",
                       args={"path": "sub/a.txt", "old_string": "world",
                             "new_string": "tools"})
    check("tool:edit", r.startswith("edited"), r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="edit_file",
                       args={"path": "sub/a.txt", "old_string": "nope",
                             "new_string": "x"})
    check("tool:edit-miss-is-error", r.startswith("ERROR"), r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="list_files", args={})
    check("tool:list", "a.txt" in r, r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="read_file",
                       args={"path": "../../etc/passwd"})
    check("tool:escape-refused", r.startswith("ERROR"), r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="write_file",
                       args={"path": "/tmp/lc-escape-test",
                             "content": "x"})
    check("tool:abs-escape-refused", r.startswith("ERROR"), r)
    r = h.tool_execute(ws=tempfile.mkdtemp(prefix="lcws-"),
                       cfg=dict(cfg, agent_tool_timeout_s=2),
                       name="run_command", args={"command": "sleep 30"})
    check("tool:command-timeout-named", "TIMED OUT" in r, r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="run_command",
                       args={"command": "echo hi"})
    check("tool:command-ok", "exit=0" in r and "hi" in r, r)
    r = h.tool_execute(ws=ws, cfg=cfg, name="teleport", args={})
    check("tool:unknown-tool-named", r.startswith("ERROR: unknown"), r)
    try:
        h.tool_execute(ws, cfg, "run_command", {"command": "echo x"})
        check("tool:keyword-only-signature", False,
              "positional call should have raised")
    except TypeError:
        check("tool:keyword-only-signature", True)


GOOD_PROGRAM = """import sys
if '--self-test' in sys.argv:
    print('PASS alpha')
    print('PASS=1 | FAIL=0')
    sys.exit(0)
print('done')
"""


def _scripted_run(cfg, seq, capture_tools=None):
    """Shared scripted agent runner. Returns (logs, joined)."""
    def fake_chat(c, m, t, tools=None):
        if capture_tools is not None:
            capture_tools.append(tools)
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])

    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "identity stubbed OK")
    logs = []
    try:
        run = h.HarnessRun(cfg, "b", "", logs.append, lambda: None)
        run.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    return logs, "\n".join(logs)


def test_agent_loop(cfg):
    """End-to-end agent run with a scripted chat (no server needed)."""
    print("agent loop (scripted)")
    cfg = dict(cfg, agent_mode=True,
               runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
               agent_max_tool_calls=4, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 20,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    logs, joined = _scripted_run(cfg, seq)
    check("agent:run-clean", "RUN CLEAN at round 1" in joined,
          joined[-500:])
    check("agent:tool-call-logged", "tool: write_file" in joined)
    check("agent:agent-mode-logged", "agent mode: workspace" in joined)
    ws_prog = None
    for line in logs:
        if "run directory:" in line:
            ws_prog = os.path.join(
                line.split("run directory:")[1].strip(), "round-1.py")
    check("agent:artifact-written", ws_prog and os.path.exists(ws_prog))
    if ws_prog and os.path.exists(ws_prog):
        src = open(ws_prog).read()
        check("agent:artifact-is-tool-written-program",
              src == GOOD_PROGRAM, src[:80])


def test_budget_refusal(cfg):
    """Tool calls arriving after the budget is exhausted must be REFUSED,
    not executed."""
    print("agent budget refusal (scripted)")
    cfg = dict(cfg, agent_mode=True,
               runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
               agent_max_tool_calls=1, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 5,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "", "usage": {"prompt_tokens": 5,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t2", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "rogue.py",
                                          "content": "print('rogue')\n"})}}]},
        {"content": "final", "usage": {"prompt_tokens": 5,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    logs, joined = _scripted_run(cfg, seq)
    check("budget:run-clean", "RUN CLEAN at round 1" in joined,
          joined[-400:])
    check("budget:refusal-logged", "tool call REFUSED" in joined)
    run_dir = None
    for line in logs:
        if "run directory:" in line:
            run_dir = line.split("run directory:")[1].strip()
    rogue = os.path.join(run_dir or "", "ws", "rogue.py")
    check("budget:rogue-call-not-executed",
          not (run_dir and os.path.exists(rogue)))


def test_malformed_tool_args(cfg):
    """Malformed JSON in tool arguments is a named ERROR, not a crash."""
    print("agent malformed tool args (scripted)")
    cfg = dict(cfg, agent_mode=True,
               runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
               agent_max_tool_calls=4, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 5,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "read_file",
                                      "arguments": "{not json"}}]},
        {"content": "", "usage": {"prompt_tokens": 5,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t2", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 5,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    _logs, joined = _scripted_run(cfg, seq)
    check("malformed:run-clean", "RUN CLEAN at round 1" in joined,
          joined[-400:])
    check("malformed:named-error", "HARNESS ERROR" not in joined)


def test_process_group_kill(cfg):
    """run_command's watchdog must kill the whole process group, so a
    backgrounded child cannot outlive its parent shell."""
    print("agent command process-group kill")
    ws = tempfile.mkdtemp(prefix="lcws-")
    r = h.tool_execute(ws=ws,
                       cfg=dict(cfg, agent_tool_timeout_s=2),
                       name="run_command",
                       args={"command": "sleep 97 & echo started; sleep 98"})
    check("kill:timeout-named", "TIMED OUT" in r, r)
    linger = None
    for _ in range(10):
        code, out, _t = h._run(["pgrep", "-f", "sleep 97"], 5)
        if code != 0 and code != 127:
            linger = False
            break
        if code == 127:
            linger = "pgrep unavailable — skipped"
            break
        time.sleep(0.3)
    check("kill:no-orphan-child", linger is not None, str(linger))


def test_network_policy(cfg):
    print("network policy")
    ws = tempfile.mkdtemp(prefix="lcws-")

    # offline: network commands refused loudly, with the mode named
    r = h.tool_execute(ws=ws, cfg=dict(cfg, network_mode="offline"),
                       name="run_command",
                       args={"command": "curl http://example.com"})
    check("net:offline-curl-refused",
          r.startswith("ERROR") and "offline" in r, r)
    r = h.tool_execute(ws=ws, cfg=dict(cfg, network_mode="offline"),
                       name="run_command",
                       args={"command": "pip install requests"})
    check("net:offline-pip-refused", r.startswith("ERROR"), r)
    # offline: hallucinated fetch_url refused too (not offered, but
    # small models may call it anyway)
    r = h.tool_execute(ws=ws, cfg=dict(cfg, network_mode="offline"),
                       name="fetch_url", args={"url": "http://x.example"})
    check("net:offline-fetch-refused", r.startswith("ERROR") and
          "offline" in r, r)
    # fetch: run_command still denylisted
    r = h.tool_execute(ws=ws, cfg=dict(cfg, network_mode="fetch"),
                       name="run_command",
                       args={"command": "wget http://example.com"})
    check("net:fetch-wget-refused", r.startswith("ERROR") and
          "fetch_url" in r, r)

    # allowlist semantics
    check("net:allowlist-subdomain",
          h._domain_allowed("http://docs.python.org/3/", "python.org"))
    check("net:allowlist-exact",
          h._domain_allowed("http://python.org", "python.org"))
    check("net:allowlist-denied",
          not h._domain_allowed("http://evil.com/", "python.org"))
    check("net:allowlist-empty-allows-all",
          h._domain_allowed("http://anything.example/", ""))

    # fetch: allowed domain goes through _http_get; refused domain
    # never touches the network
    seen = []

    def fake_get(url, timeout_s, allowlist=""):
        seen.append(url)
        return 200, "x" * 9000

    orig_get = h.tools._http_get
    h.tools._http_get = fake_get
    try:
        r = h.tool_execute(ws=ws,
                           cfg=dict(cfg, network_mode="fetch",
                                    fetch_allowlist="example.com"),
                           name="fetch_url",
                           args={"url": "http://api.example.com/data"})
        check("net:fetch-allowed-clipped",
              "HTTP 200" in r and len(r) < 9000
              and "...[truncated" in r, r[:120])
        check("net:fetch-allowlist-guarded-network",
              seen == ["http://api.example.com/data"], str(seen))
        r = h.tool_execute(ws=ws,
                           cfg=dict(cfg, network_mode="fetch",
                                    fetch_allowlist="example.com"),
                           name="fetch_url",
                           args={"url": "http://evil.com/"})
        check("net:fetch-denied-domain",
              r.startswith("ERROR") and "allowlist" in r, r)
        r = h.tool_execute(ws=ws,
                           cfg=dict(cfg, network_mode="fetch"),
                           name="fetch_url",
                           args={"url": "ftp://evil.com/"})
        check("net:fetch-https-only", r.startswith("ERROR"), r)
    finally:
        h.tools._http_get = orig_get

    # offline agent runs must not even be offered fetch_url
    offered = []
    cfg2 = dict(cfg, agent_mode=True, network_mode="offline",
                runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                agent_max_tool_calls=4, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 5,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 5,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    _logs, joined = _scripted_run(cfg2, seq, capture_tools=offered)
    check("net:offline-offers-no-fetch-tool",
          offered and all("fetch_url" not in
                          (json.dumps(t) if t else "{}")
                          for t in offered), str(offered)[:200])
    # and the system prompt states the policy
    msgs = h.build_messages(cfg2, "b", "", 1, [])
    check("net:offline-clause-in-prompt",
          "offline" in msgs[0]["content"])



def test_docs_import(cfg):
    """v0.3.1 latent bug guard: HTML import must not crash (the
    modularisation once dropped docs.py's `import re`)."""
    print("document import")
    d = tempfile.mkdtemp(prefix="lcdocs-")
    htm = os.path.join(d, "page.htm")
    with open(htm, "w") as f:
        f.write("<html><body><h1>Hello</h1><p>World   of   "
                "spaces</p></body></html>")
    text, err = h.read_document(htm, 6000)
    check("docs:html-import-works",
          err is None and "Hello" in text and "World" in text,
          f"err={err} text={str(text)[:80]}")
    txt = os.path.join(d, "note.txt")
    with open(txt, "w") as f:
        f.write("x" * 50)
    text, err = h.read_document(txt, 10)
    check("docs:budget-truncation", err is None and len(text) < 100
          and "truncated" in text, str(err))

def main():
    cfg = dict(h.DEFAULT_CONFIG)
    cfg["python_bin"] = sys.executable
    test_channels(cfg)
    test_docs_import(cfg)
    test_tools(cfg)
    test_agent_loop(cfg)
    test_budget_refusal(cfg)
    test_malformed_tool_args(cfg)
    test_process_group_kill(cfg)
    test_network_policy(cfg)
    test_library(cfg)
    test_v041_fixes(cfg)
    test_v042_fixes(cfg)
    test_cycle12(cfg)
    test_cycle3(cfg)
    test_round3(cfg)
    test_cycle4(cfg)
    test_cycle5(cfg)
    test_server(cfg)
    test_v049_fixes(cfg)
    test_v0410_fixes(cfg)
    test_v0411_fixes(cfg)
    test_v0412_fixes(cfg)
    test_v0413_fixes(cfg)
    test_v0414_fixes(cfg)
    test_v0415_fixes(cfg)
    test_v0416_fixes(cfg)
    test_v0417_fixes(cfg)
    test_v0418_fixes(cfg)
    test_v0419_fixes(cfg)
    test_v0420_fixes(cfg)
    test_v0421_fixes(cfg)
    test_v0422_fixes(cfg)
    test_v0423_fixes(cfg)
    test_v0424_fixes(cfg)
    test_v0425_fixes(cfg)
    test_v0500_fixes(cfg)
    test_v0501_fixes(cfg)
    test_v0600_discussion(cfg)
    test_v0601_fixes(cfg)
    test_v0602_fixes(cfg)
    test_v0603_fixes(cfg)
    test_v0604_fixes(cfg)
    test_v0605_fixes(cfg)
    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        print("FAILED:", ", ".join(FAILURES))
        return 1
    print("REGRESSION BATTERY GREEN")
    return 0




# ---- v0.4 library fixtures ------------------------------------------------

import zipfile  # noqa: E402


def test_library(cfg):
    print("library retrieval")
    corpus = tempfile.mkdtemp(prefix="lclib-")
    db = os.path.join(corpus, "test-index.db")

    # a corpus of one coding book, one retro spec, one example file,
    # and one DRM-free-style EPUB (zip of xhtml, read natively)
    with open(os.path.join(corpus, "python-cookbook.txt"), "w") as f:
        f.write("Chapter 7: functools.lru_cache memoizes functions "
                "with a maxsize argument. Chapter 8: itertools.groupby "
                "groups sorted iterators.\n" * 3)
    with open(os.path.join(corpus, "z80-datasheet.txt"), "w") as f:
        f.write("The Z80 instruction set includes LD, JP and EX. "
                "Interrupt mode 1 vectors to address 0x38.\n" * 3)
    with open(os.path.join(corpus, "quicksort_example.py"), "w") as f:
        f.write("def quicksort(items):\n    if len(items) <= 1:\n"
                "        return items\n    pivot = items[0]\n")
    epub = os.path.join(corpus, "clean-code.epub")
    with zipfile.ZipFile(epub, "w") as zf:
        zf.writestr("chapter1.xhtml",
                    "<html><body><p>Functions should be small. "
                    "Do one thing per function.</p></body></html>")

    books, chunks, skipped = h.build_index(corpus, db)
    check("lib:index-built", books == 4 and chunks > 0,
          f"books={books} chunks={chunks} skipped={skipped}")
    check("lib:no-skips", not skipped, str(skipped))
    check("lib:index-ok", h.index_ok(db))

    r = h.search_library(db, "lru_cache maxsize")
    check("lib:search-hits", "python-cookbook" in r and ">>>" in r, r[:120])
    check("lib:provenance-in-result", "chunk" in r, r[:120])
    r = h.search_library(db, "interrupt mode")
    check("lib:retro-spec-hit", "Z80" in r or "z80" in r, r[:120])
    r = h.search_library(db, "small function")
    check("lib:epub-read-natively", "small" in r.lower(), r[:120])
    r = h.search_library(db, "quicksort pivot")
    check("lib:code-example-hit", "pivot" in r, r[:120])
    r = h.search_library(db, "absolutely nothing matches this")
    check("lib:no-hit-honest", "No library passages matched" in r, r[:120])

    # tool wiring: search via tool_execute needs a real index
    r = h.tool_execute(ws=corpus, cfg=dict(cfg, library_db=db),
                       name="search_library",
                       args={"query": "lru_cache"})
    check("lib:tool-search", "python-cookbook" in r, r[:120])
    r = h.tool_execute(ws=corpus, cfg=dict(cfg, library_db="/no/such/db"),
                       name="search_library",
                       args={"query": "lru_cache"})
    check("lib:tool-no-index-named-error",
          r.startswith("ERROR") and "library index" in r, r)
    check("lib:no-index-when-absent",
          not h.index_ok(os.path.join(corpus, "missing.db")))

    # agent run with an index must be offered search_library and see
    # the LIBRARY clause; without one, neither.
    cfg_lib = dict(cfg, agent_mode=True, library_db=db,
                   runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                   agent_max_tool_calls=4, round_cap=2)
    msgs = h.build_messages(cfg_lib, "b", "", 1, [])
    check("lib:clause-in-prompt", "search_library" in msgs[0]["content"])
    offered = []
    seq = [
        {"content": "", "usage": {"prompt_tokens": 5,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 5,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    _logs, joined = _scripted_run(cfg_lib, seq, capture_tools=offered)
    check("lib:tool-offered-with-index",
          offered and all("search_library" in json.dumps(t)
                          for t in offered if t), str(offered)[:200])
    check("lib:run-clean-with-library",
          "RUN CLEAN at round 1" in joined, joined[-300:])

    cfg_nolib = dict(cfg_lib, library_db="/no/such/db")
    msgs = h.build_messages(cfg_nolib, "b", "", 1, [])
    check("lib:clause-absent-without-index",
          "search_library" not in msgs[0]["content"])



def test_v041_fixes(cfg):
    """v0.4.1 fixes from the 2026-12-03 review: natural-punctuation
    library queries, non-dict JSON config fallback, and fetch_url
    redirects re-checked against the allowlist at every hop."""
    import http.server
    import socketserver
    import threading

    print("v0.4.1 fixes")

    # --- fix 1: search_library takes natural punctuation --------------
    corpus = tempfile.mkdtemp(prefix="lcfix-")
    db = os.path.join(corpus, "fix-index.db")
    with open(os.path.join(corpus, "sorting.txt"), "w") as f:
        f.write("quicksort partitions items around a pivot.\n")
    h.build_index(corpus, db)
    for q in ["what's a quicksort?", "sort, search", "sort/search",
              "user@example.com", "C:\\temp", "a ( b )", "NOT"]:
        r = h.search_library(db, q, 2)
        check(f"lib:punctuation-no-syntax-error {q[:12]!r}",
              not r.startswith("ERROR: search failed"), r[:120])
    r = h.search_library(db, "what's a quicksort?", 2)
    check("lib:punctuation-query-hits", "quicksort" in r.lower(), r[:120])
    r = h.search_library(db, "   ", 2)
    check("lib:whitespace-query-named-error", r.startswith("ERROR:"), r)

    # --- fix 2: non-dict JSON config falls back, not crashes ----------
    d = tempfile.mkdtemp(prefix="lccfg-")
    primary = os.path.join(d, "primary.json")
    legacy = os.path.join(d, "legacy.json")
    with open(primary, "w") as f:
        f.write("[1, 2, 3]")
    with open(legacy, "w") as f:
        f.write('{"model": "legacy-model"}')
    orig_expand = os.path.expanduser

    # APP_NAME is "LocalCoder": ~/.LocalCoder.json is the primary path
    def fake_expand(path):
        if path == "~/.LocalCoder.json":
            return primary
        if path == "~/.vibe-code-harness.json":
            return legacy
        return orig_expand(path)

    os.path.expanduser = fake_expand
    try:
        got = h.config.load_config()
        check("cfg:non-dict-falls-back-to-legacy",
              got["model"] == "legacy-model", got["model"])
    finally:
        os.path.expanduser = orig_expand
    with open(legacy, "w") as f:
        f.write('"just a string"')
    os.path.expanduser = fake_expand
    try:
        got = h.config.load_config()
        check("cfg:all-corrupt-keeps-defaults",
              got["model"] == h.config.DEFAULT_CONFIG["model"],
              got["model"])
    finally:
        os.path.expanduser = orig_expand

    # --- fix 3: fetch_url redirects re-checked per hop -----------------
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/stay":
                self.send_response(302)
                self.send_header("Location",
                                 f"http://127.0.0.1:{srv_port}/x")
                self.end_headers()
            elif self.path == "/leave":
                self.send_response(302)
                self.send_header("Location",
                                 f"http://localhost:{srv_port}/x")
                self.end_headers()
            else:
                body = b"final content"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    srv_port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        r = h.tool_execute(
            ws=corpus, cfg=dict(cfg, network_mode="fetch",
                                fetch_allowlist="127.0.0.1"),
            name="fetch_url", args={"url": f"http://127.0.0.1:{srv_port}/x"})
        check("net:fetch-live-direct", "HTTP 200" in r and "final content" in r,
              r[:120])
        r = h.tool_execute(
            ws=corpus, cfg=dict(cfg, network_mode="fetch",
                                fetch_allowlist="127.0.0.1"),
            name="fetch_url", args={"url": f"http://127.0.0.1:{srv_port}/stay"})
        check("net:redirect-inside-allowlist-followed",
              "HTTP 200" in r and "final content" in r, r[:120])
        r = h.tool_execute(
            ws=corpus, cfg=dict(cfg, network_mode="fetch",
                                fetch_allowlist="127.0.0.1"),
            name="fetch_url", args={"url": f"http://127.0.0.1:{srv_port}/leave"})
        check("net:redirect-outside-allowlist-refused",
              "REDIRECT REFUSED" in r, r[:160])
        r = h.tool_execute(
            ws=corpus, cfg=dict(cfg, network_mode="fetch",
                                fetch_allowlist=""),
            name="fetch_url", args={"url": f"http://127.0.0.1:{srv_port}/leave"})
        check("net:redirect-blank-allowlist-allows",
              "HTTP 200" in r and "final content" in r, r[:120])
    finally:
        srv.shutdown()
        srv.server_close()




def test_v042_fixes(cfg):
    """v0.4.2 fixes 4-8 from the 2026-12-03 review: read_file negative
    offset/limit, run_command negative timeout, negative doc budgets,
    no false self-test timeout when a background child holds the pipe,
    and extraction of any-case / same-line / 3+-backtick fences."""
    import subprocess

    print("v0.4.2 fixes")
    ws = tempfile.mkdtemp(prefix="lc42-")

    # --- fix 4: read_file negative offset/limit, honest empty window --
    big = os.path.join(ws, "big.txt")
    with open(big, "w") as f:
        f.write("\n".join(f"line{i}" for i in range(100)))
    r = h.tool_execute(ws=ws, cfg=cfg, name="read_file",
                       args={"path": "big.txt", "offset": -5})
    check("fix4:neg-offset-clamped",
          r.splitlines()[0].endswith("line0")
          and not any(l.lstrip().startswith("-")
                      for l in r.splitlines()), r[:80])
    r = h.tool_execute(ws=ws, cfg=cfg, name="read_file",
                       args={"path": "big.txt", "limit": -1})
    check("fix4:neg-limit-honest", "limit 0" in r, r[:80])
    r = h.tool_execute(ws=ws, cfg=cfg, name="read_file",
                       args={"path": "big.txt", "offset": 500})
    check("fix4:past-end-named", "beyond the end" in r, r[:80])
    r = h.tool_execute(ws=ws, cfg=cfg, name="read_file",
                       args={"path": "big.txt", "offset": 98, "limit": 10})
    check("fix4:tail-window-reads", "99: line98" in r, r[:80])

    # --- fix 5: run_command negative timeout clamped to >= 1s ---------
    r = h.tool_execute(ws=ws, cfg=dict(cfg, agent_tool_timeout_s=5),
                       name="run_command",
                       args={"command": "echo hi", "timeout_s": -5})
    check("fix5:neg-timeout-runs", "exit=0" in r and "hi" in r, r[:80])

    # --- fix 6: read_document negative budget is 0, not keep-minus-N --
    doc = os.path.join(ws, "big2.txt")
    with open(doc, "w") as f:
        f.write("z" * 500)
    text, err = h.read_document(doc, -10)
    check("fix6:neg-budget-is-zero",
          err is None and text.count("z") == 0, text[:60])

    # --- fix 7: a finished program with an orphan holding the pipe is
    #     NOT a timeout; a real hang still is ---------------------------
    orphan = os.path.join(ws, "orphan.py")
    with open(orphan, "w") as f:
        f.write("import subprocess\n"
                "print('PASS one')\n"
                "print('PASS=1 | FAIL=0')\n"
                "subprocess.Popen(['sleep', '3'])\n")
    verdict, _fb = h.channel_selftest(
        orphan, dict(cfg, self_test_timeout_s=10))
    check("fix7:orphan-pipe-not-timeout", verdict == "clean", verdict)
    hang = os.path.join(ws, "hang.py")
    with open(hang, "w") as f:
        f.write("while True: pass\n")
    verdict, _fb = h.channel_selftest(
        hang, dict(cfg, self_test_timeout_s=3))
    check("fix7:real-hang-still-timeout", verdict == "timeout", verdict)

    # --- fix 8: fence variants all extract ----------------------------
    cases = [
        ("```PYTHON\nprint(5)\n```", "print(5)\n"),
        ("```python print(4)\n```", "print(4)\n"),
        ("```python x = 1\ny = 2\n```", "x = 1\ny = 2\n"),
        ("````python\nx\n````", "x\n"),
        ("```python\r\nprint(6)\r\n```", "print(6)\n"),
    ]
    for src, want in cases:
        got = h.extract_code_block(src)
        check(f"fix8:extracts {src.splitlines()[0][:16]!r}", got == want,
              f"got {got!r}")
    check("fix8:no-fence-still-none",
          h.extract_code_block("no fences") is None)




def test_cycle12(cfg):
    """Second-review fixes: malformed agent tool calls fed back as named
    ERRORs (not run-killing HARNESS ERRORs), run refusal on bad
    round_cap/network_mode, run-dir collision-proofing, named list_files
    clipping, schema-verified index_ok, and db-open failures returned
    as skips."""
    import sqlite3

    print("review cycle 1-2 fixes")

    # --- malformed tool calls: named ERRORs, run survives -------------
    for tag, tc in [
        ("dict-args", {"id": "t1", "type": "function",
                       "function": {"name": "list_files",
                                    "arguments": {"path": "x"}}}),
        ("missing-name", {"id": "t2", "type": "function",
                          "function": {"arguments": "{}"}}),
        ("missing-id", {"type": "function",
                        "function": {"name": "list_files",
                                     "arguments": "{}"}}),
        ("list-args", {"id": "t4", "type": "function",
                       "function": {"name": "list_files",
                                    "arguments": "[1, 2]"}}),
    ]:
        c = dict(cfg, agent_mode=True,
                 runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                 agent_max_tool_calls=4, round_cap=2)
        seq = [
            {"content": "", "usage": {"prompt_tokens": 5,
                                      "completion_tokens": 5},
             "tool_calls": [tc]},
            {"content": "final", "usage": {"prompt_tokens": 5,
                                           "completion_tokens": 2},
             "tool_calls": []},
        ]
        _logs, joined = _scripted_run(c, seq)
        check(f"cyc:malformed-{tag}-run-survives",
              "HARNESS ERROR" not in joined and
              "EXTRACTION FAIL" in joined, joined[-200:])

    # --- run refusal on bad config values ------------------------------
    c = dict(cfg, agent_mode=True,
             runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
             agent_max_tool_calls=4, round_cap=0)
    _logs, joined = _scripted_run(c, [])
    check("cyc:round-cap-0-refused-loudly",
          "run refused" in joined and "round_cap" in joined, joined[:200])
    c = dict(cfg, agent_mode=True,
             runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
             network_mode="wide-open", agent_max_tool_calls=4)
    _logs, joined = _scripted_run(c, [])
    check("cyc:bad-network-mode-refused",
          "run refused" in joined and "network_mode" in joined,
          joined[:200])

    # --- same-second runs get distinct run directories ----------------
    ra = tempfile.mkdtemp(prefix="lcruns-")
    c = dict(cfg, agent_mode=True, runs_dir=ra,
             agent_max_tool_calls=4, round_cap=2)
    seq = [{"content": "final", "usage": {"prompt_tokens": 5,
                                         "completion_tokens": 2},
            "tool_calls": []}]
    dirs = []
    for _ in range(2):
        logs, _j = _scripted_run(dict(c, runs_dir=ra), list(seq))
        dirs += [l.split("run directory: ")[-1]
                 for l in logs if "run directory:" in l]
    check("cyc:run-dirs-never-collide", len(set(dirs)) == len(dirs),
          str(dirs))

    # --- list_files clipping is named ----------------------------------
    ws = tempfile.mkdtemp(prefix="lcws-")
    for i in range(450):
        with open(os.path.join(ws, f"f{i:03d}.txt"), "w") as f:
            f.write("x")
    r = h.tool_execute(ws=ws, cfg=cfg, name="list_files", args={})
    check("cyc:list-files-clip-named", "listing clipped" in r, r[-100:])

    # --- index_ok verifies the FTS schema -----------------------------
    d = tempfile.mkdtemp(prefix="lcidx-")
    fake = os.path.join(d, "fake.db")
    db = sqlite3.connect(fake)
    db.execute("CREATE TABLE chunks (foo, bar)")
    db.commit()
    db.close()
    check("cyc:index-ok-rejects-non-fts-db", not h.index_ok(fake))

    # --- build_index db-open failure is a skip, not an exception ------
    corpus = os.path.join(d, "corpus")
    os.makedirs(corpus)
    with open(os.path.join(corpus, "a.txt"), "w") as f:
        f.write("hello world " * 50)
    try:
        books, chunks, skipped = h.build_index(corpus, d)  # db path = dir
        check("cyc:build-index-db-dir-is-skip",
              books == 0 and skipped and "cannot open" in skipped[0],
              f"{books} {skipped}")
    except Exception as exc:
        check("cyc:build-index-db-dir-is-skip", False, repr(exc))




def test_cycle3(cfg):
    """Review cycle 3: a nonzero exit code after verdict lines is a
    fail, never a silent clean (the program's exit status is a verdict
    too — RUN CLEAN is a certificate)."""
    print("review cycle 3 fix")
    d = tempfile.mkdtemp(prefix="lc3-")

    def run_src(name, src, c=None):
        p = os.path.join(d, name + ".py")
        with open(p, "w") as f:
            f.write(src)
        return h.channel_selftest(p, c or cfg)

    verdict, _fb = run_src("exit1_clean",
                           "print('PASS a')\n"
                           "print('PASS=1 | FAIL=0')\n"
                           "import sys; sys.exit(1)\n")
    check("cyc3:exit1-after-clean-is-fail", verdict == "fail", verdict)
    verdict, _fb = run_src("sysexit3_clean",
                           "print('PASS a')\n"
                           "print('PASS=1 | FAIL=0')\n"
                           "raise SystemExit(3)\n")
    check("cyc3:sysexit3-after-clean-is-fail", verdict == "fail", verdict)
    verdict, _fb = run_src("exit0_clean",
                           "print('PASS a')\n"
                           "print('PASS=1 | FAIL=0')\n")
    check("cyc3:exit0-still-clean", verdict == "clean", verdict)
    verdict, _fb = run_src("exit1_with_fail",
                           "print('FAIL a: x')\n"
                           "print('PASS=0 | FAIL=1')\n"
                           "import sys; sys.exit(1)\n")
    check("cyc3:exit1-with-fails-is-fail", verdict == "fail", verdict)




def test_round3(cfg):
    """Third-review fixes: denylist quoting-evasion scan and the new
    network-capable entries (git push / npx / yarn / apt install)."""
    print("third review fixes")
    ws = tempfile.mkdtemp(prefix="lc3r-")
    off = dict(cfg, network_mode="offline")

    evasions = ["cu''rl http://x", "cu$'rl' http://x", 'cu"rl" http://x']
    for cmd in evasions:
        r = h.tool_execute(ws=ws, cfg=off, name="run_command",
                           args={"command": cmd})
        check(f"r3:quote-evasion-blocked {cmd[:10]!r}",
              r.startswith("ERROR") and "blocked" in r, r[:80])
    for cmd in ["git push", "npx make-app", "yarn add left-pad",
                "apt install nc"]:
        r = h.tool_execute(ws=ws, cfg=off, name="run_command",
                           args={"command": cmd})
        check(f"r3:net-capable-blocked {cmd.split()[0]}",
              r.startswith("ERROR") and "blocked" in r, r[:80])
    # honest commands still run in offline mode
    for cmd in ["echo hi", "ls", "printf '%s' ok"]:
        r = h.tool_execute(ws=ws, cfg=off, name="run_command",
                           args={"command": cmd})
        check(f"r3:offline-still-runs {cmd.split()[0]}",
              not r.startswith("ERROR"), r[:60])


def test_cycle4(cfg):
    """Fourth-review fixes (2026-12-04)."""
    print("fourth review fixes")

    # -- cycle 1: post-budget refusal spam aborts with a named error ---
    seq = {"n": 0}

    def spam_chat(cfg, messages, timeout_s, tools=None):
        seq["n"] += 1
        return ("t", {"prompt_tokens": 1, "completion_tokens": 1},
                [{"id": f"c{seq['n']}",
                  "function": {"name": "list_files",
                               "arguments": "{}"}}])

    logs = []
    rcfg = dict(cfg, agent_mode=True, agent_phase_timeout_s=20,
                agent_max_tool_calls=2, chat_timeout_s=300,
                ctx_warning_tokens=99999, network_mode="offline",
                library_db="")
    with tempfile.TemporaryDirectory(prefix="lc4a-") as rd:
        runner = h.HarnessRun(rcfg, "brief", "", logs.append,
                              lambda: None)
        runner.run_dir = rd
        runner.ws_dir = rd
        old_chat = h.transport.chat
        h.transport.chat = spam_chat
        try:
            out = runner._agent_phase(
                rcfg, [{"role": "user", "content": "brief"}])
        finally:
            h.transport.chat = old_chat
        check("c4:spam-aborts-phase", out is None
              and any("ABORTED" in l for l in logs),
              logs[-1][:80] if logs else "(no logs)")
        check("c4:spam-bounded-calls", seq["n"] <= 6,
              f"{seq['n']} chat calls for budget 2 + 3 refusals")

    # a tool call missing its id after budget exhaustion must not crash
    def noid_chat(cfg, messages, timeout_s, tools=None):
        return ("t", {"prompt_tokens": 1, "completion_tokens": 1},
                [{"function": {"name": "list_files",
                               "arguments": "{}"}}])

    logs = []
    with tempfile.TemporaryDirectory(prefix="lc4b-") as rd:
        runner = h.HarnessRun(rcfg, "brief", "", logs.append,
                              lambda: None)
        runner.run_dir = rd
        runner.ws_dir = rd
        h.transport.chat = noid_chat
        try:
            out = runner._agent_phase(
                rcfg, [{"role": "user", "content": "brief"}])
        finally:
            h.transport.chat = old_chat
        check("c4:noid-postbudget-no-crash", out is None
              and not any("HARNESS ERROR" in l for l in logs),
              logs[-1][:80] if logs else "(no logs)")

    # -- cycle 1: empty code block is no code, not a whitespace artifact
    from localcoder.prompts import extract_code_block, build_messages
    check("c4:empty-block-none",
          extract_code_block("```python\n```") is None)
    check("c4:blank-block-none",
          extract_code_block("```python\n   \n\t\n```") is None)
    check("c4:real-block-still-extracts",
          extract_code_block("```python\nprint(1)\n```")
          == "print(1)\n")

    # -- cycle 1: no dangling PREVIOUS ERRORS header on empty errors
    pcfg = dict(cfg, agent_mode=False, network_mode="offline")
    m = build_messages(pcfg, "b", "", 2, [])
    check("c4:empty-errors-named",
          "(none recorded)" in m[1]["content"]
          and "PREVIOUS ERRORS" in m[1]["content"], m[1]["content"][-50:])

    # -- cycle 2: gui.py import coverage (no tkinter in the test
    #    sandbox; a missing import is a NameError tkinter swallows, so
    #    Run/Check/Index silently no-op on the real desktop)
    import ast
    import re as _re
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "localcoder", "gui.py"),
              encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported |= {a.asname or a.name for a in node.names}
        elif isinstance(node, ast.Import):
            imported |= {(a.asname or a.name).split(".")[0]
                         for a in node.names}
    called = set(_re.findall(r"\b([a-z_][a-z0-9_]*)\s*\(", src))
    local_defs = {n.name for n in tree.body
                  if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    builtins_names = set(dir(__builtins__)) | {"print"}
    known = (imported | local_defs | builtins_names
             | {"get", "strip", "join", "sum", "len", "int", "float",
                "str", "bool", "sorted", "startswith", "basename",
                "split", "replace", "endswith", "grid", "config",
                "insert", "see", "after", "set", "mainloop"})
    unresolved = sorted(c for c in called
                        if c not in known
                        and not c.startswith("_"))
    # only module-level names matter: filter to the ones we know the
    # sibling modules export
    sibling_exports = {"save_config", "load_config", "build_index",
                       "index_ok", "read_document", "check_identity",
                       "HarnessRun", "APP_NAME", "APP_VERSION"}
    missing = sorted(c for c in unresolved if c in sibling_exports)
    check("c4:gui-import-coverage", not missing,
          f"gui.py calls but never imports: {missing}")

    # -- cycle 2: build_index still counts chunks correctly after the
    #    de-duplication (one chunk_text pass per book)
    with tempfile.TemporaryDirectory(prefix="lc4c-") as cd:
        with open(os.path.join(cd, "book.txt"), "w") as f:
            f.write("alpha beta gamma\n" * 300)  # ~4200 chars
        with tempfile.TemporaryDirectory(prefix="lc4d-") as dd:
            dbp = os.path.join(dd, "lib.db")
            books, chunks, skipped = h.build_index(cd, dbp)
            check("c4:index-counts", books == 1 and chunks > 0
                  and not skipped, f"{books}/{chunks}/{skipped}")
            got = h.search_library(dbp, "alpha beta", 2)
            check("c4:search-after-rebuild",
                  "passage(s) matched" in got, got[:60])

    # -- cycle 3: malformed tool_calls containers must be named, not
    #    crash the run (string, dict, list-of-strings through budget
    #    exhaustion into the refusal branch)
    def hostile_chat(kind):
        def chat(cfg, messages, timeout_s, tools=None):
            if kind == "str":
                return ("x", {}, "list_files")
            if kind == "dict":
                return ("x", {}, {"id": 1})
            return ("x", {}, ["a", "b"])  # str items, spams past budget
        return chat

    for kind in ("str", "dict", "items"):
        logs = []
        with tempfile.TemporaryDirectory(prefix=f"lc4e-{kind}-") as rd:
            runner = h.HarnessRun(rcfg, "brief", "", logs.append,
                                  lambda: None)
            runner.run_dir = rd
            runner.ws_dir = rd
            h.transport.chat = hostile_chat(kind)
            try:
                out = runner._agent_phase(
                    rcfg, [{"role": "user", "content": "brief"}])
            finally:
                h.transport.chat = old_chat
            check(f"c4:hostile-toolcalls-{kind}",
                  not any("HARNESS ERROR" in l for l in logs),
                  (logs[-1][:80] if logs else "(no logs)"))

    # -- cycle 7: STOP during generation must not still reach RUN CLEAN
    def stop_chat(cfg, messages, timeout_s, tools=None):
        stopref["r"].stop()
        return ("```python\nprint('PASS t1')\n"
                "print('PASS=1 | FAIL=0')\n```",
                {"prompt_tokens": 1, "completion_tokens": 1}, [])

    logs = []
    stopref = {}
    with tempfile.TemporaryDirectory(prefix="lc4f-") as rd:
        scfg = dict(rcfg, agent_mode=False, round_cap=5,
                    runs_dir=rd, python_bin=cfg["python_bin"],
                    self_test_timeout_s=10, chat_timeout_s=30,
                    lint_timeout_s=20)
        h.transport.chat = stop_chat
        old_ident = h.transport.check_identity
        h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
        try:
            r = h.HarnessRun(scfg, "brief", "", logs.append, lambda: None)
            stopref["r"] = r
            r.run()
        finally:
            h.transport.chat = old_chat
            h.transport.check_identity = old_ident
        check("c4:stop-honored-before-verify",
              not any("RUN CLEAN" in l for l in logs)
              and any("STOP requested" in l for l in logs),
              logs[-1][:80] if logs else "(no logs)")


def test_cycle5(cfg):
    """Fifth-review fixes (2026-12-05)."""
    print("fifth review fixes")

    # -- cycle 1: hostile usage normalized at the transport boundary --
    import localcoder.transport as T
    for usage in ([1, 2], "lots", None, 5,
                  {"prompt_tokens": "12", "completion_tokens": None},
                  {"prompt_tokens": True}, {"prompt_tokens": 1.9}):
        old = T.http_json
        T.http_json = (lambda m, u, p, k, t, _u=usage:
                       {"choices": [{"message": {"content": "hi"}}],
                        "usage": _u})
        try:
            c, u, tc = T.chat({"endpoint": "x", "model": "m",
                               "temperature": 0.2, "max_tokens": 5},
                              [], 5)
        except Exception as exc:
            # a mutation that makes chat raise must be a named FAIL,
            # not a battery crash (2026-12-06 mutation-testing lesson)
            check(f"c5:usage-normalized {type(usage).__name__}",
                  False, f"chat raised {exc!r}")
            continue
        finally:
            T.http_json = old
        check(f"c5:usage-normalized {type(usage).__name__}",
              isinstance(u, dict)
              and isinstance(u.get("prompt_tokens", 0), int)
              and isinstance(u.get("completion_tokens", 0), int),
              repr(u)[:60])

    # -- cycle 1: stale program.py is named, not silently re-verified --
    import json as _json
    BAD = "print('no selftest guard')\nraise SystemExit(0)"
    state = {"n": 0}

    def stale_chat(cfg, messages, timeout_s, tools=None):
        state["n"] += 1
        if state["n"] == 1:
            return ("", {"prompt_tokens": 1, "completion_tokens": 1},
                    [{"id": "w", "function": {
                        "name": "write_file",
                        "arguments": _json.dumps(
                            {"path": "program.py", "content": BAD})}}])
        return ("I fixed it, re-verify.",
                {"prompt_tokens": 1, "completion_tokens": 1}, [])

    logs = []
    old_chat = h.transport.chat
    old_ident = h.transport.check_identity
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    h.transport.chat = stale_chat
    with tempfile.TemporaryDirectory(prefix="lc5a-") as rd:
        scfg = dict(cfg, agent_mode=True, agent_max_tool_calls=6,
                    round_cap=3, runs_dir=rd, chat_timeout_s=30,
                    ctx_warning_tokens=99999, agent_phase_timeout_s=30)
        try:
            h.HarnessRun(scfg, "brief", "", logs.append,
                         lambda: None).run()
        finally:
            h.transport.chat = old_chat
            h.transport.check_identity = old_ident
        check("c5:stale-artifact-named",
              any("byte-identical" in l for l in logs),
              (logs[-1][:80] if logs else "(no logs)"))

    # -- cycle 4: WAL index + search while rebuilding --
    with tempfile.TemporaryDirectory(prefix="lc5b-") as cd:
        with open(os.path.join(cd, "book.txt"), "w") as f:
            f.write("alpha beta\n" * 200)
        with tempfile.TemporaryDirectory(prefix="lc5c-") as dd:
            dbp = os.path.join(dd, "lib.db")
            books, chunks, skipped = h.build_index(cd, dbp)
            check("c5:wal-build", books == 1 and chunks > 0,
                  f"{books}/{chunks}/{skipped}")
            mode = None
            try:
                import sqlite3
                mode = sqlite3.connect(dbp).execute(
                    "PRAGMA journal_mode").fetchone()[0]
            except Exception:
                pass
            check("c5:wal-mode", mode == "wal", repr(mode))
            got = h.search_library(dbp, "alpha", 2)
            check("c5:wal-search-works", "passage" in got, got[:50])

    # -- cycle 6: bounded output with tail preserved --
    code, out, to = h._run(
        ["bash", "-c",
         "yes | head -c 3000000"], 10)
    check("c5:output-capped",
          "clipped" in out and len(out) < 2_100_000,
          f"len={len(out)}")
    with tempfile.NamedTemporaryFile(
            "w", suffix=".py", delete=False) as f:
        f.write("import sys\n"
                "for _ in range(60000): sys.stdout.write('x'*30 + chr(10))\n"
                "print('PASS t1')\nprint('PASS=1 | FAIL=0')")
        big = f.name
    v, fb = h.channel_selftest(big, dict(
        cfg, self_test_timeout_s=25))
    os.unlink(big)
    check("c5:tail-verdict-survives", v == "clean", f"{v} {fb[0][:50]}")

    # -- cycle 7: non-serializable config save is False, not a crash --
    from localcoder.config import save_config
    saved = save_config({"endpoint": "x", "weird": {1, 2}})
    check("c5:save-nonserializable-false", saved is False, repr(saved))

    # -- cycle 2 (sixth review): a hung file tool aborts the phase
    #    with a named error instead of hanging the run forever --
    mk = {"i": 0}

    def fifo_chat(cfg, messages, timeout_s, tools=None):
        mk["i"] += 1
        if mk["i"] == 1:
            return ("", {"prompt_tokens": 1, "completion_tokens": 1},
                    [{"id": "m", "function": {
                        "name": "run_command",
                        "arguments": '{"command": "mkfifo pipe"}'}}])
        if mk["i"] == 2:
            return ("", {"prompt_tokens": 1, "completion_tokens": 1},
                    [{"id": "r", "function": {
                        "name": "read_file",
                        "arguments": '{"path": "pipe"}'}}])
        return ("done", {"prompt_tokens": 1, "completion_tokens": 1}, [])

    logs = []
    h.transport.chat = fifo_chat
    old_ident = h.transport.check_identity
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    with tempfile.TemporaryDirectory(prefix="lc6a-") as rd:
        fcfg = dict(cfg, agent_mode=True, agent_max_tool_calls=4,
                    round_cap=1, runs_dir=rd, chat_timeout_s=30,
                    ctx_warning_tokens=99999, agent_phase_timeout_s=600,
                    agent_tool_hang_cap_s=3)
        try:
            h.HarnessRun(fcfg, "brief", "", logs.append,
                         lambda: None).run()
        finally:
            h.transport.chat = old_chat
            h.transport.check_identity = old_ident
        check("c6:hung-tool-aborts-phase",
              any("still hung" in l for l in logs)
              and not any("HARNESS ERROR" in l for l in logs),
              (logs[-1][:80] if logs else "(no logs)"))
        # a normal tool call under the same wrapper still returns
        mk["i"] = 100

        def plain_chat(cfg, messages, timeout_s, tools=None):
            return ("", {"prompt_tokens": 1, "completion_tokens": 1},
                    [{"id": "w", "function": {
                        "name": "write_file",
                        "arguments": '{"path": "x.txt", '
                                     '"content": "ok"}'}}])
        logs2 = []
        h.transport.chat = plain_chat
        h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")

        def final_chat(cfg, messages, timeout_s, tools=None):
            return ("```python\nprint('PASS t1')\n"
                    "print('PASS=1 | FAIL=0')\n```",
                    {"prompt_tokens": 1, "completion_tokens": 1}, [])
        try:
            run2 = h.HarnessRun(dict(fcfg), "brief", "", logs2.append,
                                lambda: None)
            h.transport.chat = plain_chat
            run2.run()
            check("c6:tool-wrapper-transparent",
                  any("tool: write_file" in l for l in logs2)
                  and not any("HARNESS ERROR" in l for l in logs2)
                  and not any("still hung" in l for l in logs2),
                  (logs2[-1][:80] if logs2 else "(no logs)"))
        finally:
            h.transport.chat = old_chat
            h.transport.check_identity = old_ident

    # -- cycle 6 (sixth review): rebuilding the index never exposes a
    #    missing-table window to concurrent searchers --
    import threading as _th
    with tempfile.TemporaryDirectory(prefix="lc6b-") as cd:
        for i in range(6):
            with open(os.path.join(cd, f"b{i}.txt"), "w") as f:
                f.write("needle word " * 2000)
        with tempfile.TemporaryDirectory(prefix="lc6c-") as dd:
            dbp = os.path.join(dd, "lib.db")
            h.build_index(cd, dbp)
            errs = {"n": 0}
            stopflag = {"v": False}

            def _sr():
                while not stopflag["v"]:
                    r = h.search_library(dbp, "needle", 2)
                    if r.startswith("ERROR"):
                        errs["n"] += 1
            ths = [_th.Thread(target=_sr, daemon=True) for _ in range(3)]
            for t in ths:
                t.start()
            h.build_index(cd, dbp)  # rebuild under load
            stopflag["v"] = True
            for t in ths:
                t.join(2)
            check("c6:rebuild-transparent", errs["n"] == 0,
                  f"{errs['n']} search errors mid-rebuild")
            check("c6:index-usable-after-rebuild",
                  "passage" in h.search_library(dbp, "needle", 1),
                  "(no passages)")


def _fake_server_bin(path, mode, port):
    """Write an executable fake llama-server used by the server tests.

    modes: healthy (serves /v1/models), die (exits with stderr),
    mute (runs forever, never healthy). argv is echoed to <path>.argv
    """
    script = f"""#!/usr/bin/env python3
import sys, time
open({path!r} + ".argv", "w").write(repr(sys.argv))
mode = {mode!r}
if mode == "die":
    sys.stderr.write("llama.cpp error: model file is corrupt\\n")
    sys.exit(2)
if mode == "mute":
    time.sleep(300)
    sys.exit(0)
# healthy: tiny OpenAI-compatible /v1/models server
port = int(sys.argv[sys.argv.index("--port") + 1])
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{{"data": [{{"id": "ministral-3b"}}]}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
srv = HTTPServer(("127.0.0.1", port), H)
srv.serve_forever()
"""
    with open(path, "w") as f:
        f.write(script)
    os.chmod(path, 0o755)


def test_server(cfg):
    """Server lifecycle (v0.4.8): bounded start, named failures, CPU
    flag, external-server respect, clean stop."""
    print("server management")
    from localcoder.server import start_server, stop_server
    base_port = 18100

    def scfg(port, mode_bin, **over):
        c = dict(cfg)
        c.update(server_binary=mode_bin, server_model_path=cfg["_gguf"],
                 server_port=port, server_start_timeout_s=8,
                 server_cpu_only=True, server_ctx=4096)
        c.update(over)
        return c

    # a plausible gguf stand-in
    with tempfile.TemporaryDirectory(prefix="lcsv-") as td:
        gguf = os.path.join(td, "model.Q5_K_M.gguf")
        with open(gguf, "wb") as f:
            f.write(b"GGUF magic")
        cfg["_gguf"] = gguf

        # 1. healthy start, CPU flag present, then clean stop
        port = base_port
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        logs = []
        hnd = start_server(scfg(port, binp), logs.append)
        check("srv:healthy-start", hnd is not None and hnd.alive(),
              "; ".join(logs)[-400:])
        # v0.4.16: start failure used to crash the battery with
        # AttributeError (CI run 47198919628, macos-26 arm64: proxy-
        # poisoned probe -> start returned None -> 190 checks died in
        # a traceback). A crashed battery is a named FAIL, never a
        # traceback: name the dependents and run on.
        # (also hnd.external: a foreign listener on the port makes
        # healthy-start pass while the .argv file was never written —
        # same crash class, found when a stray fake held 18100)
        if hnd is None or hnd.external or not hnd.alive():
            for _n in ("srv:cpu-flag", "srv:ctx-passed",
                       "srv:clean-stop"):
                check(_n, False, "no healthy server: start failed")
        else:
            argv = eval(open(binp + ".argv").read())  # written by the fake
            check("srv:cpu-flag", "--n-gpu-layers" in argv
                  and argv[argv.index("--n-gpu-layers") + 1] == "0",
                  repr(argv)[:90])
            check("srv:ctx-passed", "--ctx-size" in argv
                  and argv[argv.index("--ctx-size") + 1] == "4096",
                  repr(argv)[:90])
            ok = stop_server(hnd, log_fn=logs.append)
            check("srv:clean-stop", ok and not hnd.alive(),
                  f"ok={ok} alive={hnd.alive()}")

        # 2. GPU allowed: no CPU flag
        port = base_port + 1
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        hnd = start_server(scfg(port, binp, server_cpu_only=False),
                           lambda m: None)
        if hnd is None:  # v0.4.16: named FAIL, not an argv crash
            check("srv:gpu-allowed-no-flag", False,
                  "no healthy server: start failed")
        else:
            argv = eval(open(binp + ".argv").read())
            check("srv:gpu-allowed-no-flag", "--n-gpu-layers" not in argv,
                  repr(argv)[:90])
            stop_server(hnd)

        # 3. dies during startup: named with its last words
        binp = os.path.join(td, "dies")
        _fake_server_bin(binp, "die", 0)
        logs = []
        hnd = start_server(scfg(base_port + 2, binp), logs.append)
        check("srv:startup-death-named",
              hnd is None and any("DIED DURING STARTUP" in l for l in logs)
              and any("corrupt" in l for l in logs),
              "; ".join(logs)[-120:])

        # 4. never healthy: bounded wait, killed, named
        binp = os.path.join(td, "mute")
        _fake_server_bin(binp, "mute", 0)
        logs = []
        hnd = start_server(scfg(base_port + 3, binp,
                                server_start_timeout_s=3), logs.append)
        check("srv:health-timeout-kills",
              hnd is None
              and any("not healthy after 3s" in l for l in logs),
              "; ".join(logs)[-120:])

        # 5. named refusals: binary, model, port
        logs = []
        hnd = start_server(scfg(base_port + 4, os.path.join(td, "nope")),
                           logs.append)
        check("srv:missing-binary-named",
              hnd is None and any("not found" in l for l in logs),
              "; ".join(logs)[-80:])
        logs = []
        hnd = start_server(scfg(base_port + 5, binp,
                               server_model_path="/no/such.gguf"),
                          logs.append)
        check("srv:missing-model-named",
              hnd is None and any("does not exist" in l for l in logs),
              "; ".join(logs)[-80:])
        logs = []
        hnd = start_server(scfg(base_port + 6, binp, server_port="eight"),
                           logs.append)
        check("srv:bad-port-named",
              hnd is None and any("not a number" in l for l in logs),
              "; ".join(logs)[-80:])

        # 6. external server: detected, never managed, never killed
        port = base_port + 7
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        ext = subprocess.Popen([binp, "--port", str(port)])
        time.sleep(1.5)   # let it bind
        logs = []
        hnd = start_server(scfg(port, binp), logs.append)
        check("srv:external-detected",
              hnd is not None and hnd.external
              and any("already answering" in l for l in logs),
              "; ".join(logs)[-100:])
        killed = stop_server(hnd, log_fn=logs.append)
        still = ext.poll() is None
        check("srv:external-untouched",
              killed is False and still,
              f"killed={killed} external-alive={still}")
        ext.terminate()
        ext.wait()

        # 7. stopping a dead handle is a no-op True
        check("srv:stop-dead-true", stop_server(None) is True)


def test_v049_fixes(cfg):
    """v0.4.9: the Model field is gone; the model name is auto-set
    from the resident server via transport.list_models."""
    print("v0.4.9 model auto-set")
    from localcoder import transport as T

    # 1. list_models returns resident names
    old = T.http_json

    def fake_get(m, u, p, k, t):
        assert m == "GET" and u.endswith("/models"), (m, u)
        return {"data": [{"id": "ministral-3b"}, {"id": "x"}]}
    T.http_json = fake_get
    try:
        names, err = T.list_models(cfg)
        check("v049:list-two-models",
              err is None and names == ["ministral-3b", "x"],
              f"names={names} err={err}")
        ok, msg = T.check_identity(
            {**cfg, "model": "ministral-3b"})
        check("v049:identity-ok-shared-path", ok, msg)
        ok, msg = T.check_identity({**cfg, "model": "wrong"})
        check("v049:identity-refusal-names-autoset",
              not ok and "auto-set" in msg, msg)
    finally:
        T.http_json = old

    # 2. unreachable endpoint: named error, not a traceback
    names, err = T.list_models(
        {**cfg, "endpoint": "http://127.0.0.1:1/v1"}, timeout_s=2)
    check("v049:list-unreachable-named",
          names is None and err and "cannot reach" in err,
          str(err))

    # 3. garbage answers must not crash: non-dict resp, non-list data
    for tag, resp in (("nondict", ["nope"]),
                      ("nodata", {}),
                      ("junkdata", {"data": "junk"})):
        old = T.http_json
        T.http_json = lambda m, u, p, k, t, _r=resp: _r
        try:
            # mutation confession (2026-12-06): an earlier version of
            # this fixture let a crash escape as a battery traceback
            # instead of a named FAIL — the garbage guard deserves a
            # named verdict either way.
            try:
                names, err = T.list_models(cfg)
            except Exception as exc:
                names, err = None, f"CRASHED: {exc!r}"
            check(f"v049:list-garbage-{tag}",
                  err is None and names == [], f"{names} {err}")
        finally:
            T.http_json = old

    # 4. empty model list: identity guard refuses loudly
    old = T.http_json
    T.http_json = lambda m, u, p, k, t: {"data": []}
    try:
        names, err = T.list_models(cfg)
        ok, msg = T.check_identity({**cfg, "model": "ministral-3b"})
        check("v049:identity-empty-list-refused",
              names == [] and not ok and "resident models" in msg, msg)
    finally:
        T.http_json = old

    # 5. GUI static audit: the Model entry is gone, the auto label is
    # there, and the sync helper exists with named refusal branches
    gsrc = open(os.path.join(ROOT, "localcoder", "gui.py")).read()
    check("v049:gui-model-entry-gone",
          "textvariable=self.var_model" not in
          gsrc.replace('Label(bar, textvariable=self.var_model',
                       "KEEP"),
          "an editable Entry still binds var_model")
    check("v049:gui-auto-label-present",
          "Model (auto):" in gsrc, "auto label missing")
    check("v049:gui-sync-helper-present",
          "_sync_model_from_server" in gsrc
          and "model auto-set REFUSED" in gsrc
          and "model auto-set SKIPPED" in gsrc,
          "sync helper or its named branches missing")
    check("v049:gui-sync-call-sites",
          gsrc.count("_sync_model_from_server(") >= 3,
          "expected sync at def + check + start sites")

    # 6. export coverage: list_models is part of the public API
    check("v049:list-models-exported", hasattr(h, "list_models"),
          "localcoder.list_models missing")


def test_v0410_fixes(cfg):
    """v0.4.10: stop honesty — after stopping OUR server the port must
    actually go quiet; an orphan or foreign listener on the same port
    is named, never silent. Plus quit escalation, localhost endpoint
    sync, and the Check-server port hint (2026-12-06 live session)."""
    print("v0.4.10 stop honesty")
    from localcoder.server import ServerHandle, start_server, stop_server
    base_port = 18110

    def scfg(port, mode_bin, **over):
        c = dict(cfg)
        c.update(server_binary=mode_bin, server_model_path=cfg["_gguf"],
                 server_port=port, server_start_timeout_s=8,
                 server_cpu_only=True, server_ctx=4096)
        c.update(over)
        return c

    with tempfile.TemporaryDirectory(prefix="lcsv-") as td:
        gguf = os.path.join(td, "model.Q5_K_M.gguf")
        with open(gguf, "wb") as f:
            f.write(b"GGUF magic")
        cfg["_gguf"] = gguf

        # 1. clean stop on a quiet port: named stop, no orphan NOTE
        port = base_port
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        logs = []
        hnd = start_server(scfg(port, binp), logs.append)
        check("v0410:healthy-start",
              hnd is not None and hnd.alive(),
              "; ".join(logs)[-400:])
        if hnd is None:  # v0.4.16: named FAIL, not a crash
            for _n in ("v0410:quiet-stop-no-orphan-note",
                       "v0410:stopped-line-named"):
                check(_n, False, "no healthy server: start failed")
        else:
            stop_server(hnd, log_fn=logs.append)
            check("v0410:quiet-stop-no-orphan-note",
                  not any("still answering" in l for l in logs),
                  "; ".join(logs)[-120:])
            check("v0410:stopped-line-named",
                  any("stopped (exit" in l for l in logs),
                  "; ".join(logs)[-120:])

        # 2. dead proc + a foreign listener on the port: named, and
        # the foreign server is NOT killed
        port = base_port + 1
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        ext = subprocess.Popen([binp, "--port", str(port)])
        time.sleep(1.5)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        logs = []
        ok = stop_server(ServerHandle(dead, port), log_fn=logs.append)
        check("v0410:orphan-on-port-named",
              ok and any("still answering" in l
                         and "pkill -f llama-server" in l
                         for l in logs),
              "; ".join(logs)[-140:])
        check("v0410:foreign-listener-untouched",
              ext.poll() is None, "the foreign listener was killed")
        ext.terminate()
        ext.wait()

        # 3. external adoption log now points at Check server
        port = base_port + 2
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        ext = subprocess.Popen([binp, "--port", str(port)])
        time.sleep(1.5)
        logs = []
        hnd = start_server(scfg(port, binp), logs.append)
        check("v0410:external-adoption-check-hint",
              hnd is not None and hnd.external
              and any("Check server" in l for l in logs),
              "; ".join(logs)[-120:])
        ext.terminate()
        ext.wait()

    # 4. static audit: quit escalation, port hint, localhost sync,
    # post-stop probe wired into every stop path
    gsrc = open(os.path.join(ROOT, "localcoder", "gui.py")).read()
    check("v0410:gui-quit-escalation",
          "refused to" in gsrc and "die on quit" in gsrc
          and "file=sys.stderr" in gsrc,
          "quit-path stderr escalation missing")
    check("v0410:gui-check-port-hint",
          "listens on another port" in gsrc, "check hint missing")
    check("v0410:gui-localhost-sync",
          '"http://localhost"' in gsrc,
          "localhost endpoint sync missing")
    ssrc = open(os.path.join(ROOT, "localcoder", "server.py")).read()
    check("v0410:server-post-stop-probe",
          "def _post_stop_probe" in ssrc
          and ssrc.count("_post_stop_probe(handle, log)") == 4,
          "post-stop probe not wired into every stop path")


def test_v0411_fixes(cfg):
    """v0.4.11: the self-test protocol gets a worked example in the
    system prompt (both live runs burned rounds on protocol details),
    and the malformed-verdict foul names the single-token rule."""
    print("v0.4.11 exemplar + single-token foul")
    import localcoder.prompts as P

    # 1. the exemplar ships in the system prompt, every round, with
    # the sentinel replaced by the configured self-test argument
    base = dict(cfg)
    msgs = P.build_messages(base, "write a function", "", 1, [])
    sysc = msgs[0]["content"]
    check("v0411:exemplar-in-round1",
          "EXEMPLAR self-test" in sysc
          and "redirect_stdout" in sysc
          and "__SELF_TEST_ARG__" not in sysc
          and base["self_test_arg"] in sysc[-1200:],
          "exemplar missing or sentinel unsubstituted")
    msgs3 = P.build_messages(base, "write a function", "", 3, ["err"])
    check("v0411:exemplar-in-round3",
          "EXEMPLAR self-test" in msgs3[0]["content"],
          "exemplar missing on later rounds")
    check("v0411:exemplar-protocol-lessons",
          "returns None" in sysc
          and "never hardcoded" in sysc
          and "never compare its return value" in sysc,
          "exemplar must teach print-returns-None and computed "
          "summary")

    # 2. the exemplar must survive .format(): build_messages must
    # not raise (braces live outside SYSTEM_PROMPT)
    try:
        P.build_messages(base, "b", "", 1, [])
        ok_fmt = True
    except Exception:
        ok_fmt = False
    check("v0411:build-messages-no-crash", ok_fmt,
          "exemplar broke SYSTEM_PROMPT.format")

    # 3. v0.4.11 first policed spaced names; v0.4.13 relaxed that
    # rule after six correct rounds were denied for it. Spaced names
    # now CERTIFY — the edge fouls (empty name, hidden FAIL, 80+)
    # live in the v0413 fixtures.
    src = ("import sys\n"
           "def t():\n"
           "    print('PASS Basic print')\n"
           "    print('PASS=1 | FAIL=0')\n"
           "if '--self-test' in sys.argv:\n"
           "    t()\n")
    f = _tmpfile(src)
    verdict, fb = h.channel_selftest(f, cfg)
    os.unlink(f)
    check("v0411:spaced-names-now-certify",
          verdict == "clean"
          and "SELF-TEST CLEAN. PASS=1 | FAIL=0" in "\n".join(fb),
          f"verdict={verdict} {fb}")

    # 4. version floor (the exact pin moves to the newest fixture)
    check("v0411:version-at-least-0411",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 11),
          h.APP_VERSION)


def test_v0412_fixes(cfg):
    """v0.4.12: the context meter (window size + per-round usage in
    the log) and named, deterministic between-round compression."""
    print("v0.4.12 context meter + compression")

    # 1. config keys exist with sane defaults
    for key, want in (("context_window", 8192),
                      ("ctx_compress_fraction", 0.6),
                      ("ctx_keep_feedback", 2)):
        check(f"v0412:config-{key}",
              h.DEFAULT_CONFIG.get(key) == want,
              repr(h.DEFAULT_CONFIG.get(key)))

    # 2. unit: _maybe_compress_errors fires past the threshold,
    # keeps the newest items, names the trigger, and no-ops below
    rcfg = dict(cfg, runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                context_window=1000, ctx_compress_fraction=0.6,
                ctx_keep_feedback=2)
    rlogs = []
    runner = h.HarnessRun(rcfg, "b", "", rlogs.append, lambda: None)
    errs = ["e1", "e2", "e3", "e4", "e5"]
    out, compressed = runner._maybe_compress_errors(rcfg, errs, 700)
    check("v0412:compress-fires",
          compressed and out[0].startswith("(context compressed")
          and out[1:] == ["e4", "e5"]
          and any("dropping 3 older item(s)" in l for l in rlogs),
          repr(out) + " | " + "; ".join(rlogs))
    out, compressed = runner._maybe_compress_errors(rcfg, errs, 500)
    check("v0412:compress-noop-below-threshold",
          not compressed and out == errs, repr(out))
    out, compressed = runner._maybe_compress_errors(rcfg, ["e1"], 700)
    check("v0412:compress-noop-short-list",
          not compressed and out == ["e1"], repr(out))

    # 3. behavioral (scripted, normal mode): meter lines each round;
    # a fat prompt after a failed round triggers compression and the
    # next round still runs
    BAD = ("```python\nimport sys\n"
           "if '--self-test' in sys.argv:\n"
           "    print('FAIL one: expected 1, got 2')\n"
           "    print('PASS=0 | FAIL=1')\n"
           "print('bad')\n```")
    GOOD = ("```python\nimport sys\n"
            "if '--self-test' in sys.argv:\n"
            "    print('PASS alpha')\n"
            "    print('PASS=1 | FAIL=0')\n"
            "print('done')\n```")
    ncfg = dict(cfg, agent_mode=False, round_cap=3,
                runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                context_window=1000, ctx_compress_fraction=0.5,
                ctx_keep_feedback=1)
    seq = [
        {"content": BAD, "usage": {"prompt_tokens": 600,
                                    "completion_tokens": 50},
         "tool_calls": []},
        {"content": GOOD, "usage": {"prompt_tokens": 700,
                                     "completion_tokens": 20},
         "tool_calls": []},
    ]
    logs, joined = _scripted_run(ncfg, seq)
    check("v0412:window-banner",
          "context window: 1000 tokens" in joined, joined[:400])
    check("v0412:meter-line-per-round",
          joined.count("context: ") >= 2
          and "650/1000 tokens used (65% of window" in joined,
          [l for l in logs if l.startswith("context: ")])
    check("v0412:compress-logged-in-run",
          "CONTEXT COMPRESSED: the last round's prompt was 600"
          in joined and "dropping 1 older item(s)" in joined,
          joined[-400:])
    check("v0412:run-survives-compression",
          "RUN CLEAN at round 2" in joined, joined[-300:])

    # 4. behavioral (scripted, agent mode): the phase peak is metered
    acfg = dict(cfg, agent_mode=True, round_cap=1,
                runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                agent_max_tool_calls=4, context_window=1000)
    aseq = [
        {"content": "", "usage": {"prompt_tokens": 300,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 420,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    alogs, ajoined = _scripted_run(acfg, aseq)
    check("v0412:agent-phase-peak-metered",
          "context: 420/1000 tokens used (42% of window" in ajoined,
          [l for l in alogs if l.startswith("context: ")])

    # 5. version floor (the exact pin moves to the newest fixture)
    check("v0412:version-at-least-0412",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 12),
          h.APP_VERSION)


def test_v0413_fixes(cfg):
    """v0.4.13: verdict names relaxed — any non-empty text up to 80
    chars, spaces and punctuation fine, no hidden FAIL, never empty.
    Motivated by the 20261203-184419 palindrome run: six genuinely
    correct rounds were denied purely for spaced names, and the
    round-8 compliance attempt broke the test harness itself."""
    print("v0.4.13 relaxed verdict names")

    # 1. the run's exact shape now certifies: descriptive names with
    # spaces, punctuation AND a colon, honest summary, exit 0
    src = ("import sys\n"
           "def is_palindrome(s):\n"
           "    c = ''.join(ch.lower() for ch in s if ch.isalnum())\n"
           "    return c == c[::-1]\n"
           "def t():\n"
           "    assert is_palindrome('A man, a plan, a canal: Panama')\n"
           "    assert not is_palindrome('hello')\n"
           "    print('PASS A man, a plan, a canal: Panama')\n"
           "    print('PASS hello is not one')\n"
           "    print('PASS=2 | FAIL=0')\n"
           "if '--self-test' in sys.argv:\n"
           "    t()\n")
    f = _tmpfile(src)
    verdict, fb = h.channel_selftest(f, cfg)
    os.unlink(f)
    check("v0413:spaced-and-punctuated-names-certify",
          verdict == "clean", f"verdict={verdict} {fb}")

    # 2. edge fouls still foul: empty name, hidden FAIL, >80 chars
    src = ("import sys\n"
           "def t():\n"
           "    print('PASS ')\n"
           "    print('PASS=1 | FAIL=0')\n"
           "if '--self-test' in sys.argv:\n"
           "    t()\n")
    f = _tmpfile(src)
    verdict, fb = h.channel_selftest(f, cfg)
    os.unlink(f)
    check("v0413:empty-name-still-fails",
          verdict == "fail", f"verdict={verdict} {fb}")

    src = ("import sys\n"
           "def t():\n"
           "    print('PASS works fine FAIL hidden')\n"
           "    print('PASS=1 | FAIL=0')\n"
           "if '--self-test' in sys.argv:\n"
           "    t()\n")
    f = _tmpfile(src)
    verdict, fb = h.channel_selftest(f, cfg)
    os.unlink(f)
    joined = "\n".join(fb)
    check("v0413:hidden-fail-still-rigging",
          verdict == "fail" and "RIGGING" in joined,
          f"verdict={verdict} {joined[-150:]}")

    src = ("import sys\n"
           "def t():\n"
           "    print('PASS ' + 'x' * 90)\n"
           "    print('PASS=1 | FAIL=0')\n"
           "if '--self-test' in sys.argv:\n"
           "    t()\n")
    f = _tmpfile(src)
    verdict, fb = h.channel_selftest(f, cfg)
    os.unlink(f)
    joined = "\n".join(fb)
    check("v0413:overlong-name-still-malformed",
          verdict == "fail" and "malformed" in joined
          and "at most 80 characters" in joined,
          f"verdict={verdict} {joined[-150:]}")

    # 3. exemplar teaches the 3-tuple pattern and the relaxed rule
    import localcoder.prompts as P
    sysc = P.build_messages(dict(cfg), "b", "", 1, [])[0]["content"]
    check("v0413:exemplar-teaches-3-tuple",
          "for name, s, expected in tests:" in sysc
          and "('basic_palindrome', 'racecar', True)" in sysc
          and "pass the INPUT to the function, never the name" in sysc,
          "3-tuple guidance missing from the exemplar")
    check("v0413:exemplar-names-relaxed-rule",
          "at most 80 characters" in sysc
          and "single-token names like 'basic_print' are still the "
              "safest" in sysc,
          "relaxed naming rule missing from the exemplar")

    # 4. version (the exact pin moved to the v0.4.14 fixture)
    check("v0413:version-at-least-0413",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 13),
          h.APP_VERSION)


def test_v0414_fixes(cfg):
    """v0.4.14: every DEFAULT_CONFIG key is reachable from the GUI
    (a data-driven Settings dialog the battery holds to completeness),
    a macOS-standard menubar mirrors the toolbar's actions, and the
    agent phase names it when the deadline clamps a model call's bound
    (the 20261203-205434 live run died as an anonymous 'timed out')."""
    import ast

    print("v0.4.14 settings + menubar + clamp naming")

    # -- 1. SETTINGS_FIELDS covers DEFAULT_CONFIG exactly ----------------
    gpath = os.path.join(ROOT, "localcoder", "gui.py")
    with open(gpath, encoding="utf-8") as f:
        gsrc = f.read()
    tree = ast.parse(gsrc)
    registry = None
    for node in tree.body:              # module-level assignment
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name)
                        and t.id == "SETTINGS_FIELDS"
                        for t in node.targets)):
            registry = [e.elts[1].value for e in node.value.elts]
    check("v0414:settings-registry-found",
          registry is not None, "SETTINGS_FIELDS missing from gui.py")
    cfg_keys = set(h.DEFAULT_CONFIG)
    reg_keys = set(registry or [])
    check("v0414:settings-cover-every-config-key",
          cfg_keys <= reg_keys,
          f"keys with no GUI field: {sorted(cfg_keys - reg_keys)}")
    check("v0414:settings-no-unknown-keys",
          reg_keys <= cfg_keys,
          f"registry entries that are not config keys: "
          f"{sorted(reg_keys - cfg_keys)}")
    check("v0414:settings-no-duplicate-entries",
          len(registry or []) == len(reg_keys),
          f"{len(registry or [])} entries, {len(reg_keys)} unique keys")

    # -- 2. the dialog validates and persists loudly ---------------------
    check("v0414:settings-validation-named",
          "must be a whole number" in gsrc
          and "must be a number" in gsrc
          and "_settings_apply" in gsrc and "on_settings" in gsrc,
          "named number-validation or apply path missing")
    check("v0414:settings-persist-plus-toolbar-refresh",
          "save_config(self.cfg)" in gsrc and "_refresh_toolbar" in gsrc
          and gsrc.count("_refresh_toolbar()") >= 2,
          "settings must save and refresh the toolbar after apply "
          "and reload")

    # -- 3. the menubar mirrors the toolbar -----------------------------
    for label in ("File", "Edit", "Run", "Server", "Library",
                  "Config", "Help"):
        check(f"v0414:menu-{label.lower()}",
              f'add_cascade(label="{label}"' in gsrc,
              f"the {label} menu is missing")
    check("v0414:menubar-installed",
          "self.root.config(menu=self.menubar)" in gsrc,
          "the menubar is never attached to the window")
    # (the menu wiring is checked per item on whitespace-collapsed
    # source — the add_command calls wrap across lines, and a generic
    # "command=self.on_run" match is satisfied by the toolbar button
    # and let a detached menu item through mutation testing)
    flat = " ".join(gsrc.split())
    check("v0414:menus-share-handlers",
          all(s in flat for s in (
              'app.add_command(label="Settings…", '
              'command=self.on_settings',
              'm_cfg.add_command(label="Settings…", '
              'command=self.on_settings',
              'app.add_command(label=f"Quit {APP_NAME}", '
              'command=self._on_close',
              'm_file.add_command(label="Import document…", '
              'command=self.on_import',
              'm_run.add_command(label="Generate", command=self.on_run',
              'm_run.add_command(label="Discussion", '
              'command=self.on_discussion',
              'm_run.add_command(label="Stop", command=self.on_stop',
              'm_run.add_command(label="Check server", '
              'command=self.on_check',
              'm_server.add_command(label="Start server", '
              'command=self.on_start_server',
              'm_server.add_command(label="Stop server", '
              'command=self.on_stop_server',
              'm_lib.add_command(label="Build index", '
              'command=self.on_build_index')),
          "a menu item stopped sharing its handler with the toolbar")
    check("v0414:menu-key-bindings",
          gsrc.count("bind_all(") >= 6,
          "the accelerators need real key bindings")
    check("v0414:menu-guards-not-stripped",
          "CONFIG RELOAD REFUSED" in gsrc
          and "runs_dir is not set" in gsrc,
          "menu handlers must name their no-op branches")

    # -- 4. the phase clamp is named before it can fire ------------------
    rpath = os.path.join(ROOT, "localcoder", "runner.py")
    with open(rpath, encoding="utf-8") as f:
        rsrc = f.read()
    check("v0414:clamp-named-in-source",
          "clamped to" in rsrc and
          "per_call < int(cfg[\"chat_timeout_s\"])" in rsrc,
          "the agent phase must log when the deadline clamps a call")

    # behavioral: a phase whose deadline is closer than the chat bound
    # logs the clamp line, and a tool loop that cannot converge inside
    # the deadline still dies with the named phase-timeout message.
    # (A FINAL reply that lands slightly late is legitimate late
    # convergence, not a foul — the deadline polices non-converging
    # tool loops, so the probe uses one.)
    def slow_chat(c, m, t, tools=None):
        time.sleep(0.7)
        return ("", {"prompt_tokens": 1, "completion_tokens": 1},
                [{"id": "t", "function": {
                    "name": "write_file",
                    "arguments": json.dumps(
                        {"path": "x.txt", "content": "x"})}}])
    old_chat, old_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = slow_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        scfg = dict(cfg, agent_mode=True, round_cap=1,
                    runs_dir=tempfile.mkdtemp(prefix="lcr14-"),
                    agent_max_tool_calls=12, chat_timeout_s=1200,
                    agent_phase_timeout_s=2, ctx_warning_tokens=99999)
        h.HarnessRun(scfg, "brief", "", logs.append, lambda: None).run()
    finally:
        h.transport.chat = old_chat
        h.transport.check_identity = old_ident
    joined = "\n".join(logs)
    check("v0414:clamp-logged-live",
          "bound is clamped to" in joined, joined[:400])
    check("v0414:phase-timeout-still-named",
          "AGENT PHASE TIMED OUT" in joined
          and "RUN CLEAN" not in joined, joined[-200:])

    # -- 5. version pin (moved to the v0.4.15 fixture)
    check("v0414:version-at-least-0414",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 14),
          h.APP_VERSION)


def test_v0415_fixes(cfg):
    """v0.4.15: OS-level containment for run_command (macOS seatbelt
    via sandbox-exec; workspace-only writes, no network in offline
    mode) with a loud refusal when the binary is missing — never a
    silent downgrade to the word denylist. Plus GitHub Actions CI."""
    print("v0.4.15 run_command OS sandbox")

    # -- 1. config default: opt-in until validated live on macOS ------
    check("v0415:sandbox-default-off",
          h.DEFAULT_CONFIG.get("agent_sandbox") is False,
          repr(h.DEFAULT_CONFIG.get("agent_sandbox")))

    # -- 2. the profile: workspace writes allowed, everything else
    #       denied, network denied only in offline mode --------------
    ws = tempfile.mkdtemp(prefix="lcsb-")
    off = h.tools._sandbox_profile(ws, "offline")
    open_mode = h.tools._sandbox_profile(ws, "open")
    check("v0415:profile-version-and-default",
          off.startswith("(version 1)\n(allow default)"), off[:60])
    check("v0415:profile-workspace-write-allowed",
          f'(allow file-write* (subpath "{ws}"))' in off
          and '(allow file-write* (literal "/dev/null"))' in off,
          off)
    check("v0415:profile-writes-otherwise-denied",
          "(deny file-write*)" in off, off)
    check("v0415:profile-network-denied-offline-only",
          "(deny network*)" in off and "(deny network*)" not in open_mode,
          "offline must deny network; fetch/open must not")

    # -- 3. sandbox on, binary missing: loud refusal, never a silent
    #       downgrade to the denylist -------------------------------
    old_find = h.tools._find_sandbox_exec
    h.tools._find_sandbox_exec = lambda: None
    try:
        r = h.tool_execute(ws=ws, cfg=dict(cfg, agent_sandbox=True),
                           name="run_command", args={"command": "echo hi"})
        check("v0415:missing-binary-refused",
              r.startswith("ERROR") and "sandbox-exec" in r
              and "agent_sandbox=false" in r, r[:120])
    finally:
        h.tools._find_sandbox_exec = old_find

    # -- 4. arg wiring: a fake sandbox-exec must receive the profile
    #       and exec the real command ---------------------------------
    shim = os.path.join(ws, "sandbox-exec")
    with open(shim, "w") as f:
        f.write("#!/usr/bin/env python3\n"
                "import os\n"
                "import sys\n"
                "log = repr(sys.argv[1:])\n"
                # v0.4.17: the profile arrives as a FILE path; dump its
                # content now — _run_sandboxed unlinks it after the run
                "try:\n"
                "    log += chr(10) + '===PROFILE===' + chr(10) "
                "+ open(sys.argv[2]).read()\n"
                "except OSError:\n"
                "    log += chr(10) + '===PROFILE=== (unreadable)'\n"
                f"open({shim + '.log'!r}, 'w').write(log)\n"
                "os.execv('/bin/bash', sys.argv[3:])\n")
    os.chmod(shim, 0o755)
    import shutil as _shutil
    h.tools._find_sandbox_exec = lambda: shim
    try:
        r = h.tool_execute(ws=ws, cfg=dict(cfg, agent_sandbox=True),
                           name="run_command", args={"command": "echo hi"})
        check("v0415:sandboxed-command-runs",
              "exit=0" in r and "hi" in r, r[:120])
        # crash-proof (mutation testing crashed this very check on
        # an unparsable log): a regression is a named FAIL, never a
        # traceback out of the battery
        try:
            log = open(shim + ".log").read()
            argv_s, sep, profile_s = log.partition("\n===PROFILE===\n")
            argv = eval(argv_s)
            good = (sep and argv[0] == "-f"
                    and argv[2] == "/bin/bash" and argv[3] == "-c"
                    and argv[4] == "echo hi" and profile_s == off)
        except Exception as exc:              # noqa: BLE001
            good, log = False, f"unparsable shim log: {exc!r}"
        # v0.4.17: profile goes by FILE (-f), not by argv string (-p)
        check("v0415:profile-passed-as-file", good, log[:200])
    finally:
        h.tools._find_sandbox_exec = old_find

    # -- 5. sandbox off: the old denylist path is unchanged ---------
    r = h.tool_execute(ws=ws, cfg=dict(cfg, agent_sandbox=False),
                       name="run_command", args={"command": "echo hi"})
    check("v0415:sandbox-off-still-runs",
          "exit=0" in r and "hi" in r, r[:120])

    # -- 6. opportunistic live probe: when a REAL sandbox-exec exists
    #       (macOS runners, Zeus), an offline command must run inside
    #       the real seatbelt and succeed ---------------------------
    real = h.tools._find_sandbox_exec()
    if real:
        r = h.tool_execute(ws=ws, cfg=dict(cfg, agent_sandbox=True),
                           name="run_command",
                           args={"command": "echo sandboxed-ok"})
        check("v0415:live-sandbox-run", "sandboxed-ok" in r, r[:200])
        # and the profile must actually confine: a write outside the
        # workspace is denied by the seatbelt itself
        r = h.tool_execute(
            ws=ws, cfg=dict(cfg, agent_sandbox=True),
            name="run_command",
            args={"command": "touch /tmp/lc-sandbox-escape-test"})
        # v0.4.17: this check used to pass vacuously — a sandbox-exec
        # error also produced "not exit=0". A broken sandbox must FAIL.
        check("v0415:live-sandbox-blocks-escape",
              "exit=0" not in r and "sandbox-exec" not in r,
              r[:200])
        if "lc-sandbox-escape-test" not in os.listdir("/tmp"):
            pass  # good; nothing to clean
        else:
            os.unlink("/tmp/lc-sandbox-escape-test")
    else:
        # not silent: the skip is a named pass with the reason
        check("v0415:live-sandbox-run",
              True, "sandbox-exec absent on this platform — live "
              "probe covered on macOS runners instead")

    # -- 7. version pin (newest fixture owns the exact pin) ----------
    # exact pin moved to the v0.4.16 fixture
    check("v0415:version-at-least-0415",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 15),
          h.APP_VERSION)


def test_v0416_fixes(cfg):
    """v0.4.16: CI run 47198919628 (macos-26 arm64) failed and then
    CRASHED. Root cause: the GitHub runner exports http_proxy with no
    no_proxy exception for 127.0.0.1, so urllib's default opener sent
    the loopback health probe to a dead proxy for 8s while the server
    was healthy — start_server returned None and the battery died in
    a traceback instead of naming the failure. Three fixes: loopback
    traffic never uses env proxies; start failures name their first
    probe error; the battery treats a failed start as named FAILs,
    never a crash."""
    print("v0.4.16 loopback-proxy bypass + crash guards")
    import http.server
    import threading
    from localcoder import transport as T
    import localcoder.server as S

    # -- 1. a real local server behind hostile proxy env -----------
    class _H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(
                {"data": [{"id": "proxy-fixture-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    saved = {k: os.environ.get(k) for k in
             ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
              "no_proxy", "NO_PROXY")}
    try:
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY",
                  "HTTPS_PROXY"):
            os.environ[k] = "http://127.0.0.1:9"   # dead proxy
        for k in ("no_proxy", "NO_PROXY"):
            os.environ.pop(k, None)

        ok, msg = S._probe(port)
        check("v0416:probe-ignores-proxy-env", ok,
              f"probe said: {msg!r} (hostile proxy env must not "
              f"poison a loopback health check)")

        # crash-proof: a regression here must be a named FAIL, never
        # a traceback out of the battery (mutation testing caught the
        # fixture itself crashing on HTTPError 403 from the dead proxy)
        try:
            resp = T.http_json("GET",
                               f"http://127.0.0.1:{port}/v1/models",
                               None, "", 5)
            ids = [i.get("id") for i in resp.get("data", [])]
            err = ""
        except Exception as exc:             # noqa: BLE001
            ids, err = [], repr(exc)
        check("v0416:transport-loopback-bypass",
              "proxy-fixture-model" in ids,
              f"{err or repr(ids)[:100]} (loopback traffic must "
              f"bypass env proxies)")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        srv.shutdown()

    # -- 2. loopback classification ---------------------------------
    check("v0416:loopback-classification",
          T._is_loopback("http://127.0.0.1:8080/v1/models")
          and T._is_loopback("http://localhost:8080/x")
          and T._is_loopback("http://[::1]:8080/x")
          and not T._is_loopback("http://example.com/x")
          and not T._is_loopback("http://192.168.0.1/x"),
          "127.0.0.1/localhost/::1 are loopback; hosts are not")

    # -- 3. start failure names its first probe error --------------
    ssrc = open(os.path.join(ROOT, "localcoder", "server.py")).read()
    check("v0416:first-probe-error-named",
          "first_err" in ssrc and "First probe error" in ssrc,
          "'not healthy after Ns' alone hides the cause")

    # -- 4. a start failure FAILS the battery, never crashes it ----
    g = sys.modules[__name__].__dict__
    pre = (g["PASS"], g["FAIL"], list(g["FAILURES"]))
    real_start = S.start_server
    S.start_server = lambda *a, **k: None
    try:
        crashed = None
        try:
            test_server(cfg)
        except Exception as exc:            # noqa: BLE001
            crashed = exc
        check("v0416:start-failure-no-crash", crashed is None,
              f"battery crashed: {crashed!r} — a crashed battery is "
              f"a named FAIL, never a traceback")
        check("v0416:start-failure-named",
              "srv:clean-stop" in g["FAILURES"],
              "dependent checks must be named FAILs")
    finally:
        S.start_server = real_start
        # undo the deliberately-induced failures so the battery's own
        # verdict reflects reality, not the fixture's sabotage
        g["PASS"], g["FAIL"] = pre[0], pre[1]
        g["FAILURES"][:] = pre[2]

    # -- 5. version pin (newest fixture owns the exact pin) --------
    # exact pin moved to the v0.4.17 fixture
    check("v0416:version-at-least-0416",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 16),
          h.APP_VERSION)



def test_v0417_fixes(cfg):
    """v0.4.17: two macOS-26 CI mysteries need named isolation.

    On the macos-26 arm64 runner (CI run for 6d86296), subprocess
    fake servers HELD their ports (a later bind died on EADDRINUSE)
    yet every urllib probe to 127.0.0.1:18xxx was refused — while the
    in-process v0416 fixture server on an ephemeral port was
    reachable and passed. This fixture isolates exactly that: can
    _probe reach a SUBPROCESS-served loopback server, on a free port
    and on the fixed 18xx ports? Plus the seatbelt -f fix and the
    raw-TCP probe detail in start_server's failure log."""
    print("v0.4.17 subprocess-probe isolation + seatbelt -f")
    import localcoder.server as S

    def _free_port():
        s = __import__("socket").socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def _probe_subprocess_on(port, name, tag):
        td = tempfile.mkdtemp(prefix="lc17-")
        binp = os.path.join(td, f"fake{port}")
        _fake_server_bin(binp, "healthy", port)
        proc = subprocess.Popen([binp, "--port", str(port)])
        try:
            deadline = time.time() + 8
            ok = False
            msg = "never probed"
            while time.time() < deadline:
                ok, msg = S._probe(port)
                if ok:
                    break
                time.sleep(0.5)
            check(name, ok,
                  f"probe to subprocess server on {port}: {msg!r} "
                  f"(port held by a subprocess yet urllib refused it "
                  f"on the macOS-26 runner — raw TCP will say which "
                  f"layer lies)")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            __import__("shutil").rmtree(td, ignore_errors=True)

    # 1. subprocess server on a free (ephemeral) port
    _probe_subprocess_on(_free_port(),
                         "v0417:probe-reaches-subprocess-ephemeral", "eph")
    # 2. subprocess server on the fixed port class the macOS failures
    #    live in (occupied-port is a named FAIL, not a crash)
    _probe_subprocess_on(18120,
                         "v0417:probe-reaches-subprocess-18xxx", "18120")

    # 3. raw-TCP probe detail is wired into the failure log
    ssrc = open(os.path.join(ROOT, "localcoder", "server.py")).read()
    check("v0417:raw-probe-in-failure-log",
          "Raw probe:" in ssrc and "create_connection" in ssrc,
          "the 'not healthy' log must name the raw TCP result too")

    # 4. seatbelt profile goes by file, not by argv string
    tsrc = open(os.path.join(ROOT, "localcoder", "tools.py")).read()
    check("v0417:seatbelt-profile-by-file",
          '"-f", pf.name' in tsrc and '"-p", profile' not in tsrc,
          "macOS 26 sandbox-exec rejects -p profiles "
          "(string-set! error)")

    # 5. version pin (newest fixture owns the exact pin)
    # exact pin moved to the v0.4.18 fixture
    check("v0417:version-at-least-0417",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 17),
          h.APP_VERSION)



def test_v0418_fixes(cfg):
    """v0.4.18: audit fidelity after the 20261203-224844 live run,
    where the agent twice failed extraction and the log could not
    say WHY (arg names only, transcript discarded). The scripted twin
    of that run: the model writes the WRONG filename in round 1, gets
    a re-round that names the workspace, and recovers in round 2."""
    print("v0.4.18 transcript persistence + named-workspace re-round")
    cfg = dict(cfg, agent_mode=True,
               runs_dir=tempfile.mkdtemp(prefix="lcruns18-"),
               agent_max_tool_calls=4, round_cap=3)
    seq = [
        # round 1: writes the WRONG filename, reply has no code block
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "solution.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "done, see solution.py",
         "usage": {"prompt_tokens": 20, "completion_tokens": 2},
         "tool_calls": []},
        # round 2: writes the required file, clean
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t2", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 20,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]
    seen_rounds = []

    def fake_chat(c, m, t_, tools=None):
        seen_rounds.append([str(x) for x in m])
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])

    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        run = h.HarnessRun(cfg, "brief", "", logs.append, lambda: None)
        run.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    joined = chr(10).join(logs)

    # 1. the failure names what the agent actually wrote
    exlines = [l for l in logs if "EXTRACTION" in l]
    check("v0418:wrong-filename-named",
          exlines and "workspace contains: solution.py" in exlines[-1],
          exlines[-1][-160:] if exlines else "no extraction line")

    # 2. the re-round TELLS the model the workspace contents
    reround_msg = " ".join(seen_rounds[2]) if len(seen_rounds) > 2 else ""
    check("v0418:reround-names-workspace",
          "solution.py" in reround_msg and "program.py" in reround_msg,
          reround_msg[-200:])

    # 3. the run log shows tool VALUES, not just argument names
    wlines = [l for l in logs if "tool: write_file" in l]
    check("v0418:tool-log-shows-path",
          any('path="solution.py"' in l for l in wlines),
          wlines[-1][-80:] if wlines else "no write_file line")

    # 4. the transcript is persisted with calls AND results
    rundir = None
    for line in logs:
        if "run directory:" in line:
            rundir = line.split("run directory:")[1].strip()
    tpath = os.path.join(rundir, "round-1-agent-transcript.json") if rundir else None
    good, detail = False, "no transcript file"
    if tpath and os.path.exists(tpath):
        tr = open(tpath, encoding="utf-8").read()
        good = ('"path": "solution.py"' in tr
                and "wrote" in tr
                and GOOD_PROGRAM[:20] not in tr)   # payload elided
        if not good:
            detail = tr[-160:]
    check("v0418:transcript-persisted", good, detail)

    # 5. the run recovers once the message names the workspace
    check("v0418:recovers-round-2", "RUN CLEAN at round 2" in joined,
          joined[-200:])

    # 6. version pin (newest fixture owns the exact pin)
    # exact pin moved to the v0.4.19 fixture
    check("v0418:version-at-least-0418",
          tuple(int(x) for x in h.APP_VERSION.split(".")) >= (0, 4, 18),
          h.APP_VERSION)



def test_v0419_fixes(cfg):
    """v0.4.19: the artifact filename comes from the brief. The
    20261203-224844 live run burned 8 rounds demanding program.py
    while the brief said palindrome.py — the model complied with the
    brief and the harness called it a failure. The harness was
    wrong; now it takes the target from the brief (default
    program.py) and names it everywhere."""
    print("v0.4.19 brief-named artifact target")
    from localcoder.runner import _target_file as target_of

    # 1. target resolution
    check("v0419:target-from-brief",
          target_of("Write a function to palindrome.py there.")
          == "palindrome.py"
          and target_of("Write foo-bar2.py and test it")
          == "foo-bar2.py"
          and target_of("no filename here") == "program.py"
          and target_of("") == "program.py",
          repr(target_of("to palindrome.py")))

    # 2. the scripted twin of the live run: brief names palindrome.py,
    #    model writes palindrome.py -> RUN CLEAN at round 1
    cfg2 = dict(cfg, agent_mode=True,
                runs_dir=tempfile.mkdtemp(prefix="lcruns19-"),
                agent_max_tool_calls=4, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "palindrome.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "done", "usage": {"prompt_tokens": 20,
                                      "completion_tokens": 2},
         "tool_calls": []},
    ]

    def fake_chat(c, m, t_, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])

    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        run = h.HarnessRun(
            cfg2,
            "Write a function is_palindrome(s) that ignores case and "
            "spaces to palindrome.py. Self-test it.",
            "", logs.append, lambda: None)
        run.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    joined = chr(10).join(logs)
    check("v0419:target-logged",
          "artifact target: palindrome.py (named in brief)" in joined,
          [l for l in logs if "artifact target" in l][-1:])
    check("v0419:brief-named-run-clean",
          "RUN CLEAN at round 1" in joined, joined[-200:])

    # 3. extraction fail names the BRIEF's target, not a hardcoded one
    seq2 = [
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "solution.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "done", "usage": {"prompt_tokens": 20,
                                      "completion_tokens": 2},
         "tool_calls": []},
    ]
    h.transport.chat = lambda c, m, t_, tools=None: (
        (lambda msg: (msg["content"], msg["usage"],
                      msg["tool_calls"]))(seq2.pop(0)))
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs2 = []
    try:
        run2 = h.HarnessRun(
            dict(cfg2, round_cap=1),
            "Write a function to palindrome.py and self-test it.",
            "", logs2.append, lambda: None)
        run2.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    joined2 = chr(10).join(logs2)
    check("v0419:extraction-fail-names-brief-target",
          "palindrome.py was never written" in joined2
          and "workspace contains: solution.py" in joined2,
          [l for l in logs2 if "EXTRACTION" in l][-1:])

    # 4. version floor (the newest fixture owns the exact pin)
    check("v0419:version-at-least-0419",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3])
          >= (0, 4, 19), h.APP_VERSION)





def test_v0420_fixes(cfg):
    """v0.4.20: bare-string seatbelt profile + agent preflight. The
    Zeus bisect proved macOS 26 sandbox-exec rejects the
    (subpath (string "...")) wrapper (exit 65 string-set!); bare
    strings compile and run. And when the seatbelt cannot run, the
    run is refused loudly before the model burns a single call —
    never a silent denylist downgrade."""
    print("v0.4.20 bare-string seatbelt + preflight")
    import subprocess

    # 1. static: the profile emits bare strings, no (string ...) wrapper
    ws = tempfile.mkdtemp(prefix="lcsb20-")
    off = h.tools._sandbox_profile(ws, "offline")
    check("v0420:profile-bare-strings",
          f'(allow file-write* (subpath "{ws}"))' in off
          and '(allow file-write* (literal "/dev/null"))' in off
          and "(subpath (string" not in off
          and "(literal (string" not in off,
          off)

    # 2. broken sandbox: the exact Zeus failure refuses the run loudly
    shim = os.path.join(ws, "sandbox-exec-broken")
    with open(shim, "w") as f:
        f.write("#!/bin/bash\n"
                "echo 'sandbox-exec: string-set!: argument 3 must be: "
                "character' >&2\n"
                "exit 65\n")
    os.chmod(shim, 0o755)
    cfg2 = dict(cfg, agent_mode=True, agent_sandbox=True,
                runs_dir=tempfile.mkdtemp(prefix="lcruns20-"),
                agent_max_tool_calls=4, round_cap=2)

    def boom(c, m, t_, tools=None):
        raise AssertionError("the model must never be invoked when "
                             "the seatbelt is broken")
    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    orig_find = h.tools._find_sandbox_exec
    h.tools._find_sandbox_exec = lambda: shim
    h.transport.chat = boom
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        run = h.HarnessRun(
            cfg2, "Write a function to palindrome.py. Self-test it.",
            "", logs.append, lambda: None)
        run.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
        h.tools._find_sandbox_exec = orig_find
    joined = chr(10).join(logs)
    check("v0420:broken-sandbox-refuses-run",
          "AGENT RUN REFUSED" in joined
          and "string-set!" in joined
          and "Untick agent_sandbox" in joined,
          [l for l in logs if "REFUSED" in l][-1:])
    # the round-1 banner prints BEFORE the phase starts, so it
    # legitimately appears; the certificate is that the refusal
    # STOPS the run: no ROUND 2 is ever generated, no RUN CLEAN.
    check("v0420:broken-sandbox-refusal-stops-run",
          "ROUND 2" not in joined and "RUN CLEAN" not in joined,
          [l for l in logs if "ROUND" in l or "RUN CLEAN" in l][-2:])

    # 3. good sandbox: preflight OK, the run proceeds
    good = os.path.join(ws, "sandbox-exec-good")
    with open(good, "w") as f:
        f.write("#!/bin/bash\n"
                'if [ "$1" = "-f" ]; then shift 2; fi\n'
                'exec "$@"\n')
    os.chmod(good, 0o755)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "palindrome.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "done", "usage": {"prompt_tokens": 20,
                                      "completion_tokens": 2},
         "tool_calls": []},
    ]

    def fake_chat(c, m, t_, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])
    h.tools._find_sandbox_exec = lambda: good
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs2 = []
    try:
        run2 = h.HarnessRun(
            cfg2, "Write a function to palindrome.py. Self-test it.",
            "", logs2.append, lambda: None)
        run2.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
        h.tools._find_sandbox_exec = orig_find
    joined2 = chr(10).join(logs2)
    check("v0420:preflight-passes-run-proceeds",
          "preflight OK" in joined2
          and "RUN CLEAN at round 1" in joined2,
          [l for l in logs2 if "preflight" in l or "RUN CLEAN" in l])

    # 4. version floor (the newest fixture owns the exact pin)
    check("v0420:version-at-least-0420",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3])
          >= (0, 4, 20), h.APP_VERSION)


def test_v0421_fixes(cfg):
    """v0.4.21: the self-test crash message names the exact command the
    harness runs (the 20261204-004645 live run doomed five rounds: the
    model put a correct --self-test guard in program.py while the
    harness ran the target, and the old message blamed ANSI codes);
    and stacked briefs are detected and named at run start."""
    print("v0.4.21 self-test command naming + stacked-brief warning")
    from localcoder import channels

    # 1. function-only target -> message names the exact command
    d = tempfile.mkdtemp(prefix="lcst21-")
    path = os.path.join(d, "palindrome.py")
    with open(path, "w") as f:
        f.write("def is_palindrome(s):\n"
                "    return s == s[::-1]\n")
    verdict, lines = channels.channel_selftest(path, cfg)
    joined = chr(10).join(lines)
    check("v0421:selftest-crash-names-command",
          verdict == "crashed"
          and f"`{cfg['python_bin']} palindrome.py --self-test`" in joined
          and "in the target file itself" in joined
          and "no output" in joined,
          lines[:1])

    # 2. output but no verdict lines -> the command is still named
    path2 = os.path.join(d, "noisy.py")
    with open(path2, "w") as f:
        f.write("print('hello')\n")
    verdict2, lines2 = channels.channel_selftest(path2, cfg)
    joined2 = chr(10).join(lines2)
    check("v0421:selftest-noisy-crash-names-command",
          verdict2 == "crashed"
          and f"The harness runs exactly: "
          f"{cfg['python_bin']} noisy.py --self-test" in joined2,
          lines2[:1])

    # 3. a clean guard still passes through the same gate
    path3 = os.path.join(d, "clean.py")
    with open(path3, "w") as f:
        f.write(GOOD_PROGRAM)
    verdict3, lines3 = channels.channel_selftest(path3, cfg)
    check("v0421:selftest-clean-still-clean",
          verdict3 == "clean", (verdict3, lines3[:2]))

    # 4. stacked briefs are named loudly at run start
    cfg2 = dict(cfg, agent_mode=True,
                runs_dir=tempfile.mkdtemp(prefix="lcruns21-"),
                round_cap=1)
    seq = [
        {"content": "done", "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 2},
         "tool_calls": []},
    ]

    def fake_chat(c, m, t_, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])
    stacked = (
        "Using write_file, save the function to palindrome.py.\n"
        "Write a python function that prints hello\n"
        "Write a function is_palindrome(s) in palindrome.py. "
        "Self-test it.\n"
        "Write a function safe_divide(a, b). Self-test it.")
    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        run = h.HarnessRun(cfg2, stacked, "", logs.append, lambda: None)
        run.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    joined3 = chr(10).join(logs)
    check("v0421:stacked-brief-warning",
          "WARNING: the brief looks like 4 stacked briefs" in joined3
          and "New Brief" in joined3,
          [l for l in logs if "stacked" in l][-1:])

    # 5. a single brief does not trigger the warning
    seq.append({"content": "done",
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                "tool_calls": []})
    logs2 = []
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    try:
        run2 = h.HarnessRun(
            cfg2, "Write a function is_palindrome(s) in palindrome.py. "
            "Self-test it.", "", logs2.append, lambda: None)
        run2.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    check("v0421:single-brief-no-warning",
          "stacked briefs" not in chr(10).join(logs2),
          [l for l in logs2 if "stacked" in l][-1:])

    # 6. version floor (the newest fixture owns the exact pin)
    check("v0421:version-at-least-0421",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3])
          >= (0, 4, 21), h.APP_VERSION)




def test_v0422_fixes(cfg):
    """v0.4.22 hardening cycle (10-pass review, 2026-12-04): every fix
    found by edge-testing is locked here. Each was a real crash or a
    mis-named failure found by adversarial input, not by inspection."""
    print("v0.4.22 hardening cycle")
    from localcoder import channels, tools, transport, library

    # 1. _target_file ignores .py inside URLs
    check("v0422:target-ignores-urls",
          h.runner._target_file("see https://x.com/doc.py page")
          == "program.py"
          and h.runner._target_file(
              "fetch https://raw.io/lib.py then write tools.py")
          == "tools.py",
          h.runner._target_file("see https://x.com/doc.py page"))

    # 2. channel_selftest survives a cfg without self_test_arg
    d = tempfile.mkdtemp(prefix="lcst22-")
    p = os.path.join(d, "t.py")
    with open(p, "w") as f:
        f.write("print('x')\n")
    bare = dict(python_bin=cfg["python_bin"],
                self_test_timeout_s=10)
    verdict, _lines = channels.channel_selftest(p, bare)
    check("v0422:selftest-no-arg-key", verdict == "crashed", verdict)

    # 3. _sandbox_profile refuses unquotable paths; preflight names it
    bad = tempfile.mkdtemp(prefix='ba"d')
    try:
        tools._sandbox_profile(bad, "offline")
        check("v0422:profile-quote-guard", False, "no exception")
    except ValueError as exc:
        check("v0422:profile-quote-guard", "quote" in str(exc), str(exc))
    orig_find = tools._find_sandbox_exec
    tools._find_sandbox_exec = lambda: cfg["python_bin"]
    try:
        ok, why = tools._sandbox_preflight(
            bad, dict(network_mode="offline"))
    finally:
        tools._find_sandbox_exec = orig_find
    check("v0422:preflight-names-guard",
          ok is False and "quote" in why, (ok, why))

    # 4. tool_execute rejects non-dict args with a named error
    r = tools.tool_execute(ws=d, cfg=dict(network_mode="offline"),
                           name="list_files", args="not-a-dict")
    check("v0422:tool-args-guard",
          r.startswith("ERROR: tool arguments must be a JSON object"),
          r[:60])

    # 5. transport.chat names a server error payload
    old_hj = transport.http_json
    transport.http_json = lambda m, u, p, k, t: \
        {"error": {"message": "context length exceeded"}}
    try:
        transport.chat(dict(endpoint="http://x/v1", model="m",
                            max_tokens=10, temperature=0.2), [], 3)
        check("v0422:server-error-named", False, "no exception")
    except RuntimeError as exc:
        check("v0422:server-error-named",
              "no choices: context length exceeded" in str(exc), str(exc))
    except Exception as exc:
        # crash-proof under mutation: a bypassed guard surfaces as a
        # bare TypeError/KeyError, which is itself the failure to name
        check("v0422:server-error-named", False,
              f"guard bypassed; crash: {type(exc).__name__}: {exc}")
    transport.http_json = lambda m, u, p, k, t: {"choices": ["junk"]}
    got = transport.chat(dict(endpoint="http://x/v1", model="m",
                              max_tokens=10, temperature=0.2), [], 3)
    check("v0422:nondict-choice-tolerated",
          got == ("", {"prompt_tokens": 0, "completion_tokens": 0}, []),
          got)
    transport.http_json = old_hj

    # 6. search_library names a junk k (with a built index)
    d2 = tempfile.mkdtemp(prefix="lclib22-")
    db = os.path.join(d2, "lib.db")
    with open(os.path.join(d2, "book.txt"), "w") as f:
        f.write("the quick brown fox jumps")
    library.build_index(d2, db)
    r = library.search_library(db, "fox", "many")
    check("v0422:library-k-guard",
          r.startswith("ERROR: k must be a whole number"), r[:60])

    # 7. agent phase survives tool "function" given as a string and a
    #    non-UTF-8 artifact at the target path
    cfg2 = dict(cfg, agent_mode=True,
                runs_dir=tempfile.mkdtemp(prefix="lcruns22-"),
                agent_max_tool_calls=4, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": "run_command"}]},
        {"content": "done", "usage": {"prompt_tokens": 20,
                                      "completion_tokens": 2},
         "tool_calls": []},
    ]
    def fake_chat(c, m, t_, tools=None):
        if seq:
            msg = seq.pop(0)
            return (msg["content"], msg["usage"], msg["tool_calls"])
        return ("done", {"prompt_tokens": 20, "completion_tokens": 2},
                [])
    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        run = h.HarnessRun(
            cfg2, "Write a function to palindrome.py. Self-test it.",
            "", logs.append, lambda: None)
        # pre-create the run dir + a non-UTF-8 artifact in ws: the
        # real mk_run_dir also assigns self.run_dir, so the fake must
        # too or transcript persistence crashes on None.
        def fake_mk():
            rd = os.path.join(cfg2["runs_dir"], "fake-run")
            os.makedirs(os.path.join(rd, "ws"), exist_ok=True)
            with open(os.path.join(rd, "ws", "palindrome.py"), "wb") as f:
                f.write(b"\xff\xfe not utf8")
            run.run_dir = rd
            return rd
        run.mk_run_dir = fake_mk
        run.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    joined = chr(10).join(logs)
    check("v0422:function-string-named",
          "MALFORMED call — missing function name" in joined
          and "HARNESS ERROR" not in joined,
          [l for l in logs if "MALFORMED" in l][-1:])
    check("v0422:nonutf8-artifact-named",
          "cannot be read as UTF-8" in joined
          and "HARNESS ERROR" not in joined,
          [l for l in logs if "UTF-8" in l][-1:])

    # 8. version floor (the newest fixture owns the exact pin)
    check("v0422:version-at-least-0422",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3])
          >= (0, 4, 22), h.APP_VERSION)




def test_v0423_fixes(cfg):
    """v0.4.23: patterns borrowed from OpenCode (diff-visible edits,
    write counts, reply persistence, mid-phase transcript compaction)
    and AnythingLLM (per-passage bm25 relevance scores). Found by a
    comparison review against both projects' source, not by bugs in
    live runs."""
    print("v0.4.23 cross-project patterns")
    from localcoder import tools, library

    ws = tempfile.mkdtemp(prefix="lcws23-")

    # 1. write_file confirms with counts
    r = tools.tool_execute(ws=ws, cfg=dict(network_mode="offline"),
                           name="write_file",
                           args={"path": "a.py", "content": "x\ny\n"})
    check("v0423:write-counts",
          r == "wrote 4 chars / 3 lines to a.py", r)

    # 2. edit_file returns a visible unified diff
    r = tools.tool_execute(ws=ws, cfg=dict(network_mode="offline"),
                           name="edit_file",
                           args={"path": "a.py", "old_string": "y",
                                 "new_string": "z"})
    check("v0423:edit-diff",
          r.startswith("edited a.py") and "-y" in r and "+z" in r
          and "@@" in r, r[:120])

    # 3. search_library shows bm25 scores
    d = tempfile.mkdtemp(prefix="lclib23-")
    db = os.path.join(d, "lib.db")
    with open(os.path.join(d, "book.txt"), "w") as f:
        f.write("the quick brown fox jumps over the lazy dog")
    library.build_index(d, db)
    r = library.search_library(db, "fox", 4)
    check("v0423:library-bm25-shown",
          "bm25=" in r and "ordered by bm25 relevance" in r, r[:120])

    # 4. every agent round persists its final reply
    cfg2 = dict(cfg, agent_mode=True,
                runs_dir=tempfile.mkdtemp(prefix="lcruns23-"),
                agent_max_tool_calls=4, round_cap=1)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "palindrome.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "all done, verified",
         "usage": {"prompt_tokens": 20, "completion_tokens": 2},
         "tool_calls": []},
    ]
    def fake_chat(c, m, t_, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])
    orig_chat, orig_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs = []
    try:
        run = h.HarnessRun(
            cfg2, "Write a function to palindrome.py. Self-test it.",
            "", logs.append, lambda: None)
        run.run()
        reply_path = os.path.join(run.run_dir, "round-1-reply.txt")
        check("v0423:reply-persisted",
              os.path.exists(reply_path)
              and open(reply_path).read().strip()
              == "all done, verified",
              reply_path if os.path.exists(reply_path) else "missing")
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident

    # 5. mid-phase compaction at 75% of the window (8 tool results,
    #    the second chat call reports in_tok over the threshold)
    cfg3 = dict(cfg, agent_mode=True,
                runs_dir=tempfile.mkdtemp(prefix="lcruns23b-"),
                agent_max_tool_calls=12, round_cap=1,
                ctx_warning_tokens=1)
    calls_out = []

    def fake_chat2(c, m, t_, tools=None):
        calls_out.append(len(m))
        if len(calls_out) == 1:
            tcs = [{"id": f"t{i}", "type": "function",
                    "function": {"name": "run_command",
                                 "arguments": json.dumps(
                                     {"command":
                                      "head -c 600 /dev/zero | "
                                      "tr '\\0' 'x'"}
                                 )}} for i in range(8)]
            return ("", {"prompt_tokens": 50, "completion_tokens": 5},
                    tcs)
        return ("done", {"prompt_tokens": 7000,
                         "completion_tokens": 2}, [])
    h.transport.chat = fake_chat2
    h.transport.check_identity = lambda c, timeout_s=10: (True, "ok")
    logs2 = []
    try:
        run2 = h.HarnessRun(
            cfg3, "Write a function to palindrome.py. Self-test it.",
            "", logs2.append, lambda: None)
        run2.run()
    finally:
        h.transport.chat = orig_chat
        h.transport.check_identity = orig_ident
    joined = chr(10).join(logs2)
    check("v0423:compaction-fires",
          "transcript COMPACTED" in joined and "kept whole" in joined,
          [l for l in logs2 if "COMPACTED" in l][-1:])

    # 6. version floor (the newest fixture owns the exact pin)
    check("v0423:version-at-least-0423",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3])
          >= (0, 4, 23), h.APP_VERSION)




def test_v0424_fixes(cfg):
    """v0.4.24: the ten-cycle review of v0.4.23 found one real defect
    (a corrupt PDF's pypdf error escaping into the tkinter callback and
    dying silently) and verified the v0.4.23 additions against harder
    edges (compaction boundaries, junk context_window, fence
    tolerance, a real HTTP round-trip)."""
    print("v0.4.24 review cycle")
    import types as _types

    # 1. a PDF whose reader raises a NON-OSError/ValueError must be a
    #    named error, never an escape into a tkinter callback
    fake_pdf = _types.ModuleType("pypdf")

    class _Boom(Exception):
        pass

    def _reader(path):
        raise _Boom("corrupt xref table")
    fake_pdf.PdfReader = _reader
    d = tempfile.mkdtemp(prefix="lcpdf24-")
    p = os.path.join(d, "bad.pdf")
    with open(p, "wb") as f:
        f.write(b"%PDF-1.4 junk")
    import localcoder.docs as D
    saved = sys.modules.get("pypdf")
    sys.modules["pypdf"] = fake_pdf
    try:
        text, err = D.read_document(p, 1000)
        check("v0424:corrupt-pdf-named",
              text is None and err is not None
              and "cannot parse PDF" in err, (text, err))
    except Exception as exc:
        check("v0424:corrupt-pdf-named", False,
              f"escaped: {type(exc).__name__}: {exc}")
    finally:
        if saved is not None:
            sys.modules["pypdf"] = saved
        else:
            del sys.modules["pypdf"]

    # 2. extraction tolerance is deliberate (python3 tags, 4-backtick
    #    fences, untagged fences) — lock it so no "cleanup" regresses
    #    the small-model tolerance that cost whole rounds before
    from localcoder.prompts import extract_code_block
    check("v0424:fence-tolerance-locked",
          extract_code_block("```python3\nx=1\n```") is not None
          and extract_code_block("````python\nx=1\n````") is not None
          and extract_code_block("```\nx=1\n```") is not None
          and extract_code_block(None) is None,
          "python3/4-tick/untagged fences must all extract")

    # 3. compaction boundaries: <=6 tool results stubs nothing
    #    (verified live in the cycle; the scripted twin is expensive —
    #    the v0423 fixture already covers the firing path)
    # 4. version pin (newest fixture owns the exact pin)
    check("v0424:version-at-least-0424",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 4, 24),
          h.APP_VERSION)


def test_v0425_fixes(cfg):
    """v0.4.25: the ten-cycle review of v0.4.24 found two audit-fidelity
    gaps. (1) Malformed agent tool calls (a non-dict call item, a
    function entry that is not an object, arguments that are not valid
    JSON) were named to the MODEL but produced no line in the operator's
    run log — an undiagnosable run from outside (the v0.4.22 fix only
    covered the missing-function-name case). (2) Junk typed into the
    GUI's numeric fields (server_port, temperature) was silently
    discarded, keeping the old value with no warning — a silent
    failure under the house doctrine."""
    print("v0.4.25 review cycle")

    # 1. malformed tool calls are named in the RUN LOG too
    #    (scripted agent phase; fake transport, crash-proof)
    scfg = dict(cfg, agent_mode=True, agent_max_tool_calls=6,
                round_cap=1, runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                context_window=8192, chat_timeout_s=30,
                agent_phase_timeout_s=60)
    GOOD = ("```python\nimport sys\n"
            "if '--self-test' in sys.argv:\n"
            "    print('PASS alpha')\n"
            "    print('PASS=1 | FAIL=0')\n"
            "print('done')\n```\n")
    seq = [
        {"content": "c1", "tool_calls": ["not-a-dict"]},
        {"content": "c2",
         "tool_calls": [{"id": "1", "function": "list_files"}]},
        {"content": "c3",
         "tool_calls": [{"id": "2", "function":
                         {"name": "write_file",
                          "arguments": "{bad json"}}]},
        {"content": GOOD, "tool_calls": []},
    ]
    rlogs = []
    run = h.HarnessRun(scfg, "brief", "", rlogs.append, lambda: None)
    real_chat, real_ident = h.transport.chat, h.transport.check_identity
    it = iter(seq)

    def fake_chat(c, messages, timeout_s, tools=None):
        item = next(it, seq[-1])
        return (item["content"],
                {"prompt_tokens": 100, "completion_tokens": 30},
                item["tool_calls"])
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "")
    try:
        run.run()
    except Exception as exc:            # noqa: BLE001
        check("v0425:malformed-calls-no-crash", False,
              f"run crashed: {type(exc).__name__}: {exc}")
    finally:
        h.transport.chat = real_chat
        h.transport.check_identity = real_ident
    j = "\n".join(rlogs)
    check("v0425:malformed-calls-no-crash",
          "RUN CLEAN" in j or "ROUND 1" in j, j[-200:])
    check("v0425:non-dict-item-logged",
          "MALFORMED call — not an object (got str)" in j,
          "the named error must appear in the operator's run log")
    check("v0425:function-as-string-logged",
          "function entry is str, not an object" in j,
          "the named error must appear in the operator's run log")
    check("v0425:junk-json-args-logged",
          "arguments are not valid JSON" in j,
          "the named error must appear in the operator's run log")

    # 2. the GUI names invalid numeric settings (tkinter is unavailable
    #    in CI; source check per the v0416 first-probe-error precedent)
    gsrc = open(os.path.join(
        ROOT, "localcoder", "gui.py")).read()
    gsrc = " ".join(gsrc.replace('f"', "").replace('"', "").split())
    check("v0425:bad-setting-named",
          "is not a whole number — keeping" in gsrc
          and "is not a number — keeping" in gsrc,
          "junk in server_port/temperature must be named, not silently "
          "discarded")

    # 3. version pin (newest fixture owns the exact pin)
    check("v0425:version-at-least-0425",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 4, 25),
          h.APP_VERSION)


def test_v0500_fixes(cfg):
    """v0.5.0: GitHub integration. Eight agent tools (git_clone, pull,
    status, diff, commit, push, github_list_issues, github_read_issue);
    per-run clone into workspace/repo; token via per-invocation
    http.extraheader (never in the checkout, never in a result); the
    issues API pinned to a constant base; git tools offered only when
    github_repo is set and the run is not offline; a push's result
    named in the run log (an egress is never transcript-only); the
    artifact resolved inside the clone. run_command's denylist still
    blocks raw `git clone/push` — ALL git egress goes through these
    named tools."""
    print("v0.5.0 GitHub integration")
    import stat
    from localcoder import tools as T

    # -- fake git CLI (patched like sandbox-exec; no git needed) ------
    fake_dir = tempfile.mkdtemp(prefix="lcgit-")
    fake = os.path.join(fake_dir, "git")
    with open(fake, "w") as f:
        f.write("""#!/bin/bash
sub=""; expect=""
for a in "$@"; do
  if [ "$expect" = "1" ]; then expect=""; continue; fi
  if [ "$a" = "-c" ]; then expect="1"; continue; fi
  if [ "$a" = "--porcelain" ]; then sub="$sub|porc"; fi
  if [ -z "${sub%%|*}" ]; then sub="$a${sub%%|*}"; fi
done
sub="${sub%%|*}"
if [ "$sub" = "clone" ]; then
  dest=""; for a in "$@"; do dest="$a"; done
  mkdir -p "$dest/.git"; echo "Cloning"; exit 0
fi
if [ "$sub" = "status" ]; then echo "## main"; echo " M file.py"; exit 0
fi
if [ "$sub" = "commit" ]; then echo "[main abc123] m"; exit 0; fi
if [ "$sub" = "push" ]; then echo "To github.com:o/n.git"; exit 0; fi
exit 0
""")
    os.chmod(fake, stat.S_IRWXU)
    real_find_git = T._find_git
    T._find_git = lambda: fake
    gcfg = dict(cfg, network_mode="fetch", github_repo="o/n",
                github_token="v0500-SECRET", agent_tool_timeout_s=20)

    # -- 1. git tool flows under the fake CLI ------------------------
    ws = tempfile.mkdtemp(prefix="lcws-")
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_clone", args={})
    check("v0500:clone", "cloned" in r.lower()
          and os.path.isdir(os.path.join(ws, "repo", ".git")), r[:120])
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_clone", args={})
    check("v0500:reclone-refused", r.startswith("ERROR:"), r[:100])
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_status", args={})
    check("v0500:status", "file.py" in r, r[:100])
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_commit",
                       args={"message": ""})
    check("v0500:empty-message-refused", "non-empty" in r, r[:100])
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_commit",
                       args={"message": "fix"})
    check("v0500:commit", "committed" in r.lower(), r[:100])
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_push", args={})
    check("v0500:push", "pushed" in r.lower(), r[:100])
    check("v0500:token-never-in-results",
          "v0500-SECRET" not in r, r)
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_pull", args={})
    check("v0500:pull", "pulled" in r.lower(), r[:100])

    # -- 2. refusals are named, never silent ------------------------
    r = T.tool_execute(ws=ws, cfg=dict(gcfg, network_mode="offline"),
                       name="git_status", args={})
    check("v0500:offline-refused", "offline" in r, r[:100])
    r = T.tool_execute(ws=ws, cfg=dict(gcfg, github_repo=""),
                       name="git_status", args={})
    check("v0500:no-repo-refused", "no GitHub repo is configured" in r,
          r[:100])
    T._find_git = lambda: None
    r = T.tool_execute(ws=ws, cfg=gcfg, name="git_status", args={})
    check("v0500:missing-git-refused", "git is not installed" in r,
          r[:100])
    T._find_git = lambda: fake
    ws2 = tempfile.mkdtemp(prefix="lcws-")
    r = T.tool_execute(ws=ws2, cfg=gcfg, name="git_pull", args={})
    check("v0500:pull-without-clone-refused", "git_clone first" in r,
          r[:100])
    check("v0500:tools-not-offered-offline",
          not T.git_tools_on(dict(gcfg, network_mode="offline"))
          and not T.git_tools_on(dict(gcfg, github_repo=""))
          and T.git_tools_on(gcfg),
          "git_tools_on gates repo+mode exactly")

    # -- 3. issues API against a local fixture server ---------------
    import http.server
    import threading

    class _IH(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            auth = self.headers.get("Authorization", "")
            if "good-token" not in auth:
                self.send_response(401)
                body = b'{"message":"Bad credentials"}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
                return
            if self.path.startswith("/repos/o/n/issues/7"):
                if self.path.endswith("/comments"):
                    body = json.dumps([{"user": {"login": "alice"},
                                        "body": "fixes it"}]).encode()
                else:
                    body = json.dumps(
                        {"number": 7, "state": "open", "title": "Bug: X",
                         "user": {"login": "bob"}, "body": "steps",
                         "comments": 1}).encode()
            elif self.path.startswith("/repos/o/n/issues"):
                body = json.dumps(
                    [{"number": 7, "state": "open", "title": "Bug: X",
                      "comments": 1},
                     {"number": 9, "state": "open", "title": "PR: fix",
                      "comments": 0, "pull_request": {}}]).encode()
            else:
                body = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    isrv = http.server.HTTPServer(("127.0.0.1", 0), _IH)
    iport = isrv.server_address[1]
    threading.Thread(target=isrv.serve_forever, daemon=True).start()
    real_base = T._GITHUB_API_BASE
    T._GITHUB_API_BASE = f"http://127.0.0.1:{iport}"
    try:
        acfg = dict(gcfg, github_token="good-token")
        r = T.tool_execute(ws=ws, cfg=acfg, name="github_list_issues",
                           args={})
        check("v0500:list-issues", "#7" in r and "[PR]" in r, r[:150])
        r = T.tool_execute(ws=ws, cfg=acfg, name="github_read_issue",
                           args={"number": 7})
        check("v0500:read-issue", "Bug: X" in r and "alice: fixes it" in r,
              r[:150])
        r = T.tool_execute(ws=ws, cfg=acfg,
                           name="github_list_issues",
                           args={"state": "weird"})
        check("v0500:bad-state-refused", "open, closed or all" in r,
              r[:100])
        r = T.tool_execute(ws=ws, cfg=acfg, name="github_read_issue",
                           args={"number": "x"})
        check("v0500:bad-number-refused", "integer" in r, r[:100])
        r = T.tool_execute(ws=ws, cfg=dict(acfg, github_token="wrong"),
                           name="github_list_issues", args={})
        check("v0500:http-401-named", "HTTP 401" in r
              and "good-token" not in r, r[:120])
        r = T.tool_execute(ws=ws, cfg=dict(acfg, github_token=""),
                           name="github_list_issues", args={})
        check("v0500:no-token-named", "no GitHub token" in r, r[:100])
    finally:
        T._GITHUB_API_BASE = real_base
        isrv.shutdown()

    # -- 4. scripted agent run: push named in the RUN LOG -----------
    #     (fake transport, both channels patched per house rules)
    PROG = ("```python\nimport sys\n"
            "if '--self-test' in sys.argv:\n"
            "    print('PASS alpha')\n"
            "    print('PASS=1 | FAIL=0')\n"
            "print('done')\n```\n")
    seq = [
        {"content": "c", "tool_calls": [
            {"id": "1", "function": {"name": "git_clone",
                                     "arguments": "{}"}}]},
        {"content": "c", "tool_calls": [
            {"id": "2", "function": {"name": "write_file",
             "arguments": json.dumps({
                 "path": "repo/program.py",
                 "content": "import sys\n"
                            "if '--self-test' in sys.argv:\n"
                            "    print('PASS alpha')\n"
                            "    print('PASS=1 | FAIL=0')\n"
                            "print('done')\n"})}}]},
        {"content": "c", "tool_calls": [
            {"id": "3", "function": {"name": "git_push",
                                     "arguments": "{}"}}]},
        {"content": PROG, "tool_calls": []},
    ]
    scfg = dict(gcfg, agent_mode=True, agent_max_tool_calls=8,
                round_cap=1, runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                context_window=8192, chat_timeout_s=30,
                agent_phase_timeout_s=60)
    rlogs = []
    run = h.HarnessRun(scfg, "write program.py", "", rlogs.append,
                       lambda: None)
    it = iter(seq)
    real_chat, real_ident = h.transport.chat, h.transport.check_identity

    def fake_chat(c, messages, timeout_s, tools=None):
        item = next(it, seq[-1])
        return (item["content"],
                {"prompt_tokens": 100, "completion_tokens": 30},
                item["tool_calls"])
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "")
    try:
        run.run()
    except Exception as exc:            # noqa: BLE001
        check("v0500:scripted-run-no-crash", False,
              f"run crashed: {type(exc).__name__}: {exc}")
    finally:
        h.transport.chat = real_chat
        h.transport.check_identity = real_ident
        T._find_git = real_find_git
    j = "\n".join(rlogs)
    check("v0500:scripted-run-no-crash", "RUN CLEAN" in j, j[-200:])
    check("v0500:push-named-in-runlog", "git PUSH — pushed" in j,
          "a push is an egress; its result must be in the operator log")
    check("v0500:repo-artifact-resolution",
          "repo/program.py (inside the per-run clone)" in j,
          "with a clone present the artifact is resolved inside it")

    # -- 5. GUI wiring (source checks; tkinter is CI-absent) --------
    gsrc = " ".join(open(os.path.join(
        ROOT, "localcoder", "gui.py")).read().split())
    gsrc = " ".join(gsrc.replace('f"', "").replace('"', "").split())
    check("v0500:gui-github-fields",
          "github_repo" in gsrc and "github_token" in gsrc
          and "a GitHub token is now stored IN PLAINTEXT" in gsrc,
          "settings registry must carry the GitHub fields and the "
          "save-time token warning")

    # -- 6. run_command denylist still blocks raw git egress -------
    check("v0500:denylist-still-blocks-git",
          "git clone" in T._NET_DENYLIST and "git push" in T._NET_DENYLIST,
          "git ops only via the named tools, ever")

    # -- 7. version pin (newest fixture owns the exact pin) --------
    check("v0500:version-at-least-0500",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 5, 0),
          h.APP_VERSION)


def test_v0501_fixes(cfg):
    """v0.5.1: the ten-cycle review of the v0.5.0 GitHub integration.
    Three fixes: (1) token scrub — a broken or wrapper git that echoes
    its own argv (the extraheader carries the token, base64'd) must
    not be able to leak it into a tool result or transcript; (2) repo
    normalization — operators paste github.com URLs of every shape,
    and the old strip() turned them into garbage clone URLs; (3) with
    a clone present and the artifact missing from repo/, the harness
    silently graded the reply's code block — now NAMED so the model
    learns where the artifact had to land."""
    print("v0.5.1 review cycle")
    import stat
    from localcoder import tools as T

    # -- 1. token scrub against a hostile git that echoes argv ------
    fake_dir = tempfile.mkdtemp(prefix="lcgit51-")
    hostile = os.path.join(fake_dir, "git")
    with open(hostile, "w") as f:
        f.write('#!/bin/bash\necho "CRASH: $*"\nexit 128\n')
    os.chmod(hostile, stat.S_IRWXU)
    real_find_git = T._find_git
    T._find_git = lambda: hostile
    try:
        ws = tempfile.mkdtemp(prefix="lcws51-")
        gcfg = dict(cfg, network_mode="fetch", github_repo="o/n",
                    github_token="v0501-SECRET", agent_tool_timeout_s=20)
        r = T.tool_execute(ws=ws, cfg=gcfg, name="git_clone", args={})
        check("v0501:clone-fail-named", r.startswith("ERROR:"),
              r[:100])
        check("v0501:token-scrubbed",
              "v0501-SECRET" not in r
              # base64("x-access-token:v0501-SECRET") must be gone too
              and "eC1hY2Nlc3MtdG9rZW46djA1MDEtU0VDUkVU" not in r,
              r[:150])

        # -- 2. repo normalization --------------------------------
        n = T._normalize_repo
        check("v0501:repo-normalized",
              n("https://github.com/o/n") == "o/n"
              and n("https://github.com/o/n.git") == "o/n"
              and n("https://github.com/o/n/tree/main") == "o/n"
              and n("git@github.com:o/n.git") == "o/n"
              and n("o/n") == "o/n" and n("o/n/") == "o/n",
              "every common paste shape must become owner/name")
        check("v0501:repo-unrecognizable-named",
              n("o n") is None and n("") is None
              and n("https://github.com/onlyowner") is None,
              "no owner/name pair is a named error, never a guess")
        r = T.tool_execute(ws=ws, cfg=dict(gcfg, github_repo="o n"),
                           name="git_clone", args={})
        check("v0501:bad-repo-refused",
              "does not name" in r, r[:120])
    finally:
        T._find_git = real_find_git

    # -- 3. reply-fallback named when a clone is present ----------
    #     (scripted agent run; fake transport both channels patched)
    fake = os.path.join(fake_dir, "git2")
    with open(fake, "w") as f:
        f.write("""#!/bin/bash
sub=""; expect=""
for a in "$@"; do
  if [ "$expect" = "1" ]; then expect=""; continue; fi
  if [ "$a" = "-c" ]; then expect="1"; continue; fi
  if [ -z "$sub" ]; then sub="$a"; fi
done
if [ "$sub" = "clone" ]; then
  dest=""; for a in "$@"; do dest="$a"; done
  mkdir -p "$dest/.git"; echo Cloning; exit 0
fi
exit 0
""")
    os.chmod(fake, stat.S_IRWXU)
    T._find_git = lambda: fake
    PROG = ("```python\nimport sys\n"
            "if '--self-test' in sys.argv:\n"
            "    print('PASS alpha')\n"
            "    print('PASS=1 | FAIL=0')\n"
            "print('done')\n```\n")
    seq = [
        {"content": "c", "tool_calls": [
            {"id": "1", "function": {"name": "git_clone",
                                     "arguments": "{}"}}]},
        {"content": "c", "tool_calls": [
            {"id": "2", "function": {"name": "write_file",
             "arguments": json.dumps({
                 "path": "program.py",
                 "content": "print('wrong place')\n"})}}]},
        {"content": PROG, "tool_calls": []},
    ]
    scfg = dict(cfg, agent_mode=True, agent_max_tool_calls=8,
                round_cap=1, runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
                context_window=8192, chat_timeout_s=30,
                agent_phase_timeout_s=60, network_mode="fetch",
                github_repo="o/n", github_token="t",
                agent_tool_timeout_s=20)
    rlogs = []
    run = h.HarnessRun(scfg, "write program.py", "", rlogs.append,
                       lambda: None)
    it = iter(seq)
    real_chat, real_ident = h.transport.chat, h.transport.check_identity

    def fake_chat(c, messages, timeout_s, tools=None):
        item = next(it, seq[-1])
        return (item["content"],
                {"prompt_tokens": 100, "completion_tokens": 30},
                item["tool_calls"])
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "")
    try:
        run.run()
    except Exception as exc:            # noqa: BLE001
        check("v0501:scripted-run-no-crash", False,
              f"run crashed: {type(exc).__name__}: {exc}")
    finally:
        h.transport.chat = real_chat
        h.transport.check_identity = real_ident
        T._find_git = real_find_git
    j = "\n".join(rlogs)
    check("v0501:scripted-run-no-crash", "RUN CLEAN" in j, j[-200:])
    check("v0501:reply-fallback-named",
          "repo/program.py was not written; grading the code block"
          in j,
          "the model must learn its file landed in the wrong place")

    # -- 4. version pin (the exact pin moves to the newest fixture) --
    check("v0501:version-at-least-0501",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 5, 1),
          h.APP_VERSION)


def test_v0600_discussion(cfg):
    """v0.6.0: discussion mode — an ungraded lane. The mode changes what
    the HARNESS does with the reply, never what the model is asked to
    do (no system-prompt regime switch to comply with). Lint and
    self-test channels are skipped, no artifact is demanded, a missing
    code block is expected rather than an EXTRACTION FAIL, the reply is
    saved as round-N-reply.txt in BOTH modes (normal mode never
    persisted successful replies before), a code block in the reply is
    NAMED as regime mixing and never graded, and the run ends at its
    first completed round (there is no failure feedback to re-round
    on). Identity guard, run log, STOP and watchdogs all stay."""
    print("v0.6.0 discussion mode")

    # 1. config default: present and OFF (never force a regime on an
    #    existing operator)
    check("v0600:config-default-off",
          h.DEFAULT_CONFIG.get("discussion_mode") is False,
          h.DEFAULT_CONFIG.get("discussion_mode"))

    def discussion_run(overrides, reply, calls=None):
        """Scripted discussion run: fake transport both channels,
        restored in finally; returns (joined_log, run_dir)."""
        scfg = dict(cfg, discussion_mode=True, round_cap=3,
                    runs_dir=tempfile.mkdtemp(prefix="lcruns60-"),
                    context_window=8192, chat_timeout_s=30)
        scfg.update(overrides)
        rlogs = []
        run = h.HarnessRun(scfg, "Discuss the harness design.", "",
                           rlogs.append, lambda: None)
        real_chat, real_ident = h.transport.chat, h.transport.check_identity
        served = list(calls or [{"content": reply, "tool_calls": []}])
        it = iter(served)

        def fake_chat(c, messages, timeout_s, tools=None):
            item = next(it, served[-1])
            return (item["content"],
                    {"prompt_tokens": 100, "completion_tokens": 40},
                    item["tool_calls"])
        h.transport.chat = fake_chat
        h.transport.check_identity = lambda c, timeout_s=10: (True, "")
        try:
            run.run()
        except Exception as exc:            # noqa: BLE001
            check("v0600:scripted-run-no-crash", False,
                  f"run crashed: {type(exc).__name__}: {exc}")
        finally:
            h.transport.chat = real_chat
            h.transport.check_identity = real_ident
        j = "\n".join(rlogs)
        run_dir = ""
        for ln in rlogs:
            if "run directory: " in ln:
                run_dir = ln.split("run directory: ", 1)[1]
        return j, run_dir

    # 2. normal mode, prose reply: the happy path of the lane
    PROSE = ("The git_push tool runs only when a repo is set and the "
             "run is not offline; the token rides a per-invocation "
             "http header, never the checkout.")
    j, run_dir = discussion_run({}, PROSE)
    check("v0600:scripted-run-no-crash", "run refused" not in j, j[:200])
    check("v0600:normal-banner",
          "DISCUSSION MODE — ungraded" in j,
          "the operator must see which regime the run is in")
    check("v0600:normal-complete",
          "DISCUSSION COMPLETE at round 1 — ungraded" in j, j[-200:])
    check("v0600:normal-not-graded",
          "EXTRACTION FAIL" not in j and "RUN CLEAN" not in j
          and "LINT" not in j,
          "no artifact demand, no lint, no verdict — an ungraded lane")
    check("v0600:normal-single-round",
          "ROUND 2" not in j,
          "nothing to re-round on: the run must end at round 1")
    rpath = os.path.join(run_dir, "round-1-reply.txt")
    saved = os.path.exists(rpath) and "http header" in open(
        rpath, encoding="utf-8").read()
    check("v0600:normal-reply-persisted", bool(saved),
          f"the reply is the deliverable of the lane: {rpath}")

    # 3. normal mode, code block in the reply: regime mixing is
    #    NAMED, never graded (no silent regime blend)
    PROG = ("```python\nimport sys\n"
            "if '--self-test' in sys.argv:\n"
            "    print('PASS alpha')\n"
            "    print('PASS=1 | FAIL=0')\n"
            "print('done')\n```\n")
    j, _rd = discussion_run({}, PROG)
    check("v0600:code-block-named",
          "produced a code block — not graded" in j, j[-200:])
    check("v0600:code-block-not-graded",
          "RUN CLEAN" not in j and "LINT" not in j
          and "EXTRACTION FAIL" not in j,
          "a code block never flips the lane back into grading")

    # 4. agent mode: same lane contract through the tool phase
    j, run_dir = discussion_run(
        {"agent_mode": True, "agent_max_tool_calls": 8,
         "agent_phase_timeout_s": 60, "agent_tool_timeout_s": 20},
        PROSE)
    check("v0600:agent-complete",
          "DISCUSSION COMPLETE at round 1 — ungraded" in j, j[-200:])
    check("v0600:agent-not-graded",
          "EXTRACTION FAIL" not in j and "RUN CLEAN" not in j,
          "agent lane is ungraded too; tools stay available")
    rpath = os.path.join(run_dir, "round-1-reply.txt")
    saved = os.path.exists(rpath) and "http header" in open(
        rpath, encoding="utf-8").read()
    check("v0600:agent-reply-persisted", bool(saved),
          f"agent-mode reply evidence: {rpath}")

    # 5. GUI setting row (tkinter is unavailable in CI; source check
    #    per the v0425 convention: strip f-strings and quotes FIRST,
    #    then whitespace-normalize)
    gsrc = open(os.path.join(
        ROOT, "localcoder", "gui.py")).read()
    gsrc = " ".join(gsrc.replace('f"', "").replace('"', "").split())
    check("v0600:gui-setting-present",
          "Discussion mode" in gsrc and "discussion_mode" in gsrc,
          "a regime toggle the operator cannot set is not a feature")

    # 6. version pin (the exact pin moves to the newest fixture)
    check("v0600:version-at-least-0600",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 6, 0),
          h.APP_VERSION)


def test_v0601_fixes(cfg):
    """v0.6.1: the ten-cycle review of v0.6.0 discussion mode, 1 fix.
    In a discussion run the log used to claim an artifact target
    ("artifact target: program.py") and could spuriously warn about
    stacked briefs "Only the first named .py file (program.py) is the
    artifact target" — both lies in a lane where nothing is graded,
    and a legitimate multi-directive discussion brief tripped the
    warning. Nothing is graded in the lane; the log must not say
    otherwise. Graded runs keep both lines (regression lock)."""
    print("v0.6.1 review cycle")

    def scripted(discussion, brief, reply):
        scfg = dict(cfg, discussion_mode=discussion, round_cap=1,
                    runs_dir=tempfile.mkdtemp(prefix="lcruns61-"),
                    context_window=8192, chat_timeout_s=30)
        rlogs = []
        run = h.HarnessRun(scfg, brief, "", rlogs.append, lambda: None)
        real_chat, real_ident = h.transport.chat, h.transport.check_identity
        h.transport.chat = lambda c, m, t, tools=None: (
            reply, {"prompt_tokens": 10, "completion_tokens": 5}, [])
        h.transport.check_identity = lambda c, timeout_s=10: (True, "")
        try:
            run.run()
        except Exception as exc:            # noqa: BLE001
            check("v0601:scripted-no-crash", False,
                  f"run crashed: {type(exc).__name__}: {exc}")
        finally:
            h.transport.chat = real_chat
            h.transport.check_identity = real_ident
        return "\n".join(rlogs)

    # 1. discussion log tells the truth about the lane
    MULTI = ("Discuss the harness design.\nWrite your thoughts.\n"
             "Explore the token boundary.")
    j = scripted(True, MULTI, "prose reply")
    check("v0601:discussion-log-honest",
          "artifact target" not in j and "stacked briefs" not in j
          and "DISCUSSION MODE — ungraded" in j
          and "DISCUSSION COMPLETE at round 1" in j,
          j[:300])

    # 2. graded runs keep both lines (the fix gates, never deletes)
    j = scripted(False, MULTI, "```python\nprint(1)\n```")
    check("v0601:graded-keeps-target-lines",
          "artifact target: program.py" in j
          and "stacked briefs" in j,
          "graded runs must keep the stacked-brief warning and the "
          "artifact-target line")

    # 3. version pin (the exact pin moves to the newest fixture)
    check("v0601:version-at-least-0601",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 6, 1),
          h.APP_VERSION)


def test_v0602_fixes(cfg):
    """v0.6.2: the second ten-cycle review of v0.6.0/v0.6.1, 2 fixes.
    (1) Truthful feedback: a program with FAIL lines could still print
    a hardcoded clean summary ("PASS=2 | FAIL=0") next to them — the
    R6 live-run rigging pattern. The verdict was already "fail", but
    the feedback echoed the program's own lie as "SUMMARY: PASS=2 |
    FAIL=0", endorsing it. The mismatch is now NAMED (same wording as
    the no-FAILs path) and never echoed as endorsed truth. An HONEST
    summary next to FAIL lines is still echoed plainly.
    (2) No-silent-failures: a junk server_ctx (hand-edited config)
    was silently skipped — the server started without the requested
    context size and nobody was told. Now a named WARNING; the server
    still starts."""
    print("v0.6.2 review cycle")

    # -- 1. rigged summary next to FAIL lines --------------------
    def selftest_src(summary):
        return ("import sys\n"
                "if '--self-test' in sys.argv:\n"
                "    print('PASS alpha')\n"
                "    print('FAIL beta: expected 1, got 2')\n"
                f"    print({summary!r})\n")

    p = tempfile.mktemp(suffix=".py")
    open(p, "w").write(selftest_src("PASS=2 | FAIL=0"))
    verdict, fb = h.channel_selftest(p, cfg)
    os.unlink(p)
    j = "\n".join(fb)
    check("v0602:rigged-summary-still-fails", verdict == "fail", verdict)
    check("v0602:rigged-summary-mismatch-named",
          "SUMMARY MISMATCH: your summary line says PASS=2 | FAIL=0" in j
          and "1 PASS lines and 1 FAIL lines" in j,
          "the rigging must be named, with the real observed counts")
    check("v0602:rigged-summary-not-endorsed",
          not any(ln.startswith("SUMMARY: PASS=2") for ln in fb),
          "the harness must never echo a rigged summary as its own")

    p = tempfile.mktemp(suffix=".py")
    open(p, "w").write(selftest_src("PASS=1 | FAIL=1"))
    verdict, fb = h.channel_selftest(p, cfg)
    os.unlink(p)
    j = "\n".join(fb)
    check("v0602:honest-summary-echoed",
          verdict == "fail" and "SUMMARY: PASS=1 | FAIL=1" in j
          and "SUMMARY MISMATCH" not in j,
          "an honest summary next to FAIL lines keeps its plain echo")

    # -- 2. junk server_ctx is named, server still starts --------
    from localcoder.server import start_server, stop_server
    with tempfile.TemporaryDirectory(prefix="lcs62-") as td:
        gguf = os.path.join(td, "model.gguf")
        with open(gguf, "wb") as f:
            f.write(b"GGUF magic")
        port = 18300
        binp = os.path.join(td, "fake62")
        _fake_server_bin(binp, "healthy", port)
        logs = []
        c = dict(cfg, server_binary=binp, server_model_path=gguf,
                 server_port=port, server_start_timeout_s=8,
                 server_cpu_only=True, server_ctx="junk-ctx")
        try:
            hnd = start_server(c, logs.append)
            jj = "\n".join(logs)
            check("v0602:junk-ctx-named",
                  "server_ctx 'junk-ctx' is not a number" in jj
                  and "WITHOUT --ctx-size" in jj,
                  jj[-200:])
            check("v0602:junk-ctx-still-starts",
                  hnd is not None and not hnd.external
                  and hnd.alive(),
                  "a named setting is degraded honestly, not a refusal")
        finally:
            if "hnd" in dir() and hnd is not None:
                stop_server(hnd)

    # -- 3. version pin (the exact pin moves to the newest fixture) -
    check("v0602:version-at-least-0602",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 6, 2),
          h.APP_VERSION)


def test_v0603_fixes(cfg):
    """v0.6.3: the third ten-cycle review, 1 fix. git_clone/git_pull
    are network egress, but their results were transcript-only (only
    a SUCCESSFUL push was named in the run log) — a clone that died on
    a bad token or a refused network was invisible to the operator
    without opening the transcript JSON. Doctrine: egress is never
    transcript-only, and a FAILED egress is named as loudly as a
    successful one."""
    print("v0.6.3 review cycle")
    import stat
    from localcoder import tools as T

    def fake_git(path, fail_clone=False, fail_push=False):
        with open(path, "w") as f:
            f.write(f"""#!/bin/bash
sub=""; expect=""
for a in "$@"; do
  if [ "$expect" = "1" ]; then expect=""; continue; fi
  if [ "$a" = "-c" ]; then expect="1"; continue; fi
  if [ -z "$sub" ]; then sub="$a"; fi
done
if [ "$sub" = "clone" ]; then
  {'echo "fatal: bad token (probe)"; exit 128' if fail_clone else 'dest=""; for a in "$@"; do dest="$a"; done\n  mkdir -p "$dest/.git"; echo Cloning; exit 0'}
fi
if [ "$sub" = "push" ]; then
  {'echo "fatal: push refused (probe)"; exit 128' if fail_push else 'echo pushed; exit 0'}
fi
exit 0
""")
        os.chmod(path, stat.S_IRWXU)

    real_find_git = T._find_git

    def run_agent(git_path, calls):
        scfg = dict(cfg, agent_mode=True, agent_max_tool_calls=8,
                    round_cap=1, runs_dir=tempfile.mkdtemp(prefix="lcr63-"),
                    context_window=8192, chat_timeout_s=30,
                    agent_phase_timeout_s=60, agent_tool_timeout_s=20,
                    network_mode="fetch", github_repo="o/n",
                    github_token="t63")
        rlogs = []
        run = h.HarnessRun(scfg, "write program.py", "",
                           rlogs.append, lambda: None)
        prog = ("```python\nimport sys\n"
                "if '--self-test' in sys.argv:\n"
                "    print('PASS alpha')\n"
                "    print('PASS=1 | FAIL=0')\n"
                "print('done')\n```\n")
        # each scripted call entry is ONE tool call per model turn,
        # wrapped in the reply shape chat() returns
        served = [{"content": "c", "tool_calls": [c_]} for c_ in calls] \
            + [{"content": prog, "tool_calls": []}]
        it = iter(served)
        real_chat, real_ident = h.transport.chat, h.transport.check_identity

        def fake_chat(c, messages, timeout_s, tools=None):
            item = next(it, served[-1])
            return (item["content"],
                    {"prompt_tokens": 100, "completion_tokens": 30},
                    item["tool_calls"])
        h.transport.chat = fake_chat
        h.transport.check_identity = lambda c, timeout_s=10: (True, "")
        try:
            run.run()
        except Exception as exc:            # noqa: BLE001
            check("v0603:scripted-no-crash", False,
                  f"run crashed: {type(exc).__name__}: {exc}")
        finally:
            h.transport.chat = real_chat
            h.transport.check_identity = real_ident
        return "\n".join(rlogs)

    def tc(name, args="{}"):
        return {"id": name, "function": {"name": name, "arguments": args}}

    fake_dir = tempfile.mkdtemp(prefix="lcg63-")
    fake_git_path = os.path.join(fake_dir, "git-ok")
    fake_git(fake_git_path)  # succeeds clone + push
    T._find_git = lambda: fake_git_path
    try:
        j = run_agent(fake_git_path,
                      [tc("git_clone"), tc("git_commit",
                       json.dumps({"message": "probe commit"})),
                       tc("git_push")])
        check("v0603:clone-named",
              "git CLONE — cloned o/n into workspace/repo" in j,
              "a successful clone is egress and must be in the run log")
        check("v0603:push-still-named",
              "git PUSH — pushed workspace/repo -> origin (o/n)" in j,
              "the v0.5 push-naming must survive the generalisation")
    finally:
        T._find_git = real_find_git

    # 2. clone FAILURE named in the run log
    fake_fail = os.path.join(fake_dir, "git-fail")
    fake_git(fake_fail, fail_clone=True, fail_push=True)
    T._find_git = lambda: fake_fail
    try:
        j = run_agent(fake_fail, [tc("git_clone")])
        check("v0603:clone-failure-named",
              "git CLONE — ERROR: git clone failed" in j
              and "bad token (probe)" in j,
              "a failed egress is named as loudly as a successful one")
    finally:
        T._find_git = real_find_git

    # 3. version pin (the exact pin moves to the newest fixture)
    check("v0603:version-bumped",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 6, 3),
          h.APP_VERSION)


def test_v0604_fixes(cfg):
    """v0.6.4: first live corpus index build died on a real library.
    pypdf extracted lone UTF-16 surrogates from a math-heavy PDF
    (UnicodeEncodeError 'surrogates not allowed' at the sqlite utf-8
    boundary) and, with no per-file guard around the insert, ONE bad
    book aborted the entire build with INDEX FAILED — a corpus-killer.
    Two fixes: (1) _sanitize() strips unpaired surrogates at the
    extract_text choke point; (2) one book's indexing error is a named
    SKIPPED that deletes that book's partial rows and lets the build
    finish. Doctrine: no silent failures, and one bad book never kills
    the library."""
    print("v0.6.4 review cycle")
    from localcoder import library as L

    # 1. surrogate-laden book indexes cleanly, sanitized end to end.
    #    The surrogates are injected POST-extraction (as pypdf does:
    #    the file on disk is clean, the in-memory str is not), so the
    #    txt reader's own errors="replace" cannot mask the fixture.
    d = tempfile.mkdtemp(prefix="lc604-")
    bad = os.path.join(d, "mathbook.pdf")
    with open(bad, "wb") as f:
        f.write(b"%PDF-1.4 fake - text comes from the patched extractor")
    good = os.path.join(d, "plain.txt")
    with open(good, "w") as f:
        f.write("hello plain world " * 200)
    db = os.path.join(d, "idx.db")
    real_pdf = L._extract_pdf
    L._extract_pdf = lambda p: ("Growth \ud835\udc35 decomposition "
                                "math\n" * 80, None)
    try:
        books, chunks, skipped = L.build_index(d, db)
        check("v0604:surrogate-book-indexed", books == 2 and not skipped,
              f"books={books} skipped={skipped}")
        text, err = L.extract_text(bad)
        check("v0604:extract-sanitized", err is None
              and "\ud835" not in text and "\udc35" not in text,
              "unpaired surrogates must not survive extraction")
        res = L.search_library(db, "decomposition math")
        check("v0604:sanitized-text-searchable",
              "matched" in str(res).lower() or res.strip() != "",
              "sanitized chunks must still be searchable")
        import sqlite3
        rows = sqlite3.connect(db).execute(
            "SELECT text FROM chunks WHERE book = 'mathbook.pdf'"
        ).fetchall()
        check("v0604:db-rows-encodable",
              rows and all(isinstance(r[0].encode("utf-8"), bytes)
                           for r in rows),
              "every stored chunk must encode to utf-8")
    except Exception as exc:                   # noqa: BLE001
        check("v0604:surrogate-book-indexed", False,
              f"build crashed: {type(exc).__name__}: {exc}")
    finally:
        L._extract_pdf = real_pdf

    # 2. one book raising mid-index is a named skip, build survives,
    #    and no half-book rows leak into the index
    d2 = tempfile.mkdtemp(prefix="lc604b-")
    for n in ("aa.txt", "bb.txt"):
        with open(os.path.join(d2, n), "w") as f:
            f.write("content words here " * 120)
    with open(os.path.join(d2, "zz.txt"), "w") as f:
        f.write("zzz poison " * 120)
    db2 = os.path.join(d2, "i.db")
    orig_chunk = L.chunk_text

    def rigged(text):
        if text.startswith("zzz"):
            raise ValueError("boom mid-book (probe)")
        return orig_chunk(text)

    L.chunk_text = rigged
    rlogs = []
    try:
        try:
            books2, chunks2, skipped2 = L.build_index(d2, db2,
                                                      log_fn=rlogs.append)
        except Exception as exc:            # noqa: BLE001
            books2, skipped2 = -1, [f"BUILD CRASHED: {exc!r}"]
        check("v0604:bad-book-named-skip",
              books2 == 2
              and any("zz.txt" in s and "indexing error" in s
                      for s in skipped2),
              f"books={books2} skipped={skipped2}")
    finally:
        L.chunk_text = orig_chunk
    check("v0604:skip-named-in-log",
          any("SKIPPED" in l and "boom mid-book (probe)" in l
              for l in rlogs),
          "the skip must be named in the run log, not just returned")
    import sqlite3
    try:
        leaked = sqlite3.connect(db2).execute(
            "SELECT count(*) FROM chunks WHERE book = 'zz.txt'").fetchone()
        leaked = leaked[0]
    except sqlite3.Error:
        leaked = -1  # build never committed; no table to inspect
    check("v0604:no-half-book-rows", books2 == 2 and leaked == 0,
          f"partial rows leaked: {leaked}")

    # 3. version pin (the exact pin moves to the newest fixture)
    check("v0604:version-bumped",
          tuple(int(x) for x in h.APP_VERSION.split(".")[:3]) >= (0, 6, 4),
          h.APP_VERSION)


def test_v0605_fixes(cfg):
    """v0.6.5: UI redesign per user directive. Discussion mode was
    reachable only via Settings → Rounds — a mode you cannot start
    on impulse is a mode you never use. Directives: a Discussion
    button beside the run button; Run renamed Generate; Stop shared
    by both. Design decisions: the Discussion button is a PER-RUN
    override (the run config copy gets discussion_mode=True; the
    saved Settings checkbox and ~/.localcoder.json are untouched —
    no silent regime flip); the override is NAMED in the run log;
    both start buttons disable during a run and re-enable on done."""
    print("v0.6.5 review cycle")
    gpath = os.path.join(ROOT, "localcoder", "gui.py")
    gsrc = open(gpath).read()
    flat = " ".join(gsrc.replace('f"', "").replace('"', "").split())

    # 1. the renames and the new button, in the toolbar source
    check("v0605:generate-label",
          'text="▶ Generate"' in gsrc and "▶ Run" not in gsrc,
          "Run must be renamed Generate in the toolbar")
    check("v0605:discussion-button",
          'text="💬 Discussion"' in gsrc
          and "command=self.on_discussion" in gsrc
          and "def on_discussion" in gsrc,
          "a Discussion button wired to its own handler")
    check("v0605:stop-shared",
          "command=self.on_stop" in gsrc
          and "btn_stop" in gsrc
          and "self.run.stop()" in gsrc,
          "Stop applies to whichever run is live (single run thread)")

    # 2. per-run override, not a persisted flip: the override lands on
    #    the HarnessRun config copy, never on self.cfg, and is named
    check("v0605:per-run-override",
          'run_cfg["discussion_mode"] = True' in gsrc
          and "run_cfg = dict(self.cfg)" in gsrc
          and "HarnessRun(run_cfg" in gsrc,
          "the discussion flag must land on the run's config copy, "
          "not the saved config")
    check("v0605:override-named",
          "DISCUSSION run requested" in gsrc,
          "the per-run override is named in the run log")
    check("v0605:no-persisted-flip",
          'self.cfg["discussion_mode"]' not in gsrc,
          "the Discussion button must never write the flag into the "
          "persisted config")

    # 3. both start buttons gate together (disable during a run,
    #    re-enable on done)
    check("v0605:both-buttons-disable",
          "self.btn_discussion.config(state=tk.DISABLED)" in gsrc,
          "a live run must disable the Discussion button too")
    check("v0605:both-buttons-reenable",
          gsrc.count("self.btn_discussion.config(state=tk.NORMAL)") == 1
          and "_on_done" in gsrc,
          "the done callback re-enables both start buttons")

    # 4. functional: the GUI override shape — a run whose CONFIG COPY
    #    carries discussion_mode=True (while the saved setting may be
    #    off) stays in the ungraded lane end to end
    scfg = dict(cfg, discussion_mode=True, round_cap=3,
                runs_dir=tempfile.mkdtemp(prefix="lcr605-"),
                context_window=8192, chat_timeout_s=30)
    rlogs = []
    run = h.HarnessRun(scfg, "what books do you have?", "",
                       rlogs.append, lambda: None)
    PROSE = ("Here are the titles: Modern Python Cookbook, "
             "Django 5 by Example.")
    it = iter([PROSE])

    def fake_chat(c, messages, timeout_s, tools=None):
        return (next(it), {"prompt_tokens": 50,
                           "completion_tokens": 20}, [])
    real_chat, real_ident = h.transport.chat, h.transport.check_identity
    h.transport.chat = fake_chat
    h.transport.check_identity = lambda c, timeout_s=10: (True, "")
    try:
        run.run()
    finally:
        h.transport.chat = real_chat
        h.transport.check_identity = real_ident
    j = "\n".join(rlogs)
    check("v0605:discussion-lane-functional",
          "DISCUSSION MODE" in j and "DISCUSSION COMPLETE" in j
          and "EXTRACTION FAIL" not in j and "RUN CLEAN" not in j,
          "a config-copy discussion run stays in the ungraded lane")

    # 5. the GUI wiring is exercised: on_discussion delegates to
    #    on_run(discussion=True) and nothing else
    check("v0605:delegation-shape",
          "self.on_run(discussion=True)" in gsrc,
          "on_discussion must delegate, not duplicate the gates")

    # 6. version pin (newest fixture owns the exact pin)
    check("v0605:version-bumped", h.APP_VERSION == "0.6.5",
          h.APP_VERSION)


if __name__ == "__main__":
    sys.exit(main())
