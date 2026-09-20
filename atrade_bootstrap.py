"""Re-exec into the project virtualenv.

The dependencies live in ``.venv``, so ``python3 serve.py`` from a shell that
has not activated it dies on ``ModuleNotFoundError: No module named 'uvicorn'``.
That error names the wrong problem -- the module is installed, just not for the
interpreter that was used -- so rather than documenting the right incantation,
the entry points hand themselves over to the right interpreter.

Imported and called before any third-party import, because the whole point is
that those imports are not yet satisfiable.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_GUARD = "ALPACA_DESK_REEXEC"


def venv_python(root: Path) -> Path | None:
    for rel in ("bin/python", "Scripts/python.exe"):
        p = root / ".venv" / rel
        if p.exists():
            return p
    return None


def ensure_venv(entry: str, *, needs: str = "uvicorn") -> None:
    """Hand execution to .venv's interpreter when the deps are missing here."""
    entry_path = Path(entry).resolve()
    root = entry_path.parent

    try:                                   # already good: nothing to do
        __import__(needs)
        return
    except ImportError:
        pass

    if os.environ.get(_GUARD):             # we already tried; don't loop
        _die_missing(root, needs)

    py = venv_python(root)
    if py is None:
        _die_no_venv(root)

    # A venv's bin/python is usually a SYMLINK to the base interpreter, so
    # comparing resolved executable paths reports "already in the venv" for
    # every interpreter on the system. sys.prefix is what actually identifies
    # the active environment.
    if Path(sys.prefix).resolve() == (root / ".venv").resolve():
        _die_missing(root, needs)          # venv exists but is incomplete

    os.environ[_GUARD] = "1"
    os.execv(str(py), [str(py), str(entry_path), *sys.argv[1:]])


def _die_no_venv(root: Path) -> None:
    print(
        f"\n  No virtualenv found at {root / '.venv'}.\n\n"
        f"  Create it once:\n"
        f"    python3 -m venv {root / '.venv'}\n"
        f"    {root / '.venv' / 'bin' / 'pip'} install -r {root / 'requirements.txt'}\n",
        file=sys.stderr,
    )
    raise SystemExit(2)


def _die_missing(root: Path, needs: str) -> None:
    pip = root / ".venv" / "bin" / "pip"
    print(
        f"\n  '{needs}' is not installed in {root / '.venv'}.\n\n"
        f"  Install the dependencies:\n"
        f"    {pip} install -r {root / 'requirements.txt'}\n",
        file=sys.stderr,
    )
    raise SystemExit(2)
