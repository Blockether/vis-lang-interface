"""How language results appear in the activity view.

Every language extension shows the same thing for the same kind of work. It
shows a capitalized headline that names the task and a summary that a reader can
act on. It also shows the findings, grouped where a reader looks for them. Lint
findings are grouped by directory, and a test run by failing test. Nothing below
a summary repeats it. Build a render callback with `renderer` and give it to
`_activity.Activity`.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import textwrap
from dataclasses import fields

from blockether.vis import activity as _activity

from vis_lang_interface.results import LEVELS

MAX_ROWS = 20
MAX_TEXT = 4000
# A directory's findings and a run's failing tests each wait behind their own
# disclosure; these bounds only stop a pathological run, and a cut is labelled.
MAX_FINDINGS = 100
MAX_SECTIONS = 50
MAX_LINE = 200

# Vis hosts that predate check verdicts refuse the keyword; the summary reports alone.
_REPORTS_VERDICT = "verdict" in {
    field.name for field in fields(_activity.ActivityPresentation)
}


# Vis hosts before the shared tally and compare blocks show the plain form.
_RICH = hasattr(_activity, "ActivityTally") and hasattr(_activity, "ActivityCompare")
_TRAIL = "trail" in {field.name for field in fields(_activity.ActivitySection)}
_LANGUAGES = {"clojure", "python", "javascript", "typescript"}
_VALUE_LABEL = re.compile(
    r"^(expected|actual|received|form|diff)[ \t]*:[ \t]?(.*)$", re.I
)
# After the values, Lazytest names its diff parts with a heading line of its own.
_VALUE_HEADING = re.compile(r"^([A-Z][A-Za-z ]{1,40}):$")
_VALUE_TONES = {
    "expected": "ok",
    "actual": "error",
    "received": "error",
    "only in first argument": "ok",
    "only in second argument": "error",
}
_MAX_TRAIL = 8


def _sdk(name):
    """The SDK class `name`, read by name: hosts before it do not reach this call."""
    return getattr(_activity, name)


def _files(count):
    """`count` as "1 file" or "7 files"."""
    return f"{count} file" if count == 1 else f"{count} files"


def _artifacts(count):
    """`count` as "1 artifact" or "3 artifacts"."""
    return f"{count} artifact" if count == 1 else f"{count} artifacts"


def _size(count):
    """`count` bytes as a short, readable size."""
    if count < 1000:
        return f"{count} B"
    if count < 1000 * 1000:
        return f"{count / 1000:.1f} kB"
    return f"{count / 1000 / 1000:.1f} MB"


def _duration(ms):
    """`ms` milliseconds as "12 ms" or "1.5 s"."""
    if ms < 1000:
        return f"{ms} ms"
    return f"{ms / 1000:.1f} s"


def _clip(text, limit=MAX_TEXT):
    """`text` without surrounding blank lines, cut at `limit` characters and marked.

    Indentation of the first line stays, so pretty-printed code keeps its shape.
    """
    lines = text.rstrip().splitlines()
    start = next((n for n, line in enumerate(lines) if line.strip()), len(lines))
    body = "\n".join(lines[start:])
    if len(body) <= limit:
        return body
    return body[:limit] + "\n… truncated"


def _count(count, noun):
    """`count` with its noun, as "1 error", "2 errors" or "2 info"."""
    if count == 1 or noun == "info":
        return f"{count} {noun}"
    return f"{count} {noun}s"


def _tally(rows):
    """Non-zero finding counts of `rows` by level, as "2 errors, 1 warning"."""
    counts = {level: sum(1 for row in rows if row.level == level) for level in LEVELS}
    return ", ".join(_count(count, level) for level, count in counts.items() if count)


def _flat(text):
    """`text` on one line: control characters and whitespace runs become one space."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def _line(text, limit=MAX_LINE):
    """`text` as one line a headline or summary can carry, marked when cut."""
    line = _flat(text)
    if len(line) > limit:
        line = line[: limit - 1].rstrip() + "…"
    if len(line.encode("utf-8")) > 512:
        line = line.encode("utf-8")[:509].decode("utf-8", "ignore") + "…"
    return line


def _tail(text, limit=MAX_LINE):
    """`text` as one line that keeps its end, marked at the front when cut.

    A nested test name ends with its own case, which sets it apart from its
    siblings. So a long name loses its outer descriptions first.
    """
    line = _flat(text)
    if len(line) > limit:
        line = "…" + line[len(line) - limit + 1 :].lstrip()
    data = line.encode("utf-8")
    if len(data) > 512:
        line = "…" + data[-509:].decode("utf-8", "ignore")
    return line


