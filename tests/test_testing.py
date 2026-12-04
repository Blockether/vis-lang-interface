"""The shared assertions reject violations of extension contracts."""

from types import ModuleType

import pytest

from vis_lang_interface.testing import (
    assert_frozen_annotated,
    assert_methods,
    assert_thin,
)


@pytest.mark.parametrize(
    "source",
    [
        "import blockether.vis as vis",
        "from blockether import vis",
        "import tree_sitter",
    ],
)
def test_thin_rejects_forbidden_imports(tmp_path, source):
    path = tmp_path / "backend.py"
    path.write_text(f"def call():\n    {source}\n")
    with pytest.raises(AssertionError, match="backend.py:2"):
        assert_thin(tmp_path)
    path.write_text(
        '"An example: import blockether.vis"\nfrom .blockether import local\n'
    )
    assert_thin(tmp_path)


def test_thin_rejects_a_missing_source_directory(tmp_path):
    with pytest.raises(AssertionError, match="No Python source"):
        assert_thin(tmp_path / "absent")


@pytest.mark.parametrize(
    ("frozen", "field", "error"),
    [
        (False, 'Annotated[str, "Field text."]', "Result must be a frozen dataclass"),
        (True, "str", "Result.value must use Annotated"),
    ],
)
def test_result_shape_rejects_invalid_public_types(frozen, field, error):
    module = ModuleType("bad_results")
    exec(
        f"from dataclasses import dataclass\n"
        f"from typing import Annotated\n"
        f"@dataclass(frozen={frozen})\nclass Result:\n    value: {field}\n",
        vars(module),
    )
    with pytest.raises(AssertionError, match=error):
        assert_frozen_annotated(module)


@pytest.mark.parametrize(
    ("extra", "error"),
    [({}, "Activity presentation"), ({"activity": {"label": "run"}}, "capitalized")],
)
def test_method_requires_a_capitalized_activity(extra, error):
    with pytest.raises(AssertionError, match=f"run.*{error}"):
        assert_methods([{"name": "run", **extra}])
    assert_methods([{"name": "run", "activity": {"label": "Run tests"}}])
