# LocalCoder

A tkinter round-loop coding harness for small local LLMs (llama-server /
OpenAI-compatible endpoints). Plain mode and an OpenCode-inspired agent
mode with tool use and a three-tier network policy.

Design doctrine: no silent failures. Every channel is bounded by a
watchdog; every failure is named; every verdict is audited.

Using the app? See **USER_MANUAL.md** — the task-oriented guide
(first run, all settings, reading the run log, troubleshooting).

## Quick start

```bash
python3 harness.py
```

(Or start llama-server yourself: `llama-server -m /path/to/model.gguf
-c 16384 --port 8080 --host 127.0.0.1` — the harness detects an
already-running server, uses it, and never kills one it did not
start.)

- Pick the GGUF with Browse and press "Start server" (or point the
  Endpoint at an already-running llama-server). The model name is
  auto-set from the server's `GET /v1/models` — there is no Model
  field to keep in sync.
- Click "Check server" (identity guard refuses wrong resident models).
- Paste a brief and Run. The model iterates against three verification
  channels until clean or the round cap:

  1. **Lint** — must compile. No verdict without it.
  2. **Self-test** — the program's `--self-test` must print real
     `PASS <name>` / `FAIL <name>: reason` lines plus a computed
     `PASS=<n> | FAIL=<m>` summary. Bounded by a hard watchdog; crashes
     are fed back with tracebacks; hangs are killed and named; rigged
     verdict lines (a PASS line with a FAIL buried inside, or a summary
     that does not match the observed lines) are caught and named.
  3. **Human audit** — a clean verdict is a certificate, not proof:
     the final artifact is read for domesticated or vacuous tests.

## Agent mode (v0.2)

Tick "Agent (tools)" to give the model a tool loop, OpenCode-style:

- **Tools**: `list_files`, `read_file`, `write_file`, `edit_file`,
  `run_command` (shell, watchdog-bounded, output truncated, whole
  process group killed on timeout so backgrounded children cannot
  outlive the watchdog), plus `fetch_url` when the network policy
  allows it.
- **Private workspace**: every run gets `<run-dir>/ws/`; tool paths are
  confined to that subtree (symlink-checked). The program under test
  must end up at `ws/program.py`; the same lint/self-test channels then
  judge it. The workspace persists across rounds within a run, so
  feedback rounds can read and incrementally edit the prior draft.
- **Bounds**: per-command timeout (`agent_tool_timeout_s`), a per-round
  tool-call budget (`agent_max_tool_calls` — post-budget tool calls are
  refused, not executed), and a per-round wall clock
  (`agent_phase_timeout_s`). Every limit violation is a named log line,
  never a hang.

## Server management (v0.4.8+)

The Server row starts and stops llama-server itself: pick the GGUF
(Browse), port and CPU-only flag (default on — GPU watchdog crashes
were observed on Macs), Start. Health is polled; a slow CPU load of
a 3B is normal (up to 3 min). The model name auto-sets from
/v1/models, the endpoint syncs to the started port. Doctrine:
LocalCoder only kills servers it started — an external server on the
port is detected, used, and left alive on quit (a warning names it
if it lingers).

## Discussion mode (v0.6, v0.6.5)

