# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Library retrieval: a local FTS5 index over a corpus of coding books,
technical specifications, and source examples.

Doctrine: retrieval is a shelf, not context. The model consults it
through the audited search_library tool; every passage it sees carries
provenance (book, path, chunk). Indexing is local-only; no network, no
embeddings, no third-party packages (pypdf optional for PDFs, EPUBs
read natively as zip+xhtml).
"""
import os
import re
import sqlite3
import zipfile

from .docs import _strip_html

CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200
SUPPORTED = (".txt", ".md", ".py", ".csv", ".json", ".htm", ".html",
             ".pdf", ".epub")


def _extract_pdf(path):
    try:
        from pypdf import PdfReader  # optional dependency
    except ImportError:
        return None, ("PDF indexing needs the pypdf package: "
                      "pip install pypdf (or convert to txt)")
    try:
        reader = PdfReader(path)
        pages = [(p.extract_text() or "") for p in reader.pages]
        return "\n\n".join(pages), None
    except Exception as exc:
        return None, f"cannot parse {path}: {exc}"


def _extract_epub(path):
    """EPUB is a zip of xhtml files; read them natively."""
    try:
        parts = []
        with zipfile.ZipFile(path) as zf:
            for name in sorted(n for n in zf.namelist()
                               if n.lower().endswith((".xhtml", ".html",
                                                      ".htm"))):
                raw = zf.read(name).decode("utf-8", errors="replace")
                parts.append(_strip_html(raw))
        return "\n\n".join(parts), None
    except Exception as exc:
        return None, f"cannot parse {path}: {exc}"


def _sanitize(text):
    """Drop unpaired surrogate codepoints. pypdf can extract lone
    UTF-16 surrogates from math-heavy PDFs (CID-font glyph fragments);
    a str can hold them in memory, but the sqlite utf-8 boundary
    raises UnicodeEncodeError('surrogates not allowed') and one bad
    book would otherwise kill the whole build. Replaced with U+FFFD,
    never a crash."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="replace").decode("utf-8")


def extract_text(path):
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf":
            text, err = _extract_pdf(path)
        elif ext == ".epub":
            text, err = _extract_epub(path)
        elif ext in (".htm", ".html"):
            with open(path, "r", encoding="utf-8",
                      errors="replace") as f:
                text, err = _strip_html(f.read()), None
        else:
            with open(path, "r", encoding="utf-8",
                      errors="replace") as f:
                text, err = f.read(), None
        if err is None and text is not None:
            text = _sanitize(text)
        return text, err
    except OSError as exc:
        return None, f"cannot read {path}: {exc}"


def chunk_text(text):
    """Overlapping character chunks with provenance offsets."""
    step = max(1, CHUNK_CHARS - CHUNK_OVERLAP)
    chunks = []
    start = 0
    while start < len(text):
        piece = text[start:start + CHUNK_CHARS].strip()
        if piece:
            chunks.append((start, piece))
        if start + CHUNK_CHARS >= len(text):
            break
        start += step
    return chunks


def index_ok(db_path):
    """True if a usable FTS5 index exists at db_path. Verifies the
    schema, not just table existence: any sqlite file with a plain
    `chunks` table used to pass this check, and then every
    search_library call errored (2026-12-03 review, cycle 2)."""
    if not db_path or not os.path.exists(db_path):
        return False
    try:
        db = sqlite3.connect(db_path)
        db.execute("SELECT book, path, idx, offset, text FROM chunks "
                   "WHERE chunks MATCH 'x' LIMIT 0").fetchone()
        db.close()
        return True
    except sqlite3.Error:
        return False


