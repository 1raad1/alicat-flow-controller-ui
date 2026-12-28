"""Fail when a function, class, method or file has no user in the application.

Tests do not count as users, so code that only its own tests call is reported.

A definition is used when its name appears anywhere else in the application as
a name, an attribute or a whole string (actions are looked up by name), or in
pyproject.toml. A file is used when another application file imports it, or
when a document, batch file, pyproject.toml or another application file names it.

Names are matched without working out types. Two methods that share a name hide
each other, so a clean result does not prove that everything is used. Methods
in camelCase are skipped, because Qt calls those overrides itself.

    python scripts/check_dead_code.py
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("*.py", "flow_controller/**/*.py", "mexa_bridge/**/*.py", "scripts/**/*.py")
DOCUMENTS = ("*.md", "*.bat", "*.toml", "docs/**/*.md")
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def read(root, patterns):
    """Return {repository path: text} for the files that match."""
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8-sig")
            for pattern in patterns for path in sorted(root.glob(pattern))}


def names_used(tree):
    """Count every name that the code under a node refers to."""
    used = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used[node.id] += 1
        elif isinstance(node, ast.Attribute):
            used[node.attr] += 1
        elif isinstance(node, ast.alias) and node.asname:
            used[node.name] += 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            used[node.value] += 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, bytes):
            used[node.value.decode("latin-1")] += 1  # Qt property names
    return used


def definitions(node, owner=""):
    """Yield (qualified name, node) for each function, class and method."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, DEFINITIONS):
            name = f"{owner}{child.name}"
            yield name, child
            yield from definitions(child, f"{name}.")
        else:
            yield from definitions(child, owner)


def called_by_framework(name):
    return (name.startswith("__") and name.endswith("__")
            or re.match(r"_?[a-z]+[A-Z]", name) is not None)


def modules_imported(path, tree):
    """Return the dotted names a file imports, with relative imports resolved."""
    package = path.split("/")[:-1]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[:len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *filter(None, [node.module])])
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def unused_code(root):
    """Return the unused files, as paths, and definitions, as "path: name"."""
    sources = read(root, SOURCES)
    documents = read(root, DOCUMENTS)
    trees = {path: ast.parse(text, path) for path, text in sources.items()}
    imported = {path: modules_imported(path, tree) for path, tree in trees.items()}

    unused = []
    for path in trees:
        file = path.rsplit("/", 1)[-1]
        module = path.removesuffix(".py").replace("/", ".")
        others = [text for other, text in sources.items() if other != path]
        named = re.compile(rf"(?<!\w){re.escape(file)}|(?<![\w.]){re.escape(module)}(?!\w)")
        if (file not in ("__init__.py", "__main__.py")
                and not any(module in names or file[:-3] in names
                            for other, names in imported.items() if other != path)
                and not any(map(named.search, [*others, *documents.values()]))):
            unused.append(path)

    # An unused file does not keep the code it calls in use.
    trees = {path: tree for path, tree in trees.items() if path not in unused}
    used = sum((names_used(tree) for tree in trees.values()), Counter())
    used.update(re.findall(r"\w+", documents.get("pyproject.toml", "")))
    for path, tree in trees.items():
        for name, node in definitions(tree):
            if (not called_by_framework(node.name)
                    and used[node.name] == names_used(node)[node.name]):
                unused.append(f"{path}: {name}")
    return unused


def main():
    unused = unused_code(ROOT)
    for entry in unused:
        print(f"{entry}: nothing in the application uses this; delete it")
    print(f"{len(unused)} dead code problems")
    return 1 if unused else 0


if __name__ == "__main__":
    sys.exit(main())
