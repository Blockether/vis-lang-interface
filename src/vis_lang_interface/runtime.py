"""A language runtime that outlives the call that started it.

`vis-lang-python` keeps one interpreter that holds the REPL's globals.
`vis-lang-clojure` keeps one JVM that owns every nREPL it started. Both speak
the same shape of protocol with their runtime: one JSON request per line in, one
JSON answer per line out.

Those two lines cannot be the child's own stdin and stdout any more. Everything
a language extension starts goes through `Bash(..., is_jailed=True)`. A shell child runs
under a pty that merges stdout with stderr and normalizes what passes through. A
framed protocol does not survive that.

So the extension arranges a rendezvous instead. This is a private directory that
holds two FIFOs. They are given to that one child as its stdin and stdout and
granted to it by name. The child keeps reading lines from stdin and writing
lines to stdout, exactly as before. The pty log keeps whatever the runtime says
about itself, and a failed start gives back that log.

Closing the request FIFO is what ends a runtime, so an extension that goes away
never leaves an interpreter behind. A kept runtime is the exception: it holds
its own FIFOs and outlives the process that started it. Nothing can then close
its channel, so every runtime also ends itself when it is idle: `start` gives it
`VIS_LANG_IDLE_S`, and the runtime exits when no request ran for that many
seconds and no request runs now.
"""

from __future__ import annotations

import errno
import json
import os
import queue
import select
import shlex
import shutil
import stat
import tempfile
import threading
import time

from vis_lang_interface.process import (
    _shell_result,
    attach_shell,
    run_directory,
    spawn,
    tool_path,
)

DEFAULT_TIMEOUT_S = 120.0
"""Seconds `request` waits for an answer when the caller names no budget."""

IDLE_ENV = "VIS_LANG_IDLE_S"
"""Variable that gives a runtime its idle limit in seconds. 0 turns the limit off."""

IDLE_LIMIT_S = 900
"""Seconds without a request after which a runtime ends itself: 15 minutes."""

LOG_TAIL_LINES = 40
"""Lines of the runtime's own output a failure hands back."""

_LIVENESS_STEP_S = 0.5
"""First pause between two checks of whether the runtime is still there."""

_LIVENESS_MAX_S = 5.0
"""Longest pause between two of those checks, once a call settles in to wait."""

_READ_POLL_S = 0.1
"""How long the reader waits on a quiet rendezvous before looking again."""


class RuntimeGone(RuntimeError):
    """The runtime stopped, or never started, instead of answering."""


KEPT_RENDEZVOUS_TTL_S = 7 * 24 * 3600
"""A kept rendezvous that nobody used for this long belongs to a runtime that
ended by itself, so the next kept start removes it."""


def kept_directory():
    """The private directory for the rendezvous of kept runtimes.

    A kept runtime outlives the turn and the worker that started it, so its
    rendezvous cannot live in their scratch (`VIS_SESSION_TMPDIR`), which goes
    with them. In a package worker `VIS_HOME` is the package's writable state.
    Rendezvous left by runtimes that ended long ago are removed here.
    """
    home = os.environ.get("VIS_HOME") or os.path.expanduser("~/.vis")
    parent = os.path.join(home, "lang", "rendezvous")
    os.makedirs(parent, mode=0o700, exist_ok=True)
    cutoff = time.time() - KEPT_RENDEZVOUS_TTL_S
    for entry in os.scandir(parent):
        try:
            used = max(
                os.stat(os.path.join(entry.path, fifo)).st_mtime
                for fifo in ("requests", "answers")
            )
        except (OSError, ValueError):
            used = entry.stat().st_mtime
        if used < cutoff:
            shutil.rmtree(entry.path, ignore_errors=True)
    return parent


