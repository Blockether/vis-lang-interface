# Language extension reference

This reference describes the result types and shared helpers for Vis language extensions. See the
[README](../README.md) to add the contract to an extension.

## Return a result

```python
from vis_lang_interface import LintResult, process

def lint(paths):
    done = process.run(["ruff", "check", "--output-format=json", *paths])
    return LintResult.of("python", findings_of(done.out), files=len(paths))
```

## Modules

| Module | What it gives you |
| --- | --- |
| `vis_lang_interface.results` | `Diagnostic`, `FormatResult`, `LintResult`, `SyntaxResult`, `TestResult`, `TestFailure`, `CoverageResult`, `FileCoverage`, `CoverageGap`, `BuildResult`, `BuildArtifact`, `ReplResult`, `ReplSession` |
| `vis_lang_interface.changes` | `line_changes` — the lines an edit added and removed, as `git diff --minimal --numstat` counts them |
| `vis_lang_interface.process` | `run`, `spawn`, `call_env`, `env_fingerprint`, `tool_path`, `vis_python`, `VisPython`, `ToolRun`, `ToolMissing`, `ToolTimeout` |
| `vis_lang_interface.runtime` | `start`, `Runtime`, `Rendezvous`, `RuntimeGone` — a runtime that stays alive between calls |
| `vis_lang_interface.project` | `project_root`, `source_files`, `string_list` — a list argument that arrived as one bare string becomes one entry, not one entry for each character |
| `vis_lang_interface.presentation` | Activity rendering every language binding shares: a pass or fail verdict for lint, syntax and test runs, changed-line counts for formatting, and an evaluation's code, repairs, output, error and value |
| `vis_lang_interface.syntax` | `SyntaxGuard` — validates edit previews, applies language repairs and reports files that remain unparseable |
| `vis_lang_interface.prompt` | `routing` — the block that tells the model your verbs exist |

## Count what formatting changed

`FormatResult.lines_added` and `lines_removed` say how much formatting changed. Count them with
`line_changes`, so every extension reports the numbers `git diff --minimal --numstat` gives:

```python
from vis_lang_interface import FormatResult, line_changes

added, removed = line_changes(before, formatted)
result = FormatResult(
    "python", (path,), (), is_written=True, lines_added=added, lines_removed=removed
)
```

A line counts with its newline: a changed line counts once as removed and once as added, and a last
line that only gains or loses its newline counts as changed. A source file of a few thousand lines
takes about a millisecond. A changed region of tens of thousands of lines that exact counting cannot
settle in about half a second is matched through the lines that repeat least; its counts can then
exceed the fewest, never fall below them.

## Say which command ran

When an extension chooses among several tools, `FormatResult` and `LintResult` carry the argv that
ran in `command` and who chose it in `chosen_by`: `project`, `global`, or `preset:<name>` when the
extension picked the tool from the project's files. A printed result shows both only for a
`preset:` choice, because only a guess explains a result that differs from CI. The Activity card
shows the command every time:

```python
LintResult.of("javascript", rows, files=3, command=argv, chosen_by="preset:oxlint")
```

## Tell the model your verbs exist

Vis prints one section per active extension into the system prompt. An extension that contributes
none still works, but the model has to discover it first, so it reaches for a shell line it already
knows and never asks whether the REPL this session started is still running — nothing else reports
that. `prompt.routing` writes that section for you:

```python
from blockether.vis import Extension
from vis_lang_interface import prompt

PROMPT = prompt.routing(
    "Python",
    "py",
    ("format_code", "lint_code", "run_tests", "repl_start", "repl_eval", "repl_stop"),
    notes=("`py.repl_eval` needs the REPL `py.repl_start` already started.",),
    tools=PythonTools,
)

extension = Extension("vis-lang-python", description="Python tools.", alias="py", prompt=PROMPT)
```

With `tools`, each verb gets one line with its real signature, such as
`py.repl_eval(code, *, cwd='', timeout_ms=30000) -> ReplResult`, so the model calls it without a
probe first. Keep `notes` to routing and policy — when a verb is the right approach and what it
refuses. Do not repeat a signature in a note.

## Keep source files parseable

`SyntaxGuard` asks the language's own parser whether changed files still parse. Syntax checks run
only through edit hooks. They are not tools available to `py3` or public routing verbs.

The interface has no parser. Supply the file suffixes and a private `_check_syntax` callback.
The callback takes `{path: text}` and the workspace root. It returns a `SyntaxResult` whose
diagnostics name the supplied paths. Keep the callback outside the extension's exported symbols.

```python
from blockether.vis import Extension
from vis_lang_interface import Diagnostic, SyntaxResult
from vis_lang_interface.syntax import SyntaxGuard

def _check_syntax(sources, root):
    rows = [Diagnostic(path, line, column, "error", message) for ... in parse(sources)]
    return SyntaxResult.of("clojure", rows, files=len(sources))

guard = SyntaxGuard("clojure", (".clj", ".cljs", ".cljc", ".edn"), _check_syntax, background=True)
extension = Extension("vis-lang-clojure", description="Clojure tools.", ctx=guard.ctx)
guard.register_hooks(extension)
```

- After a Python block, the guard can repair changed files before checking them again.
  This includes writes from `Path.write_text()`, `open(..., "w")` and programs started by the block.
