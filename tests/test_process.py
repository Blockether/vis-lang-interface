"""Running a toolchain program reports its output, status and absence."""

import sys
from types import SimpleNamespace

import pytest
from blockether import vis

from vis_lang_interface import ToolMissing, ToolTimeout, process

_host_start = process.shell_call
_host_attach = process.attach_shell


def test_run_captures_output_and_status():
    done = process.run([sys.executable, "-c", "print('hi')"])
    assert done.exit_code == 0
    assert done.out.strip() == "hi"
    assert done.is_ok is True
    assert done.duration_ms >= 0


def test_run_reports_a_failing_status():
    done = process.run([sys.executable, "-c", "raise SystemExit(3)"])
    assert done.exit_code == 3
    assert done.is_ok is False


def test_run_reads_stdin():
    done = process.run(
        [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"],
        stdin="abc",
    )
    assert done.out.strip() == "ABC"


def test_the_two_streams_stay_apart():
    """A pty would merge them; a tool's output is data, so each keeps its own file."""
    done = process.run(
        [
            sys.executable,
            "-c",
            "import sys, json; sys.stdout.write(json.dumps({'ok': True}));"
            " sys.stderr.write('noise')",
        ]
    )
    assert done.out == '{"ok": true}'
    assert done.err == "noise"


def test_run_applies_one_calls_environment():
    done = process.run(
        [sys.executable, "-c", "import os; print(os.environ['VIS_LANG_PROBE'])"],
        env={"VIS_LANG_PROBE": "set-for-this-run"},
    )
    assert done.out.strip() == "set-for-this-run"


def test_run_gives_a_child_the_variables_of_an_op_hook(monkeypatch):
    added = {"VIS_LANG_HOOK": "from-hook"}
    monkeypatch.setattr(vis.context, "call_env", lambda: added)
    done = process.run(
        [sys.executable, "-c", "import os; print(os.environ.get('VIS_LANG_HOOK'))"]
    )
    assert done.out.strip() == "from-hook"


def test_the_callers_own_variables_win_over_an_op_hook(monkeypatch):
    monkeypatch.setattr(vis.context, "call_env", lambda: {"VIS_LANG_PROBE": "hook"})
    done = process.run(
        [sys.executable, "-c", "import os; print(os.environ['VIS_LANG_PROBE'])"],
        env={"VIS_LANG_PROBE": "tool"},
    )
    assert done.out.strip() == "tool"


def test_an_env_fingerprint_names_each_variable_without_its_value():
    printed = process.env_fingerprint({"TOKEN": "secret-value", "GONE": None})
    assert sorted(printed) == ["GONE", "TOKEN"]
    assert printed["GONE"] == "unset"
    assert "secret-value" not in repr(printed)
    assert printed == process.env_fingerprint({"GONE": None, "TOKEN": "secret-value"})
    assert printed != process.env_fingerprint({"TOKEN": "other", "GONE": None})


def test_missing_program_names_itself():
    with pytest.raises(ToolMissing, match="vis-no-such-tool"):
        process.run(["vis-no-such-tool"])


def test_tool_path_includes_the_install_hint():
    with pytest.raises(ToolMissing, match="install it with brew"):
        process.tool_path("vis-no-such-tool", "install it with brew")


def test_vis_python_runs_the_vis_that_the_host_names(tmp_path, monkeypatch):
    # Regression, vis#479: a Vis that is not on PATH, such as a native binary in a
    # container, was not found.
    from types import SimpleNamespace

    named = SimpleNamespace(
        launcher=("/var/task/vis", "-Duser.home=/tmp"),
        shared_packages=tmp_path / "packages",
    )
    monkeypatch.setattr(vis.python, "runtime", lambda: named)
    monkeypatch.setenv("PATH", str(tmp_path))
    found = process.vis_python()
    assert found.shared_packages == tmp_path / "packages"
    assert found.uv("sync", shared=True) == [
        "/var/task/vis",
        "-Duser.home=/tmp",
        "python",
        "--shared",
        "uv",
        "sync",
    ]


def test_vis_python_finds_vis_on_path_outside_a_vis_process(tmp_path, monkeypatch):
    # vis#479: outside a Vis process, launcher discovery keeps the PATH rule.
    def unbound():
        raise vis.errors.NotBound("No host")

    monkeypatch.setattr(vis.python, "runtime", unbound)
    agent = tmp_path / "bin" / "vis-agent"
    agent.parent.mkdir()
    agent.write_text("#!/bin/sh\n")
    agent.chmod(0o755)
    monkeypatch.setenv("PATH", str(agent.parent))
    monkeypatch.delenv("VIS_PYTHON_PACKAGES", raising=False)
    monkeypatch.setenv("VIS_HOME", str(tmp_path / "home"))
    found = process.vis_python()
    assert found.python("-m", "pytest") == [str(agent), "python", "-m", "pytest"]
    assert found.shared_packages == tmp_path / "home" / "python" / "packages"
    monkeypatch.setenv("PATH", str(tmp_path))
    absent = process.vis_python()
    assert absent.is_available is False
    with pytest.raises(ToolMissing, match="vis-agent is not on PATH"):
        absent.uv("sync")


def test_timeout_names_the_program():
    with pytest.raises(ToolTimeout, match="did not finish"):
        process.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=1)