def _location(path, line):
    """`path:line`, or whichever of the two is known."""
    if path and line:
        return f"{path}:{line}"
    return path or (str(line) if line else "")


def _checks(label, summary, content, sections=(), *, is_passed):
    """A check's presentation, carrying its verdict to Vis hosts that read one."""
    if not _REPORTS_VERDICT:
        return _activity.ActivityPresentation(label, summary, content, sections)
    verdict = "passed" if is_passed else "failed"
    return _activity.ActivityPresentation(
        label, summary, content, sections, verdict=verdict
    )


def _line_changes(result):
    """The lines formatting changed, as "+14 −9 lines", or empty when none were counted."""
    if not (result.lines_added or result.lines_removed):
        return ""
    return f"+{result.lines_added} −{result.lines_removed} lines"


def _command(result):
    """The command a format or lint ran and who chose it, or nothing when unreported."""
    if not result.command:
        return ()
    chosen = (
        (_activity.ActivityText(f"Chosen by {result.chosen_by}"),)
        if result.chosen_by
        else ()
    )
    return (*_block("Command", shlex.join(result.command), "shell"), *chosen)


def format_presentation(label, result):
    """Presentation for a `FormatResult`: how much formatting changed, in its summary.

    A reader wants to know whether formatting touched anything and how much, so
    the summary counts files and changed lines. The formatted text and the file
    list stay in the result that a model reads. The activity repeats neither. It
    shows the command that ran, when the extension reports one.
    """
    return _activity.ActivityPresentation(
        label, _format_summary(result), _command(result)
    )


def _format_summary(result):
    """What formatting changed, on one line."""
    lines = _line_changes(result)
    counted = f" ({lines})" if lines else ""
    changed = len(result.changed)
    files = changed + len(result.unchanged)
    if not files:
        if lines:
            return f"reformatted{counted}"
        return "already formatted" if result.source else "nothing to format"
    if not changed:
        return f"{_files(files)} already formatted"
    where = f"{changed} of {_files(files)}" if files > changed else _files(changed)
    if result.is_written:
        return f"{where} reformatted{counted}"
    verb = "needs formatting" if changed == 1 else "need formatting"
    return f"{where} {verb}{counted}"


def _findings(rows, directory=""):
    """`rows` as a findings table. Within `directory`, a file is named alone."""
    shown = rows[:MAX_FINDINGS]
    table = _activity.ActivityTable(
        ("Location", "Level", "Rule", "Message"),
        tuple(
            (
                _location(
                    posixpath.basename(row.path) if directory else row.path, row.line
                ),
                row.level,
                row.rule,
                row.message,
            )
            for row in shown
        ),
    )
    if len(shown) == len(rows):
        return (table,)
    note = f"Showing the first {len(shown)} of {len(rows)} findings."
    return (table, _activity.ActivityText(note))


def _directory_section(directory, rows):
    """One directory's findings, with its own counts in the summary."""
    files = sorted({row.path for row in rows})
    where = posixpath.basename(files[0]) if len(files) == 1 else _files(len(files))
    return _activity.ActivitySection(
        _line(directory),
        _line(f"{_tally(rows)} in {where}"),
        _findings(rows, directory),
    )


def lint_presentation(label, result):
    """Presentation for a `LintResult`, its findings grouped by directory.

    Each directory is a section whose summary carries its own counts, so a reader
    sees where the findings are before opening any of them. Findings in a single
    directory need no grouping and form one table. The command that ran follows
    the findings, when the extension reports one.
    """
    command = _command(result)
    if result.is_clean:
        checked = f" in {_files(result.files)}" if result.files else ""
        return _checks(label, f"no findings{checked}", command, is_passed=True)
    return _found(label, result, command)


def _found(label, result, after=()):
    """The findings of a lint or syntax result that is not clean, then `after`."""
    rows = result.diagnostics
    flagged = len({row.path for row in rows})
    where = (
        f"{flagged} of {_files(result.files)}"
        if result.files > flagged
        else _files(flagged)
    )
    summary = f"{_tally(rows)} in {where}"
    groups = {}
    for row in rows:
        groups.setdefault(posixpath.dirname(row.path) or ".", []).append(row)
    if len(groups) == 1:
        return _checks(label, summary, (*_findings(rows), *after), is_passed=False)
    directories = sorted(groups)
    sections = tuple(
        _directory_section(directory, groups[directory])
        for directory in directories[:MAX_SECTIONS]
    )
    content = ()
    if len(directories) > MAX_SECTIONS:
        note = f"Showing the first {MAX_SECTIONS} of {len(directories)} directories."
        content = (_activity.ActivityText(note),)
    return _checks(label, summary, (*content, *after), sections, is_passed=False)


