"""Verification channels: bounded subprocess run, lint, and the
self-test channel with verdict-line anti-rigging."""
import os
import re
import signal
import subprocess

def _run(cmd, timeout_s, kill_on_timeout=True, cwd=None):
    """Bounded subprocess run. Returns (exit_code, stdout+stderr, timed_out).
    Children run in their own session and the whole group is killed on
    timeout, so backgrounded orphans cannot outlive the watchdog."""
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, stdin=subprocess.DEVNULL, cwd=cwd,
            start_new_session=True)
        try:
            out, err = proc.communicate(timeout=timeout_s)
            return (proc.returncode, (out or "") + (err or ""), False)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                proc.kill()
            out, err = proc.communicate()

            def _dec(x):
                if isinstance(x, bytes):
                    return x.decode("utf-8", errors="replace")
                return x or ""

            return 124, _dec(out) + _dec(err), True
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}", False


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
    cwd = os.path.dirname(os.path.abspath(path))
    code, output, timed_out = _run(cmd, cfg["self_test_timeout_s"], cwd=cwd)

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