The toolbar 💬 Discussion button (Settings → Rounds → Discussion mode
remains the persistent default): an ungraded lane. The button is a
per-run override — the saved setting is never flipped silently. No lint, no
self-test, nothing graded; the reply is saved verbatim as
round-N-reply.txt (both modes); a code block in the reply is named,
never graded; the run is banner-tagged and ends after round 1.
Agent tools stay available (discuss issue #N with the issue open).

## GitHub integration (v0.5)

Settings → GitHub (repo, PAT, author): the agent gains git_clone,
git_pull, git_status, git_diff, git_commit, git_push,
github_list_issues, github_read_issue. All egress results (clone,
pull, push — success AND failure) are named in the run log, never
transcript-only. The token is passed via extraheader and scrubbed
(raw + base64) from git output; it is plaintext in the config file
(a named warning on every save) and visible in argv during a git
call — scope the PAT to the one repo.

## Context meter (v0.4.12)

A "context window: N tokens" banner at run start and a per-generation
"used/window (P%)" meter line; when past-round feedback passes
ctx_compress_fraction of the window it is trimmed to the newest
ctx_keep_feedback items, named in the log and marked in the prompt —
never a silent deletion.

## Network policy (v0.3)

Selected in the GUI; every mode states its rules in the system prompt:

- **offline** (default): no network of any kind. `run_command` blocks
  network commands via a word denylist (curl, wget, ssh, pip install,
  git clone, …); `fetch_url` is not even offered to the model, and a
  hallucinated call to it is refused. Honest limitation: the denylist
  is a word list, not an OS-level sandbox — a determined script can
  route around it. True isolation needs sandbox-exec/containers.
- **fetch**: network only through the audited `fetch_url` tool — GET
  only, no request bodies or headers, so nothing leaves the machine but
  the URL itself; responses are clipped; every call is a transcript
  line. `run_command` stays denylisted. An optional comma-separated
  domain allowlist (subdomains included) is enforced before any socket
  opens.
- **open**: no restrictions; every outbound touch is on the transcript.

Privacy stance: imported documents and briefs never leave the machine.
fetch_url carries a URL outbound and nothing else — no document
material is ever sent to the network.

## Tests

```bash
python3 tests/run_tests.py
```

A 382-check regression battery: channel fixtures (clean, honest-fail,
rigged, summary-mismatch, crash, hang, literal placeholders), tool
confinement and budget refusal, scripted end-to-end agent runs, and
the network policy (denylist naming, allowlist semantics, offline
tool-offering, fetch clipping). Headless: no server or display needed.

## Configuration

`~/.localcoder.json` (created on first save; the legacy
`~/.vibe-code-harness.json` is still read). **Every field is also
editable in the GUI**: the Settings dialog (menu bar → Config →
Settings…, or Cmd-,) exposes every key below, grouped by section,
with named validation (a bad number is refused, not silently
coerced) and a save+apply that keeps the toolbar in sync. The
regression battery enforces that every config key has a dialog
field, so none can ship GUI-invisible:

| field | default | meaning |
|---|---|---|
| endpoint | http://127.0.0.1:8080/v1 | llama-server / any OpenAI-compatible |
| model | ministral-3b | auto-set from /v1/models (Start server / Check server) |
| api_key | local | sent as Bearer if set |
| python_bin | (running interpreter) | interpreter used for lint/self-test |
| temperature | 0.2 | run temperature |
| round_cap | 8 | max feedback rounds |
| chat_timeout_s | 1200 | per-generation bound |
| self_test_timeout_s | 120 | self-test watchdog |
| max_tokens | 4096 | generation ceiling |
| agent_mode | false | tool loop on/off |
| agent_max_tool_calls | 12 | tool-call budget per round |
| agent_tool_timeout_s | 30 | per run_command/fetch bound |
| agent_phase_timeout_s | 900 | wall clock for a round's tool phase |
| agent_sandbox | false | run_command under macOS seatbelt; refuses loudly if sandbox-exec is missing |
| network_mode | offline | offline / fetch / open |
| fetch_allowlist | (empty) | domains for fetch mode; empty = allow all |
| context_window | 8192 | assumed KV window; match an external server's --ctx-size |
| ctx_compress_fraction | 0.6 | compress feedback once a prompt passes this fraction of the window |
| ctx_keep_feedback | 2 | newest feedback items kept when compression fires |

## Docs

The GUI's "Import document" button imports .txt/.md/.json/.htm/.html/
.csv/.py/.pdf files into the prompt (with token budgets per file),
plain code files by full text.

## Library retrieval (v0.4)

Point the GUI's Library field at a folder of DRM-free coding books,
old technical specifications, and retro-coding examples, then click
Build index. Formats: .txt .md .py .csv .json .htm .html .epub
(natively, as zip+xhtml) and .pdf (needs `pip install pypdf`).
Everything indexes locally into an SQLite FTS5 database
(`~/.localcoder-library.db`) — keyword search, bm25-ranked, provenance
(book, chunk, offset) on every passage. The index persists; rebuild
when the corpus changes. One book that fails to index is a named
SKIPPED and the build continues (v0.6.4: one bad book never kills
the library; unpaired surrogates from PDF math extraction are
sanitized before storage).

In agent mode the model gets a `search_library` tool: audited like
every other tool, budget-counted, offline-safe (retrieval is local).
The system prompt tells it to consult the library before guessing at
an API, protocol or hardware detail, and to name the source book in a
comment when a passage shapes the program.

## Layout

```
harness.py                 launcher (python3 harness.py starts the GUI)
localcoder/
  config.py                identity, defaults, config persistence
  docs.py                  document import (txt/md/json/htm/csv/py/pdf)
  transport.py             HTTP transport to the model server
  tools.py                 agent tools: bounded, workspace-confined
  prompts.py               the contract, agent addendum, network clause
  channels.py              lint + self-test channels, bounded subprocess
  library.py               local FTS5 library index + search
  runner.py                HarnessRun: rounds, agent phase, pipeline
  gui.py                   tkinter interface (only imported by the launcher)
tests/run_tests.py         382-check regression battery (headless)
USER_MANUAL.md             task-oriented user guide (driving the app)
.github/workflows/tests.yml CI: the battery on ubuntu + macOS runners
```

The package `__init__` re-exports the headless API and deliberately does
not import tkinter, so tests and scripting run on machines with no
display. The GUI is imported only by the launcher.

## Provenance

Developed in the CodingEfforts repo (vibe-code-harness/); LocalCoder is
its own project home. Version: v0.6.5 (GitHub integration + review cycles + discussion mode; 382-check battery).

v0.4.1 (2026-12-03 review fixes):
- search_library quotes every query token as an FTS5 phrase, so natural
  punctuation (commas, apostrophes, slashes, @, ?) can never produce raw
  fts5 syntax errors; a query is a bag of keywords, never query syntax.
- ~/.localcoder.json containing valid JSON that is not an object (a
  list, string or number) falls back to defaults (and then the legacy
  config) instead of crashing the GUI at startup.
- fetch_url re-checks the domain allowlist at every redirect hop; an
  allowlisted page that redirects outside the allowlist is refused
  loudly (blank allowlist still allows all hops, as documented).

v0.4.2 (fixes 4-8 of the same review):
- read_file clamps negative offset/limit to 0 and names an empty
  window honestly (limit 0 vs offset beyond end of file); no more
  negative line numbers or silently dropped last lines.
- run_command clamps negative timeout_s to >= 1s (no more
  "TIMED OUT after -5s").
- Document import clamps negative char budgets to 0 (a negative
  budget once kept everything except the last N chars, mislabeled).
- channels._run drains output with reader threads using read1, so a
  background child holding the stdout pipe can no longer turn a
  finished program into a false "SELF-TEST TIMED OUT". A timeout now
  genuinely means the main program did not terminate.
- extract_code_block accepts the fences small models actually write:
  any-case language tags (```PYTHON), code on the fence line
  (```python x = 1), and 3+-backtick fences.

v0.4.3 (second full review):
- Malformed agent tool calls (dict arguments, missing function name,
  missing call id, non-object arguments) are named ERRORs the model
  can react to; they no longer kill the run as HARNESS ERROR.
- Runs are refused loudly on round_cap < 1 or an unknown network_mode.
- Same-second runs never share a run directory.
- list_files names its 400-file clipping; build_index reports a bad
  index-db path as a skip instead of raising; index_ok verifies the
  FTS schema, not just table existence.
- The self-test channel treats a nonzero exit code after verdict
  lines as a fail: the program's exit status is a verdict too.
- transport.chat normalizes a missing/None usage block.

v0.4.4 (third full review):
- The run_command denylist also scans a quote-stripped copy of the
  command, so cu''rl / cu$'rl can no longer reassemble into curl
  after the shell parses it; git push, npx, yarn and apt install are
  blocked too.
- Build index is refused (loudly) while a run is in progress —
  dropping the FTS table mid-run yanks the library out from under
  the agent.
- The GUI names a failed config save instead of ignoring it.

v0.4.5 (fourth full review):
- CRITICAL: gui.py never imported save_config, so every Run / Check
  server / Build index click raised NameError inside the tkinter
  callback — tkinter swallows callback exceptions to stderr, which
  made the Run button silently do nothing. The battery now statically
  checks gui.py import coverage (no tkinter in the test sandbox).
- A model that keeps calling tools after the budget is exhausted no
  longer spams an ever-growing transcript until the wall-clock
  deadline (55,000+ chat calls observed in a 6s probe): three
  consecutive post-budget refusals abort the phase with a named error.
- A tool call missing its id after budget exhaustion, non-dict
  tool-call items, and a tool_calls container that is a string or
  dict (hostile/buggy server) are all named errors; none crash the
  run as HARNESS ERROR anymore.
- An empty ```python block is treated as no code (re-round) instead
  of a whitespace artifact that lints clean.
- STOP is honored between generation and verification: a stop
  during generation can no longer finish the round and declare RUN
  CLEAN.
- transport.chat coerces non-string content (dict/list/null from a
  buggy server) to "" instead of leaking it into the runner.
- build_index chunks each book once (was twice per book, pure CPU
  waste) and no longer double-executes the FTS drop.
- build_messages prints "(none recorded)" instead of a dangling
  PREVIOUS ERRORS header when the errors list is empty.

v0.4.6 (fifth full review):
- Stale-artifact guard: in agent mode a model that "fixed" the code
  without ever editing program.py used to be silently re-verified
  byte-identical for every remaining round. The run now names it in
  the log AND in the next round's PREVIOUS ERRORS.
- transport.chat normalizes the whole usage block (a list/str usage,
  or string/bool/float token counts, used to crash the runner's
  token-threshold comparisons).
- Channel output is bounded: the self-test/run_command drain keeps a
  2MB tail (verdict lines and the summary print last) and names the
  clip, instead of accumulating unbounded output in RAM.
- The library index builds in WAL mode: search_library no longer hits
  "database is locked" for the duration of a long rebuild.
- The GUI warns when Run starts while an index build is in progress
  (the reverse of the v0.4.4 race guard); re-importing a document
  replaces the old copy instead of doubling the context block; the
  docs button says "Clear docs" so it cannot be mistaken for clearing
  the brief.
- harness.py names a missing tkinter plainly instead of a raw
  ImportError traceback.
- save_config catches non-serializable values (returns False; the GUI
  names it) instead of crashing the callback.
- The "crashed" verdict message now also names decorated verdict
  lines (ANSI color codes) as a possible cause.

v0.4.7 (sixth full review):
- Agent tool calls run under a watchdog: read_file on a FIFO (or a
  hung filesystem) used to block the run thread forever — past every
  deadline and immune to STOP. A still-hung tool now aborts the phase
  with a named error (agent_tool_hang_cap_s overrides the bound for
  tests).
- Same-second run directories no longer race: the exists()-then-
  makedirs check let two starting runs share a directory (briefs and
  artifacts mixed silently); the claim is now an atomic O_EXCL .owner
  marker. Verified with 8 concurrent same-stamp runs.
- Index rebuilds are transparent: the build fills chunks_new and swaps
  atomically, so concurrent search_library calls never see a missing
  table (previously "no such table: chunks" mid-rebuild).
- The battery was mutation-tested: every guard fixture was temporarily
  reverted and confirmed to fail the battery; the usage-normalization
  fixture now converts a crashing mutation into a named FAIL instead
  of a battery traceback.

v0.4.8 (server management):
- New Server row: LocalCoder starts llama-server itself — model path
  (+ Browse), port, and a CPU-only tick that passes --n-gpu-layers 0
  (default ON, so a GPU-less start never silently grabs layers).
  Startup runs in a background thread (the GUI never freezes during
  a CPU load) with a bounded health wait; a server that dies during
  startup is named with its last output lines.
- A server already answering on the port is detected, used, and
  never touched: LocalCoder only stops processes it started itself.
  Closing the window stops a server the harness started.
- Endpoint field auto-syncs to the started port in localhost
  workflows (remote endpoints are never rewritten).
- Headless API: localcoder.server.start_server / stop_server, all
  failures named, nothing raises; battery covers healthy start,
  CPU/GPU flag, ctx passing, startup death, health-timeout kill,
  missing binary/model, bad port, and external-server immunity.

v0.4.9 (model auto-set):
- The Model field is gone from the toolbar: the model name is a fact
  about the server, not a setting. A read-only "Model (auto)" label
  shows the current value, and transport.list_models (new, shared
  by the identity guard) reads the resident names off the endpoint.
- The name auto-syncs after a successful "Start server" and on
  "Check server": exactly one resident model sets it (and the change
  is logged); zero or several models is a named refusal, never a
  silent skip; an unreachable endpoint is named too.
- The identity guard's refusal message now points at the auto-set
  flow instead of the deleted field. Battery: 177 checks; the
  v0.4.9 fixtures were mutation-tested (refusal wording, sync call
  sites, garbage-response guard), and the garbage fixture now
  converts a crash into a named FAIL.

v0.4.10 (stop honesty):
- server.stop_server now re-probes the port after every stop path
  (clean SIGTERM, escalated SIGKILL, already-dead process): if
  something still answers there, it is named in the log — "another
  server we did not start is listening there" with the
  pkill -f llama-server remedy. The 2026-12-06 live session showed a
  port silently served by a process the harness did not own.
- Quit escalation: if a harness-owned llama-server refuses to die on
  window close, the warning goes to the launching terminal's stderr —
  the GUI log dies with the window, the silence must not.
- Endpoint port sync after Start server now honors http://localhost
  spellings, not only 127.0.0.1.
- Check server names the port-mismatch possibility when the endpoint
  is unreachable (hint: set Endpoint to the port the server actually
  listens on).
- External-server adoption (a server already answering on the
  configured port) now points at Check server to sync the model name.
- Battery: 187 checks; the v0.4.10 fixtures were mutation-tested
  (dead-path probe, localhost sync, check hint — each revert produced
  a named FAIL).

v0.4.11 (self-test exemplar):
- The system prompt now carries a worked EXEMPLAR self-test: a
  compact io/contextlib.redirect_stdout capture pattern, single-token
  test names, and a summary computed from real counters. Both live
  Ministral runs (20261203-181044 and -182136) burned most of their
  rounds on exactly these three protocol details despite the verbal
  spec; a concrete example is the standard small-model cure. The
  exemplar is a separate constant appended in build_messages, so
  SYSTEM_PROMPT.format() is untouched (its {self_test_arg} slot
  remains the only brace risk); the exemplar's own argument is
  substituted from config each round.
- The malformed-verdict foul now names the actual rule: test names
  are ONE token, no spaces ('PASS basic_print', not 'PASS Basic
  print'). The old wording ("no further text") never said what a
  name may contain, and live rounds were lost to spaced names.
- Battery: 194 checks; the v0411 fixtures were mutation-tested
  (exemplar removal, sentinel-substitution removal, foul-wording
  revert — each produced named FAILs).

v0.4.12 (context meter + compression):
- The run log now shows the context budget: a "context window:
  N tokens" banner at run start, and after every generation a
  meter line "context: used/window tokens used (P% of window)" —
  in normal mode the round's full footprint (prompt + completion),
  in agent mode the phase's peak prompt. No more guessing how close
  a run is to the edge.
- Named, deterministic between-round compression: once a round's
  prompt passes ctx_compress_fraction of context_window, the
  accumulated PREVIOUS ERRORS are trimmed to the newest
  ctx_keep_feedback items, the log names the trigger
  (CONTEXT COMPRESSED), and the model sees a marker line where the
  older feedback was — never a silent deletion. Trim-oldest/
  keep-newest is standard transcript practice (opencode,
  Apache-2.0, does the same); this implementation is LocalCoder's
  own.
- New config keys: context_window, ctx_compress_fraction,
  ctx_keep_feedback (documented in the table above). Battery: 206
  checks; the v0412 fixtures cover the unit thresholds and two
  scripted end-to-end runs (normal and agent), and were
  mutation-tested (compression call, normal-mode meter, agent
  peak meter — each removal produced a named FAIL).

v0.4.13 (relaxed verdict names):
- Test names in verdict lines may now be any non-empty text up to 80
  characters — spaces, punctuation and colons allowed. What stayed:
  no FAIL verdict hidden inside a PASS name (anti-rigging 1), the
  summary must still match the observed verdict lines (anti-rigging
  2), and the exit code must still agree with the printed verdict.
- Motivation (run 20261203-184419, live Ministral, palindrome
  brief): rounds 2-7 were genuinely correct programs — verified
  independently — denied certification purely for spaced test names,
  and the round-8 compliance attempt then broke the test harness
  itself (testing the name instead of the input). The strict rule was
  causing more damage than the prose-smuggling it policed.
- The exemplar now also teaches the data-driven test pattern that
  round 8 fumbled: tests as (name, input, expected) tuples, unpacked
  'for name, s, expected in tests:', with the warning to pass the
  INPUT to the function, never the name.
- Battery: 212 checks. The v0413 fixtures prove the run's exact
  shape now certifies, and the edge fouls (empty name, hidden FAIL,
  over-80 name) still fail. Mutation-tested: single-token revert,
  rigging-check removal, 3-tuple-guidance removal — each a named
  FAIL (the rigging removal was also caught by the original channel
  fixture, layered coverage working).

v0.4.14 (Settings dialog + menubar):
- Everything in the config is reachable from the GUI. The new Settings
  dialog (Cmd-,) carries one validated field per DEFAULT_CONFIG key —
  the toolbar still holds the day-to-day few, but nothing is
  config-file-only anymore. The battery parses the dialog's field
  registry and fails if any DEFAULT_CONFIG key lacks a field (or names
  a key that does not exist), so future config keys must arrive with
  their GUI exposure. Bad numbers are refused by name; Cancel changes
  nothing; Apply and Save persists and refreshes the toolbar.
- macOS-standard pull-down menus mirror the toolbar: LocalCoder
  (About / Settings / Quit), File (New brief, Import document…, Clear
  documents, Open runs folder), Edit (Cut/Copy/Paste on the focused
  widget, Clear log), Run (Run Cmd-R, Stop Cmd-., Check server),
  Server (Start/Stop, Pick GGUF…), Library (Choose folder…, Build
  index), Config (Settings…, Reload from disk) and Help (About, README).
  Menu items share their handlers with the toolbar buttons, so the two
  can never drift apart; real key bindings back the accelerator text.
  Every no-op branch is named (reload refused mid-run, runs_dir unset,
  README missing) — no silent nothing.
- The agent phase now names it when the phase deadline clamps a model
  call's bound ("…clamped to NNNs so the phase cannot overrun"). The
  first live agent run (20261203-205434) died as an anonymous
  "MODEL CALL FAILED: timed out" when the cumulative 900s phase budget
  clamped the fourth call to the 200s left — indistinguishable from a
  slow server. agent_phase_timeout_s is now a Settings field; raise it
  for slow models (gpt-oss-120b wants ~2400s).
- Battery: 233 checks. The v0414 fixtures cover registry completeness,
  named validation, the menubar wiring, and a live scripted phase that
  logs the clamp and still dies with the named phase-timeout message;
  each guard was mutation-tested (registry minus one key, handler
  rename, clamp-line removal — each a named FAIL).

v0.6.5 (UI redesign, user directive):
- Discussion mode was reachable only via Settings → Rounds — a mode
  you cannot start on impulse is a mode you never use. Directives
  implemented: a 💬 Discussion button beside the run button; Run
  renamed ▶ Generate (toolbar + menu); ■ Stop shared by both.
- The Discussion button is a PER-RUN override: the run's config copy
  gets discussion_mode=True; the saved setting and ~/.localcoder.json
  are untouched — no silent regime flip — and the override is named
  in the run log. Both start buttons disable during a run and
  re-enable on done.
- Battery: 382 checks (11 new v0605 fixtures: labels, wiring, per-run
  override, no-persisted-flip, shared Stop, config-copy discussion
  run end-to-end, delegation shape, version pin; v0414 menu pin
  updated to the renamed labels; v0604 pin relaxed to floor).

v0.6.4 (live-corpus fix — first real library build):
- First live index build over a real book tree died: pypdf extracted
  lone UTF-16 surrogates from a math-heavy PDF (CID-font glyph
  fragments) and the sqlite utf-8 boundary raised
  UnicodeEncodeError('surrogates not allowed') — and with no per-file
  guard, ONE bad book aborted the whole build with INDEX FAILED.
- Fix 1: _sanitize() strips unpaired surrogates at the extract_text
  choke point (replaced with U+FFFD); every stored chunk encodes to
  utf-8 by construction.
- Fix 2: one book's indexing error is now a named SKIPPED (error class
  + message in the run log and the skipped list), the book's partial
  rows are deleted (no silent half-book), and the build finishes.
- Battery: 371 checks (8 new v0604 fixtures; both fixes
  mutation-verified — sanitizer and per-file guard each revert to
  named FAILs).

v0.6.3 (review cycle — 10 passes over v0.6.2, 1 fix):
- Ten passes: refetch + baseline (359 green), tools.py full read
  (798 lines, all hostile paths land in named ERRORs), GUI settings
  and attribute audit, compression/run-dir edges, a multi-round
  integration probe of the v0.6.2 mismatch feedback (the wording
  reaches the model's round-2 prompt; run converges), 900-call
  fresh-seed fuzz (zero escapes), a discussion+agent+git combo probe,
  mutation verify, 3-run soak.
- Fix (egress is never transcript-only): git_clone/git_pull results
  were named only in the model transcript, and even a FAILED git push
  was invisible in the run log (only successful pushes were named).
  All three are network egress: clone, pull and push results —
  success AND failure — are now named in the run log ("git CLONE —
  ...", "git PULL — ...", "git PUSH — ...").
- Battery: 363 checks.

v0.6.2 (review cycle — 10 passes over v0.6.1, 2 fixes):
- Ten passes: refetch + baseline (352 green), agent-phase and
  compaction deep read, prompts.py full read, server input edges,
  transport.py full read, channels.py full read, docs/library hostile
  sweeps, mutation verify, 3-run soak.
- Fix 1 (truthful feedback): a program with FAIL lines could still
  print a hardcoded clean summary ("PASS=2 | FAIL=0") next to them —
  the R6 live-run rigging pattern. The verdict was already "fail", but
  the feedback echoed the program's own lie as "SUMMARY: PASS=2 |
  FAIL=0", endorsing it. The mismatch is now NAMED with the observed
  counts; an honest summary next to FAIL lines keeps its plain echo.
- Fix 2 (no-silent-failures): a junk server_ctx (hand-edited config)
  was silently skipped — the server started without the requested
  context size and nobody was told. Now a named WARNING; the server
  still starts.
- Battery: 359 checks.

v0.6.1 (review cycle — 10 passes over v0.6.0, 1 fix):
- Ten passes: baseline battery (349 green), AST lint (clean),
  discussion-mode edge probes (empty replies, reply-write failure
  named, STOP mid-generation, agent budget abort), GUI static
  review, config round-trip and legacy-merge probes, log honesty
  read, mutation verify, hostile reply-shape and flag-value fuzz,
  3-run soak.
- Fix (log honesty): in a discussion run the log used to print
  "artifact target: program.py" and could spuriously warn about
  stacked briefs ("Only the first named .py file ... is the artifact
  target") — both false in a lane where nothing is graded, and a
  legitimate multi-directive discussion brief tripped the warning.
  Both lines are now gated off in discussion mode; graded runs keep
  them unchanged.
- Battery: 352 checks.

v0.6.0 (discussion mode):
- New discussion_mode setting (Settings → Rounds, default off): an
  ungraded round for design discussion with the local model. The
  harness skips the lint and self-test channels, does not demand an
  artifact, and ends the run at its first completed round (there is
  no failure feedback to re-round on). Identity guard, run log, STOP,
  watchdogs and context meter all stay.
- The reply is saved as round-N-reply.txt in BOTH modes (normal mode
  never persisted successful replies before v0.4.23's agent-mode
  addition) — a discussion run exists for the reply, and it is the
  evidence file for diagnosing near-empty replies.
- A ```python code block in the reply is logged ("produced a code
  block — not graded"), never graded — no silent regime mixing. The
  mode changes what the harness does with the reply, never what the
  model is asked to do: there is no system-prompt regime switch to
  comply with.
- A run in discussion mode is tagged in the log ("DISCUSSION MODE —
  ungraded") so graded history stays separable.
- Battery: 349 checks (14 new v0600 fixtures: prose run, code-block
  naming, agent-mode lane, reply persistence both modes, single-round
  contract, GUI setting, version pin). Mutations verified: each
  discussion gate disabled, and the reply-write removed, each produce
  their named FAILs.

v0.5.1 (review cycle — 10 passes over v0.5.0, 3 fixes):
- Ten passes: baseline battery (327 green), AST lint (clean), token-
  leak security audit, git edge round 2, issues-API integration
  (round trip, garbage payload, unreachable — all named), adversarial
  agent runs (clone storm, wrong-place artifact), GUI/prompts review,
  fixes, mutation verify.
- Fix 1 (token scrub): a broken or wrapper git that echoes its own
  argv could have leaked the extraheader token into a tool result
  and the transcript. _git now scrubs the token and its base64 form
  from git's output before returning it. Verified against a hostile
  fake git that prints "$*".
- Fix 2 (repo normalization): github_repo accepts 'owner/name', full
  github.com URLs, '.git' suffixes, /tree/main paths, and
  git@github.com: SSH forms; a string with no recognizable owner/name
  pair is a named error, never a guess.
- Fix 3 (reply-fallback named): with a clone present and the artifact
  missing from repo/, the harness used to silently grade the reply's
  pasted code block — the model believed its file was verified where
  it never landed. Now named: "repo/<target> was not written;
  grading the code block from your final reply."
- Battery: 335 checks.

v0.5.0 (GitHub integration):
- Eight new agent tools: git_clone, git_pull, git_status, git_diff,
  git_commit, git_push, github_list_issues, github_read_issue. A
  per-run clone into workspace/repo (isolated, disposable); the
  artifact is resolved inside the clone when one exists. Issues AND
  PRs are readable (PRs marked [PR]).
- Doctrine fit: run_command's denylist STILL blocks raw `git clone/
  pull/push` — all git egress goes through the named, audited tools,
  exactly as all page egress goes through fetch_url. The tools are
  offered only when github_repo is set AND the run is not offline
  (offline means no network of any kind — never contradicted
  silently). The issues API base is a CONSTANT (api.github.com) so an
  allowlist mistake cannot redirect credentials.
- Token handling: the PAT travels as a per-invocation git
  http.extraheader — never written into the checkout's .git/config,
  never in a tool result, never in a log line. It IS in the process
  argv for the lifetime of a git call: on a single-user machine that
  is the same trust boundary as ~/.localcoder.json, which the GUI
  names (as plaintext) every time a token is saved. GitHub API calls
  carry it as a Bearer header.
- Audit: every push's result ("git PUSH — pushed workspace/repo ->
  origin (owner/name)") is named in the run log, not only the
  transcript — the operator sees exactly what left the machine.
  New settings: github_repo, github_token, github_author_name,
  github_author_email (Settings → GitHub section).
- Battery: 327 checks (22 new in the v0500 fixture: clone/pull/
  status/commit/push flows under a fake git CLI, re-clone and
  clean-tree refusals, offline/no-repo/missing-git refusals, token
  never in results, issues API against a fixture server including a
  named HTTP 401, scripted agent run proving the push log line and
  the repo artifact resolution, GUI wiring, denylist still blocks
  raw git). Every gate mutation-tested.

v0.4.25 (review cycle — 10 passes over v0.4.24, 2 fixes):
- Ten review passes: baseline battery (296 green), AST lint (clean,
  no undefined loads), 23 dynamic tool edges (incl. a symlink escape
  attempt on _safe_path), adversarial fence/target-file round 2, a
  REAL HTTP round-trip (identity ok/refused/dead named; agent-mode
  RUN CLEAN with reply, raw, transcript persisted), GUI review, docs
  + library edges (corrupt db, junk k, empty query all named),
  channel mutation hammer (timeout, crash, rigging, summary
  mismatch, missing interpreter — every one a named verdict), a live
  agent-phase adversarial run (string container, non-dict item,
  function-as-string, junk JSON args, unknown tool, post-budget
  storm — each refused/aborted by name), fixes, mutation verify.
- Fix 1 (audit fidelity): malformed agent tool calls (a non-dict
  call item, a function entry that is not an object, arguments that
  are not valid JSON) were named to the MODEL but produced no line
  in the operator's run log — an undiagnosable run from outside. The
  v0.4.22 fix covered only the missing-function-name case; all
  malformed shapes now log "tool: MALFORMED call" in the run log.
  Mutation-tested (each revert fails its check by name).
- Fix 2 (no-silent-failures): junk typed into the GUI's numeric
  fields (server_port, temperature) was silently discarded — the old
  value stayed and the operator never learned their edit was
  ignored. Now named: "WARNING: server_port 'x' is not a whole
  number — keeping 8080." The last good value is kept (never run on
  a guess). Mutation-tested.
- Battery: 302 checks.

v0.4.24 (review cycle — 10 passes over v0.4.23, 1 fix):
- Ten review passes: baseline battery, AST lint (clean), compaction
  boundary tests (<=6 results stubs nothing; junk/0/negative
  context_window falls back to 8192; single compaction per phase),
  GUI static review (clean), server edge tests (clean), prompts
  logic read, adversarial fence extraction, a REAL HTTP round-trip
  through a fake OpenAI server (identity guard, chat, extraction,
  lint, self-test, RUN CLEAN end-to-end), regression lock, mutation
  verify.
- One real defect: a corrupt or encrypted PDF raises pypdf's own
  error types, which escaped read_document's except (OSError,
  ValueError), blew through the GUI's unguarded on_import, and died
  silently in the tkinter callback (tkinter swallows callback
  exceptions to stderr). Now a named import error. Mutation-tested
  (narrowing the catch back to OSError fails the check by name).
- Also locked: the fence extractor's deliberate small-model
  tolerance (python3 tags, 4-backtick fences, untagged fences, code
  on the fence line) is now a battery check, so no future "cleanup"
  regresses what cost whole rounds to learn. Known limit, accepted:
  a triple-backtick inside a code string truncates the block; the
  harness names it via EXTRACTION FAIL.
- Battery: 296 checks.

v0.4.23 (cross-project patterns — OpenCode and AnythingLLM):
- A comparison review against OpenCode (sst/opencode) and AnythingLLM
  (Mintplex-Labs) source found five patterns worth borrowing; each
  was implemented, locked by a battery check, and mutation-tested.
- OpenCode's diff-visible edits: edit_file now returns a unified
  diff of what actually changed (clipped, so one whole-file rewrite
  cannot bloat the transcript) and write_file confirms with
  chars/lines counts — the model verifies edits without a read_file
  round-trip, and the persisted transcript shows every change.
- OpenCode's compaction: when the agent transcript's prompt reaches
  75% of the context window, older tool results (keeping the 6 most
  recent whole) are stubbed so the loop can still converge instead
  of dying on the server's context overflow. One compaction per
  phase, named in the log — never silent.
- OpenCode's session summaries: every agent round now persists its
  final reply as round-N-reply.txt (clean runs previously left no
  evidence of what the model actually said — the near-empty-reply
  mystery had nothing to inspect).
- AnythingLLM's relevance transparency: search_library shows each
  passage's bm25 score (it was computed and discarded), so the model
  can weigh weak hits instead of treating every result as equally
  authoritative.
- Battery: 293 checks. The v0423 fixture covers write counts, the
  edit diff, the bm25 display, reply persistence, and a scripted
  8-tool-call run whose second call reports 7000 prompt tokens —
  compaction fires and is named. Mutations: removing the diff, the
  compaction gate, the reply write, or the score display each fail
  their checks by name.

v0.4.22 (hardening cycle — 10-pass review, 8 fixes):
- A ten-cycle review (compile/AST lint, then adversarial edge tests
  per module) found eight real defects; every fix is locked by a
  v0422 battery check and mutation-tested.
- channels: a cfg without self_test_arg crashed channel_selftest
  (KeyError). Fixed (cfg.get).
- tools: SBPL has no string escapes — a workspace path containing
  a quote or newline would splice text into the sandbox profile.
  _sandbox_profile now refuses unquotable paths (ValueError) and
  the preflight names the refusal; tool_execute rejects non-dict
  arguments with a named error (it promised never to raise).
- runner: _target_file ignored URLs — a link like
  https://x.com/doc.py would hijack the artifact target (URLs are
  now stripped before matching); a server returning a tool call's
  "function" as a string killed the phase with AttributeError
  (now a named malformed-call error, logged for audit fidelity);
  a non-UTF-8 artifact or a directory at the target path killed
  the run as a bare HARNESS ERROR (now a named EXTRACTION FAIL the
  model can act on).
- transport: a server error payload ({"error": ...} — context
  overflow, overload) surfaced as a bare KeyError: 'choices'; now
  "model server returned no choices: <the server's message>".
- library: a junk k (string/None) surfaced as "invalid literal for
  int()"; now "k must be a whole number".
- Battery: 287 checks. The v0422 fixture covers all eight guards
  plus crash-proofing under mutation (a bypassed guard is itself a
  named FAIL, never a battery traceback).

v0.4.21 (self-test command naming + stacked-brief warning):
- Run 20261204-004645 (v0.4.20 live, agent_sandbox ON): the seatbelt
  finally worked — preflight OK every round, zero exit=65s, the
  model's python3 heredoc self-verifications ran under the real
  sandbox (exit 0, correct results). But the run still doomed five
  rounds on SELF-TEST CRASHED "(no output at all)": the model put a
  correct --self-test guard in program.py while the harness runs the
  guard against the artifact target (palindrome.py, function-only),
  and the crash message blamed ANSI color codes — a diagnosis that
  points away from the real fix. The model was right; the harness
  was wrong, again.
- The crash message now names the exact command the harness runs
  ("SELF-TEST CRASHED — `python3 palindrome.py --self-test`
  produced no output at all ... put the guarded self-test ... in
  the target file itself, not in a separate file or a run_command
  heredoc"), with a separate form when output exists but carries no
  verdict lines.
- Stacked-brief detection at run start: two live runs (224844,
  004645) shipped ~12 briefs pasted on top of each other in the GUI
  field. Nothing in the harness ever named it. Now a run that sees
  multiple imperative task lines logs "WARNING: the brief looks
  like N stacked briefs ... Clear the brief field (File → New
  Brief) and paste a single brief." (a warning, not a refusal — the
  target still resolves from the first named .py).
- Tooling incident, named per doctrine: commit 44d99a3 accidentally
  shipped a truncated tests/run_tests.py (a 64KB unpaged file read
  during the push; the post-push "verification" compared two
  truncated copies). The intact battery was reconstructed from the
  commit diff and is byte-verified against the 6d45c94 parent.
  Push reads of large files are now paged; verification uses the
  connector's full sha-keyed fetch.
- Battery: 276 checks. The v0421 fixtures cover the crash message
  (function-only target, noisy target, clean target) and the
  stacked-brief warning (fires on 4 stacked briefs, silent on one).
  Mutation-tested: removing the command name from the crash message
  and disabling the stacked-brief warning each fail their checks by
  name. The v0420 fixture is rebuilt on the restored base (its
  good-sandbox check now also fakes the identity guard).

v0.4.20 (bare-string seatbelt profile + agent preflight):
- Run 20261204-000204 exposed the real v0.4.17 bug: agent_sandbox ON,
  every run_command failed exit=65 "sandbox-exec: string-set! argument
  3 must be: character". A Zeus bisect against sandbox-exec pinned it:
  profiles with the (subpath (string "...")) wrapper are rejected by
  macOS 26 sandbox-exec; bare strings — (subpath "...") and
  (literal "...") — compile and run. v0.4.17's -f profile-file fix was
  correct in mechanism but the profile contents themselves were the
  poison. The model behaved impeccably the whole time (clean artifact,
  rational interpreter probing for its entire 12-call budget) — it was
  the harness that shipped a seatbelt that could not run.
- _sandbox_profile now emits the modern bare-string form.
- New agent preflight: when agent_sandbox is on, _agent_phase first
  executes the actual profile through sandbox-exec ("echo
  preflight-ok"). If the seatbelt cannot run, the run is refused
  loudly ("AGENT RUN REFUSED: ... Untick agent_sandbox in Settings to
  run with the word denylist only, or fix sandbox-exec.") before the
  model burns a single call. Doctrine: refuse, never a silent denylist
  downgrade (the v0.4.15 missing-binary precedent).
- Battery: 270 checks. The v0420 fixtures cover the bare-string
  profile (static), the broken-sandbox refusal (a shim returning the
  exact Zeus exit-65 error — refusal logged, no ROUND 2, no RUN CLEAN,
  model never invoked), and the good path (preflight OK → RUN CLEAN at
  round 1). Mutation-tested: reverting to the (string ...) wrapper
  fails two checks by name; disabling the preflight gate fails the
  refusal and good-path checks.

v0.4.19 (brief-named artifact target):
- The 20261203-224844 post-mortem (run artifacts) overturned the
  wrong-filename theory: the brief never asked for program.py — it
  said "to palindrome.py", and the model did exactly what the brief
  said (correct is_palindrome, self-tests, verification commands).
  Extraction demanded ws/program.py unconditionally, so every round
  was doomed and the re-round message actively contradicted the
  brief. The model was right; the harness was wrong.
- The artifact filename now comes from the brief (first *.py named
  in it), defaulting to program.py. It is named in the run log
  ("artifact target: palindrome.py (named in brief)"), used by
  extraction, named in EXTRACTION FAIL, in the re-round message,
  and in the stale-artifact warnings.
- Battery: 265 checks. The v0419 fixture is the scripted twin of
  the live run: brief names palindrome.py, model writes
  palindrome.py → RUN CLEAN at round 1 (the live run burned 8
  rounds on the same input). Mutation: reverting to the hardcoded
  program.py fails four checks by name.

v0.4.18 (agent transcript persistence + named-workspace re-rounds):
- From the first live agent EXTRACTION FAIL cycle (run
  20261203-224844, gpt-oss-120b: two identical rounds, each 12 tool
  calls, program.py never produced): the audit trail could not say
  WHY. The run log printed tool argument NAMES only (write_file(
  content, path)) and the agent transcript — tool calls AND tool
  results — was discarded in memory. Three fixes:
- The agent transcript is persisted per round
  (round-N-agent-transcript.json, bounded: contents/results clipped,
  write payloads elided) — an auditable record of every tool call
  and what came back.
- Tool log lines show short argument VALUES now
  (tool: write_file(path="solution.py", content)) — the wrong
  filename is visible in the live log, not just the transcript.
- EXTRACTION FAIL names what the agent DID write ("workspace
  contains: solution.py") and the re-round message tells the model
  the same, with the exact required path — a naming miss becomes
  self-correctable instead of a deterministic blind retry.
- Battery: 260 checks. The v0418 fixture is the scripted twin of
  the live failure (wrong filename round 1 → named re-round →
  recovers RUN CLEAN at round 2). Mutation-tested: transcript
  persistence removal and workspace-listing removal each fail by
  name.

v0.4.17 (seatbelt profile by file + subprocess-probe isolation):
- The v0.4.16 macOS leg finished (no crash — the guards held) with
  13 named FAILs, exposing two independent macOS-26 findings:
- REAL SEATBELT BUG: macOS 26's sandbox-exec rejects profiles passed
  as an argv string ("sandbox-exec: string-set!: argument 3 must
  be: character"). The profile now goes by file (-f, the standard
  route; unlinked after the run). And the escape check used to pass
  VACUOUSLY — a broken sandbox also produced "not exit=0"; it now
  requires the write denial to come from a sandbox that actually
  ran (no sandbox-exec error in the output).
- THE 18xxx MYSTERY (open): on the macos-26 arm64 runner, subprocess
  fake servers HELD their ports (a later bind died on EADDRINUSE)
  yet every urllib probe to 127.0.0.1:18xxx was Connection refused —
  while the in-process fixture server on an ephemeral port was
  reachable and passed. v0.4.17 adds the isolation checks
  (v0417:probe-reaches-subprocess-ephemeral / -18xxx) that run bare,
  without the start_server machinery, plus a raw-TCP probe result
  in every "not healthy" log — the next CI run names the lying layer.
- start_server failure logs now carry "Raw probe: raw TCP connect
  OK/<error>" alongside the urllib first error.
- Battery: 254 checks. Mutation-tested: reverting -f to -p fails
  both profile-file checks by name (the first attempt crashed the
  fixture's log parsing — the check is now crash-proof too; the
  doctrine applies to fixtures, not just the harness).

v0.4.16 (loopback proxy bypass + battery crash guards):
- Root cause of the first macOS CI failure (run 47198919628): the
  GitHub runner exports http_proxy with no no_proxy exception for
  127.0.0.1, so urllib's default opener sent the loopback health
  probe to a dead proxy for 8 seconds while the server was healthy.
  The same failure mode hits any user behind a corporate proxy. Fix:
  loopback traffic (127.0.0.1, localhost, ::1) never goes through
  environment proxies, in both the health probe (server.py) and the
  API transport (transport.py); remote endpoints still honor env
  proxies.
- start_server now names its first probe error ("First probe error:
  ...") instead of a blind "not healthy after Ns" — the cause is
  never silent.
- A failed server start used to crash the battery with an
  AttributeError, killing 190 checks in a traceback (the exact
  doctrine violation the harness exists to prevent). The battery now
  treats a failed start as named FAILs ("no healthy server: start
  failed") and runs on. The same guard covers the foreign-listener
  path, where a healthy-start can pass on someone else's server
  while the fake's .argv file was never written.
- Battery: 249 checks. New v0416 fixtures: a real local HTTP server
  behind hostile proxy env (probe and transport must both bypass),
  loopback classification, first-error naming, and a sabotaged
  start_server run proving the battery FAILs by name instead of
  crashing. Mutation-tested: probe bypass removal, transport bypass
  removal, and crash-guard removal each produce the named FAIL (the
  transport mutation initially crashed the fixture itself — the
  fixture was then hardened to be crash-proof too).

v0.4.15 (run_command OS sandbox + CI):
- New agent_sandbox option (Settings dialog, default off until
  validated live on macOS): when on, run_command executes inside a
  macOS seatbelt profile via sandbox-exec — (allow default) with
  file writes denied everywhere except the agent workspace and
  /dev/null, and (deny network*) added in offline mode. The word
  denylist still runs first; the sandbox is the backstop that cannot
  be routed around by reassembling commands. If sandbox-exec is
  missing, the command is REFUSED with the remedy named — never a
  silent downgrade to denylist-only containment. Apple deprecates
  sandbox-exec but it still enforces on current macOS; the option is
  opt-in until it has a live agent run behind it.
- GitHub Actions CI: the regression battery runs on every push and
  pull request, on ubuntu-latest and macos-latest. The macOS runner
  exercises the real sandbox: the battery's live probe runs a command
  through actual sandbox-exec and asserts a write outside the
  workspace is denied by the seatbelt itself.
- Battery: 244 checks at v0.4.15 (v0414 version pin relaxed to a
  floor). The v0415 fixtures cover profile generation, the
  missing-binary refusal, arg wiring through a fake sandbox-exec,
  and the live macOS probe;
  mutation-tested: refusal bypass, profile network-rule removal, and
  Settings-registry key removal each produced a named FAIL.

## Licence

Copyright (c) 2026 Andrew Christison, under the MIT licence: see [LICENSE](LICENSE).