def build_index(corpus_dir, db_path, log_fn=None):
    """(Re)build the FTS5 index over corpus_dir. Returns
    (books_indexed, chunks_indexed, skipped) — every skip is reported."""
    def log(msg):
        if log_fn:
            log_fn(msg)

    if not os.path.isdir(corpus_dir):
        return 0, 0, [f"not a directory: {corpus_dir}"]
    try:
        db = sqlite3.connect(db_path)
    except sqlite3.Error as exc:
        # a bad db path (a directory, an unwritable location) must be a
        # reported skip, never a raised exception through the headless
        # API (2026-12-03 review, cycle 2)
        return 0, 0, [f"cannot open index db {db_path}: {exc}"]
    # WAL: the build holds one write transaction until the final commit;
    # in rollback-journal mode that blocks concurrent search_library
    # reads for the whole build ("database is locked"). WAL lets the
    # agent search the previous index while a rebuild runs
    # (2026-12-05 review, cycle 4).
    try:
        db.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass  # a db that cannot switch mode still builds as before
    # Build into chunks_new and swap atomically: the old drop-then-
    # create left a window with no `chunks` table at all, so
    # concurrent searches errored "no such table" mid-rebuild
    # (2026-12-06 review, cycle 6). Readers see old OR new, never
    # neither. Auto-commit mode so the swap is one explicit
    # transaction.
    db.isolation_level = None
    db.execute("DROP TABLE IF EXISTS chunks_new")
    db.execute("DROP TABLE IF EXISTS chunks_old")
    db.execute("CREATE VIRTUAL TABLE chunks_new USING fts5("
               "book, path, idx, offset, text)")
    db.execute("BEGIN")
    books, chunks, skipped = 0, 0, []
    for dirpath, dirnames, filenames in os.walk(corpus_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in sorted(filenames):
            if os.path.splitext(fn)[1].lower() not in SUPPORTED:
                continue
            full = os.path.join(dirpath, fn)
            log(f"indexing {os.path.relpath(full, corpus_dir)}")
            try:
                text, err = extract_text(full)
                if err:
                    skipped.append(f"{fn}: {err}")
                    log(f"  SKIPPED — {err}")
                    continue
                if not text.strip():
                    skipped.append(f"{fn}: no extractable text")
                    log("  SKIPPED — no extractable text")
                    continue
                pieces = chunk_text(text)
                for i, (off, piece) in enumerate(pieces):
                    db.execute("INSERT INTO chunks_new(book, path, idx,"
                               " offset, text) VALUES (?, ?, ?, ?, ?)",
                               (fn, full, i, off, piece))
                books += 1
                chunks += len(pieces)
                log(f"  indexed ({len(pieces)} chunks)")
            except Exception as exc:  # one bad book is a named skip,
                # never an INDEX FAILED that kills the whole build
                db.execute("DELETE FROM chunks_new WHERE path = ?",
                           (full,))
                msg = _sanitize(f"{type(exc).__name__}: {exc}")
                skipped.append(f"{fn}: indexing error: {msg}")
                log(f"  SKIPPED — indexing error: {msg}")
    # atomic swap: other connections see the old table right up to
    # the commit, then the new one
    had_old = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'chunks'").fetchone()
    if had_old:
        db.execute("ALTER TABLE chunks RENAME TO chunks_old")
    db.execute("ALTER TABLE chunks_new RENAME TO chunks")
    db.execute("COMMIT")
    db.execute("DROP TABLE IF EXISTS chunks_old")
    db.close()
    return books, chunks, skipped


def _fts_query(query):
    """Quote each whitespace-separated token as an FTS5 phrase so
    natural punctuation (commas, apostrophes, slashes, @, ?) can never
    form FTS5 syntax. A query is a bag of keywords, never query syntax
    (the 2026-12-03 review: the old blacklist sanitizer let commas and
    apostrophes through; 'what's a quicksort?' died with a raw fts5
    syntax error instead of results)."""
    toks = [t.replace('"', '""') for t in query.split() if t]
    if not toks:
        return ""
    return " ".join('"' + t + '"' for t in toks)

def search_library(db_path, query, k=4):
    """FTS5 keyword search with bm25 ranking. Returns formatted passages
    with provenance, or a no-hit message the model can act on."""
    if not index_ok(db_path):
        return ("ERROR: no library index — ask the operator to build one "
                "(Library field + Build index button).")
    q = _fts_query(query)
    if not q:
        return "ERROR: empty search query."
    # v0.4.22: the model may pass k as a string or other junk; the
    # named error must say so, not "invalid literal for int()".
    try:
        k = max(1, int(k))
    except (TypeError, ValueError):
        return (f"ERROR: k must be a whole number, got {k!r}. "
                "Call search_library again with k as an integer.")
    db = sqlite3.connect(db_path)
    try:
        rows = db.execute(
            "SELECT book, path, idx, offset,"
            " snippet(chunks, 4, '>>>', '<<<', ' … ', 14), bm25(chunks)"
            " FROM chunks WHERE chunks MATCH ?"
            " ORDER BY bm25(chunks) LIMIT ?",
            (q, max(1, min(int(k), 12)))).fetchall()
    except sqlite3.OperationalError as exc:
        db.close()
        return f"ERROR: search failed: {exc}"
    db.close()
    if not rows:
        return (f"No library passages matched {q!r}. Try different "
                "keywords or fewer of them.")
    parts = [f"{len(rows)} passage(s) matched {q!r} "
             "(ordered by bm25 relevance; lower is stronger):"]
    for book, path, idx, off, snip, score in rows:
        # v0.4.23 (AnythingLLM pattern): show the relevance score per
        # passage so the model can weigh weak hits instead of treating
        # every result as equally authoritative.
        parts.append(f"--- {book} (chunk {idx}, char {off},"
                     f" {os.path.basename(path)},"
                     f" bm25={score:.2f}) ---\n{snip}")
    return "\n\n".join(parts)
