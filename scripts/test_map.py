"""Print which test modules exercise each source module of podcast_automate.

A test module counts for a source module when it imports it (`from podcast_automate.X import ...`,
`from podcast_automate import X`, `import podcast_automate.X`, also inside functions) or names it in a
patch target (`patch("podcast_automate.X.name")`). Only tests/test_*.py are read; the fixture
modules are left out because editing one already selects the full suite (AGENTS.md).

A source module that no test names directly is listed at the end with the source modules that import
it and the test modules reached through them.

Run from the repository root:  python scripts/test_map.py

With --check it compares the raw list with the curated map of AGENTS.md instead and exits with 1 when that map lacks
a test module, has no line for a source module or names a test module that is gone. CI's lint job runs it: the map
decides which tests a change runs, so an entry missing there is a test nobody runs.
"""

from __future__ import annotations

import ast
import collections
import fnmatch
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "podcast_automate"
SOURCE = ROOT / "src" / PACKAGE
TESTS = ROOT / "tests"
MAP_HEADING = "## Source module to test modules"
# Editing one of these selects the full Python suite, so their lines list no modules (AGENTS.md, "When to run what").
FULL_SUITE = frozenset({"errors", "models", "runner", "storage"})


def source_modules() -> list[str]:
    return sorted(path.stem for path in SOURCE.glob("*.py") if path.stem not in {"__init__", "__main__"})


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


def imported_modules(tree: ast.AST, modules: set[str], *, relative: bool) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if relative and node.level == 1:
                parts = (node.module or "").split(".")
                if node.module is None:
                    found.update(alias.name for alias in node.names if alias.name in modules)
                elif parts[0] in modules:
                    found.add(parts[0])
                continue
            parts = (node.module or "").split(".")
            if node.level or parts[0] != PACKAGE:
                continue
            if len(parts) > 1:
                found.add(parts[1])
            else:
                found.update(alias.name for alias in node.names if alias.name in modules)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == PACKAGE and len(parts) > 1:
                    found.add(parts[1])
    return found & modules


def patched_modules(tree: ast.AST, modules: set[str]) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or "patch" not in dotted(node.func).split("."):
            continue
        if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
            continue
        parts = node.args[0].value.split(".")
        if parts[0] == PACKAGE and len(parts) > 2 and parts[1] in modules:
            found.add(parts[1])
    return found


def test_mapping(modules: set[str]) -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = collections.defaultdict(set)
    for path in sorted(TESTS.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for module in imported_modules(tree, modules, relative=False) | patched_modules(tree, modules):
            mapping[module].add(path.stem)
    return mapping


def source_importers(modules: set[str]) -> dict[str, set[str]]:
    importers: dict[str, set[str]] = collections.defaultdict(set)
    for name in modules:
        tree = ast.parse((SOURCE / f"{name}.py").read_text(encoding="utf-8"))
        for imported in imported_modules(tree, modules, relative=True):
            if imported != name:
                importers[imported].add(name)
    return importers


def reached_through(module: str, mapping: dict[str, set[str]], importers: dict[str, set[str]]) -> tuple[list[str], set[str]]:
    """Walk up the importers until mapped modules are found; return them and their tests."""
    seen, queue, via, tests = {module}, collections.deque([module]), [], set()
    while queue:
        for importer in sorted(importers.get(queue.popleft(), ())):
            if importer in seen:
                continue
            seen.add(importer)
            if mapping.get(importer):
                via.append(importer)
                tests |= mapping[importer]
            else:
                queue.append(importer)
    return via, tests


def curated_mapping(text: str, modules: set[str]) -> dict[str, set[str]]:
    """The map in AGENTS.md: per source module every test module that the list items naming it left of their arrow
    name on the right. `research_*` stands for every module of that pattern."""
    section = text.replace("\r\n", "\n").partition(MAP_HEADING + "\n")[2].partition("\n## ")[0]
    mapping: dict[str, set[str]] = collections.defaultdict(set)
    for item in re.split(r"^- ", section, flags=re.MULTILINE)[1:]:
        left, arrow, right = item.partition("\n\n")[0].partition("→")
        if not arrow:
            continue
        tests = set(re.findall(r"`(test_\w+)`", right))
        for pattern in re.findall(r"`([a-z_]+\*?)`", left):
            for module in fnmatch.filter(modules, pattern):
                mapping[module] |= tests
    return mapping


def map_gaps(curated: dict[str, set[str]], raw: dict[str, set[str]], modules: set[str], tests: set[str]) -> list[str]:
    """What the curated map lacks against the raw list, one line per source module, and the test modules it names
    that do not exist. What it names beyond the raw list is its purpose (transitive dependents) and never a gap."""
    gaps = []
    for module in sorted(modules):
        missing = set() if module in FULL_SUITE else raw.get(module, set()) - curated.get(module, set())
        if module not in curated:
            gaps.append(f"{module}: no line in the map")
        elif missing:
            gaps.append(f"{module} → {', '.join(sorted(missing))}")
    unknown = set().union(*curated.values()) - tests
    return gaps + [f"{name}: named in the map, but there is no such test module" for name in sorted(unknown)]


def check(modules: set[str]) -> int:
    curated = curated_mapping((ROOT / "AGENTS.md").read_text(encoding="utf-8"), modules)
    gaps = map_gaps(curated, test_mapping(modules), modules, {path.stem for path in TESTS.glob("test_*.py")})
    if gaps:
        print(f"AGENTS.md, \"{MAP_HEADING[3:]}\", lacks what the tests import or patch. Add to the module's line:")
        print("\n".join(gaps))
        return 1
    print("The test map in AGENTS.md covers what the tests import and patch.")
    return 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    modules = set(source_modules())
    if argv == ["--check"]:
        return check(modules)
    if argv:
        print("usage: python scripts/test_map.py [--check]", file=sys.stderr)
        return 2
    mapping = test_mapping(modules)
    for module in sorted(mapping):
        print(f"{module} → {', '.join(sorted(mapping[module]))}")
    unmapped = sorted(modules - set(mapping))
    if unmapped:
        importers = source_importers(modules)
        print("\nNot named by any test (reached through importers):")
        for module in unmapped:
            via, tests = reached_through(module, mapping, importers)
            if via:
                print(f"{module} → via {', '.join(via)}: {', '.join(sorted(tests))}")
            else:
                print(f"{module} → no importer reaches a test")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
