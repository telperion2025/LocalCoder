"""Agent tools: bounded, loud, workspace-confined execution.
Every tool failure is returned as ERROR: text the model can read;
nothing raises, nothing hangs, nothing leaves the workspace."""
import difflib
import os
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request

from .channels import _run
from .library import index_ok, search_library

TOOLS_SPEC = [
    {"type": "function", "function": {
        "name": "list_files",
        "description": "List every file in the workspace, one path per "
                       "line. Start here to see what already exists.",
        "parameters": {"type": "object", "properties": {},
                       "required": []}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a workspace file, lines numbered.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "workspace-relative"},
            "offset": {"type": "integer", "description": "0-based start"},
            "limit": {"type": "integer", "description": "max lines"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Create or overwrite a workspace file.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "Replace old_string with new_string in a file. "
                       "old_string must occur exactly once.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"}},
            "required": ["path", "old_string", "new_string"]}}},
    {"type": "function", "function": {
        "name": "run_command",
        "description": "Run a shell command inside the workspace "
                       "(like bash). Bounded by a watchdog; output is "
                       "truncated. Network commands are blocked unless "
                       "the harness runs in open network mode.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"},
            "timeout_s": {"type": "integer",
                          "description": "max seconds, default 20"}},
            "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "fetch_url",
        "description": "Fetch a http(s) URL and return the response "
                       "body (clipped). GET only — no request bodies, "
                       "no headers, so nothing leaves the machine but "
                       "the URL itself. Subject to the run's domain "
                       "allowlist.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"}},
            "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "search_library",
        "description": "Search the local indexed library of coding "
                       "books, technical specifications and code "
                       "examples. Returns the best-matching passages "
                       "with provenance. Use it when the brief needs "
                       "knowledge you are unsure of; cite the book in "
                       "comments when you rely on a passage.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string",
                      "description": "keywords; FTS5 syntax not needed"},
            "k": {"type": "integer",
                  "description": "max passages, default 4"}},
            "required": ["query"]}}},
]

# Substring denylist for run_command when network_mode is not "open".
# Honest limitation: it is a word list, not an OS-level sandbox — a
# determined script can route around it (e.g. via python's urllib). It
# makes accidental network use loud; deliberate evasion is a transcript-
# audit matter. True isolation needs sandbox-exec/containers (v0.4+).
_NET_DENYLIST = ("curl", "wget", "nc ", "ncat", "netcat", "ssh ", "scp ",
                 "sftp", "ftp ", "telnet", "pip install", "pip3 install",
                 "npm install", "git clone", "git fetch", "git pull",
                 "git push", "npx ", "yarn ", "apt install",
                 "apt-get install", "brew install", "rsync ")