def syntax_presentation(label, result):
    """Presentation for a `SyntaxResult`: the sources that do not parse, by directory.

    Each source that does not parse shows the first error its parser reported,
    grouped like lint findings. A clean verdict counts the files the parser read.
    """
    if result.is_clean:
        checked = f" in {_files(result.files)}" if result.files else ""
        return _checks(label, f"no syntax errors{checked}", (), is_passed=True)
    return _found(label, result)


def _test_counts(result):
    """The run's non-zero counts, failures first as runners print them."""
    counts = (
        (result.failed, "failed"),
        (result.passed, "passed"),
        (result.skipped, "skipped"),
    )
    said = ", ".join(f"{count} {word}" for count, word in counts if count)
    return said or "no tests ran"


def _values(message):
    """The lines of `message` before its first label, and each labelled value.

    A runner writes the values of a failed check as `Expected: ...` and
    `Actual: ...` lines. A line without a label continues the value above it.
    """
    before, rows = [], []
    for line in message.splitlines():
        found = _VALUE_LABEL.match(line.strip())
        heading = rows and _VALUE_HEADING.match(line.strip())
        if found:
            rows.append((found[1].lower(), [found[2]]))
        elif heading:
            rows.append((heading[1].lower(), []))
        elif rows:
            rows[-1][1].append(line)
        else:
            before.append(line)
    values = [
        (label, textwrap.dedent("\n".join(lines)).strip("\n").rstrip())
        for label, lines in rows
    ]
    return "\n".join(before).strip(), [(label, text) for label, text in values if text]


def _named(test):
    """The headline and the trail of nested test name `test`.

    The headline is the case itself. The outer descriptions go to the trail,
    which a host shows dim and cuts first.
    """
    parts = [part.strip() for part in test.split(" › ") if part.strip()]
    if not _TRAIL or len(parts) < 2:
        return _tail(test), ()
    trail = tuple(_line(part, 128) for part in parts[:-1])[-_MAX_TRAIL:]
    return _tail(parts[-1]), trail


MAX_REASON = 80


def _rich_details(message, language):
    """The reason of one failure for its summary, and its blocks.

    A runner can put any text first, such as a whole result map. When labelled
    values follow and the first line is no short reason, the first value is the
    reason and the first line is shown whole, as code.
    """
    before, values = _values(message)
    reason, _, rest = before.partition("\n")
    if values and (not reason.strip() or len(_flat(reason)) > MAX_REASON):
        label, text = values[0]
        said, rest = f"{label.capitalize()}: {text.partition(chr(10))[0]}", before
    else:
        said = reason
    content = []
    if rest.strip():
        content.append(_activity.ActivityCode(_clip(textwrap.dedent(rest)), language))
    if values:
        rows = tuple(
            _sdk("ActivityCompareRow")(
                label, _clip(text), _VALUE_TONES.get(label, "idle"), language
            )
            for label, text in values[:16]
        )
        content.append(_sdk("ActivityCompare")(rows))
    return said.strip(), tuple(content)


def _failure_section(failure, language=None):
    """One failing test: its file and why on one line, the details behind it.

    The first line of the message is the reason, and it already sits in the
    summary. So the section holds only what follows it, such as the expected and
    actual values. A reason too long for the summary is shown whole. Hosts with
    compare blocks show the values side by side, under their labels.
    """
    message = textwrap.dedent(failure.message).strip()
    reason, _, details = message.partition("\n")
    rich = ()
    if _RICH:
        reason, rich = _rich_details(message, language)
    # The row is narrow, and the file name is the part of a path that a reader
    # needs there. The whole path stays one press away, in the details.
    location = _location(failure.path, failure.line)
    named = _location(posixpath.basename(failure.path), failure.line)
    said = " · ".join(part for part in (named, reason.strip()) if part)
    summary = _line(said)
    if _RICH:
        # A cut reason without values is shown whole; values show it themselves.
        long = summary != _flat(said) and not any(
            isinstance(block, _sdk("ActivityCompare")) for block in rich
        )
        content = (_activity.ActivityCode(_clip(message), language),) if long else rich
    elif summary != _flat(said):
        content = (_activity.ActivityCode(_clip(message)),)
    elif details.strip():
        content = (_activity.ActivityCode(_clip(textwrap.dedent(details))),)
    else:
        content = ()
    if location != named:
        content = (_activity.ActivityText(location), *content)
    headline, trail = _named(failure.test)
    headline = headline or _line(failure.path) or "Unnamed test"
    if trail:
        return _sdk("ActivitySection")(
            headline, summary or "no message", content, trail=trail
        )
    return _activity.ActivitySection(headline, summary or "no message", content)


