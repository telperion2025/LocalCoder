# LocalCoder

A tkinter round-loop coding harness for small local LLMs (llama-server /
OpenAI-compatible endpoints). Plain mode and an OpenCode-inspired agent
mode with tool use.

Design doctrine: no silent failures. Every channel is bounded by a
watchdog; every failure is named; every verdict is audited.

## Quick start

```bash
llama-server -m /path/to/model.gguf -c 16384 --port 8080 --host 127.0.0.1
python3 harness.py
```

- Set the Model field to the exact model id reported by `GET /v1/models`
  (for llama-server this is usually the full GGUF file path).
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
  `run_command` (shell, watchdog-bounded, output truncated).
- **Private workspace**: every run gets `<run-dir>/ws/`; tool paths are
  confined to that subtree (symlink-checked). The program under test must
  end up at `ws/program.py`; the same lint/self-test channels then judge
  it. Self-tests run with the workspace as cwd, so programs may read
  files they created.
- **Bounds**: per-command timeout (`agent_tool_timeout_s`), a per-round
  tool-call budget (`agent_max_tool_calls`), and a per-round wall clock
  (`agent_phase_timeout_s`), all configurable. Every limit violation is
  a named log line, never a hang.

## Tests

```bash
python3 tests/run_tests.py
```

A 26-check regression battery: channel fixtures (clean, honest-fail,
rigged, summary-mismatch, crash, hang, literal placeholders), tool
confinement (path-escape refusal, command timeout naming), and a
scripted end-to-end agent run with no server required.

## Configuration

`~/.localcoder.json` (created on first save; the legacy
`~/.vibe-code-harness.json` is still read):

| field | default | meaning |
|---|---|---|
| endpoint | http://127.0.0.1:8080/v1 | llama-server / any OpenAI-compatible |
| model | ministral-3b | must match /v1/models exactly |
| api_key | local | sent as Bearer if set |
| python_bin | (running interpreter) | interpreter used for lint/self-test |
| temperature | 0.2 | run temperature |
| round_cap | 8 | max feedback rounds |
| chat_timeout_s | 1200 | per-generation bound |
| self_test_timeout_s | 120 | self-test watchdog |
| max_tokens | 4096 | generation ceiling |
| agent_mode | false | tool loop on/off |
| agent_max_tool_calls | 12 | tool-call budget per round |
| agent_tool_timeout_s | 30 | per run_command bound |
| agent_phase_timeout_s | 900 | wall clock for a round's tool phase |

## Docs

The GUI's "Import document" button imports .txt/.md/.json/.htm/.html/
.csv/.py/.pdf files into the prompt (with token budgets per file),
plain code files by full text.

## Provenance

Developed in the CodingEfforts repo (vibe-code-harness/); LocalCoder is
its own project home. Version: v0.2.0 (agent mode).
