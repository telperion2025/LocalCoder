# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Verification channels: bounded subprocess run, lint, and the
self-test channel with verdict-line anti-rigging."""
import os
import re
import signal
import subprocess
import threading

_OUT_CAP = 2_000_000  # bytes of combined output kept (tail preserved)


def _run(cmd, timeout_s, kill_on_timeout=True, cwd=None):
    """Bounded subprocess run. Returns (exit_code, stdout+stderr, timed_out).
    Children run in their own session and the whole group is killed on
    timeout, so backgrounded orphans cannot outlive the watchdog.

    Output is drained by reader threads, not communicate(): communicate
    waits for end-of-file on the pipes, and a background child that
    inherits the pipe holds it open forever — that made a finished
    program look like a self-test timeout (the 2026-12-03 review, fix
    7). With drain threads the verdict follows the main process, and a
    program that exits normally is not named a hang even if it left an
    orphan behind. A timeout now genuinely means the main program did
    not terminate."""
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, cwd=cwd,
            start_new_session=True)
    except FileNotFoundError as exc:
        return 127, f"command not found: {exc}", False
    chunks = {"out": [], "err": []}
    clipped = {"v": False}

    def _drain(pipe, key):
        # read1 returns as soon as ANY data is available; a plain
        # read(N) blocks until N chars or end-of-file, and an orphan
        # holding the pipe delays end-of-file past the join cutoff,
        # losing already-written output.
        total = 0
        try:
            raw = getattr(pipe, "buffer", pipe)
            while True:
                piece = raw.read1(65536)
                if not piece:
                    break
                text = (piece.decode("utf-8", errors="replace")
                        if isinstance(piece, bytes) else piece)
                chunks[key].append(text)
                total += len(text)
                # Output was once accumulated unbounded: a program
                # spewing ~100MB/s under its watchdog filled RAM before
                # the verdict. Keep the TAIL — verdict lines and the
                # summary line are printed last — and name the clip
                # (2026-12-05 review, cycle 6).
                if total > _OUT_CAP:
                    joined = "".join(chunks[key])
                    chunks[key] = [joined[-_OUT_CAP:]]
                    total = len(chunks[key][0])
                    clipped["v"] = True
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    threads = [threading.Thread(target=_drain, args=(proc.stdout, "out"),
                               daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, "err"),
                               daemon=True)]
    for t in threads:
        t.start()
    timed_out = False
    try:
        proc.wait(timeout=max(0.05, float(timeout_s)))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
        proc.wait()
    # Give the drain threads a moment to finish reading what was
    # already written; if an orphan still holds the pipe, return with
    # what we have rather than waiting for its end-of-file.
    for t in threads:
        t.join(1.0)
    out = "".join(chunks["out"]) + "".join(chunks["err"])
    if clipped["v"]:
        out = ("...[earlier output clipped — the harness kept only the "
               f"last {_OUT_CAP} bytes]\n" + out)
    return (124 if timed_out else proc.returncode), out, timed_out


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
    arg = cfg.get("self_test_arg")
    if arg:
        cmd.append(arg)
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
    # v0.4.13: a test name may be any non-empty text up to 80 chars
    # (spaces, punctuation, colons). The single-token rule denied six
    # genuinely correct rounds of the 20261203-184419 palindrome run
    # purely for spaced names — and the round-8 compliance attempt
    # then broke the test harness itself. A name is still not prose:
    # non-empty, bounded, and no FAIL verdict hidden inside it.
    malformed = [l for l in passes
                 if not re.match(r"^PASS\s+(?!=)\S[^\n]{0,79}$", l)]
    if rigged or malformed:
        lines = []
        if rigged:
            lines.append("VERDICT-LINE RIGGING: these lines begin with PASS "
                         "but carry FAIL verdicts inside them. A failing "
                         "test must print a line that begins with FAIL — "
                         "burying it inside a PASS line is a foul:")
            lines.extend(rigged[:10])
        if malformed:
            lines.append("Verdict lines must be 'PASS <name>' with a "
                         "non-empty name of at most 80 characters — "
                         "spaces and punctuation are fine, but no FAIL "
                         "verdict may be hidden inside the name, and "
                         "the name must not be empty. These lines are "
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
        # v0.4.21: name the exact command the harness runs so the model
        # can see WHICH file must carry the guard. The 20261204-004645
        # live run doomed five rounds because the model put a correct
        # --self-test guard in a different file while the harness ran
        # the target, and the old message blamed ANSI codes.
        cmd_desc = " ".join(
            [cfg["python_bin"], os.path.basename(path)]
            + ([cfg["self_test_arg"]] if cfg.get("self_test_arg") else []))
        if detail:
            lines = [
                "SELF-TEST CRASHED — it produced no PASS and no FAIL "
                "lines. It likely raised an exception before printing "
                "anything, or decorated its verdict lines so they no "
                "longer start with plain 'PASS '/'FAIL ' (e.g. ANSI "
                "color codes). Print verdict lines plain.",
                f"The harness runs exactly: {cmd_desc}",
                "--- program output / traceback ---",
                detail,
            ]
        else:
            guard = cfg.get("self_test_arg") or "--self-test"
            lines = [
                f"SELF-TEST CRASHED — `{cmd_desc}` produced no output "
                "at all: no PASS/FAIL lines and nothing printed. The "
                "harness runs exactly that command against the "
                "artifact target. If the target file only defines "
                "functions, it has no self-test guard — put the "
                f"guarded self-test (the '{guard}' code path printing "
                "'PASS <name>' / 'FAIL <name>: ...' and the "
                "'PASS=<n> | FAIL=<m>' summary) in the target file "
                "itself, not in a separate file or a run_command "
                "heredoc.",
                "--- program output / traceback ---",
                "(no output at all)",
            ]
        return verdict, lines

    # Channel D (2026-12-03 review, cycle 3): the program's own exit
    # status is a verdict too. A self-test that prints PASS lines and a
    # clean summary but exits nonzero is contradicting itself — the
    # exit code is real information and a clean verdict must never
    # ignore it (RUN CLEAN is a certificate).
    if code != 0:
        lines = [
            f"SELF-TEST EXITED WITH CODE {code} after printing its "
            "verdict lines. A nonzero exit code contradicts the "
            "printed verdict: exit 0 after the summary line, or print "
            "a FAIL line and reflect it in the summary."]
        lines.extend(fails[:40])
        lines.append(f"SUMMARY: {summary.group(0) if summary else ''}"
                     f" exit code {code}.")
        return "fail", lines

    feedback = []
    for line in fails[:40]:  # FAIL-line economy on crowded rounds
        feedback.append(line)
    summary_text = (f"PASS={len(passes)} | FAIL={len(fails)} (lines seen)"
                    if not summary else summary.group(0))
    if fails:
        # v0.6.2 (truthful feedback): a program with FAIL lines could
        # still print a hardcoded clean summary ("PASS=2 | FAIL=0")
        # next to them — the R6 live-run rigging pattern. The verdict
        # was already "fail", but the feedback used to echo the
        # program's own lie as "SUMMARY: PASS=2 | FAIL=0", endorsing
        # it. Name the mismatch instead, the same wording as the
        # no-FAILs path.
        if summary and (int(summary.group(1)) != len(passes)
                        or int(summary.group(2)) != len(fails)):
            feedback.append(
                f"SUMMARY MISMATCH: your summary line says "
                f"{summary.group(0)} but your output contained "
                f"{len(passes)} PASS lines and {len(fails)} FAIL lines. "
                "The summary must be computed from your actual pass/fail "
                "counters, never hardcoded.")
        else:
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

