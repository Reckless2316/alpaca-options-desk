"""Plugin system for the desk.

A plugin is a directory with a ``plugin.yaml`` and an ``__init__.py`` exposing
``register(ctx)``. Discovery order (later wins on name collision):

    <project>/plugins/<name>/          shipped and project-local
    ~/.alpaca-desk/plugins/<name>/     user-installed

Extension points, in rough order of usefulness:

    ctx.register_strategy(Strategy)     add to the multi-leg catalog
    ctx.register_risk_rule(fn)          veto an order before it is sent
    ctx.register_scanner(name, fn)      register scanner metadata (trusted Python)
    ctx.register_hook(event, fn)        observe previews, orders, fills
    ctx.register_panel(spec)            declare a UI panel
    ctx.register_config(schema)         declare editable settings

Risk rules are the point of the whole system: a rule is a plain function that
receives the built order and returns a veto string, and a veto is enforced at
the same chokepoint as the gates. A rule that raises is treated as a veto, not
as an error to swallow -- a broken risk rule must not open the door.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import sys
import tempfile
import threading
import traceback
from functools import wraps
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger("atrade.plugins")

_lock = threading.RLock()
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEARCH_PATHS = [PROJECT_ROOT / "plugins"]

HOOKS = ("on_preview", "on_order_built", "on_order_submitted", "on_order_rejected",
         "on_gate_change", "on_startup")


def _state_path() -> Path:
    from .gates import STATE_DIR
    return STATE_DIR / "plugins.json"


def load_state() -> dict:
    """Bad preferences restore manifest defaults. Data-only screens default off."""
    try:
        p = _state_path()
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("config", {})
                for key in ("enabled", "disabled"):
                    names = d.setdefault(key, [])
                    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                        raise ValueError("invalid plugin overrides")
                if not isinstance(d["config"], dict) or not all(
                        isinstance(v, dict) for v in d["config"].values()):
                    raise ValueError("invalid plugin config")
                return d
    except Exception as e:
        log.warning("plugin state unreadable (%s); using defaults", e)
    return {"disabled": [], "config": {}}


def save_state(state: dict) -> None:
    p = _state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile("w", dir=p.parent, delete=False, encoding="utf-8")
    tmp = Path(f.name)
    try:
        with f:
            json.dump(state, f, indent=2)
        tmp.replace(p)
    finally:
        tmp.unlink(missing_ok=True)


def _serialized(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        with _lock:
            return fn(*args, **kwargs)
    return call


@_serialized
def set_enabled(name: str, enabled: bool) -> dict:
    st = load_state()
    off = set(st.get("disabled", []))
    on = set(st.get("enabled", []))
    if enabled:
        off.discard(name)
        on.add(name)
    else:
        on.discard(name)
        off.add(name)
    st["enabled"] = sorted(on)
    st["disabled"] = sorted(off)
    save_state(st)
    return st


@_serialized
def set_config(name: str, values: dict) -> dict:
    st = load_state()
    st.setdefault("config", {}).setdefault(name, {}).update(values or {})
    save_state(st)
    return st


@_serialized
def reset_config(name: str) -> dict:
    st = load_state()
    st.get("config", {}).pop(name, None)
    save_state(st)
    return st


@dataclass
class PluginInfo:
    name: str
    version: str = "0.0.0"
    description: str = ""
    author: str = ""
    path: str = ""
    enabled: bool = True
    data_only: bool = False
    error: str | None = None
    provides: dict = field(default_factory=dict)
    config_schema: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)


@dataclass
class Veto:
    rule: str
    message: str


class PluginContext:
    """Handed to each plugin's ``register()``."""

    def __init__(self, registry: "Registry", name: str):
        self._r = registry
        self._name = name

    @property
    def plugin_name(self) -> str:
        return self._name

    @property
    def project_root(self) -> Path:
        return PROJECT_ROOT

    def register_strategy(self, strategy) -> None:
        from . import strategies as S
        if not hasattr(strategy, "id"):
            raise TypeError("register_strategy expects a Strategy instance")
        S.BY_ID[strategy.id] = strategy
        if strategy.id not in {s.id for s in S.STRATEGIES}:
            S.STRATEGIES = S.STRATEGIES + (strategy,)
        self._r.provided(self._name, "strategies", strategy.id)

    def register_risk_rule(self, fn: Callable, *, name: str | None = None) -> None:
        rule = name or getattr(fn, "__name__", "rule")
        self._r.risk_rules.append((f"{self._name}:{rule}", fn))
        self._r.provided(self._name, "risk_rules", rule)

    def register_scanner(self, name: str, fn: Callable, *, description: str = "") -> None:
        if name in self._r.scanners:
            raise ValueError("Duplicate scanner name")
        self._r.scanners[name] = {"fn": fn, "plugin": self._name, "description": description}
        self._r.provided(self._name, "scanners", name)

    def register_hook(self, event: str, fn: Callable) -> None:
        if event not in HOOKS:
            raise ValueError(f"Unknown hook '{event}'. Known: {', '.join(HOOKS)}")
        self._r.hooks.setdefault(event, []).append((self._name, fn))
        self._r.provided(self._name, "hooks", event)

    def register_panel(self, spec: dict) -> None:
        spec = {**spec, "plugin": self._name}
        self._r.panels.append(spec)
        self._r.provided(self._name, "panels", spec.get("id", "panel"))

    def register_config(self, schema: dict) -> None:
        """Declare editable settings.

        Each entry: {"type", "default", "label", "help", optional "min"/"max"
        /"choices"/"unit"}. The desk resolves saved overrides over the
        defaults and hands the plugin a plain dict via ``ctx.config()``.
        """
        # The entire schema (including defaults) and overrides are public to the UI.
        for key, field_spec in schema.items():
            flat = key.lower().replace("_", "").replace("-", "")
            if (field_spec.get("secret") or field_spec.get("type") in ("password", "secret")
                    or flat in ("key", "auth") or any(word in flat for word in
                    ("apikey", "token", "secret", "password", "credential", "privatekey"))):
                raise ValueError("Keep credentials outside plugin settings")
        info = self._r.plugins.get(self._name)
        if info is not None:
            info.config_schema = schema
            info.config = self._r.resolved_config(self._name, schema)
        self._r.provided(self._name, "config", f"{len(schema)} setting(s)")

    def config(self) -> dict:
        """Current settings, re-read each call so edits apply without a reload."""
        info = self._r.plugins.get(self._name)
        schema = info.config_schema if info else {}
        return self._r.resolved_config(self._name, schema)

    def log(self, msg: str) -> None:
        log.info("[%s] %s", self._name, msg)


