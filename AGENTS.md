# vis-lang-interface guidance

Shared Python contract for language extensions; Vis has no language contract.

## Invariants

- Result types are frozen dataclasses with `Annotated` fields; `extension.py` registers the contract but serves no tools.
- Use the language's own parser for verdicts. No Clojure, JVM, local parser or tree-sitter.

## Decide

- Add a result field -> bump every extension that returns it.
- Rename a field -> only for an intentional break.
- Export a method -> set an explicit Activity presentation with a capitalized English label.
- Quick local read -> use `show_start=False`.

## Commands

- Format and lint -> ruff.
- Test from the repo root -> `vis-agent python -m pytest tests -q`.
