"""Bounded, workspace-local Python navigation hints. Never import candidate code."""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from devpilot.execution import check_execution
from devpilot.security import permitted_files
from devpilot.tools.path_guard import PathGuard
from devpilot.verification.evidence import is_test

MAX_FILES = 256
MAX_FILE_BYTES = 128 * 1024
MAX_BYTES = 2 * 1024 * 1024
MAX_HINT_CHARS = 1800


def _terms(text):
    words = set()
    for word in re.findall(r"[A-Za-z][A-Za-z_0-9]*|[一-鿿]+", text):
        if "一" <= word[0] <= "鿿":
            words.update(word[i : i + 2] for i in range(len(word) - 1))
        else:
            words.add(word.lower())
            words.update(re.sub(r"([a-z])([A-Z])", r"\1_\2", word).lower().split("_"))
    return words - {"", "py", "test", "tests", "add", "the", "and", "for", "测试", "新增"}


def _module(path):
    parts = list(Path(path).with_suffix("").parts)
    if parts[0] == "src":
        parts.pop(0)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


@dataclass
class Outline:
    symbols: list[tuple[str, int, int]]
    imports: set[str]
    matches: int


def _outline(path, source, terms):
    tree = ast.parse(source.decode("utf-8-sig"))
    symbols = []
    imports = set()
    package = _module(path).split(".")
    if Path(path).name != "__init__.py":
        package.pop()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.append((node.name, node.lineno, node.end_lineno or node.lineno))
            if isinstance(node, ast.ClassDef):
                for method in node.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        symbols.append(
                            (
                                node.name + "." + method.name,
                                method.lineno,
                                method.end_lineno or method.lineno,
                            )
                        )
        elif isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level > len(package):
                continue
            prefix = package[: len(package) + 1 - node.level] if node.level else []
            base = ".".join(prefix + ([node.module] if node.module else []))
            imports.add(base)
            imports.update(f"{base}.{alias.name}" for alias in node.names)
    # Match Chinese docstrings and route literals locally without sending their contents.
    matches = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            matches.update(terms & _terms(node.value[:512]))
    return Outline(symbols, imports, min(3, len(matches)))


class Navigation:
    """Cache only parsed outlines for one workspace and one task."""

    def __init__(self):
        self.identity = None
        self.cache = {}

    def _scan(self, root, terms, priority):
        guard = PathGuard(str(root))
        files = [
            p.relative_to(root).as_posix() for p in permitted_files(root, root) if p.suffix == ".py"
        ]
        files.sort(key=lambda p: (p not in priority, -len(_terms(p) & terms), p))
        budget = MAX_BYTES
        result = {}
        for path in files[:MAX_FILES]:
            check_execution()
            try:
                file = guard.validate_path(path)
                stat = file.stat()
                if not file.is_file() or stat.st_size > min(budget, MAX_FILE_BYTES):
                    continue
                budget -= stat.st_size
                stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                if path not in self.cache or self.cache[path][0] != stamp:
                    with file.open("rb") as stream:
                        raw = stream.read(stat.st_size + 1)
                    if len(raw) != stat.st_size:
                        continue
                    self.cache[path] = stamp, _outline(path, raw, terms)
                result[path] = self.cache[path][1]
            except (SyntaxError, UnicodeError, ValueError, RecursionError, OSError):
                continue
        return result

    def suggest(
        self, workspace: str, query: str, changed: set[str], failures: dict[str, int], limit: int
    ) -> list[dict]:
        root = Path(workspace)
        if not workspace or not root.is_dir() or limit < 240:
            return []
        identity = (root.resolve(), query)
        if self.identity != identity:
            self.cache.clear()
            self.identity = identity
        terms = _terms(query)
        try:
            files = self._scan(root, terms, changed | failures.keys())
        except TimeoutError:
            raise
        except OSError:
            return []
        modules = defaultdict(list)
        for path in files:
            modules[_module(path)].append(path)
        edges = defaultdict(set)
        scores = {}
        labels = {}
        symbols = {}
        for path, info in files.items():
            for name in info.imports:
                if name and len(modules.get(name, ())) == 1:
                    target = modules[name][0]
                    if target != path:
                        edges[path].add((target, "dependency of"))
                        edges[target].add((path, "imports"))

            failure_line = failures.get(path, 0)
            ranked = []
            for name, start, end in info.symbols:
                # A method and its class can both contain the failing line.
                contains = start <= failure_line <= end
                matches = len(terms & _terms(name))
                ranked.append((contains, start if contains else 0, matches, f"{name}:{start}"))
            ranked.sort(key=lambda item: item[:3], reverse=True)
            symbols[path] = [item[3] for item in ranked[:4]]
            score = 4 * len(terms & _terms(path)) + info.matches
            if ranked:
                score += 5 * ranked[0][2]
            if path in failures:
                scores[path], labels[path] = 100, "failed"
            elif path in changed:
                scores[path], labels[path] = 70, "changed"
            elif score:
                scores[path], labels[path] = min(40, score), "task"
        for anchor, score in sorted(list(scores.items()), key=lambda x: (-x[1], x[0])):
            for path, relation in sorted(edges[anchor]):
                weight = score * 0.8
                if weight > scores.get(path, 0):
                    scores[path], labels[path] = weight, f"{relation} {anchor}"
        lines = []
        for path in sorted(scores, key=lambda p: (-scores[p], p)):
            row = dict(path=path, test=is_test(path), reason=labels[path], symbols=symbols[path])
            cost = len(json.dumps(row)) + 1
            if cost <= limit:
                lines.append(row)
                limit -= cost
            if len(lines) >= 8:
                break
        return lines
