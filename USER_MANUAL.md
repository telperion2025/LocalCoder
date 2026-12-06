# LocalCoder — User Manual

A task-oriented guide to using LocalCoder, the tkinter round-loop
coding harness for local LLMs. Companion to README.md (which covers
the design doctrine and the full change log). This manual is about
*driving the app*.

**Version:** 0.6.5

---

## 1. What LocalCoder does

You give it a brief ("write a python function that prints hello"). It
sends the brief to a local model (llama-server or any
OpenAI-compatible server), extracts the program, and verifies it in
feedback rounds until it is provably clean or the round cap is hit:

1. **Lint** — the artifact must compile. Nothing is executed before
   it compiles.
2. **Self-test** — the program's `--self-test` mode must print real
   verdict lines (`PASS <name>` / `FAIL <name>: reason`) and a
   summary (`PASS=<n> | FAIL=<m>`) computed from real counters.
   Rigged verdicts (a hardcoded summary, a PASS line with FAIL buried
   inside, an exit code that contradicts the verdicts) are named and
   refused.
3. **Human audit** — a RUN CLEAN verdict is a certificate, not
   proof. Read the final artifact for domesticated or vacuous tests.

Every failure in every channel is *named* in the run log — the
harness never fails silently, and never certifies a lie.

## 2. Requirements

- Python 3.9+ (developed on 3.12/3.14). Tkinter ships with the
  official installers; on Debian/Ubuntu install `python3-tk`.
- A local model server: llama.cpp's `llama-server` (primary target),
  or Ollama /v1, LM Studio — anything OpenAI-compatible.
- Optional: `pip install pypdf` to index PDF books in the library.
- Nothing else. The harness is stdlib-only plus optional pypdf.

## 3. First run, five minutes

1. `python3 harness.py`
2. **Server row**: Browse to your GGUF, pick a port (default 8080),
   leave **CPU only** ticked (recommended on Macs — GPU watchdog
   crashes were observed with long Metal command buffers), press
   **Start server**. First health check can take up to 3 minutes on
   CPU; the endpoint field syncs to the port automatically.
3. The **Model (auto)** label fills in from the server's
   `/v1/models` — llama-server reports the full GGUF path as the
   model id; you never type it.
4. **Check server** — the identity guard confirms the configured
   model is actually resident and refuses otherwise.
5. Paste a brief, press **▶ Run**. Watch the run log.

If a server is already running on the port (started in a terminal,
say), the harness detects it, uses it, and will never kill it —
LocalCoder only stops servers it started itself.

## 4. The three run modes

### Plain mode (default)

The model answers in chat text; the harness extracts the
```python block, saves it as `round-N.py` in the run directory, and
runs the lint + self-test channels on it. Feedback rounds carry the
brief plus the previous round's named failures (not the previous
code).

### Agent mode (toolbar: "Agent (tools)")

The model gets a tool loop in a private per-run workspace:

- **File tools**: `list_files`, `read_file`, `write_file`,
  `edit_file` — all confined to the run's `ws/` subtree
  (symlink-checked; escapes are refused loudly).
- **`run_command`** — shell commands under a watchdog: the whole
  process group is killed on timeout, so backgrounded children
  cannot outlive it. Output above 2 MB is tailed with a clip marker.
- **`fetch_url`** — only when the network policy allows it (below).
- **`search_library`** — only when a library index exists.
- **GitHub tools** — `git_clone`, `git_pull`, `git_status`,
  `git_diff`, `git_commit`, `git_push`, `github_list_issues`,
  `github_read_issue` — see §9.

Bounds: per-command timeout, per-round tool-call budget (calls after
the budget are refused, not executed), per-round wall clock. A tool
that hangs (e.g. reading a FIFO) is detected and aborts the phase
with a named error — the GUI never wedges. The artifact is
`ws/program.py` (fallback: the reply's code block, named in the log
when used).

### Discussion mode (💬 Discussion button, or Settings → Rounds as the default)

The toolbar **💬 Discussion** button starts an ungraded run of the
brief as-is — a per-run override: the saved Discussion mode setting
(and ~/.localcoder.json) is untouched, and the override is named in
the run log. (The Settings → Rounds checkbox still exists if you
want discussion as your default lane.) An ungraded lane for talking
to the model: nothing is linted,
tested, graded, or extracted; the reply is saved verbatim as
`round-N-reply.txt` in the run directory (in both modes — the
evidence lane). The run is banner-tagged "DISCUSSION MODE —
ungraded" and ends after round 1. A code block in a discussion reply
is named ("produced a code block — not graded"), never graded.
Agent tools stay available, so the model can read an issue or search
the library while discussing. Use it for design talk, recall
questions, tradeoffs, disagreement probing.

## 5. Toolbar reference

| Control | Meaning |
|---|---|
| Endpoint | Base URL of the model server (`http://127.0.0.1:8080/v1`) |
| Model (auto) | Read-only; set from the server's /v1/models |
| Max rounds | Round cap for feedback rounds |
| Test timeout (s) | Self-test watchdog bound |
| Agent (tools) | Agent mode on/off |
| Temp | Generation temperature (0.2 is a good default) |
| Check server | Identity guard + reachability probe |
| ▶ Generate | Start a graded run (lint + self-test channels) |
| 💬 Discussion | Start an ungraded discussion run — same gates, same Stop, this run only |
| ■ Stop | Abandon the live run (Generate or Discussion), 2 s, transcript kept |
| Network + Fetch allowlist | Network policy (§7) |
| Library + Build index | Corpus indexing (§8) |
| Server row | GGUF path, port, CPU only, Start/Stop, status |

