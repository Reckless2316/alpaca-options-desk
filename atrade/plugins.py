"""Plugin system for the desk.

A plugin is a directory with a ``plugin.yaml`` and an ``__init__.py`` exposing
``register(ctx)``. Discovery order (later wins on name collision):

    <project>/plugins/<name>/          shipped and project-local
    ~/.alpaca-desk/plugins/<name>/     user-installed

Extension points, in rough order of usefulness:

    ctx.register_strategy(Strategy)     add to the multi-leg catalog
    ctx.register_risk_rule(fn)          veto an order before it is sent
    ctx.register_scanner(name, fn)      a chain screen the UI/agent can run
    ctx.register_hook(event, fn)        observe previews, orders, fills
    ctx.register_panel(spec)            declare a UI panel

Risk rules are the point of the whole system: a rule is a plain function that
receives the built order and returns a veto string, and a veto is enforced at
the same chokepoint as the gates. A rule that raises is treated as a veto, not
as an error to swallow -- a broken risk rule must not open the door.
"""
from __future__ import annotations

import importlib.util
import logging
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger("atrade.plugins")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEARCH_PATHS = [PROJECT_ROOT / "plugins"]

HOOKS = ("on_preview", "on_order_built", "on_order_submitted", "on_order_rejected",
         "on_gate_change", "on_startup")


@dataclass
class PluginInfo:
    name: str
    version: str = "0.0.0"
    description: str = ""
    author: str = ""
    path: str = ""
    enabled: bool = True
    error: str | None = None
    provides: dict = field(default_factory=dict)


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
        if self.loaded and not reload:
            return self
        if reload:
            self.__init__()
        for path in self.discover():
            self._load_one(path)
        self.loaded = True
        self.fire("on_startup")
        return self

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
             "path": p.path, "provides": p.provides}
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
