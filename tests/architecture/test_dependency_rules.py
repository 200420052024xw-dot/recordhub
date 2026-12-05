from __future__ import annotations

import ast
import unittest
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = ROOT / "src" / "recordhub"
INTERNAL_ROOT = PACKAGE_ROOT / "internal"
EXTERNAL_ROOT = PACKAGE_ROOT / "external"
COMPOSITION_ROOT = PACKAGE_ROOT / "composition"

FORBIDDEN_INTERNAL_IMPORTS = {
    "apscheduler",
    "contextvars",
    "fastapi",
    "http",
    "lark_oapi",
    "logging",
    "os",
    "pathlib",
    "requests",
    "sqlite3",
    "starlette",
    "urllib",
}


def _python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _module_name(path: Path) -> str:
    return ".".join(path.relative_to(PACKAGE_ROOT.parent).with_suffix("").parts)


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imports.append(node.module)
    return imports


class DependencyRuleTests(unittest.TestCase):
    def test_package_layout_exists(self) -> None:
        self.assertTrue(INTERNAL_ROOT.is_dir())
        self.assertTrue(EXTERNAL_ROOT.is_dir())
        self.assertTrue(COMPOSITION_ROOT.is_dir())

    def test_internal_never_imports_external_capabilities(self) -> None:
        violations: list[str] = []
        for path in _python_files(INTERNAL_ROOT):
            for imported in _imports(path):
                root = imported.split(".", 1)[0]
                if root in FORBIDDEN_INTERNAL_IMPORTS or imported.startswith(
                    ("recordhub.external", "recordhub.composition")
                ):
                    violations.append(f"{path.relative_to(ROOT)} -> {imported}")
        self.assertEqual([], violations)

    def test_internal_has_no_implicit_business_state(self) -> None:
        violations: list[str] = []
        for path in _python_files(INTERNAL_ROOT):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Global):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno} global state")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in {"open", "eval", "exec"}:
                        violations.append(
                            f"{path.relative_to(ROOT)}:{node.lineno} {node.func.id}()"
                        )
        self.assertEqual([], violations)

    def test_external_never_imports_composition(self) -> None:
        violations: list[str] = []
        for path in _python_files(EXTERNAL_ROOT):
            for imported in _imports(path):
                if imported.startswith("recordhub.composition"):
                    violations.append(f"{path.relative_to(ROOT)} -> {imported}")
        self.assertEqual([], violations)

    def test_import_graph_has_no_cycles(self) -> None:
        modules = {_module_name(path): path for path in _python_files(PACKAGE_ROOT)}
        graph: dict[str, set[str]] = defaultdict(set)
        for module, path in modules.items():
            for imported in _imports(path):
                candidates = [imported]
                parts = imported.split(".")
                candidates.extend(".".join(parts[:index]) for index in range(len(parts) - 1, 0, -1))
                for candidate in candidates:
                    if candidate in modules and candidate != module:
                        graph[module].add(candidate)
                        break

        index = 0
        indexes: dict[str, int] = {}
        lowlinks: dict[str, int] = {}
        stack: list[str] = []
        active: set[str] = set()
        cycles: list[list[str]] = []

        def visit(module: str) -> None:
            nonlocal index
            indexes[module] = index
            lowlinks[module] = index
            index += 1
            stack.append(module)
            active.add(module)
            for dependency in graph[module]:
                if dependency not in indexes:
                    visit(dependency)
                    lowlinks[module] = min(lowlinks[module], lowlinks[dependency])
                elif dependency in active:
                    lowlinks[module] = min(lowlinks[module], indexes[dependency])
            if lowlinks[module] != indexes[module]:
                return
            component: list[str] = []
            while True:
                dependency = stack.pop()
                active.remove(dependency)
                component.append(dependency)
                if dependency == module:
                    break
            if len(component) > 1:
                cycles.append(sorted(component))

        for module in modules:
            if module not in indexes:
                visit(module)
        self.assertEqual([], cycles)

    def test_legacy_python_packages_are_removed(self) -> None:
        legacy = [
            ROOT / "data" / "__init__.py",
            ROOT / "llm" / "__init__.py",
            ROOT / "schema" / "__init__.py",
            ROOT / "service" / "__init__.py",
            ROOT / "tool" / "__init__.py",
            ROOT / "config" / "__init__.py",
            ROOT / "src" / "workflow1",
            ROOT / "src" / "workflow2",
            ROOT / "main.py",
        ]
        remaining = [str(path.relative_to(ROOT)) for path in legacy if path.exists()]
        self.assertEqual([], remaining)


if __name__ == "__main__":
    unittest.main()