class _RedirectRefused(Exception):
    """A redirect hop tried to leave the run's allowlist."""


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirects are followed only while every hop stays inside the
    run's domain allowlist (the 2026-12-03 review: urlopen follows 3xx
    silently, so an allowlisted domain that redirects anywhere defeated
    the allowlist). Empty allowlist = allow all hops, as documented."""

    def __init__(self, allowlist):
        super().__init__()
        self._allowlist = allowlist

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _domain_allowed(newurl, self._allowlist):
            raise _RedirectRefused(
                f"REDIRECT REFUSED: {newurl} is not in this run's "
                "allowlist — the fetched page tried to redirect to it.")
        return super().redirect_request(req, fp, code, msg, headers,
                                        newurl)


def _http_get(url, timeout_s, allowlist=""):
    """Bounded GET for the fetch_url tool. Returns (status, body).
    Redirects are followed only within the allowlist (blank = allow
    all, per the documented policy)."""
    opener = urllib.request.build_opener(
        _AllowlistRedirectHandler(allowlist))
    req = urllib.request.Request(
        url, headers={"User-Agent": "LocalCoder/0.4"})
    with opener.open(req, timeout=timeout_s) as resp:
        return resp.status, resp.read(262144).decode(
            "utf-8", errors="replace")


def _domain_allowed(url, allowlist):
    """Empty allowlist = allow all. Otherwise the host must match one
    of the comma-separated domains (exact or a subdomain of it)."""
    domains = [d.strip().lower() for d in allowlist.split(",") if d.strip()]
    if not domains:
        return True
    host = urllib.parse.urlparse(url).hostname or ""
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in domains)

_TOOL_OUTPUT_CHARS = 4000


def _clip(text, limit=_TOOL_OUTPUT_CHARS):
    text = text or ""
    if len(text) <= limit:
        return text
    half = limit // 2
    return (text[:half] + "\n...[truncated "
            f"{len(text) - limit} chars]...\n" + text[-half:])


def _safe_path(ws, rel):
    """Confine tool file access to the workspace subtree, symlink-proofed."""
    root = os.path.realpath(ws)
    p = os.path.realpath(os.path.join(ws, rel) if not os.path.isabs(rel)
                         else rel)
    if p != root and not p.startswith(root + os.sep):
        raise ValueError(f"path escapes the workspace: {rel}")
    return p


def _find_sandbox_exec():
    """The macOS seatbelt frontend, if present. Tests patch this so the
    arg-wiring fixtures are deterministic on any platform."""
    return shutil.which("sandbox-exec")


def _sandbox_profile(ws, network_mode):
    """v0.4.15: an OS-level containment profile for run_command.

    Deny-by-exception under (allow default): all writes denied except
    inside the agent workspace (and /dev/null); network fully denied
    in offline mode (the fetch_url tool is the only audited egress
    in fetch mode, and it runs OUTSIDE this sandbox; in open mode the
    user has already accepted unrestricted network). Apple deprecates
    sandbox-exec but it still enforces on current macOS; the README
    says so honestly."""
    # v0.4.22: quoting guard. SBPL double-quoted strings have no
    # escape syntax; a workspace path containing a double quote or a
    # newline would close the string early and splice attacker text
    # into the profile. The harness creates ws itself so this should
    # be impossible, but impossible is a claim to verify, not assume.
    if '"' in ws or "\n" in ws or "\r" in ws:
        raise ValueError(
            "workspace path contains a quote or newline the SBPL "
            "profile cannot quote safely: " + repr(ws))
    # v0.4.20: BARE string arguments. macOS 26's sandbox-exec rejects
    # the old (subpath (string "...")) wrapper with "string-set!:
    # argument 3 must be: character" — Zeus bisect 2026-12-04 proved
    # only the (string ...) form dies; p4/p6/p7/p8 all pass.
    rules = ["(version 1)", "(allow default)",
             f'(allow file-write* (subpath "{ws}"))',
             '(allow file-write* (literal "/dev/null"))',
             '(deny file-write*)']
    if network_mode == "offline":
        rules.insert(2, "(deny network*)")
    return "\n".join(rules) + "\n"


def _sandbox_preflight(ws, cfg):
    """v0.4.20: prove the seatbelt can actually run BEFORE the agent
    burns its budget against a broken one. On Zeus (2026-12-04) every
    run_command failed exit=65 with the sandbox-exec string-set! error
    and the model had no way to know the sandbox was the culprit — it
    spent all 12 calls probing. Returns (True, "") or (False, reason)."""
    binary = _find_sandbox_exec()
    if not binary:
        return False, "sandbox-exec not found"
    try:
        profile = _sandbox_profile(os.path.abspath(ws),
                                   cfg.get("network_mode", "offline"))
    except ValueError as exc:
        return False, str(exc)
    pf = tempfile.NamedTemporaryFile("w", suffix=".sbpl",
                                     delete=False)
    try:
        pf.write(profile)
        pf.close()
        code, out, timed_out = _run(
            [binary, "-f", pf.name, "/bin/bash", "-c",
             "echo preflight-ok"], 15, cwd=ws)
    finally:
        try:
            os.unlink(pf.name)
        except OSError:
            pass
    if timed_out:
        return False, "sandbox-exec timed out after 15s"
    if code != 0 or "preflight-ok" not in out:
        return False, f"exit={code}: {out.strip()[-200:]}"
    return True, ""


def _run_sandboxed(ws, cfg, command, timeout):
    """Run the command under the seatbelt profile. Returns
    (code, out, timed_out) or None if the sandbox was refused (the
    caller names the refusal — never run uncontained)."""
    binary = _find_sandbox_exec()
    if not binary:
        return None
    profile = _sandbox_profile(os.path.abspath(ws),
                               cfg.get("network_mode", "offline"))
    # v0.4.17: -p (profile as an argv string) is rejected by macOS 26's
    # sandbox-exec ("string-set!: argument 3 must be: character",
    # CI run on 6d86296). The file-based -f form is the standard route
    # (Homebrew et al) and avoids argv parsing entirely.
    pf = tempfile.NamedTemporaryFile("w", suffix=".sbpl",
                                     delete=False)
    try:
        pf.write(profile)
        pf.close()
        return _run([binary, "-f", pf.name, "/bin/bash", "-c", command],
                    timeout, cwd=ws)
    finally:
        try:
            os.unlink(pf.name)
        except OSError:
            pass


def tool_execute(*, ws, cfg, name, args):
    """Bounded, loud execution of one tool call. Keyword-only so a
    swapped-argument bug is an interpreter error, not a silent one
    (the twice-made fixture mistake of 2026-12). Never raises; failures
    are returned as ERROR: text so the model can read and react."""
    # v0.4.22: the runner validates args before calling, but a public
    # function that promises never to raise must not silently accept a
    # malformed call shape from any other caller.
    if not isinstance(args, dict):
        return ("ERROR: tool arguments must be a JSON object, got "
                f"{type(args).__name__}: {str(args)[:80]!r}")
    try:
        if name == "search_library":
            db = cfg.get("library_db", "")
            if not index_ok(db):
                return ("ERROR: no library index is built — ask the "
                        "operator to build one (Library field + Build "
                        "index button).")
            k = args.get("k") or cfg.get("library_top_k", 4)
            result = search_library(db, args["query"], int(k))
            return _clip(result)
        if name == "fetch_url":
            if cfg.get("network_mode", "offline") == "offline":
                return ("ERROR: this run is offline; fetch_url is not "
                        "available. Work without network access.")
            url = args["url"]
            if not url.lower().startswith(("http://", "https://")):
                return f"ERROR: only http(s) URLs, got {url!r}"
            if not _domain_allowed(url, cfg.get("fetch_allowlist", "")):
                allow = cfg.get("fetch_allowlist", "")
                return ("ERROR: domain not in this run's allowlist "
                        f"({allow}). Ask the operator or work offline.")
            timeout = min(int(cfg["agent_tool_timeout_s"]), 30)
            status, body = _http_get(url, timeout,
                                     cfg.get("fetch_allowlist", ""))
            return _clip(f"HTTP {status}\n" + body)
        if name == "list_files":
            entries = []
            for dirpath, dirnames, filenames in os.walk(ws):
                dirnames[:] = [d for d in dirnames
                               if not d.startswith(".")]
                rel = os.path.relpath(dirpath, ws)
                for fn in sorted(filenames):
                    entries.append(fn if rel == "."
                                   else os.path.join(rel, fn))
            listing = "\n".join(entries[:400]) or "(workspace empty)"
            if len(entries) > 400:
                listing += (f"\n... (listing clipped: {len(entries)} files "
                            "exist; the listing shows only the first 400)")
            return _clip(listing)
        if name == "read_file":
            p = _safe_path(ws, args["path"])
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
            off = max(0, int(args.get("offset") or 0))
            lim = max(0, int(args.get("limit") or 500))
            window = lines[off:off + lim]
            body = "\n".join(
                f"{i + off + 1:5d}: {l}" for i, l in enumerate(window))
            if not body:
                if not lines:
                    body = "(empty file)"
                elif lim == 0:
                    body = "(limit 0: no lines requested)"
                else:
                    body = (f"(no lines in the requested window: offset "
                            f"{off} is beyond the end of this "
                            f"{len(lines)}-line file)")
            return _clip(body)
        if name == "write_file":
            p = _safe_path(ws, args["path"])
            os.makedirs(os.path.dirname(p) or ws, exist_ok=True)
            content = args["content"]
            with open(p, "w", encoding="utf-8") as f:
                f.write(content)
            # v0.4.23 (OpenCode pattern): confirm the write with
            # concrete counts so the model can verify without a
            # read_file round-trip.
            return (f"wrote {len(content)} chars / "
                    f"{content.count(chr(10)) + 1} lines to "
                    f"{args['path']}")
        if name == "edit_file":
            p = _safe_path(ws, args["path"])
            with open(p, "r", encoding="utf-8") as f:
                text = f.read()
            old, new = args["old_string"], args["new_string"]
            n = text.count(old)
            if n == 0:
                return f"ERROR: old_string not found in {args['path']}"
            if n > 1:
                return (f"ERROR: old_string occurs {n} times in "
                        f"{args['path']}; make it unique.")
            new_text = text.replace(old, new, 1)
            with open(p, "w", encoding="utf-8") as f:
                f.write(new_text)
            # v0.4.23 (OpenCode pattern): return the unified diff so
            # the edit is VISIBLE — the model (and the operator, via
            # the persisted transcript) can verify what actually
            # changed instead of trusting "edited path".
            diff = "".join(difflib.unified_diff(
                text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=args["path"], tofile=args["path"])).strip()
            # v0.4.23: a whole-file rewrite diff can be thousands of
            # lines — clip it so one edit cannot bloat the transcript
            # the compaction path exists to protect.
            return _clip(f"edited {args['path']} — diff:\n{diff}")
        if name == "run_command":
            if cfg.get("network_mode", "offline") != "open":
                low = " " + args["command"] + " "
                # Also scan a quote-stripped copy: bash reassembles
                # cu''rl / cu$'rl into curl after the shell parses it,
                # so the raw substring scan alone is trivially evaded
                # (2026-12-03 review, cycle 4). Deliberate evasion via
                # other routes (e.g. python urllib) remains a
                # transcript-audit matter — this is still a word list.
                low_flat = low.replace("'", "").replace('"', "") \
                                 .replace("$", "")
                hit = next((b.strip() for b in _NET_DENYLIST
                            if b in low or b in low_flat), None)
                if hit is not None:
                    mode = cfg.get("network_mode", "offline")
                    hint = ("use the fetch_url tool instead"
                            if mode == "fetch" else
                            "this run is offline; work without network")
                    return (f"ERROR: '{hit}' is blocked — network "
                            f"commands are disabled in {mode} mode "
                            f"({hint}).")
            budget = int(cfg["agent_tool_timeout_s"])
            timeout = max(1, min(int(args.get("timeout_s") or 20),
                                 budget))
            # v0.4.15: OS-level containment. When agent_sandbox is on,
            # the command runs under macOS seatbelt (workspace-only
            # writes, no network in offline mode). If the sandbox
            # binary is missing the command is REFUSED, never silently
            # downgraded to the word-denylist alone.
            if cfg.get("agent_sandbox"):
                res = _run_sandboxed(ws, cfg, args["command"], timeout)
                if res is None:
                    return ("ERROR: agent_sandbox is enabled but "
                            "sandbox-exec (macOS seatbelt) was not "
                            "found — refusing to run the command "
                            "uncontained. Set agent_sandbox=false in "
                            "Settings to accept word-denylist-only "
                            "containment, or run on macOS where "
                            "sandbox-exec exists.")
                code, out, timed_out = res
            else:
                code, out, timed_out = _run(
                    ["bash", "-c", args["command"]],
                    timeout, cwd=ws)
            head = f"exit={code}" + (" — TIMED OUT after "
                                    f"{timeout}s" if timed_out else "")
            return _clip(head + "\n" + (out or "(no output)"))
        return f"ERROR: unknown tool '{name}'"
    except Exception as exc:
        return f"ERROR: {type(exc).__name__}: {exc}"