def _counts_tally(result):
    """The counts of a run as one tally bar, or nothing when no test ran."""
    segments = tuple(
        _sdk("ActivityTallySegment")(word, count, tone)
        for count, word, tone in (
            (result.passed, "passed", "ok"),
            (result.failed, "failed", "error"),
            (result.skipped, "skipped", "idle"),
        )
        if count
    )
    if not segments:
        return ()
    total = result.total if result.total >= sum(s.count for s in segments) else None
    return (_sdk("ActivityTally")(segments, total),)


def _coverage_said(coverage):
    """`87.3% of 563 expressions, 71.4% of 42 branches`, or that nothing was measured."""
    if not coverage.total:
        return f"no {coverage.unit} measured"
    said = f"{coverage.percent:.1f}% of {coverage.total} {coverage.unit}"
    if coverage.branches_total:
        noun = "branch" if coverage.branches_total == 1 else "branches"
        said += f", {coverage.branch_percent:.1f}% of {coverage.branches_total} {noun}"
    return said


def _coverage_content(coverage):
    """The least covered files as a table, and the report that the run wrote."""
    content = []
    branches = any(row.branches_total for row in coverage.files)
    if coverage.files:
        rows = tuple(
            (row.path, f"{row.percent:.1f}%", f"{row.covered}/{row.total}")
            + ((f"{row.branches_covered}/{row.branches_total}",) if branches else ())
            for row in coverage.files[:MAX_ROWS]
        )
        columns = ("File", "Covered", coverage.unit.capitalize())
        content.append(
            _activity.ActivityTable(columns + (("Branches",) if branches else ()), rows)
        )
        if len(coverage.files) > MAX_ROWS:
            content.append(
                _activity.ActivityText(
                    f"Showing the {MAX_ROWS} least covered of {_files(len(coverage.files))}."
                )
            )
    if coverage.report:
        content.append(_activity.ActivityText(f"Report: {coverage.report}"))
    return content


def _gap_section(row):
    """The places of one file that the tests never ran, in line order."""
    shown = row.gaps[:MAX_FINDINGS]
    rows = tuple(
        (
            f"{gap.line}-{gap.end_line}"
            if gap.end_line > gap.line
            else str(gap.line or ""),
            gap.kind,
            _line(gap.detail),
        )
        for gap in shown
    )
    content = []
    content.append(_activity.ActivityTable(("Line", "Kind", "Never ran"), rows))
    if len(row.gaps) > len(shown):
        content.append(
            _activity.ActivityText(
                f"Showing the first {len(shown)} of {len(row.gaps)} gaps."
            )
        )
    summary = f"{_count(len(row.gaps), 'gap')} · {row.percent:.1f}% covered"
    return _activity.ActivitySection(row.path, summary, tuple(content))


def test_presentation(label, result):
    """Presentation for a `TestResult`, one section per failing test.

    A passing run's own output only repeats its counts. So the output appears
    only for a failed run that named no failing test, where it is the evidence.
    A run with coverage adds the share to the summary, a table of the least
    covered files, and one section for each file with the places that never ran.
    """
    # The host shows the time of each activity, so the summary does not repeat it.
    summary = _test_counts(result)
    shown = result.failures[:MAX_SECTIONS]
    language = result.language if result.language in _LANGUAGES else None
    sections = tuple(_failure_section(failure, language) for failure in shown)
    content: list[_activity.ActivityBlock] = (
        list(_counts_tally(result)) if _RICH else []
    )
    if len(shown) < len(result.failures):
        note = (
            f"Showing the first {len(shown)} of {len(result.failures)} failing tests."
        )
        content.append(_activity.ActivityText(note))
    elif not result.failures and not result.is_passed and result.output:
        content.append(_activity.ActivityCode(_clip(result.output)))
    coverage = result.coverage
    if coverage is not None:
        summary += f" · {_coverage_said(coverage)}"
        content += _coverage_content(coverage)
        gapped = [row for row in coverage.files if row.gaps]
        sections += tuple(_gap_section(row) for row in gapped[:MAX_ROWS])
    return _checks(label, summary, tuple(content), sections, is_passed=result.is_passed)