class Registry:
    def __init__(self):
        self.plugins: dict[str, PluginInfo] = {}
        self.risk_rules: list[tuple[str, Callable]] = []
        self.scanners: dict[str, dict] = {}
        self.hooks: dict[str, list[tuple[str, Callable]]] = {}
        self.panels: list[dict] = []
        self.loaded = False

    def resolved_config(self, name: str, schema: dict) -> dict:
        """Saved overrides layered over the schema defaults, type-coerced.

        A bad saved value falls back to the default rather than raising: a
        typo in a preferences file must not take the risk rules offline.
        """
        saved = load_state().get("config", {}).get(name, {})
        out = {}
        for key, spec in (schema or {}).items():
            val = saved.get(key, spec.get("default"))
            want = spec.get("type")
            try:
                if want == "int" and val is not None:
                    val = int(val)
                elif want == "float" and val is not None:
                    val = float(val)
                elif want == "bool":
                    val = bool(val) if not isinstance(val, str) \
                        else val.strip().lower() in ("1", "true", "yes", "on")
                elif want == "list" and isinstance(val, str):
                    val = [x.strip().upper() for x in val.replace(",", " ").split() if x.strip()]
            except (TypeError, ValueError):
                val = spec.get("default")
            out[key] = val
        return out

    def provided(self, plugin: str, kind: str, item: str) -> None:
        info = self.plugins.get(plugin)
        if info:
            info.provides.setdefault(kind, []).append(item)

    # ------------------------------------------------------------ loading --
    def discover(self) -> list[Path]:
        from .gates import STATE_DIR
        found: dict[str, Path] = {}
        for base in SEARCH_PATHS + [STATE_DIR / "plugins"]:
            if not base.is_dir():
                continue
            for d in sorted(base.iterdir()):
                if d.is_dir() and not d.name.startswith((".", "_")) and (d / "__init__.py").exists():
                    found[d.name] = d          # later path wins
        return list(found.values())

    def load(self, *, reload: bool = False) -> "Registry":
        with _lock:
            if self.loaded and not reload:
                return self
            # Build separately. A reload must never expose an empty risk registry.
            fresh = Registry()
            for path in fresh.discover():
                fresh._load_one(path)
            fresh._load_screens()
            fresh.loaded = True
            self.__dict__ = fresh.__dict__
            self.fire("on_startup")
            return self

    def _load_screens(self):
        """Only known manifest paths and built-in readers. Never import user code here."""
        from .attention import SCREENS
        from .gates import STATE_DIR

        state = load_state()
        for name, fn in SCREENS.items():
            path = STATE_DIR / "scanners" / name
            meta = path / "plugin.yaml"
            if not meta.is_file() or name in self.plugins or name in self.scanners:
                continue
            info = PluginInfo(name=name, path=str(path), enabled=False, data_only=True)
            self.plugins[name] = info
            try:
                if meta.is_symlink() or meta.stat().st_size > 4096:
                    raise ValueError
                info.version, info.description, info.author, _ = _tiny_yaml(meta)
                key = "screen:" + name
                info.enabled = key in state.get("enabled", []) and key not in state["disabled"]
                if info.enabled:
                    ctx = PluginContext(self, name)
                    ctx.register_scanner(name, fn, description=info.description)
                    ctx.register_panel({"id": name, "scanner": name, "type": "attention-v1"})
            except (ValueError, OSError):
                info.enabled = False
                info.error = "Invalid scanner manifest or preferences"

    @_serialized
    def toggle(self, name, enabled):
        info = self.plugins.get(name)
        if info is None:
            raise KeyError(name)
        if not info.data_only:
            set_enabled(name, enabled)
            return self.load(reload=True)
        # Scanner toggles never re-import Python plugins or rerun startup hooks.
        set_enabled("screen:" + name, enabled)
        fresh = Registry()
        fresh.plugins = {k: v for k, v in self.plugins.items() if not v.data_only}
        fresh.scanners = {k: v for k, v in self.scanners.items() if v["plugin"] in fresh.plugins}
        fresh.panels = [p for p in self.panels if p["plugin"] in fresh.plugins]
        fresh._load_screens()
        self.__dict__ = dict(vars(self), plugins=fresh.plugins, scanners=fresh.scanners,
                             panels=fresh.panels)
        return self

    @_serialized
    def web_scanner(self, name):
        from .attention import SCREENS

        entry = self.scanners.get(name)
        info = self.plugins.get(name)
        if (entry and info and info.data_only and info.enabled and not info.error
                and entry["plugin"] == name and entry["fn"] is SCREENS.get(name)):
            return entry["fn"]
        return None

    def _load_one(self, path: Path) -> None:
        name = path.name
        info = PluginInfo(name=name, path=str(path))
        meta = path / "plugin.yaml"
        if meta.exists():
            try:
                info.version, info.description, info.author, enabled = _tiny_yaml(meta)
                info.enabled = enabled
            except Exception as e:
                info.error = f"bad plugin.yaml: {e}"
                info.enabled = False
                self.plugins[name] = info
                return
        # A manifest can ship disabled; the user's own toggle wins over it.
        state = load_state()
        if name in state.get("enabled", []):
            info.enabled = True
        if name in state.get("disabled", []):
            info.enabled = False
        self.plugins[name] = info
        if not info.enabled:
            return
        try:
            mod_name = f"atrade_plugin_{name.replace('-', '_')}"
            spec = importlib.util.spec_from_file_location(mod_name, path / "__init__.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            register = getattr(mod, "register", None)
            if register is None:
                info.error = "no register() function"
                return
            register(PluginContext(self, name))
        except Exception as e:
            info.error = f"{type(e).__name__}: {e}"
            log.warning("plugin %s failed to load: %s", name, traceback.format_exc(limit=3))

    # ------------------------------------------------------------ runtime --
    def fire(self, event: str, **payload) -> None:
        """Hooks are observers. One that raises is logged and skipped -- it can
        never break the trading path."""
        for pname, fn in self.hooks.get(event, []):
            try:
                fn(**payload)
            except Exception as e:
                log.warning("plugin %s hook %s failed: %s", pname, event, e)

    def check_risk(self, **payload) -> list[Veto]:
        """Run every risk rule. A rule that raises counts as a veto."""
        vetoes: list[Veto] = []
        for rid, fn in self.risk_rules:
            try:
                res = fn(**payload)
            except TypeError as e:
                # Signature mismatch is the plugin author's bug, not a reason to
                # let the order through.
                vetoes.append(Veto(rid, f"risk rule signature error: {e}"))
                continue
            except Exception as e:
                vetoes.append(Veto(rid, f"risk rule raised {type(e).__name__}: {e}"))
                continue
            if res:
                vetoes.append(Veto(rid, str(res)))
        return vetoes

    def info(self) -> list[dict]:
        return [
            {"name": p.name, "version": p.version, "description": p.description,
             "author": p.author, "enabled": p.enabled, "error": p.error,
             "data_only": p.data_only,
             "path": p.path, "provides": p.provides,
             "config_schema": p.config_schema,
             "config": self.resolved_config(p.name, p.config_schema)}
            for p in sorted(self.plugins.values(), key=lambda x: x.name)
        ]


def _tiny_yaml(path: Path) -> tuple[str, str, str, bool]:
    """Read the handful of scalars we need without adding a YAML dependency."""
    ver, desc, author, enabled = "0.0.0", "", "", True
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, _, v = line.partition(":")
        v = v.strip().strip('"').strip("'")
        k = k.strip()
        if k == "version":
            ver = v
        elif k == "description":
            desc = v
        elif k == "author":
            author = v
        elif k == "enabled":
            enabled = v.lower() not in ("false", "no", "0")
    return ver, desc, author, enabled


REGISTRY = Registry()


def registry() -> Registry:
    return REGISTRY.load()
