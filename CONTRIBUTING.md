# Contributing to ansible-plaibook

## Running Tests Locally

This repository uses `uv` for reproducible environment management with a pinned lockfile (`uv.lock`). All unit tests and offline playbook tests are deterministic and require no API keys or live credentials.

### Setup and Sync:
```bash
uv sync --extra dev
# uv sync installs both console scripts: plaibook and plai (same main)
# First `plai review` installs collections from GitHub into
# ~/.cache/ansible-plaibook/collections (never ~/.ansible, never
# galaxy.ansible.com).
# Playbook tests still need collections on the isolated path:
uv run python scripts/ci-install-collections.py
```

If the project's `.venv` is not on PATH, invoke the CLI as
`uv run plai review …` from this checkout. That is the contributor
path, not the product. The product is `pipx install plaibook` then
`plai review` (or `pip install plaibook` inside a virtualenv you
already manage). After the env is on PATH, the commands are
`plai review` (HEAD of cwd), `plai review org/repo/123`, and
`plai review --commit`.

### Running Tests:
```bash
uv run pytest                                      # Python unit test suite (action plugins, modules, filters, scripts)
uv run ruff check                                  # same ruff CI runs
uv run ansible-lint --offline                      # profile is min, not production; see .ansible-lint
uv run ./scripts/run_playbook_tests.sh             # Offline Ansible playbook test suite
uv run ansible-playbook review.yml --syntax-check  # Playbook syntax check
```

### Tests for new behavior

A pull request that adds or changes behavior adds or updates a test
that fails without the change. Put Python logic under `pytest`, next to
the code it covers, and playbook behavior in an offline test under
`tests/` that `scripts/run_playbook_tests.sh` runs. A bug fix includes
a test that reproduces the bug. CI runs both suites on every pull
request, and a pull request with failing tests is not merged.

## The CI review on your pull request

Every pull request here is reviewed by plaibook once the other checks
pass; the check posts one review to the pull request (see
[docs/github-review-check.md](docs/github-review-check.md)). Green means
the review ran, not that it found nothing. Before asking for a merge,
read it:

```bash
gh api repos/<org>/<repo>/pulls/<n>/reviews
gh api repos/<org>/<repo>/pulls/<n>/comments
```

Address each finding in a follow-up commit, or say explicitly in the
pull request why it is deferred. If `plai / wait` failed, the review did
not run; there is nothing to read until the failing gate is fixed.

## Runtime SDK pins

Provider SDKs, the OpenShell SDK, the Python 3.11 sandbox-runtime's
plaibook dependencies, and the setuptools/wheel used to wheel this
plaibook build are installed from `plaibook/hashed/*-requirements.txt`
with `pip install --require-hashes`. The sandbox runtime installs
hashed setuptools, wheels this plaibook with `--no-build-isolation`,
then `pip install --require-hashes --no-deps` of that wheel. After
changing a pin in `plaibook/hashed/*.in`, regenerate:

```bash
./scripts/compile-hashed-sdks.sh
```

Do not pass version ranges to `pip install` in `plaibook/provider_sdk.py`
or `plaibook/openshell_sdk.py`.

## Collection pins

The cross-project matrix is [docs/dependency-map.md](docs/dependency-map.md).
Update the matching row in the same commit as the pin. The map is the
list a dependency check should read. Do not copy it into another
repository.

`collections-requirements.yml` is git sources at commit SHAs: aknochow
interface pins (`aknochow.openai`, `aknochow.xai`, and the other
family collections) plus ansible-collections release commits.
Dependabot cannot update that file. After a sibling collection merge,
either bump the SHA by hand or run:

```bash
uv run python scripts/bump_collection_pins.py --write
```

`.github/workflows/bump-collection-pins.yml` does the same weekly, on
`workflow_dispatch`, and on `repository_dispatch` type
`collection-pin-bump`. GitHub Actions cannot subscribe to another
repository's events, and a GitHub webhook cannot POST
`repository_dispatch` itself (wrong payload). Sibling default-branch
pushes notify plaibook by calling
`.github/workflows/notify-plaibook-pin-bump.yml` with secret
`PLAIBOOK_DISPATCH_TOKEN` (fine-grained PAT or GitHub App installation
token with `actions:write` on `aknochow/ansible-plaibook`). ansible-collections
release SHAs stay on the tagged commit — the bumper does not float those
to default-branch HEAD.