def build_presentation(label, result):
    """Presentation for a `BuildResult`."""
    seconds = result.duration_ms / 1000
    if not result.is_built:
        summary = f"build failed in {seconds:.1f} s"
    elif result.artifacts:
        summary = f"{_artifacts(len(result.artifacts))} in {seconds:.1f} s"
    else:
        summary = f"nothing to build in {seconds:.1f} s"
    content = []
    if result.artifacts:
        rows = tuple(
            (artifact.path, artifact.kind, _size(artifact.size_bytes))
            for artifact in result.artifacts[:MAX_ROWS]
        )
        content.append(_activity.ActivityTable(("Artifact", "Kind", "Size"), rows))
    if result.diagnostics:
        rows = tuple(
            (
                f"{row.path}:{row.line}" if row.path else str(row.line),
                row.level,
                row.message,
            )
            for row in result.diagnostics[:MAX_ROWS]
        )
        content.append(_activity.ActivityTable(("Location", "Level", "Message"), rows))
    elif not result.artifacts and result.output:
        content.append(_activity.ActivityText(_clip(result.output)))
    return _activity.ActivityPresentation(label, summary, tuple(content))


def _block(heading, text, language=None):
    """`text` as code under its `heading`, or nothing when there is no text."""
    if not text.strip():
        return ()
    return (
        _activity.ActivityHeading(heading),
        _activity.ActivityCode(_clip(text), language),
    )


def _repl_summary(result):
    """How an evaluation ended, on one line: error or value, time and repairs."""
    took = _duration(result.duration_ms)
    if result.repairs:
        took += f" after {_count(len(result.repairs), 'repair')}"
    error = result.error.strip()
    value = result.value.strip()
    if error:
        said = f"failed in {took} · {error.splitlines()[0]}"
    elif value and "\n" not in value and len(value) <= 80:
        said = f"returned {value} in {took}"
    elif "\n" in value:
        said = f"returned a {len(value.splitlines())}-line value in {took}"
    elif value:
        said = f"returned a value in {took}"
    else:
        said = f"finished in {took}"
    return _line(said)


def repl_presentation(label, result):
    """Presentation for a `ReplResult`, in the order a reader follows an evaluation.

    The evaluated code comes first, then the repairs made to it before it ran,
    what it printed, its error and its value. Each appears under its own
    heading, and only when there is something to show. Code and value keep the
    pretty-printing that the language extension gave them.
    """
    content = (
        *_block("Code", result.code, result.language),
        *_block("Repairs", "\n".join(result.repairs)),
        *_block("Output", result.output),
        *_block("Error", result.error),
        *_block("Value", result.value, result.language),
    )
    return _activity.ActivityPresentation(label, _repl_summary(result), content)


def session_presentation(label, session):
    """Presentation for a `ReplSession`: the REPL and what happened, on one line.

    The detail already says what happened, so it is the summary, not a preview
    that repeats it. A session without a detail reads as its state.
    """
    happened = session.detail or ("running" if session.is_running else "not running")
    return _activity.ActivityPresentation(label, _line(f"{session.id} · {happened}"))


def code_argument(language):
    """A `describe` callback showing the `code` argument of an evaluation call.

    Pass it to `activity` for a REPL binding, so the running row and a failed
    call still show the code the evaluation was given.

    Args:
        language: Language the code is written in, for highlighting.
    """

    def describe(args, kwargs):
        code = kwargs.get("code")
        if not isinstance(code, str):
            code = next((arg for arg in args if isinstance(arg, str)), "")
        return _block("Code", code, language)

    return describe


def renderer(label, build, *, describe=None):
    """A render callback showing `build(result)`, or the error when one is raised.

    Args:
        label: Headline for the binding, in capitalized English.
        build: Function turning the result into an `ActivityPresentation`.
        describe: Optional function of the call's `args` and `kwargs`. It
            returns blocks that show what the call was given. They appear while
            the call runs, and above the error when it fails.

    Returns:
        A callback for `_activity.Activity(render=...)`.
    """

    def given(args, kwargs):
        if describe is None:
            return ()
        return tuple(describe(tuple(args or ()), dict(kwargs or {})))

    def render(*, phase, args=(), kwargs=None, result=None, error=None, **_):
        if phase == "success" and result is not None:
            return build(result)
        if phase == "failure":
            detail = _clip(str(error), 1000) if error else "no detail"
            content = given(args, kwargs)
            if content:
                content += (
                    _activity.ActivityHeading("Error"),
                    _activity.ActivityCode(detail),
                )
            else:
                content = (_activity.ActivityText(detail),)
            return _activity.ActivityPresentation(label, "failed", content)
        if phase == "start":
            content = given(args, kwargs)
            if content:
                return _activity.ActivityPresentation(label, "running", content)
        return None

    return render


def activity(label, build, *, show_start=True, describe=None):
    """A complete `_activity.Activity` for a language binding. See `renderer`."""
    return _activity.Activity(
        label=label,
        render=renderer(label, build, describe=describe),
        show_start=show_start,
    )
