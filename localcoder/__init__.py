# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""LocalCoder: a round-loop coding harness for small local LLMs.
This package re-exports the headless API; the GUI lives in
localcoder.gui (imported only by the harness.py launcher) so tests
and scripting work on machines with no display."""
from .config import (APP_NAME, APP_VERSION, DEFAULT_CONFIG,
                     load_config, save_config)
from .docs import read_document
from .transport import http_json, check_identity, list_models, chat
from .tools import (TOOLS_SPEC, tool_execute, _http_get,
                    _domain_allowed, _clip)
from .prompts import (SYSTEM_PROMPT, AGENT_PROMPT_ADDENDUM,
                      _network_clause, build_messages,
                      extract_code_block)
from .channels import _run, channel_lint, channel_selftest
from .library import build_index, search_library, index_ok
from .server import start_server, stop_server
from .runner import HarnessRun

__version__ = APP_VERSION
