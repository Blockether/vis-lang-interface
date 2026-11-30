"""A syntax guard reports and repairs writes that broke parsing."""

import os
import runpy
import shutil
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest
from blockether.vis import Extension

from vis_lang_interface import Diagnostic, SyntaxResult, process, syntax
from vis_lang_interface.syntax import SyntaxGuard


class Parser:
    """A stand-in parser: a source parses when its parentheses balance."""

    def __init__(self):
        self.calls = []
        self.error = None

    def __call__(self, sources, root):
        self.calls.append((dict(sources), Path(root)))
        if self.error:
            raise self.error
        rows = [
            Diagnostic(path, text.count("\n") + 1, 1, "error", "EOF while reading")
            for path, text in sorted(sources.items())
            if text.count("(") != text.count(")")
        ]
        return SyntaxResult.of("lisp", rows, files=len(sources))


@pytest.fixture
def parser():
    return Parser()


@pytest.fixture
def guard(tmp_path, parser):
    return SyntaxGuard(
        "lisp", (".lisp", ".EDN"), parser, workspace_root=lambda: tmp_path, state={}
    )


def written(root, name, text):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def block():
    return {"op": "py3", "args": [{"code": "..."}], "result": {}}


def test_suffixes_match_in_any_case(guard):
    assert guard.covers("deps.edn") and guard.covers("SRC/CORE.LISP")
    assert not guard.covers("core.lisp.orig")


def test_a_python_block_that_writes_files_is_checked(guard, parser, tmp_path):
    existing = written(tmp_path, "src/core.lisp", "(ns core)\n")
    written(tmp_path, "README.md", "# notes\n")
    guard.before_block(block())
    existing.write_text("(ns core\n  (:require [a]))\n(defn f [", encoding="utf-8")
    created = written(tmp_path, "src/fresh/new.lisp", "(def x\n")
    written(tmp_path, "README.md", "# changed notes\n")
    guard.after_edit(block())
    assert sorted(parser.calls[-1][0]) == ["src/core.lisp", "src/fresh/new.lisp"]
    assert guard.ctx() == {
        "lisp_syntax_errors": [
            "src/core.lisp:3:1: EOF while reading",
            "src/fresh/new.lisp:2:1: EOF while reading",
        ]
    }
    existing.write_text("(ns core)\n", encoding="utf-8")
    created.unlink()
    guard.before_block(block())
    guard.after_edit(block())
    assert guard.ctx() == {}


def test_files_a_block_did_not_change_are_not_parsed(guard, parser, tmp_path):
    written(tmp_path, "src/core.lisp", "(a")
    guard.before_block(block())
    guard.after_edit(block())
    assert parser.calls == []


def test_hidden_and_build_directories_are_not_watched(guard, parser, tmp_path):
    written(tmp_path, "src/core.lisp", "(a)")
    guard.before_block(block())
    written(tmp_path, "node_modules/pkg/x.lisp", "(a")
    written(tmp_path, ".cache/y.lisp", "(a")
    written(tmp_path, "target/classes/z.lisp", "(a")
    guard.after_edit(block())
    assert parser.calls == []
    assert guard.ctx() == {}


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_decides_which_files_are_watched(guard, parser, tmp_path):
    process.run(["git", "init", "-q"], cwd=tmp_path)
    written(tmp_path, ".gitignore", "out/\n")
    ignored = written(tmp_path, "out/generated.lisp", "(a")
    source = written(tmp_path, "src/core.lisp", "(a)")
    guard.before_block(block())
    ignored.write_text("(a (b", encoding="utf-8")
    source.write_text("(a (b", encoding="utf-8")
    guard.after_edit(block())
    assert list(parser.calls[-1][0]) == ["src/core.lisp"]


