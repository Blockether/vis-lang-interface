"""Standalone tests use an explicit SDK backend."""

import json
from pathlib import Path
from runpy import run_path

import pytest
from blockether import vis
from blockether.vis._extension_bindings import PackageBindings, current

from vis_lang_interface import process, runtime


@pytest.fixture(autouse=True)
def local_sdk(monkeypatch):
    """Bind the SDK explicitly and run trusted test commands without a jail."""

    def start(command, *, allow_read_write=(), **options):
        with backend.bind(session_id="tests"):
            return process.bash_entity()(command, **options)

    def attach(shell_id):
        with backend.bind(session_id="tests"):
            return process.bash_entity().attach(shell_id)

    monkeypatch.setattr(process, "shell_call", start)
    monkeypatch.setattr(process, "attach_shell", attach)
    monkeypatch.setattr(runtime, "attach_shell", attach)
    with vis.testing.LocalBackend() as backend, backend.bind(session_id="tests"):
        yield backend


@pytest.fixture
def package_entry():
    root = Path(__file__).resolve().parents[1]
    contract = json.loads((root / "vis-extension.json").read_text())
    token = current.set(PackageBindings(contract))
    try:
        return run_path(str(root / "extension.py"))["extension"]
    finally:
        current.reset(token)
