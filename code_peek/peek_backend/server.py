"""Code Peek's backend: a type index of the project (tree-sitter, in the plugin's own
environment), asked by the editor side.

Methods (params → result):

* ``peek`` ``{root, path, text, name?, line}`` → ``{type, others}``: the type named
  ``name`` (the word at the caret) when the project defines one, else the type around
  ``line`` in the file; ``others``: further definitions of the same name.
* ``find`` ``{root, name, path?, text?}`` → ``[type]``: the definitions of a type name
  (hover, go to definition), the current file first.

A type: ``{name, kind, lang, path, line, end_line, bases, members, skeleton, extra,
subtypes}`` — ``extra``: methods defined outside its body (Go receivers, Rust ``impl``
blocks, C++ ``A::f``) and the traits it implements; ``subtypes``: types whose bases name it.

The index scans the project's source files (up to ``max_files``, files up to 512 KB, no
``.git`` / ``node_modules`` / ``target`` / build folders), keeps each file's symbols until
its size or modification time changes, and looks again at most every few seconds. The
current file's unsaved text replaces its saved one (up to 512 KB too; a bigger ``text`` is
ignored and the saved file stands in). Without a ``root`` (no project) only the current
file's own folder is indexed, not its subfolders. A cancelled request (the editor's timeout)
stops the scan between files; the next one carries on where it stopped.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from .extract import FAMILY, LANG_OF_EXT, FileSymbols, TypeDef, extract

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "target",
    "build",
    "dist",
    "out",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".idea",
    ".vscode",
    "vendor",
    "third_party",
    "cmake-build-debug",
    "cmake-build-release",
    ".untitled",
}
MAX_FILE = 512 * 1024
RESCAN_S = 5.0
BAD_PARAMS = 1001
LOCK_POLL_S = 0.1


class Cancelled(Exception):
    """The request was cancelled while the index was being scanned."""


def never() -> bool:
    return False


def inside(path: str, root: str) -> bool:
    """``path`` (a real path) is ``root`` (a real path) or lies under it."""
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == (
            os.path.normcase(root)
        )
    except ValueError:  # another drive on Windows
        return False


def lang_of(path: str) -> str | None:
    return LANG_OF_EXT.get(os.path.splitext(path)[1].lower())


class Index:
    def __init__(self, root: str, max_files: int = 5000, *, recursive: bool = True) -> None:
        self.root = root
        self.max_files = max_files
        self.recursive = recursive
        self.files: dict[str, tuple[float, int, str, FileSymbols]] = {}
        self.scanned = 0.0
        self.truncated = False
        self.logged_failure = False
        self.lock = threading.Lock()

    def refresh(self, force: bool = False, cancelled: Callable[[], bool] = never) -> None:
        """Rescan (at most every ``RESCAN_S``). ``cancelled()`` is checked between files:
        when it turns true the scan stops with :class:`Cancelled`, keeping what it parsed
        and leaving the index due for a rescan."""
        if not force and time.monotonic() - self.scanned < RESCAN_S:
            return
        seen: set[str] = set()
        real_root = os.path.realpath(self.root)
        count = 0
        truncated = False
        for dirpath, dirnames, filenames in os.walk(self.root):
            if self.recursive:
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            else:
                dirnames[:] = []
            for name in filenames:
                if cancelled():
                    raise Cancelled
                path = os.path.realpath(os.path.join(dirpath, name))
                if not inside(path, real_root):
                    continue  # a symlink out of the project: not read
                lang = lang_of(path)
                if lang is None:
                    continue
                count += 1
                if count > self.max_files:
                    truncated = True
                    break
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                # a regular file only: opening a FIFO or a device named like a source
                # file would block the scan (or read without end)
                if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE:
                    continue
                seen.add(path)
                old = self.files.get(path)
                if old is not None and old[0] == st.st_mtime and old[1] == st.st_size:
                    continue
                try:
                    with open(path, "rb") as f:
                        data = f.read(MAX_FILE + 1)
                    if len(data) > MAX_FILE:  # it grew since the stat
                        continue
                    symbols = extract(lang, data)
                except OSError:
                    continue
                except Exception as e:  # a parser bug on one file must not stop the scan
                    if not self.logged_failure:
                        self.logged_failure = True
                        logging.getLogger("code_peek").warning("cannot index %s: %r", path, e)
                    continue
                self.files[path] = (st.st_mtime, st.st_size, lang, symbols)
            if truncated:
                break
        for gone in set(self.files) - seen:
            del self.files[gone]
        self.truncated = truncated
        self.scanned = time.monotonic()

    def refresh_locked(self, cancelled: Callable[[], bool] = never) -> None:
        """:meth:`refresh` under the lock; waiting for it gives up once cancelled."""
        while not self.lock.acquire(timeout=LOCK_POLL_S):
            if cancelled():
                raise Cancelled
        try:
            self.refresh(cancelled=cancelled)
        finally:
            self.lock.release()

    def symbols(self, overlay: dict[str, tuple[str, FileSymbols]]):
        """Every file's (path, lang, symbols), the unsaved ``overlay`` winning."""
        for path, (_m, _s, lang, syms) in self.files.items():
            if path not in overlay:
                yield path, lang, syms
        for path, (lang, syms) in overlay.items():
            yield path, lang, syms