def test_git_lists_the_tree_without_the_global_config(tmp_path, monkeypatch):
    # vis#396: a jail refuses ~/.gitconfig with EPERM, and git then stops before
    # it lists anything. The guard walked the whole tree instead, ignored build
    # output included, and the first block under a jail paid for that walk.
    written(tmp_path, "gen/generated.lisp", "(a")
    written(tmp_path, "src/core.lisp", "(a)")

    def jailed_git(command, *, cwd=None, env=None, **_):
        if (env or {}).get("GIT_CONFIG_GLOBAL") != os.devnull:
            return process.ToolRun(
                tuple(command),
                128,
                "",
                "fatal: unable to access '~/.gitconfig': Operation not permitted\n",
                1,
            )
        return process.ToolRun(tuple(command), 0, "src/core.lisp\0", "", 1)

    monkeypatch.setattr(process, "run", jailed_git)
    assert syntax._listing(tmp_path) == [str(tmp_path / "src/core.lisp")]


def test_one_pass_parses_at_most_most_files_and_the_rest_wait(tmp_path, parser):
    guard = SyntaxGuard(
        "lisp",
        (".lisp",),
        parser,
        most_files=2,
        workspace_root=lambda: tmp_path,
        state={},
    )
    guard.before_block(block())
    for name in ("a", "b", "c"):
        written(tmp_path, f"{name}.lisp", "(")
    guard.after_edit(block())
    assert len(guard.ctx()["lisp_syntax_errors"]) == 2
    guard.after_edit(block())
    assert len(guard.ctx()["lisp_syntax_errors"]) == 3


def test_files_the_parser_could_not_read_are_parsed_on_the_next_pass(
    guard, parser, tmp_path
):
    guard.before_block(block())
    written(tmp_path, "a.lisp", "(")
    parser.error = RuntimeError("busy")
    guard.after_edit(block())
    assert guard.ctx() == {}
    parser.error = None
    guard._quiet_until = 0.0
    guard.after_edit(block())
    assert guard.ctx() == {"lisp_syntax_errors": ["a.lisp:1:1: EOF while reading"]}


def test_the_context_names_a_bounded_number_of_files(guard, tmp_path):
    guard.before_block(block())
    for index in range(syntax.MOST_REPORTED + 5):
        written(tmp_path, f"f{index:02}.lisp", "(")
    guard.after_edit(block())
    rows = guard.ctx()["lisp_syntax_errors"]
    assert len(rows) == syntax.MOST_REPORTED + 1
    assert rows[-1] == "... and 5 more files"


def test_each_workspace_keeps_its_own_report(tmp_path, parser):
    state = {}
    first, second = tmp_path / "one", tmp_path / "two"
    for root, source in ((first, "("), (second, "()")):
        root.mkdir()
        guard = SyntaxGuard(
            "lisp",
            (".lisp",),
            parser,
            workspace_root=lambda root=root: root,
            state=state,
        )
        guard.before_block(block())
        written(root, "a.lisp", source)
        guard.after_edit(block())
    one = SyntaxGuard(
        "lisp", (".lisp",), parser, workspace_root=lambda: first, state=state
    )
    two = SyntaxGuard(
        "lisp", (".lisp",), parser, workspace_root=lambda: second, state=state
    )
    assert one.ctx() == {"lisp_syntax_errors": ["a.lisp:1:1: EOF while reading"]}
    assert two.ctx() == {}


def test_a_failing_workspace_lookup_never_breaks_an_operation(parser):
    def missing():
        raise RuntimeError("no session")

    guard = SyntaxGuard("lisp", (".lisp",), parser, workspace_root=missing, state={})
    assert guard.before_block(block()) is None
    assert guard.after_edit(block()) is None
    assert guard.ctx() == {}


def _hooks(guard):
    extension = Extension("guard", description="Test syntax hooks.")
    guard.register_hooks(extension)
    return cast(list[dict[str, Any]], extension.to_declaration()["op_hooks"])


def test_the_hooks_cover_py3(guard):
    hooks = [(hook["ops"], hook["phase"]) for hook in _hooks(guard)]
    assert hooks == [(["py3"], "before"), (["py3"], "after")]


def test_the_interface_registers_no_syntax_tools():
    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "extension.py"))
    assert not module["extension"].to_declaration()["symbols"]