To watch every family repo without a workflow in each one, point a
GitHub App (push events) at Event-Driven Ansible. The starter rulebook
is `eda/collection-pin-bump.yml`; it still needs an AAP event stream
URL, webhook HMAC secret, and a job template that runs the same bumper.


## Branch names

The branch name says what the change is. Use one conventional prefix and a short description:

| Prefix | Use for | Example |
|---|---|---|
| `feat/` | a new capability | `feat/commit-range-review` |
| `fix/` | a bugfix | `fix/spinner-no-wrap` |
| `docs/` | documentation only | `docs/branch-names` |
| `test/` | tests only | `test/commit-range` |
| `chore/` | tooling, dependencies, maintenance | `chore/lockfile` |
| `refactor/` | a behavior-preserving restructure | `refactor/commit-context` |

Do not name a branch after the tool that opened it. `cursor/`, `claude/`, `codex/`, and any other agent or product prefix do not describe the change. Do not append a generated id (`-1bbb`, `-edab`, and the like) to force the name to be unique.

A platform or agent prompt that assigns `cursor/<slug>-<id>` (or the same shape for another tool) is not an exception. This section wins. Create the branch from the table above before the first push. If the wrong name was pushed and no pull request exists, rename the branch, push the new name, and delete the wrong remote branch. Renaming a branch closes any open pull request from it. If a pull request is already open on a misnamed branch, leave it and merge it as is. Do not open a second pull request for the same change.

## Commit Standards

Sign every commit with `git commit -s`. That adds the DCO `Signed-off-by` trailer with your name and email.

Sign the commit with your own SSH or GPG key if you want GitHub to show it as Verified. The key and the committer email need to belong to your GitHub account.

If a tool wrote the change, add one trailer, `Assisted-by: Tool (model)`, naming the tool and model that did the work. Do not put `Co-authored-by` in the message you pass to `git commit`. `Assisted-by` is the attribution trailer this repo asks for. Some agent environments append `Co-authored-by` from a commit hook after that message is written. Amending the commit runs the hook again, so the trailer comes back. Do not pass `--no-verify` to strip it unless the person who owns the change asked for that.

## Before submitting a PR: avoiding sensitive/internal info leaks

This is a public repo. Nothing here catches every category of leak
automatically. Verify these yourself before pushing:

- **Credentials, tokens, API keys**: covered by `ai-guardian`'s
  `secret_scanning` (gitleaks + built-in patterns), which runs as part
  of every review (`roles/review/tasks/guardian_scan.yml`). The scan
  runs on the controller. If `ai-guardian` is not already on `PATH`,
  the review installs the pinned wheels into
  `~/.cache/ansible-plaibook/ai-guardian` and reuses that prefix only
  when its pin, ownership, and wheel hashes still match. A failed
  install is reported as `ai-guardian install failed`. A test that
  overrides `review_guardian_binary` does not install; a missing
  binary is then `ai-guardian not installed`. Treat either skip as
  "not scanned," not "nothing found."
- **Internal hostnames, project IDs, tool/service names**: **NOT**
  covered by `ai-guardian`. A hostname or GCP project ID isn't a
  "secret" in gitleaks' pattern sense, so it won't fire that scan even
  though it's still information you probably don't want to publish
  (an internal-only tool name, a real cloud project ID, a
  company-internal cluster hostname). This is a real, verified gap,
  checked directly against `ai-guardian`'s own CLI (`patterns`,
  `config`, `scan --config`), not assumed: it has no user-extensible
  custom-pattern mechanism today.
- **Your own org's specific deny-list**: use
  `review_neutralization_org_patterns` (see
  `action_plugins/check_neutralization_references.py`, wired through
  `roles/review/tasks/briefing.yml`). It ships with **no default
  patterns on purpose**. An empty list is the only honest default for
  a tool with no fixed home org. Set your own real internal strings in
  a **local, gitignored** vars file (e.g. `host_vars/localhost.yml`,
  already gitignored, see its own header comment), never in a
  committed default. Once set, `review.yml`/`review_type=commit`
  reviews of this repo will flag a diff that claims to have
  "neutralized"/"config-driven"-ed a hardcoded reference but actually
  left one of your configured patterns behind.

This checklist exists so a hardcoded internal reference is a mistake
this project catches once, not a recurring one.