Left pane: brief editor, **Import document…** (attach reference
documents to the prompt) and **Clear docs** (clears the imported
documents — not the brief). Right pane: the run log.

## 6. Settings (Config → Settings…)

Every config key has a field here; the battery enforces that none
ships GUI-invisible. Grouped:

**Model server**: Endpoint; API key (sent as Bearer; `local` is
fine for llama-server); Model name (normally auto-set);
Temperature; Max tokens; Chat timeout (per-generation bound —
at CPU speeds a 4096-token ceiling may need minutes, so the
default is generous); Context warning tokens.

**Rounds**: Round cap; Self-test timeout; Lint timeout; Self-test
argument (the argv guard the self-test hides behind, default
`--self-test`); Discussion mode; Python binary (interpreter used for
lint/self-test); Doc char budget (per imported document, default
6000 — context protection); Runs directory (default
`~/vibe-harness-runs`).

**Agent mode**: Agent mode; Max tool calls per round (12); Tool
timeout (30 s); Agent phase timeout (900 s); OS sandbox for
run_command (macOS seatbelt via sandbox-exec — opt-in; refuses
loudly if sandbox-exec is missing rather than silently
downgrading).

**Network**: Network mode (offline/fetch/open); Fetch allowlist.

**GitHub**: Repo (owner/name, accepts full https/ssh/tree URLs);
Token (PAT — see §9 for the safety notes); Author name/email for
commits.

**Library**: Library directory; Library index DB (default
`~/.localcoder-library.db`); Passages per search.