def test_hooks_dispatch_only_to_the_parser_for_the_file_suffix(tmp_path):
    calls = []

    def _check_syntax(sources, root):
        calls.append(dict(sources))
        return SyntaxResult.of("example", (), files=len(sources))

    guards = [
        SyntaxGuard(
            language, suffixes, _check_syntax, workspace_root=lambda: tmp_path, state={}
        )
        for language, suffixes in (("lisp", (".lisp",)), ("python", (".py", ".pyi")))
    ]
    for guard in guards:
        _hooks(guard)[0]["fn"](block())
    written(tmp_path, "src/example.py", "after")
    for guard in guards:
        _hooks(guard)[1]["fn"](block())
    assert calls == [{"src/example.py": "after"}]


def test_a_guard_needs_a_suffix(parser):
    with pytest.raises(ValueError, match="suffix"):
        SyntaxGuard("lisp", (), parser)


def test_a_new_file_in_an_unwatched_directory_is_found_on_the_next_listing(
    guard, parser, tmp_path, monkeypatch
):
    empty = tmp_path / "empty"
    empty.mkdir()
    guard.before_block(block())
    written(tmp_path, "empty/late.lisp", "(")
    monkeypatch.setattr(syntax, "REFRESH_S", -1.0)
    guard.before_block(block())
    guard.after_edit(block())
    assert guard.ctx() == {
        "lisp_syntax_errors": ["empty/late.lisp:1:1: EOF while reading"]
    }
    assert os.path.isdir(empty)


class HostState(dict):
    """A state mapping that records which threads read or write it."""

    def __init__(self):
        super().__init__()
        self.threads = set()

    def get(self, key, default=None):
        self.threads.add(threading.get_ident())
        return super().get(key, default)

    def __setitem__(self, key, value):
        self.threads.add(threading.get_ident())
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self.threads.add(threading.get_ident())
        super().__delitem__(key)


@pytest.fixture
def background(tmp_path, parser):
    return SyntaxGuard(
        "lisp",
        (".lisp",),
        parser,
        workspace_root=lambda: tmp_path,
        state=HostState(),
        background=True,
    )


def test_the_first_context_builds_the_tree_in_the_background(background, tmp_path):
    # vis#396: the first block waited for the listing; now the context starts it.
    written(tmp_path, "src/core.lisp", "(a)")
    assert background.ctx() == {}
    assert str(tmp_path) in background._building
    background.before_block(block())
    assert background._building == {}
    assert str(tmp_path / "src/core.lisp") in background._trees[str(tmp_path)].seen


def test_a_block_is_checked_in_the_background_and_reported_next(
    background, parser, tmp_path
):
    # vis#396: the post-block check runs behind the block; the next call waits for it.
    background.ctx()
    background.before_block(block())
    written(tmp_path, "src/core.lisp", "(a")
    background.after_edit(block())
    assert background.ctx() == {
        "lisp_syntax_errors": ["src/core.lisp:1:1: EOF while reading"]
    }
    assert len(parser.calls) == 1


def test_background_threads_never_call_the_host(
    background, parser, tmp_path, monkeypatch
):
    logged = []
    for level in ("info", "warning"):
        monkeypatch.setattr(
            syntax._LOG, level, lambda *args: logged.append(threading.get_ident())
        )
    # A process runs through the host door, which refuses other threads.
    run, ran = process.run, set()

    def recorded(*args, **kwargs):
        ran.add(threading.get_ident())
        return run(*args, **kwargs)

    monkeypatch.setattr(process, "run", recorded)
    background.ctx()
    background.before_block(block())
    written(tmp_path, "a.lisp", "(")
    parser.error = RuntimeError("busy")
    background.after_edit(block())
    background.ctx()
    assert logged == [threading.get_ident()]
    assert background._state.threads == {threading.get_ident()}
    assert ran == {threading.get_ident()}


class SlowParser(Parser):
    """A parser that waits until the test lets the check finish."""

    def __init__(self):
        super().__init__()
        self.go = threading.Event()

    def __call__(self, sources, root):
        assert self.go.wait(10), "the test never let the check finish"
        return super().__call__(sources, root)


