"""Check the shared results against the engine schemas and both runtimes."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from blockether.vis._records import encode_plain

from vis_lang_interface import changes
from vis_lang_interface import results as r

ROOT = Path(__file__).resolve().parents[1]


def _records(args):
    row = r.Diagnostic(**args["diagnostic"])
    gap = r.CoverageGap(**args["coverage_gap"])
    file = r.FileCoverage(gaps=(gap,), **args["file_coverage"])
    other = r.FileCoverage("other.py", 4, 10)
    coverage = r.CoverageResult.of(files=[file, other], **args["coverage_result"])
    failure = r.TestFailure(**args["test_failure"])
    artifact = r.BuildArtifact(**args["build_artifact"])
    return dict(
        diagnostic=row,
        format_result=r.FormatResult(**args["format_result"]),
        lint_result=r.LintResult.of(diagnostics=[row], **args["lint_result"]),
        syntax_result=r.SyntaxResult.of(diagnostics=[row], **args["syntax_result"]),
        test_failure=failure,
        coverage_gap=gap,
        file_coverage=file,
        coverage_result=coverage,
        test_result=r.TestResult.of(
            coverage=coverage, failures=[failure], **args["test_result"]
        ),
        build_artifact=artifact,
        build_result=r.BuildResult.of(
            artifacts=[artifact], diagnostics=[row], **args["build_result"]
        ),
        repl_result=r.ReplResult(**args["repl_result"]),
        repl_session=r.ReplSession(**args["repl_session"]),
    )


def _schema_dir():
    location = os.environ.get("VIS_CONTRACT_SCHEMA_DIR")
    if not location:
        pytest.skip("Set VIS_CONTRACT_SCHEMA_DIR to the Vis contract schema directory.")
    return Path(location)


def test_package_contract():
    directory = _schema_dir()
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    from referencing.jsonschema import DRAFT202012

    schemas = (json.loads(path.read_text()) for path in directory.glob("*.json"))
    registry = referencing.Registry().with_resources(
        (
            schema["$id"],
            referencing.Resource.from_contents(
                schema, default_specification=DRAFT202012
            ),
        )
        for schema in schemas
        if "$id" in schema
    )
    schema = registry.contents("https://vis.blockether.com/schema/extension.json")
    validator = jsonschema.Draft202012Validator(schema, registry=registry)
    contract = json.loads((ROOT / "vis-extension.json").read_text())
    validator.validate(contract)
    assert contract["tools"] == []
    assert all(
        (ROOT / implementation.partition("#")[0]).is_file()
        for implementation in contract["implementations"].values()
    )


def test_result_parity():
    bb = shutil.which("bb")
    if not bb:
        pytest.skip("Install Babashka to test both runtimes.")
    subprocess.run(
        [
            bb,
            "-e",
            '(do (load-file "extension.bb") '
            "(assert (empty? (ns-interns 'vis-lang-interface.extension))))",
        ],
        cwd=ROOT / "babashka",
        check=True,
        timeout=30,
    )
    fixture = json.loads((ROOT / "tests/fixtures/parity.json").read_text())
    expected = encode_plain(
        {
            "results": _records(fixture["results"]),
            "line_changes": [
                changes.line_changes(item["before"], item["after"])
                for item in fixture["line_changes"]
            ],
        }
    )
    assert expected["line_changes"] == [
        item["result"] for item in fixture["line_changes"]
    ]
    child = subprocess.run(
        [bb, "-cp", "src:test:test/resources", "-m", "vis-lang-interface.parity"],
        cwd=ROOT / "babashka",
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    actual = json.loads(child.stdout)
    assert actual["line_changes"] == expected["line_changes"]
    assert actual["results"].keys() == expected["results"].keys()
    for key, result in expected["results"].items():
        assert actual["results"][key] == result, key


def test_record_schemas():
    directory = _schema_dir()
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((directory / "language-result.json").read_text())
    fixture = json.loads((ROOT / "tests/fixtures/parity.json").read_text())
    for key, value in encode_plain(_records(fixture["results"])).items():
        jsonschema.Draft202012Validator(
            {"$defs": schema["$defs"], "$ref": f"#/$defs/{key}"}
        ).validate(value)
