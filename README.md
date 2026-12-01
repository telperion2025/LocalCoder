# LocalCoder

A tkinter round-loop coding harness for small local LLMs (llama-server / OpenAI-compatible endpoints).

Design doctrine: no silent failures. Every channel is bounded by a watchdog; every failure is named; every verdict is audited.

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
     are fed back with tracebacks; hangs are killed and named.
  3. **Human audit** — a clean verdict is a certificate, not proof:
     the final artifact is read for domesticated or vacuous tests.

## Configuration

`~/.vibe-code-harness.json` (created on first save):

| field | default | meaning |
|---|---|---|
| endpoint | http://127.0.0.1:8080/v1 | llama-server / any OpenAI-compatible |
| model | ministral-3b | must match /v1/models exactly |
| python_bin | python3 | interpreter used for lint/self-test |
| temperature | 0.2 | run temperature |
| round_cap | 8 | max feedback rounds |
| chat_timeout_s | 1200 | per-generation bound |
| self_test_timeout_s | 120 | self-test watchdog |
| max_tokens | 4096 | generation ceiling |

## Docs

The GUI's "Docs" button imports .txt/.json/.htm/.html files into the
prompt (with token budgets per file), plain code files by full text.

## Provenance

Developed in the CodingEfforts repo (vibe-code-harness/), now landing here
as its own project. Version: v0.1.4 (verdict-line anti-rigging).
