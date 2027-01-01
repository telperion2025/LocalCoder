# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Document import for the prompt (txt/md/json/htm/csv/py/pdf)."""
import json
import os
import re
from html.parser import HTMLParser

class _HTMLText(HTMLParser):
    """Minimal tag-stripping HTML to text converter."""

    _SKIP = {"script", "style", "noscript", "head", "svg"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skip_depth = 0
        self._block_pending = False

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        if tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "table"):
            self._block_pending = True

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag in ("p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth > 0:
            return
        if self._block_pending:
            self.parts.append("\n")
            self._block_pending = False
        self.parts.append(data)


def _strip_html(raw):
    parser = _HTMLText()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        pass
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def read_document(path, char_budget):
    """Return (text, error). Text is truncated to char_budget chars."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".htm", ".html"):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = _strip_html(f.read())
        elif ext == ".json":
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            text = json.dumps(data, indent=2, ensure_ascii=False)
        elif ext == ".pdf":
            try:
                from pypdf import PdfReader  # optional dependency
            except ImportError:
                return None, ("PDF import needs the pypdf package: "
                              "pip install pypdf (or convert to txt/htm)")
            try:
                reader = PdfReader(path)
                pages = [(p.extract_text() or "")
                         for p in reader.pages]
                text = "\n\n".join(pages)
            except Exception as exc:
                # v0.4.24: a corrupt/encrypted PDF raises pypdf's own
                # error types (not OSError/ValueError); uncaught it
                # escaped into the tkinter callback and died silently
                # to stderr. Name it instead.
                return None, f"cannot parse PDF {path}: {exc}"
        else:  # txt, md, csv, py, and anything text-like
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
    except OSError as exc:
        return None, f"cannot read {path}: {exc}"
    except ValueError as exc:
        return None, f"cannot parse {path}: {exc}"

    char_budget = max(0, int(char_budget))  # negative budgets once kept
    # everything except the last N chars (2026-12-03 review, fix 6)
    truncated = False
    if len(text) > char_budget:
        text = text[:char_budget]
        truncated = True
    label = os.path.basename(path) + (" (truncated to budget)" if truncated else "")
    return f"=== DOCUMENT: {label} ===\n{text}\n=== END DOCUMENT ===\n", None