def test_run_reads_exit_from_a_completed_shell(monkeypatch):
    shell = SimpleNamespace(poll=lambda: {"status": "exited", "exit": 3})
    monkeypatch.setattr(process, "spawn", lambda *args, **kwargs: shell)
    assert process.run([sys.executable]).exit_code == 3


def test_a_terminal_host_timeout_is_not_a_run_timeout(monkeypatch):
    error = TimeoutError("host operation failed")

    def fail(**options):
        raise error

    shell = SimpleNamespace(poll=lambda: None, wait=fail)
    monkeypatch.setattr(process, "spawn", lambda *args, **kwargs: shell)
    with pytest.raises(TimeoutError) as raised:
        process.run([sys.executable])
    assert raised.value is error


def test_wait_timeout_does_not_stop_shared_child():
    def expire(*, timeout):
        assert timeout == 1
        raise vis.errors.VisTimeout("still running")

    shell = SimpleNamespace(poll=lambda: None, wait=expire)
    with pytest.raises(process._ShellWaitExpired):
        process._shell_result(shell, 1)


def test_run_stops_its_own_shell_on_timeout(monkeypatch):
    stopped = []
    shell = SimpleNamespace(
        poll=lambda: {"status": "stopped"} if stopped else None,
        stop=lambda: stopped.append(True),
    )
    monkeypatch.setattr(process, "spawn", lambda *args, **kwargs: shell)
    with pytest.raises(ToolTimeout, match="did not finish"):
        process.run([sys.executable], timeout_s=0)
    assert stopped == [True]


def test_a_jail_refusal_does_not_retry(monkeypatch):
    attempts = []

    def refuse(command, *, is_jailed, **options):
        attempts.append(is_jailed)
        raise vis.errors.PermissionDenied("Shell is not allowed")

    monkeypatch.setattr(process, "bash_entity", lambda: refuse)
    monkeypatch.setattr(process, "shell_call", _host_start)
    with pytest.raises(vis.errors.PermissionDenied):
        process.spawn("true")
    assert attempts == [True]


def test_children_start_through_bash_on_hosts_without_shell(monkeypatch):
    """Vis 0.8.11 renamed `Shell` to `Bash`. A tool must still start there."""
    calls = []

    class Bash:
        def __init__(self, command, **options):
            calls.append(("start", command, options))

        @classmethod
        def attach(cls, shell_id, **options):
            calls.append(("attach", shell_id, options))

    monkeypatch.setattr(process, "vis", SimpleNamespace(Bash=Bash))
    _host_start("ruff --version", wait=5)
    _host_attach("ruff-1")
    assert calls == [
        ("start", "ruff --version", {"is_jailed": True, "wait": 5}),
        ("attach", "ruff-1", {"is_jailed": True}),
    ]


def test_children_start_through_shell_on_hosts_before_bash(monkeypatch):
    """A host before Vis 0.8.11 has only `Shell`."""
    shell = object()
    monkeypatch.setattr(process, "vis", SimpleNamespace(Shell=shell))
    assert process.bash_entity() is shell


def _recorded(monkeypatch):
    """The options every child of this test is started with."""
    seen = []
    start = process.shell_call

    def recording(command, *, allow_read_write, **options):
        seen.append(allow_read_write)
        return start(command, allow_read_write=allow_read_write, **options)

    monkeypatch.setattr(process, "shell_call", recording)
    return seen


def test_a_run_grants_only_its_own_directory_by_default(monkeypatch):
    seen = _recorded(monkeypatch)
    done = process.run([sys.executable, "-c", "print('hi')"])
    assert done.is_ok is True
    granted = seen[0]
    assert len(granted) == 1
    assert process.RUN_PREFIX in granted[0]


def test_a_run_carries_the_paths_its_caller_named(monkeypatch, tmp_path):
    """A toolchain reaches its own dependency cache only when the run grants it."""
    cache = tmp_path / "cache"
    cache.mkdir()
    seen = _recorded(monkeypatch)
    done = process.run([sys.executable, "-c", "print('hi')"], read_write=[cache])
    assert done.is_ok is True
    granted = seen[0]
    assert str(cache) in granted
    assert len(granted) == 2
    assert process.RUN_PREFIX in granted[0]
