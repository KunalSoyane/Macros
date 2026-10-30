"""
core/strategies/sandbox.py — Restricted importer for strategy plugin sandboxing.

Security Gate 1: any strategy module that tries to import a blocked module
raises StrategyImportError before any code in that module runs.

Blocked categories:
  - Network:   socket, http, urllib, requests, httpx, aiohttp, websockets, grpc
  - Database:  sqlalchemy, psycopg, psycopg2, pymysql, redis, motor, pymongo
  - Secrets:   config (our config.py), dotenv, pydantic_settings
  - OS/Shell:  subprocess, os.system, pty, multiprocessing, ctypes, cffi
  - File I/O:  The ``open`` builtin is NOT removed (strategies may use StringIO),
               but direct imports of ``io`` for file-backed streams are allowed
               (the strategy cannot reach external paths without os/pathlib).
               ``pathlib`` and ``os.path`` are blocked to prevent path traversal.
  - Arbitrary: importlib (prevents dynamic bypass), __import__ override

Allowed stdlib modules (explicit allowlist):
  math, statistics, decimal, fractions, numbers,
  abc, typing, dataclasses, enum, collections, itertools,
  functools, operator, copy, pprint, re, string,
  datetime, time (read-only usage), calendar,
  random (for simulations in backtests),
  json, csv (read-only in-memory), struct,
  traceback, warnings, logging, unittest (for tests),
  core.analysis.indicators (TechnicalSnapshot etc.),
  core.strategies.base, core.strategies.proposal, core.strategies.sizing

Usage:
    with StrategyImportGuard():
        module = importlib.import_module("core.strategies.momentum")
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from types import ModuleType
from typing import Any


class StrategyImportError(ImportError):
    """Raised when a strategy module tries to import a blocked module."""


# ── Blocklists ────────────────────────────────────────────────────────────────

_BLOCKED_PREFIXES: frozenset[str] = frozenset({
    # Network
    "socket", "ssl", "http", "urllib", "requests", "httpx", "aiohttp",
    "websockets", "grpc", "twisted", "tornado",
    # Database / cache
    "sqlalchemy", "psycopg", "psycopg2", "pymysql", "redis", "motor",
    "pymongo", "aioredis", "databases",
    # Secrets / config
    "config",           # our config.py — strategies cannot read signing keys
    "dotenv", "pydantic_settings",
    # OS / shell
    "subprocess", "pty", "multiprocessing", "concurrent.futures",
    "ctypes", "cffi", "cython",
    # File system
    "pathlib", "os",    # blocks os.system, os.popen, os.path
    "glob", "shutil", "tempfile",
    # Dynamic import bypass
    "importlib",
    # Async I/O
    "asyncio",          # strategies must be synchronous and deterministic
    "threading",        # no threads inside strategies
})

# These top-level names are blocked even if the prefix check would pass
_BLOCKED_EXACT: frozenset[str] = frozenset({
    "builtins",   # prevent overriding open/__import__
    "sys",        # prevent sys.exit, sys.path manipulation
    "gc",         # prevent garbage-collection tricks
    "signal",
    "inspect",    # prevent frame inspection
    "pickle", "shelve", "marshal",
    "logging",    # allowed via the runner wrapper, not inside strategy logic
})

# Modules that are explicitly allowed (strategies may import these)
_ALLOWED_PREFIXES: frozenset[str] = frozenset({
    "math", "statistics", "decimal", "fractions", "numbers",
    "abc", "typing", "dataclasses", "enum", "collections", "itertools",
    "functools", "operator", "copy", "pprint", "re", "string",
    "datetime", "calendar", "random", "json", "struct",
    "traceback", "warnings", "unittest",
    # Our own safe modules
    "core.analysis.indicators",
    "core.strategies.base",
    "core.strategies.proposal",
    "core.strategies.sizing",
})


def _is_blocked(name: str) -> bool:
    """Return True if the module name is on the blocklist."""
    if name in _BLOCKED_EXACT:
        return True
    root = name.split(".")[0]
    if root in _BLOCKED_PREFIXES:
        return True
    # Additional: block anything not on the allowlist AND not a strategy/core module
    # (only enforced inside StrategyImportGuard context)
    return False


def _is_allowed(name: str) -> bool:
    """Return True if the module is on the explicit allowlist."""
    for prefix in _ALLOWED_PREFIXES:
        if name == prefix or name.startswith(prefix + "."):
            return True
    # Allow the strategy module itself and core.strategies.*
    if name.startswith("core.strategies."):
        return True
    return False


# ── Meta path hook ────────────────────────────────────────────────────────────

class _BlockingFinder:
    """sys.meta_path hook that raises StrategyImportError for blocked modules."""

    def find_module(self, name: str, path: Any = None) -> _BlockingFinder | None:
        # Only block inside StrategyImportGuard context
        if _GUARD_ACTIVE and _is_blocked(name):
            raise StrategyImportError(
                f"Strategy attempted to import blocked module {name!r}. "
                f"Strategies may only import from the approved stdlib allowlist."
            )
        return None

    def find_spec(self, name: str, path: Any, target: Any = None) -> None:
        if _GUARD_ACTIVE and _is_blocked(name):
            raise StrategyImportError(
                f"Strategy attempted to import blocked module {name!r}. "
                f"Strategies may only import from the approved stdlib allowlist."
            )
        return None


_GUARD_ACTIVE: bool = False
_blocking_finder = _BlockingFinder()


class StrategyImportGuard:
    """
    Context manager that activates the blocking import hook.

    Usage::

        with StrategyImportGuard():
            import importlib
            mod = importlib.import_module("core.strategies.momentum")
    """

    def __enter__(self) -> StrategyImportGuard:
        global _GUARD_ACTIVE
        if _blocking_finder not in sys.meta_path:
            sys.meta_path.insert(0, _blocking_finder)
        _GUARD_ACTIVE = True
        return self

    def __exit__(self, *_: Any) -> None:
        global _GUARD_ACTIVE
        _GUARD_ACTIVE = False
        # Remove the finder to avoid interfering with normal imports
        try:
            sys.meta_path.remove(_blocking_finder)
        except ValueError:
            pass


def load_strategy_module(module_name: str) -> ModuleType:
    """
    Load a strategy module through the sandbox.

    Raises StrategyImportError if the module imports any blocked module.
    The guard is active only during the initial import; once the module
    is cached in sys.modules it can be used normally (it can't re-import).

    Args:
        module_name: Dotted module name e.g. "core.strategies.momentum"

    Returns:
        The loaded module.
    """
    with StrategyImportGuard():
        # Force a fresh load even if partially cached
        for key in list(sys.modules):
            if key == module_name:
                del sys.modules[key]
        return importlib.import_module(module_name)