class Handlers:
    def __init__(self, cancelled: Callable[[], bool] = never) -> None:
        self.indexes: dict[tuple[str, bool], Index] = {}
        self.cancelled = cancelled  # server.cancelled: the request being handled

    def index(self, root: str | None, max_files: int, path: str | None = None) -> Index | None:
        """The project's index; without a project root, the file's own folder alone (not
        recursive — a loose file in the home folder must not walk the whole disk)."""
        recursive = True
        if not root and path:
            root, recursive = os.path.dirname(path), False
        if not root or not os.path.isdir(root):
            return None
        key = (os.path.realpath(root), recursive)
        idx = self.indexes.get(key)
        if idx is None:
            idx = self.indexes[key] = Index(key[0], max_files, recursive=recursive)
        idx.max_files = max_files
        idx.refresh_locked(self.cancelled)
        return idx

    def overlay(
        self, path: str | None, text: str | None, idx: Index | None = None
    ) -> dict[str, tuple[str, FileSymbols]]:
        """The current file's symbols: from its unsaved ``text`` (up to ``MAX_FILE``), else
        its saved version when the index has it."""
        if not path:
            return {}
        lang = lang_of(path)
        if lang is None:
            return {}
        real = os.path.realpath(path)
        data = text.encode("utf-8") if isinstance(text, str) else None
        if data is not None and len(data) <= MAX_FILE:
            return {real: (lang, extract(lang, data))}
        saved = idx.files.get(real) if idx is not None else None
        return {real: (saved[2], saved[3])} if saved is not None else {}

    def definitions(
        self,
        idx: Index | None,
        overlay: dict[str, tuple[str, FileSymbols]],
        name: str,
        family: str | None,
        near: str | None,
    ) -> list[dict[str, Any]]:
        everything = (
            list(idx.symbols(overlay))
            if idx is not None
            else [(p, lang, s) for p, (lang, s) in overlay.items()]
        )
        found: list[dict[str, Any]] = []
        for path, lang, syms in everything:
            if family is not None and FAMILY[lang] != family:
                continue
            for t in syms.types:
                if t.name == name:
                    found.append(self.describe(t, path, everything))
        near_dir = os.path.dirname(near) if near else None
        found.sort(
            key=lambda d: (
                d["path"] != near,
                os.path.dirname(d["path"]) != near_dir,
                d["path"],
                d["line"],
            )
        )
        return found

    @staticmethod
    def describe(
        t: TypeDef, path: str, everything: list[tuple[str, str, FileSymbols]]
    ) -> dict[str, Any]:
        family = FAMILY[t.lang]
        extra: list[dict[str, Any]] = []
        implements: list[str] = []
        subtypes: list[dict[str, Any]] = []
        for p, lang, syms in everything:
            if FAMILY[lang] != family:
                continue
            for a in syms.attached:
                if a.type_name != t.name:
                    continue
                if a.implements:
                    implements.append(a.implements)
                if a.member is not None:
                    extra.append({**asdict(a.member), "path": p})
            for other in syms.types:
                if any(_last(b) == t.name for b in other.bases):
                    subtypes.append(
                        {"name": other.name, "kind": other.kind, "path": p, "line": other.line}
                    )
        d = t.to_json()
        d.update(path=path, extra=extra, implements=sorted(set(implements)), subtypes=subtypes)
        return d

    def peek(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        lang = lang_of(path) if path else None
        family = FAMILY[lang] if lang else None
        idx = self.index(params.get("root"), int(params.get("max_files") or 5000), path)
        overlay = self.overlay(path, params.get("text"), idx)
        name = params.get("name")
        if isinstance(name, str) and name:
            found = self.definitions(
                idx, overlay, name, family, os.path.realpath(path) if path else None
            )
            if found:
                return {
                    "type": found[0],
                    "others": found[1:6],
                    "truncated": bool(idx and idx.truncated),
                }
        line = params.get("line")
        if path and isinstance(line, int) and overlay:
            ((opath, (olang, syms)),) = overlay.items()
            around = [t for t in syms.types if t.line <= line <= t.end_line]
            if around:
                inner = max(around, key=lambda t: t.line)
                everything = (
                    list(idx.symbols(overlay)) if idx is not None else [(opath, olang, syms)]
                )
                return {
                    "type": self.describe(inner, opath, everything),
                    "others": [],
                    "truncated": bool(idx and idx.truncated),
                }
        return {"type": None, "others": [], "truncated": bool(idx and idx.truncated)}

    def find(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return []
        path = params.get("path")
        lang = lang_of(path) if path else None
        idx = self.index(params.get("root"), int(params.get("max_files") or 5000), path)
        overlay = self.overlay(path, params.get("text"), idx)
        near = os.path.realpath(path) if path else None
        return self.definitions(idx, overlay, name, FAMILY[lang] if lang else None, near)[:20]


def _last(base: str) -> str:
    """The plain name in a base: ``pkg.Base`` / ``ns::Base<T>`` / ``*Base`` → Base."""
    b = base.split("<")[0].split("[")[0].strip()
    for sep in ("::", "."):
        b = b.rsplit(sep, 1)[-1]
    words = b.lstrip("*&").split()
    return words[-1] if words else b


def setup(server: Any) -> Handlers:
    handlers = Handlers(cancelled=server.cancelled)

    @server.method("peek")
    def peek(params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise server.Error(BAD_PARAMS, "params must be an object")
        try:
            return handlers.peek(params)
        except Cancelled:
            return {"type": None, "others": []}  # the runtime answers "cancelled" anyway

    @server.method("find")
    def find(params: Any) -> list[dict[str, Any]]:
        if not isinstance(params, dict):
            raise server.Error(BAD_PARAMS, "params must be an object")
        try:
            return handlers.find(params)
        except Cancelled:
            return []

    return handlers