def test_a_slow_check_does_not_hold_the_context(tmp_path):
    # A clojure context waited 15 s for the check of the last block.
    parser, state = SlowParser(), HostState()
    guard = SyntaxGuard(
        "lisp",
        (".lisp",),
        parser,
        workspace_root=lambda: tmp_path,
        state=state,
        background=True,
    )
    guard.ctx()
    guard.before_block(block())
    written(tmp_path, "old.lisp", "(")
    parser.go.set()
    guard.after_edit(block())
    assert guard.ctx() == {"lisp_syntax_errors": ["old.lisp:1:1: EOF while reading"]}
    parser.go.clear()
    guard.before_block(block())
    written(tmp_path, "old.lisp", "()")
    written(tmp_path, "new.lisp", "(a")
    guard.after_edit(block())
    started = time.monotonic()
    assert guard.ctx() == {
        "lisp_syntax_errors": ["old.lisp:1:1: EOF while reading"],
        "lisp_syntax_check": "running: the errors are from before the last Python block",
    }
    assert time.monotonic() - started < 2
    parser.go.set()
    job = guard._job
    assert job is not None
    job["thread"].join(10)
    assert guard.ctx() == {"lisp_syntax_errors": ["new.lisp:1:1: EOF while reading"]}
    assert state.threads == {threading.get_ident()}


def test_the_next_block_waits_for_the_check_in_flight(tmp_path):
    # The check and the next block share the file tree; only the context skips the wait.
    parser = SlowParser()
    guard = SyntaxGuard(
        "lisp",
        (".lisp",),
        parser,
        workspace_root=lambda: tmp_path,
        state=HostState(),
        background=True,
    )
    guard.ctx()
    guard.before_block(block())
    written(tmp_path, "a.lisp", "(")
    guard.after_edit(block())
    assert "lisp_syntax_check" in guard.ctx()
    threading.Timer(0.2, parser.go.set).start()
    guard.before_block(block())
    assert guard._job is None
    assert guard.ctx() == {"lisp_syntax_errors": ["a.lisp:1:1: EOF while reading"]}


def test_a_slow_call_logs_where_its_time_went(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(
        syntax._LOG, "info", lambda line, *args: logged.append(line % args)
    )
    parser = SlowParser()
    guard = SyntaxGuard(
        "lisp",
        (".lisp",),
        parser,
        workspace_root=lambda: tmp_path,
        state=HostState(),
        background=True,
    )
    guard.ctx()
    guard.before_block(block())
    written(tmp_path, "a.lisp", "(")
    guard.after_edit(block())
    threading.Timer(0.3, parser.go.set).start()
    guard.before_block(block())
    check = next(line for line in logged if "check of 1 files:" in line)
    before = next(line for line in logged if "before py3:" in line)
    assert check.startswith("lisp syntax guard, check of 1 files: total=")
    waits = dict(part.split("=") for part in before.split(": ", 1)[1].split())
    assert set(waits) >= {"total", "cpu", "check", "gil"}
    assert int(waits["check"].removesuffix("ms")) >= 200
    assert int(waits["total"].removesuffix("ms")) >= int(
        waits["check"].removesuffix("ms")
    )


class BusyParser(Parser):
    """A parser that keeps the CPU busy for 0.3 s."""

    def __call__(self, sources, root):
        end = time.thread_time() + 0.3
        while time.thread_time() < end:
            pass
        return super().__call__(sources, root)


def test_the_check_line_counts_only_the_check(tmp_path, monkeypatch):
    # The line timed the check until the next guard call took its report, on that thread.
    logged = []
    monkeypatch.setattr(
        syntax._LOG, "info", lambda line, *args: logged.append(line % args)
    )
    guard = SyntaxGuard(
        "lisp",
        (".lisp",),
        BusyParser(),
        workspace_root=lambda: tmp_path,
        state=HostState(),
        background=True,
    )
    guard.ctx()
    guard.before_block(block())
    written(tmp_path, "a.lisp", "(")
    guard.after_edit(block())
    job = guard._job
    assert job is not None
    job["thread"].join(10)
    time.sleep(0.7)
    guard.before_block(block())
    line = next(text for text in logged if "check of 1 files:" in text)
    waits = {
        name: int(value.removesuffix("ms"))
        for name, value in (part.split("=") for part in line.split(": ", 1)[1].split())
    }
    assert 250 <= waits["total"] < 650, line
    assert waits["cpu"] >= 250, line