- Unresolved errors appear in `session["clojure_syntax_errors"]`.
  Completed repairs appear in `session["clojure_syntax_repairs"]`, with notes and diffs.
  Other language names replace the `clojure` prefix.
- A Python block is not transactional.
  Post-block repairs happen after the original writes and cannot undo the block's other effects.
  Each repair checks that the file still matches before replacing it. Symbolic links are not replaced.
- The guard watches tracked and untracked workspace files, but skips ignored files.
  If Git cannot list files, it walks the workspace and skips hidden and build directories.
  Between listings, file and directory stat calls find changes without a process.
- Inside Vis, the guard uses the host's shared `context.workspace_files()` listing.
  The first `ctx` call starts the listing, so the first block does not wait for it.
  After a block, the check and its repairs run in the background. The next guard call waits for them,
  so `ctx` always reports a finished check. Pass `background=False` to check before the hook returns.
- If the parser is unavailable, the guard allows the operation, logs the failure and waits two minutes before retrying.
  It never accepts a repair without successful validation.

To enable repairs, pass `repair=repair_source` to `SyntaxGuard`.
The callback receives the proposed `source` and keyword arguments `original`, `spans` and `parses_clean`.
Spans are inclusive, one-based line ranges in the proposed text.
After a Python block, `original` is `None` and the spans cover the whole file.

Return an object with a changed `source` string and a nonempty list or tuple of `notes`.
Return `None` when the repair is unsafe or cannot produce valid source.
Use `parses_clean(candidate)` to validate the complete candidate without executing it.
Keep language parsing and repair algorithms in the language extension, not this package.

## Everything a language tool starts runs in the jail

`process.run` and `runtime.start` spawn through `Bash(..., is_jailed=True)` (`Shell` before Vis 0.8.11), so whatever confinement the
person running Vis turned on covers the toolchain as much as the model's own shell. A jailed
toolchain still reaches the package indexes it needs: Maven, Clojars and PyPI answer through the
egress proxy.

A shell child runs under a pty, which merges stdout with stderr and normalizes what passes through.
Tool output is data, so `process.run` gives each run a private directory, writes the two streams
into files there and reads them back — `ToolRun.out` stays parseable JSON. A runtime that stays
alive between calls gets a rendezvous instead: two FIFOs in a private directory, handed to that one
child as its stdin and stdout, so it keeps speaking one JSON request per line in and one answer per
line out without ever touching the pty.

```python
from vis_lang_interface import runtime

live = runtime.start(["python3", driver_path], cwd=project)
answer = live.request({"op": "eval", "code": "1 + 1"}, timeout_s=30)
live.stop()
```

## Variables from an op hook

A `before` op hook can add variables to one tool call with `hooks.env`. `process.call_env()`
gives them as `{name: value}`, where None unsets a name. `process.run` gives them to its child,
because that child ends inside the call. The tool's own `env` wins over them.

A child that outlives the call, such as a REPL, gets them only when its tool passes
`env=process.call_env()` to `runtime.start` or `spawn`. A runtime that every call shares must not
get them, because it would keep the variables of one call for all later calls. A tool that reuses a
live child compares `process.env_fingerprint(...)` of the two environments. The fingerprint holds
names and digests, never a value, so a status or a refusal can show it.

A sandbox restart ends the Python process that holds the rendezvous, and with it a normal runtime.
Give `start` a `shell_id` to keep the runtime across that restart. The runtime then holds its own
FIFOs, and the next `start` with the same id, command and directory attaches to it. Call `detach`
to leave a kept runtime running, and `stop` to end it.

Every runtime gets `VIS_LANG_IDLE_S`, 900 seconds unless `start` gets another `idle_s`. The
runtime must exit when no request ran for that many seconds and no request runs now. A value of 0
turns the limit off. Only the runtime knows that a request runs, so it keeps the clock itself, and
a kept runtime ends also when no Python process holds it any more.

```python
live = runtime.start(["python3", driver_path], cwd=project, shell_id="my-runtime")
live.detach()
live = runtime.start(["python3", driver_path], cwd=project, shell_id="my-runtime")
```

## Start the Python of Vis

Vis can be a command on `PATH`, a native binary in a container or a JVM from a source checkout. A
language tool that starts Vis Python or its uv asks `process.vis_python()` for the command. It does
not search `PATH` for `vis-agent`, and it does not compute the Vis home.

```python
found = process.vis_python()
if found.is_available:
    process.run(found.uv("sync", "--frozen"), cwd=project)
    command = found.python("-m", "pytest", shared=True)
packages = found.shared_packages
```

`python()` and `uv()` raise `ToolMissing` when the process has no Vis. Outside a Vis process,
the launcher is `vis-agent` on `PATH`, and the shared packages follow `VIS_PYTHON_PACKAGES`,
then `VIS_HOME`, then `~/.vis`.

## The extensions that use it

- [vis-lang-clojure](https://github.com/Blockether/vis-lang-clojure) — cljfmt, zprint, clj-kondo,
  Lazytest and an nREPL, through the `clojure` CLI.
- [vis-lang-python](https://github.com/Blockether/vis-lang-python) — ruff, pytest and a managed
  project REPL.
