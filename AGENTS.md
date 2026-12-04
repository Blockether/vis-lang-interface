# vis-lang-interface guidance

Shared Python contract for language extensions; Vis has no language contract.

## Invariants

- Use the language's own parser for verdicts. No Clojure, JVM, local parser or tree-sitter.

## Decide

- Add a result field -> bump every extension that returns it.
- Rename a field -> only for an intentional break.
- Quick local read -> use `show_start=False`.

## Commands

- Format and lint -> ruff.
- Test from the repo root -> `vis-agent python -m pytest tests -q`.
