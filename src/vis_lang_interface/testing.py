"""Assertions for tests of language extensions."""

import ast
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Annotated, get_origin, get_type_hints


def assert_thin(src_dir):
    """Reject direct imports of the Vis host or tree-sitter in Python source."""
    root = Path(src_dir)
    files = sorted(root.rglob("*.py"))
    assert files, f"No Python source in {root}"
    violations = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                package = name.split(".", 1)[0]
                if package in {"blockether", "tree_sitter"} or package.startswith(
                    "tree_sitter_"
                ):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}: {name}")
    assert not violations, "Forbidden imports:\n" + "\n".join(violations)


def assert_frozen_annotated(module):
    """Check every public result class defined in the given module."""
    results = [
        value
        for name, value in vars(module).items()
        if not name.startswith("_")
        and isinstance(value, type)
        and value.__module__ == module.__name__
    ]
    assert results, f"No public result classes in {module.__name__}"
    for result in results:
        assert (
            is_dataclass(result) and getattr(result, "__dataclass_params__").frozen
        ), f"{result.__name__} must be a frozen dataclass"
        hints = get_type_hints(result, include_extras=True)
        for field in fields(result):
            assert get_origin(hints[field.name]) is Annotated, (
                f"{result.__name__}.{field.name} must use Annotated"
            )


def assert_methods(funcs):
    """Check that declared methods have Activity labels that start with A to Z."""
    for method in funcs:
        name = method["name"]
        activity = method.get("activity")
        assert activity, f"{name} must have an Activity presentation"
        label = activity.get("label")
        assert isinstance(label, str) and label and "A" <= label[0] <= "Z", (
            f"{name} must have a capitalized Activity label, not {label!r}"
        )