**Context meter**: Context window (tokens — match an external
server's `--ctx-size`); Compress fraction (0.6); Keep feedback
items (2).

Settings are saved to `~/.localcoder.json` (legacy
`~/.vibe-code-harness.json` still read). A failed save (unwritable
home) is a named WARNING, never silent. The Server row's port, CPU
flag and ctx size are also config keys (server_port 8080,
server_cpu_only true, server_ctx 8192, server_start_timeout_s 180).

## 7. Network policy

Stated to the model in the system prompt every run:

- **offline** (default): no network. `run_command` blocks network
  commands via a word denylist; `fetch_url` is not offered and
  hallucinated calls are refused. Honest limitation: the denylist
  is a word list, not an OS sandbox (a determined Python script can
  route around it; the OS sandbox setting is the real backstop).
- **fetch**: network only through the audited `fetch_url` — GET
  only, no bodies or headers, responses clipped, every call a
  transcript line, and an optional comma-separated domain
  allowlist re-checked at every redirect hop.
- **open**: unrestricted; every outbound touch is on the
  transcript.

Privacy stance: imported documents and briefs never leave the
machine. `fetch_url` carries a URL outbound and nothing else.

## 8. Library retrieval

Point the Library field at a folder tree of books (DRM-free coding
books, technical specs, retro manuals) and press **Build index**.
The build walks the tree recursively (dot-directories skipped),
indexes `.txt .md .py .csv .json .htm .html`, EPUBs natively, and
PDFs via pypdf, into a local SQLite FTS5 database. Chunks ~1200
chars with 200 overlap; every passage carries provenance (book,
path, chunk, offset).

The index persists — rebuild only when the corpus changes (the
build refuses to run mid-run, and a run during a rebuild is
warned). Rebuilds are atomic: searches see the old or the new
index, never a half-built one.

One book that fails to index (a corrupt file, an extraction error)
is a named SKIPPED line in the run log and the build continues —
one bad book never kills the library. Text containing unpaired
surrogate codepoints (pypdf extracting math notation from
CID-font PDFs) is sanitized before storage.

In agent mode the model gets `search_library` (keyword FTS5,
bm25-ranked, k passages, provenance per passage) and the system
prompt tells it to consult the library before guessing at an API,
protocol or hardware detail, and to name the source book in a
comment when a passage shapes the program. Note: FTS5 has no
stemming — "memoize" will not match "memoizes"; search words as
written.

## 9. GitHub integration

With a repo, token and author set (Settings → GitHub), the agent
gets `git_clone`, `git_pull`, `git_status`, `git_diff`,
`git_commit`, `git_push`, `github_list_issues`,
`github_read_issue`. A typical live brief: "clone the repo, read
issue #N, fix it, commit and push." All three network egress
results (clone, pull, push — success AND failure) are named in the
run log, never transcript-only.

Token safety: the token is stored plaintext in
`~/.localcoder.json` and is visible in process argv (`ps`) during
a git call — on a single-user machine this is the same trust
boundary as the config file. It is passed via a git extraheader,
and the harness scrubs both raw and base64 forms from git output
so a broken git cannot leak it into the transcript. Scope the PAT
to the one repo and treat the transcript as sensitive anyway.

## 10. Reading the run log

Lines worth knowing by name:

| Log line | Meaning |
|---|---|
| `run directory: <path>` | All artifacts for this run live here |
| `MODEL CALL FAILED` | The server call failed (timeout, HTTP error, malformed reply) — named, the run continues or ends honestly |
| `EXTRACTION FAIL` | No ```python block in the reply — the model is told and re-rounds |
| `LINT FAILED` | Compile error, fed back with the traceback |
| `SELF-TEST FAILED` | Verdict lines + reasons fed back |
| `SELF-TEST CRASHED` | Exit without verdict lines; the actual output is quoted back |
| `SELF-TEST TIMED OUT` | Killed at the watchdog; feedback names the symptom class only |
| `VERDICT-LINE RIGGING` / `SUMMARY MISMATCH` | Rigged or hardcoded verdict naming — certification refused |
| `RUN CLEAN at round N` | The certificate. Human-audit the artifact |
| `ROUND CAP REACHED` | No clean round within the cap; all rounds' artifacts are on disk |
| `git CLONE/PULL/PUSH — …` | Network egress result, success or failure |
| `context: used/window tokens used (P%)` | Context meter, per generation |
| `CONTEXT COMPRESSED` | Older feedback was trimmed (named, marked in the next prompt) |

## 11. Run directory artifacts

Every run creates `<runs_dir>/<timestamp>/` (same-second collisions
get `-2`, `-3` suffixes; ownership is claimed atomically):

- `brief.txt`, `reference-docs.txt` — inputs as sent
- `round-N.py` — extracted artifact per round (plain mode)
- `ws/` — agent workspace; `ws/program.py` is the artifact
- `round-N-reply.txt` — the raw reply, both modes
- `round-N-raw.txt` — raw reply in graded mode
- `round-N-agent-transcript.json` — full tool-call transcript

Failures on disk are fixtures: a wedged run leaves everything
needed to diagnose it.

## 12. Troubleshooting

| Symptom | Cause / remedy |
|---|---|
| Check server: connection refused | Server not running, or on a different port (the log hints at port mismatch). Start it from the Server row |
| Server won't start on 8080 | Something already holds the port; pick another, or Check server will adopt the existing one |
| Harness quit, llama-server still alive | It is one you started yourself — by design, LocalCoder only kills servers it started |
| Model name looks like a file path | Normal for llama-server; it reports the GGUF path as the model id |
| Run feels stuck, then MODEL CALL FAILED | CPU generation of a 4096-token ceiling can exceed minutes; raise Chat timeout or lower Max tokens |
| INDEX FAILED → named SKIPPED line | A bad book is skipped and named; the rest of the library still indexes |
| `man curl` blocked in run_command | Denylist false positive in the safe direction; known word-list limitation |
| Run log says RUN CLEAN but the code is wrong | That is what human audit is for; the certificate is not proof |

Regression battery (no server, no display needed):

```bash
python3 tests/run_tests.py
```

382 checks; CI runs it on every push (ubuntu + macOS).
