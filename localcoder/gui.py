"""The tkinter interface."""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from .config import (APP_NAME, APP_VERSION, load_config, save_config)
from .docs import read_document
from .library import build_index, index_ok
from .runner import HarnessRun
from .server import start_server, stop_server
from .transport import check_identity, list_models

class HarnessUI:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.docs = []          # list of (filename, material_text)
        self.run = None
        self.indexer = None
        self.server_handle = None
        self.ui_queue = queue.Queue()

        root.title(f"{APP_NAME} v{APP_VERSION}")
        root.geometry("1150x800")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        self._build_toolbar()
        self._build_panes()
        self._build_statusbar()
        if index_ok(self.cfg["library_db"]):
            self.var_library_status.set("index ready")
        self.root.after(100, self._drain_queue)
        # a server we started must not outlive the window
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- toolbar & config ------------------------------------------------
    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(8, 6))
        bar.grid(row=0, sticky="ew")
        for i in range(13):
            bar.columnconfigure(i, weight=0)
        bar.columnconfigure(13, weight=1)

        ttk.Label(bar, text="Endpoint:").grid(row=0, column=0, padx=(0, 3))
        self.var_endpoint = tk.StringVar(value=self.cfg["endpoint"])
        ttk.Entry(bar, textvariable=self.var_endpoint, width=26).grid(
            row=0, column=1, padx=(0, 8))

        # v0.4.9: the Model name is auto-set from the resident server,
        # not typed by hand — the field is gone, the value stays
        # visible (and stays in the saved config).
        ttk.Label(bar, text="Model (auto):").grid(row=0, column=2,
                                                   padx=(0, 3))
        self.var_model = tk.StringVar(value=self.cfg["model"])
        ttk.Label(bar, textvariable=self.var_model, width=16).grid(
            row=0, column=3, padx=(0, 8), sticky="w")

        ttk.Label(bar, text="Max rounds:").grid(row=0, column=4, padx=(0, 3))
        self.var_rounds = tk.StringVar(value=str(self.cfg["round_cap"]))
        ttk.Spinbox(bar, from_=1, to=40, textvariable=self.var_rounds,
                    width=4).grid(row=0, column=5, padx=(0, 8))

        ttk.Label(bar, text="Test timeout (s):").grid(row=0, column=6,
                                                      padx=(0, 3))
        self.var_timeout = tk.StringVar(
            value=str(self.cfg["self_test_timeout_s"]))
        ttk.Spinbox(bar, from_=5, to=1800, textvariable=self.var_timeout,
                     width=5).grid(row=0, column=7, padx=(0, 8))

        self.var_agent = tk.BooleanVar(value=bool(self.cfg["agent_mode"]))
        ttk.Checkbutton(bar, text="Agent (tools)",
                        variable=self.var_agent).grid(
            row=0, column=10, padx=(0, 8))

        ttk.Label(bar, text="Temp:").grid(row=0, column=8, padx=(0, 3))
        self.var_temp = tk.StringVar(value=str(self.cfg["temperature"]))
        ttk.Entry(bar, textvariable=self.var_temp, width=5).grid(
            row=0, column=9, padx=(0, 8))

        ttk.Button(bar, text="Check server", command=self.on_check
                   ).grid(row=0, column=11, padx=(0, 5))
        self.btn_run = ttk.Button(bar, text="▶ Run", command=self.on_run)
        self.btn_run.grid(row=0, column=12)
        self.btn_stop = ttk.Button(bar, text="■ Stop", command=self.on_stop,
                                   state=tk.DISABLED)
        self.btn_stop.grid(row=0, column=13, sticky="e")

        # Row 1: network policy (v0.3)
        ttk.Label(bar, text="Network:").grid(row=1, column=0,
                                             padx=(0, 3), sticky="w")
        self.var_network = tk.StringVar(
            value=self.cfg.get("network_mode", "offline"))
        netbox = ttk.Combobox(bar, textvariable=self.var_network,
                              state="readonly", width=8,
                              values=("offline", "fetch", "open"))
        netbox.grid(row=1, column=1, padx=(0, 8), sticky="w")
        ttk.Label(bar, text="Fetch allowlist:").grid(
            row=1, column=2, padx=(0, 3), sticky="w")
        self.var_allowlist = tk.StringVar(
            value=self.cfg.get("fetch_allowlist", ""))
        ttk.Entry(bar, textvariable=self.var_allowlist, width=40).grid(
            row=1, column=3, columnspan=6, sticky="w", padx=(0, 8))
        ttk.Label(bar, text="(domains, comma-separated; blank = allow "
                            "all; applies to fetch mode)"
                  ).grid(row=1, column=9, columnspan=4, sticky="w")

        # Row 2: library retrieval (v0.4)
        ttk.Label(bar, text="Library:").grid(row=2, column=0,
                                            padx=(0, 3), sticky="w")
        self.var_library_dir = tk.StringVar(
            value=self.cfg.get("library_dir", ""))
        ttk.Entry(bar, textvariable=self.var_library_dir, width=40).grid(
            row=2, column=1, columnspan=6, sticky="w", padx=(0, 8))
        self.btn_index = ttk.Button(bar, text="Build index",
                                    command=self.on_build_index)
        self.btn_index.grid(row=2, column=7, padx=(0, 8), sticky="w")
        self.var_library_status = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.var_library_status).grid(
            row=2, column=8, columnspan=5, sticky="w")

        # Row 3: server management (v0.4.8) — start llama-server from
        # the GUI, with an explicit CPU-only option (default on)
        ttk.Label(bar, text="Server:").grid(row=3, column=0,
                                            padx=(0, 3), sticky="w")
        self.var_server_model = tk.StringVar(
            value=self.cfg.get("server_model_path", ""))
        ttk.Entry(bar, textvariable=self.var_server_model, width=38).grid(
            row=3, column=1, columnspan=5, sticky="w", padx=(0, 4))
        ttk.Button(bar, text="Browse…",
                   command=self.on_pick_model).grid(
            row=3, column=6, padx=(0, 6), sticky="w")
        self.var_server_port = tk.StringVar(
            value=str(self.cfg.get("server_port", 8080)))
        ttk.Label(bar, text="Port:").grid(row=3, column=7,
                                          padx=(0, 3), sticky="w")
        ttk.Spinbox(bar, from_=1024, to=65535, width=6,
                    textvariable=self.var_server_port).grid(
            row=3, column=8, padx=(0, 8), sticky="w")
        self.var_server_cpu = tk.BooleanVar(
            value=bool(self.cfg.get("server_cpu_only", True)))
        ttk.Checkbutton(bar, text="CPU only",
                        variable=self.var_server_cpu).grid(
            row=3, column=9, padx=(0, 8), sticky="w")
        self.btn_server_start = ttk.Button(bar, text="Start server",
                                           command=self.on_start_server)
        self.btn_server_start.grid(row=3, column=10, padx=(0, 5),
                                   sticky="w")
        self.btn_server_stop = ttk.Button(bar, text="Stop server",
                                          command=self.on_stop_server,
                                          state=tk.DISABLED)
        self.btn_server_stop.grid(row=3, column=11, sticky="w")
        self.var_server_status = tk.StringVar(value="server not managed")
        ttk.Label(bar, textvariable=self.var_server_status).grid(
            row=3, column=12, columnspan=2, sticky="w", padx=(6, 0))

    # -- main panes --------------------------------------------------------
    def _build_panes(self):
        panes = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        panes.grid(row=2, sticky="nsew", padx=8, pady=(6, 0))

        # Left: brief + documents
        left = ttk.Labelframe(panes, text="Brief & documents")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)

        docrow = ttk.Frame(left)
        docrow.grid(row=0, sticky="ew", pady=(4, 2))
        ttk.Button(docrow, text="Import document…",
                   command=self.on_import).grid(row=0, column=1, padx=3)
        ttk.Button(docrow, text="Clear docs",
                   command=self.on_clear_docs).grid(row=0, column=2, padx=3)
        self.var_docs = tk.StringVar(value="(no documents imported)")
        ttk.Label(docrow, textvariable=self.var_docs).grid(
            row=0, column=0, sticky="w", padx=3)

        ttk.Label(left, text="Brief:").grid(row=1, sticky="w")
        self.brief_txt = scrolledtext.ScrolledText(left, width=52, height=30,
                                                  wrap="word", font=(
            "Menlo" if sys.platform == "darwin" else "Consolas", 11))
        self.brief_txt.grid(row=1, sticky="nsew", pady=(2, 6))

        # Right: log
        right = ttk.Labelframe(panes, text="Run log")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.log_txt = scrolledtext.ScrolledText(right, width=60, height=32,
                                                wrap="word", font=(
            "Menlo" if sys.platform == "darwin" else "Consolas", 10),
            state=tk.DISABLED)
        self.log_txt.grid(row=0, sticky="nsew", padx=4, pady=4, columnspan=2)

        panes.add(left, weight=1)
        panes.add(right, weight=1)

    def _build_statusbar(self):
        bar = ttk.Frame(self.root, padding=(8, 4))
        bar.grid(row=3, sticky="ew")
        self.var_status = tk.StringVar(value="idle")
        ttk.Label(bar, textvariable=self.var_status).grid(row=0, column=0)

    def on_pick_model(self):
        p = filedialog.askopenfilename(
            title="Pick the GGUF model file",
            filetypes=[("GGUF models", "*.gguf"), ("All files", "*.*")])
        if p:
            self.var_server_model.set(p)

    def on_start_server(self):
        self._collect_cfg()
        cfg = dict(self.cfg)
        if self.server_handle is not None and self.server_handle.alive():
            self.log_line("SERVER: a managed server is already running "
                          "— stop it first.")
            return
        self.btn_server_start.config(state=tk.DISABLED)
        self.var_server_status.set("starting…")
        self.log_line("starting llama-server (CPU only)"
                      if cfg.get("server_cpu_only", True)
                      else "starting llama-server (GPU allowed)")

        def work():
            handle = start_server(cfg, log_fn=self.ui_queue.put)

            def finish():
                self.server_handle = handle
                if handle is not None and handle.alive():
                    self.var_server_status.set(
                        f"running on :{handle.port}"
                        + (" (external)" if handle.external else ""))
                    self.btn_server_stop.config(
                        state=tk.DISABLED if handle.external
                        else tk.NORMAL)
                    # keep the Endpoint field in sync for localhost
                    # workflows (never touch a remote endpoint)
                    cur = self.var_endpoint.get()
                    # v0.4.10: localhost spellings sync too — a
                    # http://localhost endpoint silently missed the
                    # port rewrite in the 2026-12-06 live session
                    if cur.startswith(("http://127.0.0.1",
                                       "http://localhost")):
                        self.var_endpoint.set(
                            f"http://127.0.0.1:{handle.port}/v1")
                    # v0.4.9: a freshly started server is the authority
                    # on the model name — auto-set it right away
                    self.cfg["endpoint"] = self.var_endpoint.get().strip()
                    self._sync_model_from_server(dict(self.cfg),
                                                 "server start")
                else:
                    self.var_server_status.set("not running")
                self.btn_server_start.config(state=tk.NORMAL)
            self.root.after(0, finish)

        threading.Thread(target=work, daemon=True).start()

    def on_stop_server(self):
        if self.server_handle is None:
            return
        handle = self.server_handle

        def work():
            stop_server(handle, log_fn=self.ui_queue.put)

            def finish():
                self.var_server_status.set("server not managed")
                self.btn_server_stop.config(state=tk.DISABLED)
                self.server_handle = None
            self.root.after(0, finish)

        self.var_server_status.set("stopping…")
        threading.Thread(target=work, daemon=True).start()

    def _on_close(self):
        # stop only a server WE started; external servers stay
        if self.server_handle is not None and not self.server_handle.external:
            ok = stop_server(self.server_handle, timeout_s=10)
            if not ok:
                # the window is about to die, so the GUI log cannot
                # carry this — it goes to the terminal LocalCoder was
                # launched from. Never a silent failure.
                print("WARNING: LocalCoder's llama-server refused to "
                      "die on quit — stop it manually "
                      "(pkill -f llama-server).", file=sys.stderr)
        self.root.destroy()

    # -- event handlers ---------------------------------------------------
    def on_build_index(self):
        """Index the library corpus in a background thread; progress
        lines flow through the same ui_queue as run logs."""
        self._collect_cfg()
        cfg = dict(self.cfg)
        if not cfg["library_dir"]:
            self.log_line("INDEX SKIPPED — set the Library field to a "
                          "folder of books/specs first.")
            return
        if self.run and self.run.is_alive():
            # (Re)building drops and recreates the chunks table; doing
            # that mid-run makes the agent's search_library calls fail
            # on a half-built index. Refuse loudly; wait for the run.
            self.log_line("INDEX SKIPPED — a run is in progress and a "
                          "rebuild would yank the library index out "
                          "from under the agent. Build after the run.")
            return
        if getattr(self, "indexer", None) and self.indexer.is_alive():
            return
        if index_ok(cfg["library_db"]):
            self.log_line("rebuilding library index over "
                          + cfg["library_dir"])
        else:
            self.log_line("building library index over "
                          + cfg["library_dir"])
        self.btn_index.config(state=tk.DISABLED)
        self.var_library_status.set("indexing…")

        def stamp(msg):
            return "[" + time.strftime("%H:%M:%S") + "] " + msg

        def work():
            try:
                books, chunks, skipped = build_index(
                    cfg["library_dir"], cfg["library_db"],
                    log_fn=lambda m: self.ui_queue.put(stamp(m)))
                msg = (f"index built: {books} book(s), {chunks} chunks"
                       + (f", {len(skipped)} skipped (see log)"
                          if skipped else ""))
                self.ui_queue.put(stamp(msg))

                def finish():
                    self.var_library_status.set(
                        f"{books} books / {chunks} chunks")
                    self.btn_index.config(state=tk.NORMAL)
                self.root.after(0, finish)
            except Exception as exc:
                self.ui_queue.put(stamp(f"INDEX FAILED: {exc!r}"))

                def reenable():
                    self.var_library_status.set("index failed")
                    self.btn_index.config(state=tk.NORMAL)
                self.root.after(0, reenable)

        self.indexer = threading.Thread(target=work, daemon=True)
        self.indexer.start()

    def _sync_model_from_server(self, cfg, why):
        """v0.4.9: auto-set the model name from the resident server.

        The Model field is gone from the toolbar; this sync is now the
        only way the name changes. Every branch is named — no silent
        skip. Runs on the UI thread with a short bounded timeout.
        """
        names, err = list_models(cfg, timeout_s=10)
        if err is not None:
            self.log_line(f"model auto-set SKIPPED ({why}): {err}")
            return False
        cur = self.var_model.get().strip()
        if len(names) == 1:
            self.var_model.set(names[0])
            self.cfg["model"] = names[0]
            if cur != names[0]:
                self.log_line(f"model auto-set to '{names[0]}' ({why}); "
                              f"was '{cur or '(empty)'}'")
            return True
        if not names:
            self.log_line(f"model auto-set REFUSED ({why}): the server "
                          "lists no models")
            return False
        self.log_line(f"model auto-set REFUSED ({why}): the server lists "
                      f"several models {names}; keeping '{cur}'")
        return False

    def on_check(self):
        self._collect_cfg()
        cfg = dict(self.cfg)
        self._sync_model_from_server(cfg, "check server")
        cfg["model"] = self.var_model.get().strip()
        ok, msg = check_identity(cfg)
        self.log_line(msg)
        # v0.4.10: an unreachable endpoint is usually a port mismatch
        # (the server moved to another port); name that possibility
        # instead of leaving the user to guess
        if not ok and "cannot reach" in msg:
            self.log_line(
                "hint: if the server listens on another port, set "
                "Endpoint to match, e.g. http://127.0.0.1:8090/v1 "
                "(Start server syncs this field automatically).")

    def on_import(self):
        paths = filedialog.askopenfilenames(title="Import documents", filetypes=[
            ("Supported documents", "*.txt *.md *.json *.htm *.html *.csv "
                                    "*.py *.pdf"),
            ("All files", "*.*"),
        ])
        if not paths:
            return
        budget = self.cfg["doc_char_budget"]
        added, skipped, replaced = [], [], []
        for p in paths:
            text, err = read_document(p, budget)
            if err:
                skipped.append(f"{os.path.basename(p)}: {err}")
            else:
                name = os.path.basename(p)
                # Re-importing the same file replaces, not duplicates:
                # the old copy silently doubled the context block
                # (2026-12-05 review, cycle 2).
                if any(n == name for n, _ in self.docs):
                    self.docs = [(n, t) for n, t in self.docs if n != name]
                    replaced.append(name)
                self.docs.append((name, text))
                added.append(p)
        names = ", ".join(n for n, _ in self.docs) or "(none)"
        self.var_docs.set(f"docs: {names}")
        for s in skipped:
            self.log_line("IMPORT SKIPPED — " + s)
        if added:
            note = (f", {len(replaced)} replaced" if replaced else "")
            self.log_line(f"imported {len(added)} document(s){note}, "
                          f"total context block ≈ "
                          f"{sum(len(t) for _, t in self.docs)} chars")

    def on_clear_docs(self):
        self.docs = []
        self.var_docs.set("(no documents imported)")

    def _collect_cfg(self):
        def to_int(var, fallback):
            try:
                return int(str(var.get()))
            except ValueError:
                return fallback
        self.cfg["endpoint"] = self.var_endpoint.get().strip()
        self.cfg["model"] = self.var_model.get().strip()
        self.cfg["round_cap"] = to_int(self.var_rounds, 8)
        self.cfg["agent_mode"] = bool(self.var_agent.get())
        self.cfg["network_mode"] = self.var_network.get()
        self.cfg["fetch_allowlist"] = self.var_allowlist.get().strip()
        self.cfg["library_dir"] = self.var_library_dir.get().strip()
        self.cfg["server_model_path"] = self.var_server_model.get().strip()
        try:
            self.cfg["server_port"] = int(self.var_server_port.get())
        except ValueError:
            pass
        self.cfg["server_cpu_only"] = bool(self.var_server_cpu.get())
        self.cfg["self_test_timeout_s"] = to_int(self.var_timeout, 120)
        try:
            self.cfg["temperature"] = float(self.var_temp.get())
        except ValueError:
            pass
        if not save_config(self.cfg):
            # an unwritable home must be named, not silently ignored
            self.log_line("WARNING: could not save "
                          "~/.localcoder.json (unwritable?). "
                          "Settings apply to this session only.")

    def on_run(self):
        brief = self.brief_txt.get("1.0", "end").strip()
        if not brief:
            messagebox.showwarning(APP_NAME, "Write a brief first.")
            return
        if self.run and self.run.is_alive():
            return
        if getattr(self, "indexer", None) and self.indexer.is_alive():
            # The reverse of the v0.4.4 guard: a run started while an
            # index rebuild is in progress races the drop-and-recreate
            # of the FTS table, so search_library calls can fail
            # mid-run. Named loudly, not silently (2026-12-05 review).
            self.log_line("WARNING: a library index build is still in "
                          "progress; search_library may error until it "
                          "finishes. Waiting is safer.")
        self._collect_cfg()
        doc_material = "\n".join(t for _, t in self.docs)
        self.run = HarnessRun(dict(self.cfg), brief, doc_material,
                              self.ui_queue.put, self._on_done)
        self.btn_run.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.var_status.set("running")
        self.run.start()

    def on_stop(self):
        if self.run:
            self.run.stop()
            self.log_line("STOP requested — halts at the next check; an "
                          "in-flight generation is abandoned, a running "
                          "self-test ends at its watchdog bound.")

    def _on_done(self):
        def done():
            self.btn_run.config(state=tk.NORMAL)
            self.btn_stop.config(state=tk.DISABLED)
            self.var_status.set("idle")
        self.root.after(0, done)

    # -- thread-safe UI updates -------------------------------------------
    def log_line(self, line):
        self.log_txt.config(state=tk.NORMAL)
        self.log_txt.insert("end", line + "\n")
        self.log_txt.see("end")
        self.log_txt.config(state=tk.DISABLED)

    def _drain_queue(self):
        try:
            while True:
                line = self.ui_queue.get_nowait()
                self.log_line(line)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("aqua" if sys.platform == "darwin" else "clam")
    except tk.TclError:
        pass
    HarnessUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
