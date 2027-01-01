# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Prompt construction: the contract, the agent addendum, the
network policy clause, and per-round message assembly."""
import re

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

SELF_TEST_EXEMPLAR = (
    "\n\nEXEMPLAR self-test — copy this exact shape (substitute your "
    "own code and test names). It shows the three things small "
    "programs most often get wrong: capturing printed output, "
    "single-token test names, and a computed summary line:\n"
    "```python\n"
    "import sys\n"
    "import io\n"
    "import contextlib\n"
    "\n"
    "def run_tests():\n"
    "    passed = 0\n"
    "    failed = 0\n"
    "    captured = io.StringIO()\n"
    "    with contextlib.redirect_stdout(captured):\n"
    "        do_the_thing()   # call the code under test\n"
    "    out = captured.getvalue().strip()\n"
    "    if out == \"the expected output\":\n"
    "        passed += 1\n"
    "        print(\"PASS do_the_thing\")\n"
    "    else:\n"
    "        failed += 1\n"
    "        print(f\"FAIL do_the_thing: expected 'the expected output', \"\n"
    "              f\"got '{out}'\")\n"
    "    print(f\"PASS={passed} | FAIL={failed}\")\n"
    "\n"
    "if __SELF_TEST_ARG__ in sys.argv:\n"
    "    run_tests()\n"
    "```\n"
    "Notes: if the brief says the program must PRINT, the print call "
    "returns None — never compare its return value to a string; "
    "capture stdout with contextlib.redirect_stdout as above. Test "
    "names may contain spaces and punctuation but must be non-empty, "
    "at most 80 characters, and must not contain the word FAIL; "
    "single-token names like 'basic_print' are still the safest. When "
    "tests are data-driven, carry the name WITH the data — write "
    "tests as ('basic_palindrome', 'racecar', True) tuples and "
    "unpack 'for name, s, expected in tests:' — and pass the INPUT to "
    "the function, never the name. The final summary must be computed "
    "from real counters, never hardcoded."
)



AGENT_PROMPT_ADDENDUM = (
    "\n\nAGENT MODE: you have tools — list_files, read_file, write_file, "
    "edit_file, run_command. All file paths are relative to a private "
    "workspace that starts empty each run. Explore and experiment freely "
    "with run_command (it is watched by a timeout; output is truncated), "
    "but the finished program MUST exist as 'program.py' in the workspace "
    "by your final reply — write it there with write_file. The harness "
    "will lint and self-test program.py exactly as in normal mode; a "
    "final reply without program.py on disk is treated as an extraction "
    "failure. Do not touch files outside the workspace; such calls fail "
    "loudly."
)


def extract_code_block(text):
    """Return the first fenced python code block, or None. Accepts
    the ways small models actually write fences: any-case language
    tags (```PYTHON), code starting on the fence line
    (```python x = 1), and 3-or-more-backtick fences (the
    2026-12-03 review, fix 8 — each miss cost a whole round)."""
    if not text:
        return None
    fence = re.search(
        r"```+(?:[A-Za-z][\w.+-]*)?[ \t\r]*\n(.*?)```+",
        text, re.IGNORECASE | re.DOTALL)
    if fence and fence.group(1).strip():
        return fence.group(1).strip() + "\n"
    fence = re.search(
        r"```(?:python|py)[ \t]+([^\n]+)\n(.*?)```+",
        text, re.IGNORECASE | re.DOTALL)
    if fence:
        block = (fence.group(1) + "\n" + fence.group(2)).strip()
        # an empty ```python block is no code at all: return None so
        # the runner re-rounds instead of linting a whitespace artifact
        return block + "\n" if block else None
    return None


def _network_clause(cfg):
    mode = cfg.get("network_mode", "offline")
    if mode == "offline":
        return ("\n\nNETWORK: this run is offline. No network access of "
                "any kind is available; run_command blocks network "
                "commands. If the brief cannot be satisfied offline, say "
                "so in your final reply instead of trying.")
    if mode == "fetch":
        allow = cfg.get("fetch_allowlist", "").strip()
        desc = (f"restricted to these domains: {allow}" if allow
                else "not domain-restricted")
        return ("\n\nNETWORK: network access is available ONLY through "
                "the fetch_url tool (GET, audited, " + desc + "). "
                "run_command still blocks network commands.")
    return ("\n\nNETWORK: open mode — network commands are permitted. "
            "Every outbound touch is on the transcript; keep fetches "
            "few and justified.")


def _library_clause(cfg):
    if not cfg.get("agent_mode"):
        return ""
    from .library import index_ok
    if not index_ok(cfg.get("library_db", "")):
        return ""
    return ("\n\nLIBRARY: a local indexed library of coding books, "
            "technical specifications and code examples is available "
            "through the search_library tool (keywords, returns "
            "passages with provenance). Consult it before guessing at "
            "an API, protocol or hardware detail, and name the source "
            "book in a comment when a passage materially shapes the "
            "program. Retrieval is local; it works in offline runs.")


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
        errs = ("\n".join(previous_errors) if previous_errors
                else "(none recorded)")
        user = (f"{parts[0]}\n\n(Task continues after defects; "
                f"reference documents omitted to save context.)\n\n"
                f"PREVIOUS ERRORS (from round {round_no - 1}):\n"
                + errs)
    return [
        {"role": "system",
         "content": (SYSTEM_PROMPT.format(
             self_test_arg=cfg["self_test_arg"])
             # v0.4.11: a worked example of the self-test protocol.
             # The verbal spec alone lost whole rounds in both live
             # runs (20261203-181044, 20261203-182136).
             + SELF_TEST_EXEMPLAR.replace(
                 "__SELF_TEST_ARG__", cfg["self_test_arg"])
             + (AGENT_PROMPT_ADDENDUM if cfg.get("agent_mode") else "")
             + (_network_clause(cfg) if cfg.get("agent_mode") else "")
             + _library_clause(cfg))},
        {"role": "user", "content": user},
    ]

