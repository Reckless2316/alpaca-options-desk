#!/usr/bin/env python3
"""Generate the scrubbed public mirror of this project.

The private repo is the source of truth. This produces a public copy with
secrets, personal identifiers and machine-specific details removed, so the two
can be kept in step by re-running it.

Two rules make this trustworthy rather than hopeful:

1. **Denylist by path first.** Anything matching EXCLUDE never reaches the
   output directory at all, so a scrub-rule bug cannot leak a file that was
   never supposed to ship.

2. **The scanner is verified with a positive control.** A recursive grep in
   this environment silently skips ``.env``, so "no secrets found" from a
   naive scan means nothing. ``verify()`` plants a known token, confirms the
   scanner catches it, and only then trusts a clean result.

Usage:
    python scripts/make_public.py [--out DIR] [--check]
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT.parent / (ROOT.name + "-public")

# Never copied, whatever else happens.
EXCLUDE_DIRS = {"attention", ".git", ".venv", "venv", "__pycache__", ".pytest_cache",
                ".ruff_cache", ".idea", ".vscode", "node_modules",
                # personal, machine-specific notes — excluded by path so no
                # scrub-rule bug can ever leak them
                "private"}
EXCLUDE_FILES = {"plugins.json", ".env", ".env.local", ".env.production", "gates.json",
                 "killswitch.json", "auth.json", ".netrc"}
EXCLUDE_GLOBS = ("*.key", "*.pem", "*.p12", "*.pfx", "*.sqlite", "*.db",
                 "*.log", "*.pyc", ".env.*")
KEEP_ANYWAY = {".env.example"}          # the template is the point

# Files copied verbatim. This script's own body is a list of patterns, so
# running the substitutions over it rewrites the rules themselves. It is still
# scanned like everything else — exempt from editing, not from checking.
NO_SCRUB = {"scripts/make_public.py"}

# Ordered substitutions applied to every text file that ships.
# Replacement text must never itself match a FORBIDDEN pattern, or the scanner
# flags its own output — hence the underscore, which breaks [A-Z0-9]+.
SUBSTITUTIONS: list[tuple[str, str]] = [
    # absolute home paths -> a neutral placeholder
    (re.escape(str(Path.home())), "/home/user"),
    (re.escape(Path.home().name), "user"),
    # tailnet / private addressing
    (r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b", "100.x.x.x"),
    (r"\bfd7a:115c:a1e0:[0-9a-f:]+\b", "fd7a:115c:a1e0::x"),
    # email addresses
    (r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b", "you@example.com"),
    # Alpaca account identifiers
    (r"\bPA(?=[A-Z0-9]*\d)[A-Z0-9]{8,}\b", "PA_REDACTED"),
    (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
     "00000000-0000-0000-0000-000000000000"),
    # live credentials, should they ever appear in a committed file
    (r"\b(?:PK|AK)(?=[A-Z0-9]*\d)[A-Z0-9]{16,}\b", "PK_REDACTED"),
    # a concrete ntfy topic (the generator template stays untouched)
    (r"alpaca-kill-[0-9a-f]{16,}", "alpaca-kill-<your-random-topic>"),
]

TEXT_SUFFIXES = {".py", ".js", ".css", ".html", ".md", ".json", ".yaml", ".yml",
                 ".txt", ".sh", ".toml", ".cfg", ".ini", ".example", ""}

# Patterns that must NOT survive into the public tree.
FORBIDDEN = [
    ("alpaca api key", re.compile(r"\b(?:PK|AK)(?=[A-Z0-9]*\d)[A-Z0-9]{16,}\b")),
    ("alpaca secret", re.compile(r"\bALPACA_SECRET_KEY\s*=\s*\S{20,}")),
    ("account number", re.compile(r"\bPA(?=[A-Z0-9]*\d)[A-Z0-9]{8,}\b")),
    ("home path", re.compile(re.escape(str(Path.home())))),
    ("tailnet ipv4", re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")),
    ("real email", re.compile(r"\b[\w.+-]+@(?!example\.com)[\w-]+\.[\w.-]+\b")),
    ("bearer token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]


def excluded(path: Path, rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return True
    if path.name in KEEP_ANYWAY:
        return False
    if path.name in EXCLUDE_FILES:
        return True
    return any(path.match(g) for g in EXCLUDE_GLOBS)


def iter_files(base: Path):
    """Explicit walk. Never rely on `grep -r` to enumerate — it skips files."""
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            yield p, p.relative_to(base)


def is_text(p: Path) -> bool:
    if p.suffix.lower() in TEXT_SUFFIXES:
        return True
    try:
        chunk = p.open("rb").read(2048)
        return b"\0" not in chunk
    except OSError:
        return False


def scrub(text: str) -> tuple[str, int]:
    n = 0
    for pattern, repl in SUBSTITUTIONS:
        text, k = re.subn(pattern, repl, text)
        n += k
    return text, n


def scan(base: Path) -> list[str]:
    """Return every forbidden hit under base, enumerating files explicitly."""
    hits = []
    for p, rel in iter_files(base):
        if not is_text(p):
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            hits.append(f"{rel}: UNREADABLE ({e}) — cannot clear this file")
            continue
        for label, rx in FORBIDDEN:
            for m in rx.finditer(content):
                line = content[:m.start()].count("\n") + 1
                hits.append(f"{rel}:{line}: {label}: {m.group(0)[:40]}")
    return hits


def verify(base: Path) -> bool:
    """Positive control: plant a fake secret and confirm scan() finds it.

    A clean scan is only meaningful if the scanner can see the files at all.
    """
    probe = base / "__scanner_probe__.txt"
    try:
        probe.write_text("ALPACA_SECRET_KEY=" + "Z" * 40 + "\n", encoding="utf-8")
        found = any("__scanner_probe__" in h for h in scan(base))
    finally:
        probe.unlink(missing_ok=True)
    return found


def build(out: Path) -> tuple[int, int]:
    if out.exists():
        for child in out.iterdir():
            if child.name == ".git":
                continue
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    out.mkdir(parents=True, exist_ok=True)

    files = edits = 0
    for src, rel in iter_files(ROOT):
        if excluded(src, rel):
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if is_text(src) and rel.as_posix() not in NO_SCRUB:
            try:
                text = src.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                shutil.copy2(src, dst)
                files += 1
                continue
            text, n = scrub(text)
            dst.write_text(text, encoding="utf-8")
            edits += n
        else:
            shutil.copy2(src, dst)
        files += 1
    return files, edits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--check", action="store_true",
                    help="only scan an existing output dir, build nothing")
    args = ap.parse_args()
    out = Path(args.out).resolve()

    if not args.check:
        files, edits = build(out)
        print(f"  copied {files} files, applied {edits} redactions -> {out}")

    if not verify(out):
        print("  FAIL: the scanner could not detect a planted secret — "
              "its clean result cannot be trusted.", file=sys.stderr)
        return 3

    hits = scan(out)
    if hits:
        print(f"\n  BLOCKED — {len(hits)} forbidden item(s) in the public tree:",
              file=sys.stderr)
        for hidden in hits[:40]:
            print("    " + hidden, file=sys.stderr)
        return 2

    print("  scanner verified with a planted control, and the tree is clean.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