class Rendezvous:
    """The private FIFO pair a runtime reads its requests and writes its answers on.

    Both FIFOs are opened here before the child arrives, so neither side ever
    waits for the other. The request end is held read-write. That makes opening
    it return at once, and dropping it gives the EOF that makes the runtime shut
    down. The answer end is read without blocking. So closing this rendezvous
    never races a reader that is stuck in the middle of a line.
    """

    def __init__(self, name="runtime", path=None, *, persistent=False):
        if path:
            # The rendezvous of a kept runtime that an earlier process opened.
            self.path = str(path)
            self.requests = os.path.join(self.path, "requests")
            self.answers = os.path.join(self.path, "answers")
            for fifo in (self.requests, self.answers):
                if not os.path.exists(fifo):
                    raise FileNotFoundError(errno.ENOENT, "No rendezvous FIFO.", fifo)
        else:
            if persistent:
                self.path = tempfile.mkdtemp(prefix=f"{name}-", dir=kept_directory())
            else:
                self.path = str(run_directory(name))
            self.requests = os.path.join(self.path, "requests")
            self.answers = os.path.join(self.path, "answers")
            os.mkfifo(self.requests, 0o600)
            os.mkfifo(self.answers, 0o600)
        self.name = name
        self.persistent = bool(persistent) and not path
        self.closing = threading.Event()
        self._to_runtime = None
        self._from_runtime = None

    def open(self):
        """Hold both ends, so the child's own open of either never waits."""
        self._to_runtime = os.open(self.requests, os.O_RDWR)
        try:
            self._from_runtime = os.open(self.answers, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            self.detach()
            raise
        return self

    def write(self, line):
        """Send one framed line to the runtime."""
        target = self._to_runtime
        if target is None:
            raise OSError(errno.EBADF, "The rendezvous is not open.")
        os.write(target, (line + "\n").encode("utf-8"))

    def place(self, name, text):
        """Put a file of the runtime's own next to its FIFOs.

        A runtime started from a source file, such as a driver or a script, gets
        that file here. It does not get it on a command line that the shell
        would have to carry intact.

        Args:
            name: File name inside the rendezvous directory.
            text: What the file holds.

        Returns:
            The path the file was written to.
        """
        where = os.path.join(self.path, name)
        with open(where, "w", encoding="utf-8") as opened:
            opened.write(text)
        return where

    def lines(self):
        """Every line the runtime writes, until this rendezvous is closed."""
        held = b""
        while not self.closing.is_set():
            source = self._from_runtime
            if source is None:
                return
            if not select.select([source], [], [], _READ_POLL_S)[0]:
                continue
            try:
                chunk = os.read(source, 65536)
            except BlockingIOError:
                continue
            except (OSError, ValueError):
                return
            if not chunk:
                # Nobody holds the writing end right now: the runtime has not
                # opened it yet, or it is gone. Whether it is gone is the shell
                # handle's answer, not this loop's.
                time.sleep(_READ_POLL_S)
                continue
            held += chunk
            while b"\n" in held:
                line, held = held.split(b"\n", 1)
                yield line.decode("utf-8", "replace")

    def detach(self):
        """Stop reading and drop both ends, but keep the directory and its FIFOs."""
        self.closing.set()
        for descriptor in (self._to_runtime, self._from_runtime):
            try:
                if descriptor is not None:
                    os.close(descriptor)
            except OSError:
                pass
        self._to_runtime = self._from_runtime = None

    def close(self):
        """Stop reading, drop both ends and remove the directory holding them."""
        self.detach()
        shutil.rmtree(self.path, ignore_errors=True)

    def relocate(self):
        """Move to a new private directory in the run scratch, with the same files.

        A gateway that does not grant a kept rendezvous to the runtime's shell
        refuses the start. The runtime then runs as before this directory
        existed: it lasts as long as the scratch.
        """
        old = self.path
        self.detach()
        self.closing = threading.Event()
        new = str(run_directory(self.name))
        for entry in os.scandir(old):
            target = os.path.join(new, entry.name)
            if stat.S_ISFIFO(entry.stat(follow_symlinks=False).st_mode):
                os.mkfifo(target, 0o600)
            else:
                shutil.copy2(entry.path, target)
        shutil.rmtree(old, ignore_errors=True)
        self.path = new
        self.requests = os.path.join(new, "requests")
        self.answers = os.path.join(new, "answers")
        self.persistent = False
        return self.open()


class Runtime:
    """One live language runtime and the framed conversation with it."""

    def __init__(self, handle, meeting, command, cwd, *, kept=False):
        self.shell = handle
        self.command = tuple(command)
        self.cwd = str(cwd) if cwd else None
        self.started_at = time.time()
        # A kept runtime holds both ends of its rendezvous itself. It outlives the
        # Python process that started it, and only `stop` ends it.
        self.kept = bool(kept)
        self._meeting = meeting
        # Answers that no call waits for by id. Calls without an id take them in
        # turn, one call at a time.
        self._answers: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        # One request line at a time on the channel.
        self._writing = threading.Lock()
        # The answer queue of each call that waits for an id, and the ids of the
        # calls that gave up, so that a late answer reaches no other call.
        self._routes = threading.Lock()
        self._waiting: dict[str, queue.Queue] = {}
        self._abandoned: set[str] = set()
        self._closed = False
        self._thread = threading.Thread(
            target=self._pump, name="vis-lang-runtime", daemon=True
        )
        self._thread.start()

    @property
    def id(self):
        """Id of the shell this runtime runs under."""
        return self.shell.id

    @property
    def pid(self):
        """Process id of the runtime itself."""
        return self.shell.pid

    @property
    def exit_code(self):
        """What the runtime exited with, or None while it is still running."""
        try:
            result = self.shell.poll()
            return None if result is None else result.get("exit")
        except Exception:
            return None

    @property
    def is_running(self):
        """Whether the runtime is still there, asked of the shell that owns it.

        A failed host call does not mean that the runtime is gone. Vis refuses
        host calls on a thread that the guest started (Blockether/vis#389). The
        kernel then says whether the process is still there.
        """
        try:
            return self.shell.poll() is None
        except Exception:
            return _process_exists(self.pid)

    def log_tail(self, lines=LOG_TAIL_LINES):
        """The last lines the runtime printed for itself, blank ones dropped.

        Args:
            lines: How many lines to read back.

        Returns:
            The lines, oldest first.
        """
        try:
            said = str(self.shell.logs(lines=int(lines)).get("out") or "")
        except Exception:
            return []
        return [line for line in said.splitlines() if line.strip()]

    def request(self, payload, timeout_s=DEFAULT_TIMEOUT_S, *, wants=None):
        """Send one request and wait for its answer.

        Calls with `wants` run at the same time, and each one gets the answer with
        its own id. Calls without it run one at a time and take the next answer
        that no call with an id waits for.

        Args:
            payload: The request, as JSON-safe data.
            timeout_s: Seconds to wait for the answer.
            wants: The `id` the answer must carry, for a runtime that serves
                more than one call at a time. None takes the next answer.

        Returns:
            The answer, whether it reports success or failure.

        Raises:
            RuntimeGone: The runtime stopped before answering.
            TimeoutError: The deadline passed with no answer.
        """
        if wants is None:
            with self._lock:
                return self._exchange(payload, timeout_s, self._answers, None)
        key = str(wants)
        box: queue.Queue = queue.Queue()
        with self._routes:
            if self._closed:
                raise RuntimeGone(self._stopped())
            self._waiting[key] = box
            self._abandoned.discard(key)
        answered = False
        try:
            answer = self._exchange(payload, timeout_s, box, key)
            answered = True
            return answer
        finally:
            with self._routes:
                if self._waiting.get(key) is box:
                    del self._waiting[key]
                if not answered:
                    self._abandoned.add(key)

    def _exchange(self, payload, timeout_s, box, wants):
        """Write `payload`, then wait in `box` for the answer with the id `wants`.

        With `wants` None, the next answer in `box` is the answer.
        """
        if not self.is_running:
            raise RuntimeGone(self._stopped())
        try:
            with self._writing:
                self._meeting.write(json.dumps(payload))
        except (OSError, ValueError, AttributeError) as exc:
            raise RuntimeGone(self._stopped()) from exc
        deadline = time.monotonic() + float(timeout_s)
        pause = _LIVENESS_STEP_S
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(
                    f"{self.command[0]} did not answer within {timeout_s:g}s"
                )
            try:
                answer = box.get(timeout=min(pause, left))
            except queue.Empty:
                # A runtime that died mid-call never answers: say so now
                # instead of holding the caller to the whole budget.
                if not self.is_running:
                    raise RuntimeGone(self._stopped()) from None
                pause = min(pause * 2, _LIVENESS_MAX_S)
                continue
            if answer is None:
                raise RuntimeGone(self._stopped())
            if wants is None or str(answer.get("id")) == wants:
                return answer

    def stop(self):
        """End the runtime, and with it everything it owns.

        Closing the rendezvous gives the EOF that makes the runtime shut down.
        Then the shell that it runs under is stopped, so a runtime that ignores
        EOF still stops. A kept runtime never gets that EOF, so its shell is
        stopped first.
        """
        self._meeting.closing.set()
        self._thread.join(_LIVENESS_MAX_S)
        if self.kept:
            self._stop_shell()
            self._meeting.close()
            return
        self._meeting.close()
        try:
            _shell_result(self.shell, 5)
        except Exception:
            pass
        self._stop_shell()

    def detach(self):
        """Leave the runtime running and drop this process's ends of it.

        A kept runtime then waits for the next `start` with the same shell id.
        Any other runtime gets the EOF that makes it shut down.
        """
        self._meeting.closing.set()
        self._thread.join(_LIVENESS_MAX_S)
        if self.kept:
            self._meeting.detach()
        else:
            self._meeting.close()

    def _stop_shell(self):
        try:
            self.shell.stop()
        except Exception:
            # An exited runtime has no entry left to stop, which is the outcome
            # this method wanted.
            return
        # The host may still list the shell for a moment, so a status right
        # after a stop would find it live.
        try:
            _shell_result(self.shell, 5)
        except Exception:
            pass

    def _pump(self):
        """Carry every answer the runtime writes to the call that waits for it."""
        try:
            for line in self._meeting.lines():
                text = line.strip()
                if text:
                    self._route(text)
        except (OSError, ValueError):
            pass
        finally:
            with self._routes:
                self._closed = True
                boxes = list(self._waiting.values())
            for box in boxes:
                box.put(None)
            self._answers.put(None)

    def _route(self, text):
        """Give one answer to the call that waits for its id.

        A line that is not a JSON object is not an answer: the runtime printed
        something of its own, and the pty log already has it. The late answer of
        a call that gave up reaches no call. Every other answer goes to the calls
        without an id.
        """
        try:
            answer = json.loads(text)
        except ValueError:
            return
        if not isinstance(answer, dict):
            return
        if answer.get("id") is not None:
            key = str(answer["id"])
            with self._routes:
                box = self._waiting.get(key)
                if box is not None:
                    box.put(answer)
                    return
                if key in self._abandoned:
                    self._abandoned.discard(key)
                    return
        self._answers.put(answer)

    def _stopped(self):
        """Why a call has no answer, with the last words the runtime said."""
        said = "\n".join(self.log_tail()[-3:])
        where = f" for {self.cwd}" if self.cwd else ""
        return f"the {self.command[0]} runtime{where} stopped before answering" + (
            f"\n{said}" if said else ""
        )


def _process_exists(pid):
    """Whether the kernel knows a process with the id `pid`.

    Args:
        pid: The process id, as the shell handle carries it.

    Returns:
        True when the process exists, also when it belongs to another user.
    """
    try:
        number = int(pid)
    except (TypeError, ValueError):
        return False
    if number <= 0:
        return False
    try:
        os.kill(number, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def start(
    command,
    *,
    cwd=None,
    env=None,
    read_write=(),
    name="runtime",
    meeting=None,
    shell_id=None,
    idle_s=IDLE_LIMIT_S,
):
    """Start `command` as a confined runtime listening on its own rendezvous.

    The child is spawned through the workspace jail, with its stdin and stdout
    already wired to the rendezvous. The rendezvous directory is granted to it
    by name. `VIS_LANG_RENDEZVOUS` names that directory for a runtime that wants
    to know where it is. `VIS_LANG_IDLE_S` gives it `idle_s`. The runtime must
    exit when no request ran for that many seconds and no request runs now.

    With `shell_id`, the runtime is kept: it outlives the Python process that
    started it, for example a sandbox restart. A later `start` with the same id,
    command and directory attaches to the live runtime instead of starting one.
    A live runtime under that id with another command or directory is stopped
    and replaced.

    Args:
        command: Program and arguments for the runtime.
        cwd: Directory the runtime runs in.
        env: Variables for it, over the ones it inherits. None unsets a name.
        read_write: Further paths outside the session's roots it may use.
        name: What this runtime is, used in the rendezvous directory's name.
        meeting: A rendezvous already opened and filled by the caller, for a
            runtime started from a file placed next to its FIFOs. Starting
            takes it over, closing it if the runtime never comes up.
        shell_id: Shell id that keeps the runtime across processes.
        idle_s: Seconds without a request after which the runtime ends
            itself. 0 turns the limit off.

    Returns:
        The live `Runtime`.

    Raises:
        ToolMissing: The program is not installed.
    """
    argv = [str(part) for part in command]
    if shell_id:
        found = _attach(str(shell_id), argv, cwd)
        if found is not None:
            if meeting is not None:
                meeting.close()
            return found
    meeting = meeting or Rendezvous(name, persistent=bool(shell_id)).open()

    def launch():
        requests = shlex.quote(meeting.requests)
        answers = shlex.quote(meeting.answers)
        # A kept runtime holds both FIFOs open itself (descriptors 3 and 4). It
        # never reads EOF or writes to a closed pipe when this process goes.
        held = f" 3<>{requests} 4<>{answers}" if shell_id else ""
        line = f"exec {shlex.join(argv)}{held} <{requests} >{answers}"
        return spawn(
            line,
            cwd=cwd,
            env={
                **dict(env or {}),
                "VIS_LANG_RENDEZVOUS": meeting.path,
                IDLE_ENV: str(max(0, int(idle_s))),
            },
            read_write=[meeting.path, *read_write],
            shell_id=shell_id,
        )

    try:
        if os.sep not in argv[0]:
            tool_path(argv[0])
        try:
            handle = launch()
        except Exception as ex:
            if not (meeting.persistent and _refused(ex)):
                raise
            meeting.relocate()
            handle = launch()
        return Runtime(handle, meeting, argv, cwd, kept=bool(shell_id))
    except BaseException:
        meeting.close()
        raise


def _refused(error):
    """Whether the host refused a shell its read-write paths (HTTP 403)."""
    return isinstance(error, PermissionError) or getattr(error, "status", None) == 403


def _kept_rendezvous(line, argv):
    """The rendezvous directory of a kept runtime's shell line for `argv`, or None."""
    try:
        words = shlex.split(str(line or ""))
    except ValueError:
        return None
    count = len(argv)
    if len(words) != count + 5 or words[0] != "exec" or words[1 : count + 1] != argv:
        return None
    requests = words[count + 1]
    if not requests.startswith("3<>"):
        return None
    return os.path.dirname(requests[3:])


def _same_directory(want, have):
    if not want or not have:
        return True
    return os.path.realpath(str(want)) == os.path.realpath(str(have))


def _attach(shell_id, argv, cwd):
    """The kept runtime that runs `argv` in `cwd` under `shell_id`, or None.

    A live shell under that id that runs something else is stopped, so that
    the id is free for the new runtime.
    """
    try:
        handle = attach_shell(shell_id)
    except Exception:
        return None
    if handle.poll() is not None:
        return None
    path = _kept_rendezvous(handle.command, argv)
    meeting = None
    if path and _same_directory(cwd, handle.cwd):
        try:
            meeting = Rendezvous(path=path).open()
        except OSError:
            meeting = None
    if meeting is None:
        try:
            handle.stop()
        except Exception:
            pass
        return None
    return Runtime(handle, meeting, argv, cwd, kept=True)


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "IDLE_ENV",
    "IDLE_LIMIT_S",
    "LOG_TAIL_LINES",
    "Rendezvous",
    "Runtime",
    "RuntimeGone",
    "start",
]
