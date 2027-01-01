# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Application identity, defaults, and config persistence."""
import json
import os
import sys

APP_NAME = "LocalCoder"
APP_VERSION = "0.6.5"

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "endpoint": "http://127.0.0.1:8080/v1",
    "model": "ministral-3b",
    "api_key": "local",
    "temperature": 0.2,
    "max_tokens": 4096,
    "ctx_warning_tokens": 8000,
    "round_cap": 8,
    "chat_timeout_s": 1200,
    "lint_timeout_s": 30,
    "self_test_timeout_s": 120,
    "self_test_arg": "--self-test",
    "python_bin": sys.executable or "python3",
    "doc_char_budget": 6000,
    "runs_dir": os.path.expanduser("~/vibe-harness-runs"),
    # --- agent mode (v0.2, OpenCode-inspired tool use) ---
    "agent_mode": False,
    # v0.6.0: discussion mode — an ungraded round. The harness skips
    # the lint and self-test channels, does not demand an artifact,
    # saves the reply as round-N-reply.txt, and ends the run. A code
    # block in the reply is logged, never graded.
    "discussion_mode": False,
    "agent_max_tool_calls": 12,     # per round, not per run
    "agent_tool_timeout_s": 30,     # per run_command tool call
    "agent_phase_timeout_s": 900,   # wall clock for one round's tool phase
    "agent_sandbox": False,           # run_command under macOS seatbelt; refuse when sandbox-exec is missing (v0.4.15)
    # --- network policy (v0.3) ---
    # "offline": no network of any kind (denylist on run_command,
    #   fetch_url not offered). "fetch": run_command still denylisted,
    #   network only via the audited fetch_url tool + domain allowlist.
    #   "open": no restrictions (power user; audit the transcript).
    "network_mode": "offline",
    "fetch_allowlist": "",          # comma-separated domains, "" = allow all
    # --- library retrieval (v0.4) ---
    "library_dir": "",              # corpus of books/specs/examples to index
    "library_db": os.path.expanduser("~/.localcoder-library.db"),
    "library_top_k": 4,             # passages per search_library call
    # --- server management (v0.4.8) ---
    "server_binary": "llama-server",  # or an absolute path
    "server_model_path": "",          # the .gguf to load
    "server_port": 8080,
    "server_cpu_only": True,          # --n-gpu-layers 0 unless unticked
    "server_start_timeout_s": 180,    # CPU load of a 3B can take a while
    "server_ctx": 8192,               # passed as --ctx-size
    # --- context meter + compression (v0.4.12) ---
    "context_window": 8192,            # assumed KV window; match an external server's --ctx-size
    "ctx_compress_fraction": 0.6,     # compress feedback once a prompt passes this fraction of the window
    "ctx_keep_feedback": 2,           # newest feedback items kept when compression fires
    # --- GitHub integration (v0.5) ---
    # "owner/name" of the repo the agent may clone per-run (empty =
    # git/github tools are not offered at all — no silent capability).
    "github_repo": "",
    # A PAT with repo scope. Stored IN PLAINTEXT in ~/.localcoder.json
    # — the GUI names this when it saves one; treat the machine as the
    # security boundary (same doctrine as the api_key field).
    "github_token": "",
    "github_author_name": "LocalCoder",
    "github_author_email": "localcoder@localhost",
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    path = os.path.expanduser(f"~/.{APP_NAME}.json")
    legacy = os.path.expanduser("~/.vibe-code-harness.json")
    for candidate in (path, legacy):
        try:
            with open(candidate, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                # Valid JSON that is not an object (a list, string or
                # number) is corrupt: dict.update(list) raises TypeError
                # and used to crash the GUI at startup (2026-12-03
                # review). Defaults stand; the next candidate is tried.
                continue
            cfg.update(loaded)
            break
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg):
    path = os.path.expanduser(f"~/.{APP_NAME}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        return True
    except (OSError, TypeError, ValueError):
        # TypeError: non-serializable values must not crash a GUI
        # callback (tkinter swallows callback exceptions to stderr,
        # where nobody reads them) — return False and let the caller
        # name it (2026-12-05 review, cycle 7)
        return False

