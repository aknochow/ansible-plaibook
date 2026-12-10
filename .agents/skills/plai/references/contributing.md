# Changing plaibook itself

Read this only inside an ansible-plaibook checkout.

1. Read `AGENTS.md` and `CONTRIBUTING.md` first. They set branch names,
   commit trailers and the tests to run.
2. Run plai from the checkout: `uv sync --extra dev`, then `uv run plai ...`
   if `.venv` is not on PATH.
3. `plai review` uses the installed `review.yml`. To test this checkout's
   playbook, pass `--root .`.
4. Tests:

   ```bash
   uv run pytest
   uv run ruff check
   uv run ansible-lint --offline
   uv run ./scripts/run_playbook_tests.sh
   ```

5. Before asking for a merge, review your own change twice, after the
   user agrees to the cost:

   ```bash
   plai review --commit --sha origin/main..HEAD --json
   plai review <org>/<repo>/<N> --json
   ```

6. Run `git fetch origin main` before reviewing a branch. A stale `main`
   makes a wrong diff.

This skill's source is `.agents/skills/plai/`. Edit it there. `plai skill`
and the installed copies come from the released package.
