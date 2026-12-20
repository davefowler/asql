# ASQL documentation

The source of the docs site (mkdocs-material). The pages and their order are
the `nav` of `mkdocs.yml` at the repository root; a page left out of it fails
the build.

- `just docs` serves the site with reload; `just docs-build` builds it into
  `./site` with `mkdocs build --strict` (what CI runs).
- ` ```asql-play ` blocks are runnable examples: `tests/test_docs_examples.py`
  compiles each one and `tests/test_docs_execute.py` runs it on DuckDB.
  ` ```asql ` blocks are snippets and are not compiled, except in `spec.md`,
  where `tests/test_spec_examples.py` checks every one.
- `<!-- asql:... -->` markers are filled from the registry at build time
  (`macros.py`); `AGENTS.md` lists them.
- `style_guide.md` is the style of the examples.
- `spec_future.md` and `playground.md` are kept in the repository and left
  out of the site (`exclude_docs` in `mkdocs.yml`).
