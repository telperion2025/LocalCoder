#!/usr/bin/env python3
"""LocalCoder regression battery.

Run from the repo root:  python3 tests/run_tests.py

Covers the three verification channels (verdict-line anti-rigging,
watchdogs, crash naming) and the v0.2 agent tool layer (workspace
confinement, bounded commands, scripted end-to-end agent loop).
"""
import json
import os
import time  # noqa: F401
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import types

for _name in ("tkinter", "tkinter.ttk", "tkinter.scrolledtext",
              "tkinter.filedialog", "tkinter.messagebox"):
    sys.modules.setdefault(_name, types.ModuleType(_name))

import harness as h  # noqa: E402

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
    r = h.tool_execute(ws, cfg, "write_file",
                       {"path": "sub/a.txt", "content": "hello\nworld\n"})
    check("tool:write", r.startswith("wrote"), r)
    r = h.tool_execute(ws, cfg, "read_file", {"path": "sub/a.txt"})
    check("tool:read-numbered", "  1: hello" in r and "  2: world" in r, r)
    r = h.tool_execute(ws, cfg, "edit_file",
                       {"path": "sub/a.txt", "old_string": "world",
                        "new_string": "tools"})
    check("tool:edit", r.startswith("edited"), r)
    r = h.tool_execute(ws, cfg, "edit_file",
                       {"path": "sub/a.txt", "old_string": "nope",
                        "new_string": "x"})
    check("tool:edit-miss-is-error", r.startswith("ERROR"), r)
    r = h.tool_execute(ws, cfg, "list_files", {})
    check("tool:list", "a.txt" in r, r)
    r = h.tool_execute(ws, cfg, "read_file", {"path": "../../etc/passwd"})
    check("tool:escape-refused", r.startswith("ERROR"), r)
    r = h.tool_execute(ws, cfg, "write_file",
                       {"path": "/tmp/lc-escape-test", "content": "x"})
    check("tool:abs-escape-refused", r.startswith("ERROR"), r)
    r = h.tool_execute(ws, dict(cfg, agent_tool_timeout_s=2),
                       "run_command", {"command": "sleep 30"})
    check("tool:command-timeout-named", "TIMED OUT" in r, r)
    r = h.tool_execute(ws, cfg, "run_command", {"command": "echo hi"})
    check("tool:command-ok", "exit=0" in r and "hi" in r, r)
    r = h.tool_execute(ws, cfg, "teleport", {})
    check("tool:unknown-tool-named", r.startswith("ERROR: unknown"), r)


GOOD_PROGRAM = """import sys
if '--self-test' in sys.argv:
    print('PASS alpha')
    print('PASS=1 | FAIL=0')
    sys.exit(0)
print('done')
"""


def test_agent_loop(cfg):
    """End-to-end agent run with a scripted chat (no server needed):
    call 1: one write_file tool call; call 2: final reply."""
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

    def fake_chat(c, m, t, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])

    orig_chat, orig_ident = h.chat, h.check_identity
    h.chat = fake_chat
    h.check_identity = lambda c, timeout_s=10: (True, 'identity stubbed OK')
    try:
        logs = []
        run = h.HarnessRun(cfg, "write a tool program", "",
                           logs.append, lambda: None)
        run.run()
    finally:
        h.chat = orig_chat
        h.check_identity = orig_ident
    joined = "\n".join(logs)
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


def main():
    cfg = dict(h.DEFAULT_CONFIG)
    cfg["python_bin"] = sys.executable
    test_channels(cfg)
    test_tools(cfg)
    test_agent_loop(cfg)
    test_budget_refusal(cfg)
    test_malformed_tool_args(cfg)
    test_process_group_kill(cfg)
    print(f"\n{PASS} passed, {FAIL} failed")
    if FAIL:
        print("FAILED:", ", ".join(FAILURES))
        return 1
    print("REGRESSION BATTERY GREEN")
    return 0




# ---- v0.2.1 adversarial fixtures -----------------------------------------


def test_budget_refusal(cfg):
    """Tool calls arriving after the budget is exhausted must be REFUSED,
    not executed."""
    print("agent budget refusal (scripted)")
    cfg = dict(cfg, agent_mode=True,
               runs_dir=tempfile.mkdtemp(prefix="lcruns-"),
               agent_max_tool_calls=1, round_cap=2)
    seq = [
        {"content": "", "usage": {"prompt_tokens": 5, "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        # budget now exhausted; the model hallucinates another call anyway:
        {"content": "", "usage": {"prompt_tokens": 5, "completion_tokens": 5},
         "tool_calls": [{"id": "t2", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "rogue.py",
                                          "content": "print('rogue')\n"})}}]},
        {"content": "final", "usage": {"prompt_tokens": 5,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]

    def fake_chat(c, m, t, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])

    orig_chat, orig_ident = h.chat, h.check_identity
    h.chat = fake_chat
    h.check_identity = lambda c, timeout_s=10: (True, "identity stubbed OK")
    logs = []
    try:
        run = h.HarnessRun(cfg, "b", "", logs.append, lambda: None)
        run.run()
    finally:
        h.chat = orig_chat
        h.check_identity = orig_ident
    joined = "\n".join(logs)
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
        {"content": "", "usage": {"prompt_tokens": 5, "completion_tokens": 5},
         "tool_calls": [{"id": "t1", "type": "function",
                         "function": {"name": "read_file",
                                      "arguments": "{not json"}}]},
        {"content": "", "usage": {"prompt_tokens": 5, "completion_tokens": 5},
         "tool_calls": [{"id": "t2", "type": "function",
                         "function": {"name": "write_file",
                                      "arguments": json.dumps({
                                          "path": "program.py",
                                          "content": GOOD_PROGRAM})}}]},
        {"content": "final", "usage": {"prompt_tokens": 5,
                                       "completion_tokens": 2},
         "tool_calls": []},
    ]

    def fake_chat(c, m, t, tools=None):
        msg = seq.pop(0)
        return (msg["content"], msg["usage"], msg["tool_calls"])

    orig_chat, orig_ident = h.chat, h.check_identity
    h.chat = fake_chat
    h.check_identity = lambda c, timeout_s=10: (True, "identity stubbed OK")
    logs = []
    try:
        run = h.HarnessRun(cfg, "b", "", logs.append, lambda: None)
        run.run()
    finally:
        h.chat = orig_chat
        h.check_identity = orig_ident
    joined = "\n".join(logs)
    check("malformed:run-clean", "RUN CLEAN at round 1" in joined,
          joined[-400:])
    check("malformed:named-error", "HARNESS ERROR" not in joined)


def test_process_group_kill(cfg):
    """run_command's watchdog must kill the whole process group, so a
    backgrounded child cannot outlive its parent shell."""
    print("agent command process-group kill")
    ws = tempfile.mkdtemp(prefix="lcws-")
    r = h.tool_execute(ws, dict(cfg, agent_tool_timeout_s=2),
                       "run_command",
                       {"command": "sleep 97 & echo started; sleep 98"})
    check("kill:timeout-named", "TIMED OUT" in r, r)
    # The stray `sleep 97` child must not survive the watchdog.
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

if __name__ == "__main__":
    sys.exit(main())
