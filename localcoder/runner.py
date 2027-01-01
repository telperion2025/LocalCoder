# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""HarnessRun: the worker thread driving rounds, the agent tool
phase, and the verification pipeline. Transport calls go through the
module attribute (transport.chat) so tests can patch them."""
import json
import os
import re
import threading

# v0.4.19: the artifact filename comes from the brief when it names
# one ("... to palindrome.py" / "in foo.py"), defaulting to
# program.py. The 20261203-224844 run failed 8 rounds because the
# brief said palindrome.py and extraction demanded program.py —
# the model was RIGHT and the harness was wrong.
_TARGET_FILE_RE = re.compile(r"\b([A-Za-z0-9_\-]+\.py)\b")


_URL_RE = re.compile(r"https?://\S+", re.I)


def _target_file(brief):
    # v0.4.22: strip URLs first — a link like
    # https://x.com/doc.py would otherwise hijack the artifact target
    # (a URL's .py is a path segment, not a brief's artifact name).
    m = _TARGET_FILE_RE.search(_URL_RE.sub(" ", brief or ""))
    return m.group(1) if m else "program.py"

import time

from . import transport
from .channels import channel_lint, channel_selftest
from .library import index_ok
from .prompts import build_messages, extract_code_block
from .tools import (TOOLS_SPEC, tool_execute,
                   _sandbox_preflight, git_tools_on,
                   _GIT_TOOL_NAMES)

class HarnessRun(threading.Thread):
    def __init__(self, cfg, brief, docs, log_fn, done_fn):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.brief = brief.strip()
        self.target = _target_file(self.brief)
        self.docs = docs
        self.log_fn = log_fn
        self.done_fn = done_fn
        self.stop_flag = threading.Event()
        self.run_dir = None
        self.ws_dir = None

    def stop(self):
        self.stop_flag.set()

    def log(self, msg):
        self.log_fn(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def _ctx_window(self, cfg):
        """v0.4.12: the assumed KV context window, from the
        context_window config. Set it to match an external server's
        --ctx-size; the in-house starter's window is server_ctx."""
        try:
            w = int(cfg.get("context_window", 0))
        except (TypeError, ValueError):
            w = 0
        return w if w > 0 else 8192

    def _ctx_line(self, cfg, used):
        """One round's context meter line. `used` is the KV footprint
        (prompt + completion tokens of the call just made)."""
        w = self._ctx_window(cfg)
        pct = (100 * used) // w
        return (f"context: {used}/{w} tokens used ({pct}% of window, "
                "window from the context_window config)")

    def _maybe_compress_errors(self, cfg, errors, prompt_tokens):
        """v0.4.12: named, deterministic context compression between
        rounds. When the previous round's prompt passed
        ctx_compress_fraction of the window, keep only the newest
        ctx_keep_feedback items and mark the omission. Trim-oldest,
        keep-newest is standard practice (opencode, Apache-2.0,
        trims transcripts the same way; this implementation is ours).
        Compression is LOUD: the log names the trigger and the model
        sees a marker where older feedback was — never a silent
        deletion. Returns (errors, compressed?)."""
        w = self._ctx_window(cfg)
        try:
            frac = float(cfg.get("ctx_compress_fraction", 0.6))
        except (TypeError, ValueError):
            frac = 0.6
        frac = min(0.95, max(0.1, frac))
        try:
            keep = max(1, int(cfg.get("ctx_keep_feedback", 2)))
        except (TypeError, ValueError):
            keep = 2
        thresh = int(w * frac)
        if prompt_tokens <= thresh or len(errors) <= keep:
            return errors, False
        dropped = len(errors) - keep
        self.log(f"CONTEXT COMPRESSED: the last round's prompt was "
                 f"{prompt_tokens} tokens, past {thresh} "
                 f"({int(frac * 100)}% of the {w}-token window). "
                 f"Keeping the newest {keep} feedback item(s); "
                 f"dropping {dropped} older item(s).")
        marker = (f"(context compressed to fit the window: {dropped} "
                   "older feedback item(s) from earlier rounds were "
                   "omitted; only the freshest feedback follows. "
                   "Fix the defects below.)")
        return [marker] + list(errors[-keep:]), True

    def mk_run_dir(self):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = os.path.join(self.cfg["runs_dir"], stamp)
        n = 1
        while True:
            # two runs in the same second must not share a directory
            # (briefs and artifacts would mix silently). The old
            # exists()-then-makedirs check raced: two threads both saw
            # "missing" and makedirs(exist_ok=True) masked the loss.
            # The .owner marker is created with O_EXCL, the one atomic
            # "we own it" primitive (2026-12-06 review, cycle 3).
            try:
                os.makedirs(base, exist_ok=True)
                if os.listdir(base):
                    n += 1
                    base = os.path.join(self.cfg["runs_dir"],
                                        f"{stamp}-{n}")
                    continue
                fd = os.open(os.path.join(base, ".owner"),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()}:{threading.get_ident()}"
                         .encode())
                os.close(fd)
                self.run_dir = base
                return base
            except FileExistsError:
                n += 1
                base = os.path.join(self.cfg["runs_dir"],
                                    f"{stamp}-{n}")

    def write(self, name, content):
        with open(os.path.join(self.run_dir, name), "w",
                  encoding="utf-8") as f:
            f.write(content)

    def chat_interruptible(self, cfg, messages, timeout_s, tools=None):
        """Chat call that yields to STOP. Returns chat's (content, usage,
        tool_calls), or None if STOP was requested while waiting (the
        in-flight request is abandoned on the wire; the server may still
        finish generating, its reply is ignored, the slot frees itself)."""
        result = {}

        def worker():
            try:
                result["out"] = transport.chat(cfg, messages, timeout_s,
                                     tools=tools)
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

    def _bounded_tool_execute(self, cfg, name, args, timeout_s):
        """tool_execute in a helper thread with its own watchdog.
        File tools have no internal bound: read_file on a FIFO (a
        workspace can contain one) or a hung filesystem blocks the
        open() forever, which used to hang the whole agent phase past
        every deadline — STOP could not interrupt it because the run
        thread itself was the one blocked (2026-12-06 review, cycle 2).
        Returns the tool result string, or None if the call is still
        hung at the bound (the helper stays behind as a daemon)."""
        box = {}

        def work():
            try:
                box["r"] = tool_execute(ws=self.ws_dir, cfg=cfg,
                                        name=name, args=args)
            except Exception as exc:  # tool_execute never raises; belt
                box["e"] = exc

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(timeout_s)
        if t.is_alive():
            return None
        if "e" in box:
            raise box["e"]
        return box.get("r")

    def _agent_phase(self, cfg, messages):
        """OpenCode-style tool-use loop for one round. The model may call
        tools (list/read/write/edit/run_command) inside its private
        workspace until it produces a final reply. Everything is bounded:
        per-call watchdog, total tool-call count, total wall clock. Returns
        (final_content, transcript) or None if the phase was aborted."""
        deadline = time.time() + int(cfg["agent_phase_timeout_s"])
        budget = int(cfg["agent_max_tool_calls"])
        # v0.4.20: if the OS sandbox is on, prove it RUNS before the
        # model spends a single call on it. A broken seatbelt refused
        # loudly beats twelve blind exit=65s the model cannot diagnose
        # (Zeus 2026-12-04). Never a silent denylist downgrade.
        if cfg.get("agent_sandbox"):
            ok, why = _sandbox_preflight(self.ws_dir, cfg)
            if not ok:
                self.log(
                    "AGENT RUN REFUSED: agent_sandbox is on but the "
                    "OS sandbox cannot execute the profile ("
                    f"{why}). Every sandboxed command would fail. "
                    "Untick agent_sandbox in Settings to run with "
                    "the word denylist only, or fix sandbox-exec.")
                return None
            self.log("agent sandbox preflight OK — run_command "
                     "executes under the real seatbelt")
        warn = int(cfg["ctx_warning_tokens"])
        warned = False
        compacted = False  # one compaction per phase (v0.4.23)
        peak_in = 0  # v0.4.12: the phase's largest prompt, for the meter
        calls = 0
        refusals = 0  # consecutive post-budget refusals; spam aborts the phase
        transcript = list(messages)
        # Tools on offer depend on the network policy and the library:
        # offline runs never see fetch_url; search_library appears only
        # when a usable index exists.
        mode = cfg.get("network_mode", "offline")
        has_library = index_ok(cfg.get("library_db", ""))
        # v0.5: the GitHub tools appear only when a repo is configured
        # and the run is not offline — same named-capability doctrine
        # as fetch_url and search_library (never a silent offer).
        git_on = git_tools_on(cfg)
        offered_tools = [t for t in TOOLS_SPEC
                         if (mode != "offline"
                             or t["function"]["name"] != "fetch_url")
                         and (has_library
                              or t["function"]["name"] != "search_library")
                         and (git_on
                              or t["function"]["name"]
                              not in _GIT_TOOL_NAMES)]
        if has_library:
            self.log(f"library index active: {cfg['library_db']}")
        while True:
            if self.stop_flag.is_set():
                return None
            remaining = deadline - time.time()
            if remaining <= 0:
                self.log(f"AGENT PHASE TIMED OUT after "
                         f"{cfg['agent_phase_timeout_s']}s — the tool loop "
                         f"did not converge to a final reply.")
                return None
            # Clamp each chat call to the phase deadline so the bound is
            # real: the phase cannot overrun by a whole chat_timeout_s.
            per_call = max(60, min(int(cfg["chat_timeout_s"]),
                                   int(remaining)))
            if per_call < int(cfg["chat_timeout_s"]):
                # v0.4.14: the live agent run (20261203-205434) died
                # with "MODEL CALL FAILED: timed out" when the phase
                # deadline clamped the call's socket bound to the 200s
                # left — indistinguishable from a slow server. Name the
                # clamp so the log says which bound actually fired.
                self.log(f"agent phase deadline in {int(remaining)}s "
                         f"— this model call's bound is clamped to "
                         f"{per_call}s so the phase cannot overrun.")
            tools = offered_tools if calls < budget else None
            try:
                outcome = self.chat_interruptible(cfg, transcript,
                                                  per_call, tools=tools)
            except Exception as exc:
                self.log(f"MODEL CALL FAILED (agent phase): {exc}")
                return None
            if outcome is None:
                self.log("STOP — abandoning in-flight generation.")
                return None
            content, usage, tool_calls = outcome
            in_tok = usage.get("prompt_tokens", 0)
            out_tok = usage.get("completion_tokens", 0)
            if in_tok > peak_in:
                peak_in = in_tok
            if in_tok > warn and not warned:
                warned = True
                self.log(f"WARNING: agent transcript already {in_tok} "
                         f"tokens (> {warn}); keep tool outputs short.")
            # v0.4.23 (OpenCode compaction pattern): the old harness
            # only WARNED while the transcript grew toward the window
            # and the phase died on the server's context overflow. At
            # 75% of the window, stub the older tool results (keeping
            # the most recent whole) so the loop can still converge.
            # One compaction per phase; named in the log — never silent.
            if not compacted and in_tok >= int(
                    0.75 * self._ctx_window(cfg)):
                compacted = True
                stubbed = 0
                saved = 0
                tool_idx = [i for i, m in enumerate(transcript)
                            if isinstance(m, dict)
                            and m.get("role") == "tool"]
                for i in tool_idx[:-6]:
                    c = transcript[i].get("content")
                    if isinstance(c, str) and len(c) > 400:
                        saved += len(c)
                        stubbed += 1
                        transcript[i]["content"] = (
                            f"COMPACTED: this earlier tool result "
                            f"({len(c)} chars) was stubbed to protect "
                            "the context window. Re-run the tool if "
                            "you still need its contents.")
                if stubbed:
                    self.log(
                        f"agent transcript COMPACTED: {stubbed} old "
                        f"tool result(s) stubbed, {saved} chars "
                        "removed; the 6 most recent results are "
                        "kept whole.")
            if tool_calls:
                # Container sanity (2026-12-04 review, cycle 3): a
                # hostile or buggy server can return tool_calls as a
                # string or dict; iterating that raised AttributeError
                # and killed the run. Non-dict ITEMS are named errors
                # the model can react to, per the v0.4.3 doctrine.
                if not isinstance(tool_calls, list):
                    self.log("agent: MALFORMED tool_calls container "
                             f"({type(tool_calls).__name__}, not a "
                             "list) — ignored; treat the text reply "
                             "as final.")
                    tool_calls = []
            if tool_calls:
                if tools is None:
                    # Budget exhausted: refuse execution loudly, do not
                    # run hallucinated tool calls past the budget. A
                    # model that keeps calling tools anyway is spammed
                    # tokens into a growing transcript for the rest of
                    # the phase; three consecutive refusals abort with
                    # a named error instead (2026-12-04 review, cycle 1).
                    refusals += 1
                    self.log("agent: tool call REFUSED — tool budget "
                             "exhausted; a final answer is required.")
                    if refusals >= 3:
                        self.log(
                            "AGENT PHASE ABORTED: the model made "
                            f"{refusals} tool calls in a row after the "
                            "budget was exhausted, each refused. It "
                            "cannot converge to a final reply.")
                        return None
                    transcript.append({"role": "assistant",
                                       "content": content or None,
                                       "tool_calls": tool_calls})
                    for tc in tool_calls:
                        transcript.append(
                            {"role": "tool",
                             "tool_call_id":
                             (tc.get("id") if isinstance(tc, dict)
                              else None) or f"malformed-{calls}",
                             "content": "ERROR: the tool budget is "
                             "exhausted; tools are no longer available. "
                             "Reply with your final answer now."})
                    continue
                refusals = 0
                self.log(f"agent: {len(tool_calls)} tool call(s) "
                         f"({in_tok} in / {out_tok} out tokens)")
                transcript.append({"role": "assistant",
                                   "content": content or None,
                                   "tool_calls": tool_calls})
                for tc in tool_calls:
                    # Defensive per-call parsing (2026-12-03 review,
                    # cycle 1): a small model can emit dict arguments,
                    # missing names or missing ids. A malformed call is
                    # a named ERROR the model can react to — never a
                    # HARNESS ERROR that kills the whole run.
                    if not isinstance(tc, dict):
                        result = ("ERROR: tool call is not an object "
                                  f"(got {type(tc).__name__}); call a "
                                  "tool from the offered list by name.")
                        # v0.4.25 (audit fidelity, the v0.4.22 missing-
                        # name precedent): a malformed call named only
                        # to the model is invisible in the operator's
                        # run log — an undiagnosable run from outside.
                        self.log("  tool: MALFORMED call — not an "
                                 f"object (got {type(tc).__name__}); "
                                 "named error returned.")
                        transcript.append(
                            {"role": "tool",
                             "tool_call_id": f"malformed-{calls}",
                             "content": result})
                        calls += 1
                        continue
                    cid = tc.get("id") or f"malformed-{calls}"
                    fn = tc.get("function")
                    if not isinstance(fn, dict):
                        # v0.4.22: a server can return "function" as a
                        # string; .get on it would raise AttributeError
                        # and kill the phase. Named error instead
                        # (the v0.4.3 malformed-call doctrine).
                        # v0.4.25: name it in the run log too — the
                        # named error must not be model-only (audit
                        # fidelity, the v0.4.22 missing-name precedent).
                        self.log("  tool: MALFORMED call — function "
                                 f"entry is {type(fn).__name__}, not "
                                 "an object; named error returned.")
                        fn = {}
                    fname = fn.get("name")
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, dict):
                        fargs = raw_args
                    else:
                        try:
                            fargs = json.loads(raw_args or "{}")
                        except (ValueError, TypeError) as exc:
                            fargs = None
                            result = (f"ERROR: malformed tool "
                                      f"arguments: {exc}")
                            # v0.4.25: name it in the run log too —
                            # the named error must not be model-only
                            # (audit fidelity, the v0.4.22 precedent).
                            self.log("  tool: MALFORMED call — "
                                     f"arguments are not valid JSON "
                                     f"({exc}); named error returned.")
                    if not fname:
                        # v0.4.22: malformed calls were silent in the
                        # run log (the named error went only to the
                        # model); log them for audit fidelity.
                        self.log("  tool: MALFORMED call — missing "
                                 "function name; named error returned.")
                        result = ("ERROR: tool call is missing its "
                                  "function name; call a tool from the "
                                  "offered list by name.")
                    elif fargs is None:
                        pass
                    elif not isinstance(fargs, dict):
                        result = ("ERROR: tool arguments must be a JSON "
                                  "object, not "
                                  f"{type(fargs).__name__}.")
                    else:
                        # v0.4.18: audit fidelity — the live run log
                        # printed argument NAMES only, so a wrong-file
                        # extraction failure was undiagnosable from the
                        # log. Short string values are shown (clipped);
                        # bulky values (file content) stay elided.
                        parts = []
                        for k in sorted(fargs):
                            v = fargs[k]
                            if isinstance(v, str) and len(k) < 24:
                                parts.append(f'{k}="{v[:60]}"')
                            else:
                                parts.append(k)
                        self.log(f"  tool: {fname}("
                                 + ", ".join(parts) + ")")
                        # bound the call (FIFO/hung-fs hangs, cycle 2);
                        # generous over the run_command/fetch bounds.
                        # agent_tool_hang_cap_s overrides for tests.
                        tool_cap = int(cfg.get("agent_tool_hang_cap_s",
                                               0)) or max(
                            30, int(cfg["agent_tool_timeout_s"]) + 30)
                        tool_cap = max(3, tool_cap)
                        result = self._bounded_tool_execute(
                            cfg, fname, fargs, tool_cap)
                        if result is None:
                            self.log(
                                f"AGENT PHASE ABORTED: tool {fname} is "
                                f"still hung after {tool_cap}s (an "
                                "unreadable file, a FIFO, or a dead "
                                "filesystem). The call cannot be "
                                "killed safely; aborting the phase.")
                            return None
                        elif fname in ("git_clone", "git_pull",
                                       "git_push"):
                            # v0.5: a push is an egress — its result
                            # (branch, remote) is named in the run log,
                            # not only the model transcript. The
                            # operator sees exactly what left the
                            # machine, even without opening the JSON.
                            # v0.6.3: clone and pull are network
                            # egress too, and a FAILED egress is
                            # named as loudly as a successful one —
                            # a clone that died on a bad token or a
                            # refused network was transcript-only.
                            self.log("  git "
                                     + {"git_clone": "CLONE",
                                        "git_pull": "PULL",
                                        "git_push": "PUSH"}[fname]
                                     + " — " + result.splitlines()[0])
                    transcript.append({"role": "tool",
                                       "tool_call_id": cid,
                                       "content": result})
                    calls += 1
                if calls >= budget:
                    self.log(f"tool budget ({budget}) reached — "
                             "final reply without tools now.")
                continue
            # No tool calls: final reply.
            self.log(f"model returned {in_tok} in / {out_tok} out tokens "
                     f"(final agent reply, {calls} tool call(s) used)")
            self._phase_peak = peak_in
            self.log(self._ctx_line(cfg, peak_in))
            return content, transcript

    def _persist_transcript(self, round_no, transcript):
        """v0.4.18: the agent transcript (tool calls AND tool results)
        used to exist only in memory — the audit trail for an agent
        round was one-line summaries. Persist it, bounded: contents
        and results clipped, write_file/edit payloads elided."""
        def clip(s, n=2000):
            s = str(s)
            return s if len(s) <= n else s[:n] + f"... <clipped {len(s)-n} chars>"

        slim = []
        for m in transcript:
            try:
                role = m.get("role")
                entry = {"role": role}
                if m.get("content"):
                    entry["content"] = clip(m["content"])
                calls = m.get("tool_calls")
                if calls:
                    slim_calls = []
                    for tc in calls:
                        if not isinstance(tc, dict):
                            slim_calls.append(clip(tc))
                            continue
                        fn = tc.get("function") or {}
                        raw = fn.get("arguments")
                        try:
                            args = json.loads(raw) if isinstance(raw, str) else raw
                        except (ValueError, TypeError):
                            args = raw
                        if isinstance(args, dict):
                            args = dict(args)
                            for big in ("content", "new_string"):
                                if isinstance(args.get(big), str):
                                    args[big] = f"<{len(args[big])} chars>"
                        # keep dicts as dicts (real JSON), clip scalars
                        slim_calls.append(
                            {"name": fn.get("name"),
                             "args": args if isinstance(args, dict)
                             else clip(args, 2000)})
                    entry["tool_calls"] = slim_calls
                slim.append(entry)
            except Exception as exc:   # noqa: BLE001 — never fail a run
                slim.append({"role": "unparsable", "error": repr(exc)})
        try:
            self.write(f"round-{round_no}-agent-transcript.json",
                       json.dumps(slim, indent=1))
        except OSError as exc:
            self.log(f"WARNING: agent transcript for round {round_no} "
                     f"could not be saved: {exc}")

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
        ok, msg = transport.check_identity(cfg)
        self.log(msg)
        if not ok:
            self.log("run refused by identity guard.")
            return

        rounds = int(cfg["round_cap"])
        if rounds < 1:
            self.log(f"run refused: round_cap={cfg['round_cap']} is "
                      "not a positive number. Fix the config.")
            return
        if cfg.get("network_mode", "offline") not in ("offline", "fetch",
                                                      "open"):
            self.log(f"run refused: network_mode="
                      f"{cfg.get('network_mode')!r} is not one of "
                      "offline/fetch/open. Fix the config.")
            return

        run_dir = self.mk_run_dir()
        self.log(f"run directory: {run_dir}")
        self.log(f"context window: {self._ctx_window(cfg)} tokens "
                 "(context_window config)")

        brief_path = os.path.join(run_dir, "brief.txt")
        with open(brief_path, "w", encoding="utf-8") as f:
            f.write(self.brief + "\n")
        # v0.6.0: discussion mode — an ungraded lane. The mode changes
        # what the HARNESS does with the reply, never what the model is
        # asked to do: no system-prompt regime switch to comply with.
        # Identity guard, run log, watchdogs, STOP and reply evidence
        # all stay; the lint/self-test channels and the artifact
        # contract are skipped for the whole run. The flag is read
        # BEFORE the stacked-brief warning and the artifact-target
        # line: v0.6.1 — both talked about an artifact target that
        # does not exist in this lane, and a legitimate multi-line
        # discussion brief spuriously tripped the stacked-brief
        # warning. Nothing is graded here; the log must not say
        # otherwise.
        discussion = bool(cfg.get("discussion_mode"))
        if discussion:
            self.log("DISCUSSION MODE — ungraded: lint and self-test "
                     "channels are skipped, no artifact is demanded, "
                     "the reply is saved as round-N-reply.txt.")
        # v0.4.21: stacked-brief detection. Two live runs (20261203-
        # 224844, 20261204-004645) shipped ~12 briefs pasted on top
        # of each other in the GUI field; nothing in the harness ever
        # names it, so the model is handed contradictory tasks.
        try:
            n_tasks = len([
                ln for ln in self.brief.splitlines()
                if re.match(r"\s*(write|using|explore|create|build|"
                            r"implement|fix|refactor)\b", ln, re.I)])
        except Exception:
            n_tasks = 0
        if n_tasks >= 2 and not discussion:
            self.log(
                f"WARNING: the brief looks like {n_tasks} stacked "
                "briefs (multiple imperative task lines). Only the "
                f"first named .py file ({self.target}) is the "
                "artifact target, and the model will see every line "
                "as part of one task. Clear the brief field "
                "(File → New Brief) and paste a single brief.")
        if not discussion:
            self.log(f"artifact target: {self.target} "
                     + ("(named in brief)" if self.target != "program.py"
                        else "(default: not named in brief)"))
        if self.docs:
            self.write("reference-docs.txt", self.docs)

        prior_code = None
        errors = []
        last_prompt = 0  # v0.4.12: previous round's prompt size
        last_code = None  # last artifact sent to verification
        rounds = int(cfg["round_cap"])
        agent_mode = bool(cfg.get("agent_mode"))
        if agent_mode:
            self.ws_dir = os.path.join(run_dir, "ws")
            os.makedirs(self.ws_dir, exist_ok=True)
            self.log(f"agent mode: workspace {self.ws_dir}")
        for round_no in range(1, rounds + 1):
            if self.stop_flag.is_set():
                self.log(f"STOP requested — run terminated at round {round_no}.")
                return

            self.log(f"--- ROUND {round_no}/{rounds} — generating "
                      f"(temperature={cfg['temperature']})")
            # v0.4.12: compress accumulated feedback when the previous
            # round's prompt passed the window budget
            errors, _compressed = self._maybe_compress_errors(
                cfg, errors, last_prompt)
            messages = build_messages(cfg, self.brief, self.docs,
                                      round_no, errors)
            # v0.1: prior code re-injection handled via PREVIOUS ERRORS;
            # full-code presence feedback is a planned channel.
            if agent_mode:
                agent_out = self._agent_phase(cfg, messages)
                if agent_out is None:
                    return
                content, _transcript = agent_out
                # v0.4.23 (OpenCode session-summary pattern): persist
                # the final reply EVERY round — the 20261204-004645
                # run's near-empty replies (28-30 tokens) existed only
                # in the transcript; the raw file was written only on
                # extraction fails, so a clean run left no evidence.
                try:
                    self.write(f"round-{round_no}-reply.txt",
                               (content or "(no content in reply)")
                               + "\n")
                except OSError as exc:
                    self.log(f"WARNING: reply for round {round_no} "
                             f"could not be saved: {exc}")
                self._persist_transcript(round_no, _transcript)
                last_prompt = getattr(self, "_phase_peak", 0)
                if discussion:
                    # v0.6.0: ungraded lane. A code block is evidence
                    # of regime mixing and is NAMED, never graded.
                    if extract_code_block(content):
                        self.log("NOTE: discussion run produced a code "
                                 "block — not graded (discussion mode).")
                    self.log(f"DISCUSSION COMPLETE at round {round_no} "
                             "— ungraded. Reply saved as "
                             f"round-{round_no}-reply.txt.")
                    return
                # v0.5 (GitHub integration): when the agent cloned a
                # repo this round, the artifact lives INSIDE it —
                # repo/<target>, not the bare workspace. Named in the
                # log so the operator sees where the verdict came from.
                prog = os.path.join(self.ws_dir, self.target)
                if os.path.isdir(os.path.join(self.ws_dir, "repo",
                                              ".git")):
                    prog = os.path.join(self.ws_dir, "repo", self.target)
                    self.log(f"artifact target: repo/{self.target} "
                             "(inside the per-run clone)")
                if os.path.exists(prog):
                    # v0.4.22: a non-UTF-8 artifact (bytes written via
                    # a run_command heredoc) or a DIRECTORY sitting at
                    # the target path used to raise and kill the run
                    # as a bare HARNESS ERROR. Name it so the model
                    # can rewrite the file.
                    try:
                        with open(prog, "r", encoding="utf-8") as f:
                            code = f.read()
                    except (UnicodeDecodeError, OSError) as exc:
                        self.log(
                            f"EXTRACTION FAIL (agent): {self.target} "
                            f"cannot be read as UTF-8 text "
                            f"({type(exc).__name__}: {exc}). Write the "
                            "program again with write_file.")
                        errors = [
                            f"Your workspace file {self.target} could "
                            f"not be read as UTF-8 text ({type(exc).__name__}: "
                            f"{exc}). It may contain non-UTF-8 bytes or "
                            "be a directory. Use write_file to rewrite "
                            f"{self.target} as plain UTF-8 Python."]
                        continue
                    # Silent stale-artifact guard (2026-12-05 review,
                    # cycle 1): if the model finished the round without
                    # touching program.py, the harness used to re-verify
                    # the identical bytes and never say so — the model
                    # believed it had fixed the code while every
                    # remaining round re-tested the old file.
                    if last_code is not None and code == last_code:
                        self.log(
                            f"WARNING: {self.target} is "
                            "byte-identical to "
                            "the previous round's verified artifact — "
                            "no edit reached the file this round.")
                else:
                    code = extract_code_block(content)
                    if code and os.path.isdir(os.path.join(
                            self.ws_dir, "repo", ".git")):
                        # v0.5.1 (2026-12-05 review, cycle 6): with a
                        # clone present the artifact is graded at
                        # repo/<target>; when the model wrote it
                        # elsewhere and the reply carries a code block,
                        # the block is graded — but that fact must be
                        # NAMED, or the model believes its file was
                        # verified where it never landed.
                        self.log(
                            f"NOTE: repo/{self.target} was not written; "
                            "grading the code block from your final "
                            "reply. Write the artifact to "
                            f"repo/{self.target} so commit/push "
                            "include it.")
                    if not code:
                        # v0.4.18: name what the agent DID write — the
                        # 20261203-224844 live run failed this twice
                        # with no way to see the wrong filename
                        try:
                            ws_files = sorted(os.listdir(self.ws_dir))[:12]
                        except OSError:
                            ws_files = []
                        ws_note = (", ".join(ws_files) if ws_files
                                   else "(empty)")
                        self.log(f"EXTRACTION FAIL (agent): "
                                 f"{self.target} was never written "
                                 f"(workspace contains: {ws_note}) and "
                                 "the final reply had no ```python "
                                 "block. Re-rounding.")
                        errors = [f"You did not write {self.target} to "
                                  "the workspace and your final reply "
                                  "had no code block. Your workspace "
                                  f"currently contains: {ws_note}. Use "
                                  "write_file with the exact path "
                                  f"'{self.target}' before answering."]
                        self.write(f"round-{round_no}-raw.txt",
                                   content or "(no content in reply)")
                        continue
            else:
                try:
                    outcome = self.chat_interruptible(
                        cfg, messages, int(cfg["chat_timeout_s"]))
                except Exception as exc:
                    self.log(f"MODEL CALL FAILED (after "
                             f"{cfg['chat_timeout_s']}s bound): {exc}")
                    return
                if outcome is None:
                    self.log("STOP — abandoning in-flight generation "
                             "(the reply is ignored; the server slot frees "
                             "itself when the request completes).")
                    return
                content, usage, _tool_calls = outcome
                in_tok = usage.get("prompt_tokens", 0)
                last_prompt = in_tok
                warn = int(cfg["ctx_warning_tokens"])
                if in_tok > warn and round_no == 1:
                    self.log(f"WARNING: prompt already {in_tok} tokens "
                             f"(> {warn}); expect few feedback rounds "
                             "before context exhaustion.")
                self.log(f"model returned {in_tok} in / "
                         f"{usage.get('completion_tokens', 0)} out tokens")
                self.log(self._ctx_line(
                    cfg, in_tok + int(usage.get("completion_tokens", 0))))
                if discussion:
                    # v0.6.0: ungraded lane. Normal mode never
                    # persisted a successful reply (v0.4.23 added
                    # that for agent mode only) — a discussion run
                    # exists FOR the reply, so it is saved every
                    # time, and a code block is named, never graded.
                    try:
                        self.write(f"round-{round_no}-reply.txt",
                                   (content or "(no content in reply)")
                                   + "\n")
                    except OSError as exc:
                        self.log(f"WARNING: reply for round {round_no} "
                                 f"could not be saved: {exc}")
                    if extract_code_block(content):
                        self.log("NOTE: discussion run produced a code "
                                 "block — not graded (discussion mode).")
                    self.log(f"DISCUSSION COMPLETE at round {round_no} "
                             "— ungraded. Reply saved as "
                             f"round-{round_no}-reply.txt.")
                    return
                code = extract_code_block(content)
                if not code:
                    self.log("EXTRACTION FAIL: no ```python code block in "
                             "reply. Re-rounding with an explicit reminder.")
                    errors = ["Your previous reply contained no ```python "
                              "code block. Output the program inside one, "
                              "nothing else."]
                    self.write(f"round-{round_no}-raw.txt",
                               content or "(no content in reply)")
                    continue

            # STOP must be honored promptly: a stop requested during
            # generation used to be ignored until the top of the NEXT
            # round, so the run kept verifying and could even declare
            # RUN CLEAN after the user pressed Stop (2026-12-04 review,
            # cycle 7).
            if self.stop_flag.is_set():
                self.log("STOP requested — run terminated before "
                         "verification of this round.")
                return
            artifact = os.path.join(run_dir, f"round-{round_no}.py")
            self.write(f"round-{round_no}.py", code)
            stale = (agent_mode and last_code is not None
                     and code == last_code)
            last_code = code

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
            if stale:
                # name the stale artifact to the model directly: it
                # did not actually edit the file it claimed to fix
                errors = list(errors) + [
                    f"NOTE: your {self.target} is "
                    "byte-identical to the "
                    "previous round's failed artifact — no edit reached "
                    "the file. Use write_file or edit_file to change it."]

        self.log(f"ROUND CAP REACHED ({rounds}) without a clean round. "
                 f"Last artifact: round-{round_no}.py in {run_dir}")

