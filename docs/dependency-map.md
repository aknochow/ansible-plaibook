---
type: Reference
title: Dependency map
description: The pins between plaibook, the provider collections, the Python SDKs, and OpenShell. Update the row in the same commit as the pin.
tags: [dependencies, pins, collections]
status: stable
---

# Dependency map

This file is the source of truth for how plaibook pins the provider
collections and their Python SDKs. A separate checkout of one of those
collections is not a pin. `plai review` installs the commit named in
[`collections-requirements.yml`](../collections-requirements.yml).

When a pin changes, update the matching row in the same commit. Do not
copy this matrix into another repository. Link here. Two copies drift,
and a drifted pin is how a review starts calling a module argument that
no longer exists.

`scripts/test_dependency_map.py` fails when a collection SHA, a hashed
SDK version, or a review-workflow pin is missing from this file.

## Projects

| Project | Repository | Role |
|---|---|---|
| plaibook | [ansible-plaibook](https://github.com/aknochow/ansible-plaibook) | The review playbook and the `plai` / `plaibook` package. It consumes the collections below. They do not depend on it. |
| aknochow.claude | [ansible-claude](https://github.com/aknochow/ansible-claude) | Claude module. Pins the Anthropic and Claude Agent SDKs. |
| aknochow.gemini | [ansible-gemini](https://github.com/aknochow/ansible-gemini) | Gemini module. Pins `google-genai`. |
| aknochow.openai | [ansible-openai](https://github.com/aknochow/ansible-openai) | OpenAI-compatible chat module. Pins the `openai` SDK. |
| aknochow.xai | [ansible-xai](https://github.com/aknochow/ansible-xai) | xAI chat module. Pins `xai-sdk`. |
| aknochow.openshell | [ansible-openshell](https://github.com/aknochow/ansible-openshell) | Sandbox lifecycle and the SSH proxy. Pins the `openshell` Python SDK. |

The provider collections do not import each other. Plaibook composes
them with ordinary Ansible primitives. OpenShell does not import a
provider collection, and a provider collection does not import OpenShell.

## Rules

1. Change collection code in that collection's repository. After the
   merge, move only that collection's SHA in
   `collections-requirements.yml` to the merge commit. The SHA has to
   be an ancestor of the collection's default branch. Galaxy clones
   the default branch, then checks out the SHA.
2. `scripts/bump_collection_pins.py` and
   `.github/workflows/bump-collection-pins.yml` float aknochow
   collection SHAs to the default branch. They leave
   ansible-collections release SHAs on the tagged commit. A moved SHA
   also moves in this map and in the `ALLOWED_SHA` fetch guard of
   `scripts/test_openshell_collection_pin.py`, in the same signed
   plai-crew commit.
3. A Python SDK that plaibook installs at runtime comes from
   `plaibook/hashed/*-requirements.txt` (`pip install --require-hashes`).
   The exact version has to satisfy the range in the collection
   `requirements.txt` at the SHA in rule 1. Regenerate with
   `./scripts/compile-hashed-sdks.sh` after editing the matching
   `plaibook/hashed/*.in` file.
4. The execution environment installs
   `execution-environment-requirements.txt` with
   `pip install --require-hashes`. Direct pins are
   `execution-environment-requirements.in`. That file is not
   `plaibook/hashed`. Rebuild it with the `uv pip compile` command in
   its header when a pin changes. An image pin has to satisfy the
   collection range at the SHA in rule 1. The provider SDK pins in
   the image and in `plaibook/hashed` are the same version:
   `scripts/test_sdk_pins_match_image.py` fails when they differ, so a
   bump to one moves the other in the same pull request. Dependabot
   ignores these SDKs and openshell. `bump-provider-sdks.yml` runs
   `scripts/bump_provider_sdks.py` every Monday and opens one plai-crew
   pull request that moves the image pins, the hashed pins and this
   map together. The script and the tests run in a job with no
   credentials. A second job takes only the files the script owns from
   that job's artifact and commits them through the GitHub API, so the
   commit is signed.
5. OpenShell is three pins. The Python SDK, the gateway installer, and
   the sandbox image move separately. Matching the SDK to the gateway's
   major version is required. Copying one version number onto the
   other two is not.
6. The GitHub review check is two SHAs. `pull_request_target` reads
   the caller from the default branch. Update the inner checkout first,
   merge that, then point the caller at that merge commit. Do not pass
   `@main`. See [GitHub plaibook review check](github-review-check.md).
7. Sibling collection CI calls
   `collection-ci.yml@main`. That ref floats. The review check must
   not.

## Collection git pins

Recorded in `collections-requirements.yml`. `version` is a full commit
SHA.

| Id | Collection | SHA | Which change |
|---|---|---|---|
| `collection.openshell` | ansible-openshell | `1350ea95180da8a128663252c72a1c356c364a64` | ansible-openshell #49. Its development lock tests SDK 0.1.11. SDK range is still `openshell>=0.1.3,<0.2` from #36. |
| `collection.claude` | ansible-claude | `822ab3a9b400e18a0f89cccb131dc698a62edcaf` | ansible-claude #39. `agent` returns `rate_limit` and `limit_reached`, which the claude\_cli limit stop reads. SDK pins are still `anthropic` 1.11.0 and `claude-agent-sdk` 0.2.163 from #30. |
| `collection.gemini` | ansible-gemini | `3242c63b1ab50f62336aeb66ae7bbd57901c76cf` | ansible-gemini #29. Lock off published advisories. `google-genai` 2.27.0 is still the pin from #22. |
| `collection.openai` | ansible-openai | `136ca89afc96ee2a1c23bc66f649373439106b20` | ansible-openai #32. Lock off published advisories. The collection locks `openai` 3.29.0 since #27. |
| `collection.xai` | ansible-xai | `dfbb12ef6b1b93b9f706d198d2e56d206de11e2a` | ansible-xai #3. `agent_family=xai` calls `aknochow.xai.chat`. `xai-sdk` 1.21.0 is the hashed pin. That revision sends `conversation_id` as `x-grok-conv-id`, keeps tool calls on assistant turns, reports `attempts` usage, spends one `timeout` budget across retries, and accepts a response that repeats the same JSON object. |
| `collection.community.general` | community.general | `049524674b13ad9782849c427266935c8ec61954` | Release 13.4.0. Do not float to the default branch. |
| `collection.kubernetes.core` | kubernetes.core | `0f472b53e2ee73e11b5f9067ab0826d76183c157` | Release 6.5.0. Do not float to the default branch. |
| `collection.ansible.posix` | ansible.posix | `e98d9a0756458be1ac710988498000973889075c` | Release 2.2.2. Do not float to the default branch. |

## Python SDK pins

The collection column is `requirements.txt` at the SHA above. The
hashed column is what `pip install --require-hashes` installs. The
hashed version has to fall inside the collection range. A newer
hashed version than the collection allows is a broken pin, not a
head start.

| Id | Package | Collection range | Plaibook range | Hashed install | Hashed file |
|---|---|---|---|---|---|
| `sdk.anthropic` | anthropic | `anthropic[vertex]>=0.84.0` | same floor, via the collection | `anthropic==2.20.0` | `plaibook/hashed/claude-requirements.txt` |
| `sdk.claude-agent` | claude-agent-sdk | `claude-agent-sdk>=0.2.144` | same floor, via the collection | `claude-agent-sdk==0.2.193` | `plaibook/hashed/claude-requirements.txt` |
| `sdk.gemini` | google-genai | `google-genai>=1.0.0` | same floor, via the collection | `google-genai==3.9.0` on Python 3.11+, `google-genai==2.27.0` on 3.10 | `plaibook/hashed/gemini-requirements.txt` |
| `sdk.openai` | openai | `openai>=1.58.0` | same floor, via the collection | `openai==3.68.0` | `plaibook/hashed/openai-requirements.txt` |
| `sdk.openshell` | openshell | `openshell>=0.1.3,<0.2` | `openshell>=0.1.3,<0.2` in `pyproject.toml` and `plaibook/openshell_sdk.py` | `openshell==0.1.12` | `plaibook/hashed/openshell-requirements.txt` |

Direct inputs for the hashed files are `plaibook/hashed/*.in`.
`scripts/compile-hashed-sdks.sh` writes the `*-requirements.txt`
files. `uv.lock` pins the same OpenShell version for
the plaibook package itself. google-genai 3.x requires Python 3.11, so
`gemini.in` keeps 2.27.0 behind a `python_version < "3.11"` marker and
the gemini file is compiled with `--universal`.

## OpenShell is three pins

| Id | What it is | Current pin | Where |
|---|---|---|---|
| `sdk.openshell` | Python package imported by the collection and by plaibook | `openshell==0.1.12`, range `openshell>=0.1.3,<0.2` | Hashed file, `plaibook/openshell_sdk.py`, and the collection at `collection.openshell`. |
| `openshell.gateway` | CLI and local gateway the review workflow starts | `OPENSHELL_VERSION=v0.1.12`. Installer source commit `2b9b535669d7348d109ca3193a8114eb30d53435`. sha256 `83d3bdc5ef140ccfa4cdbca02a0777b8754ebf560d44645b626022db975f97d8` | `.github/openshell-pins.env` |
| `openshell.sandbox-image` | Guest image the review runs inside | `ghcr.io/nvidia/openshell-community/sandboxes/base@sha256:aeef1c63f00e2913ea002ccb3aaf925f338b5c5d70e63576f0d95c16a138044e` | `.github/openshell-pins.env` |

`bump-openshell-pins.yml` opens a pull request when OpenShell publishes a release, the SDK moves, or the image moves. It resolves and locks in a job with no credentials. A second job commits only the files the bump script owns, through the GitHub API, so the commit is signed. The OpenShell smoke check starts that gateway and a sandbox, with no secrets. After a merge, `scripts/move_review_pin.py` moves `review.checkout` and then `review.caller`, in two pull requests. That step stays manual, because a bot that edits those pins would need permission to edit workflow files.

The gateway and the Python SDK share a major version (`0.1`). They do
not share a patch number. Bumping the SDK does not by itself
move the installer or the image digest.

The image lock pins `openshell==0.1.12`. That matches the plaibook
hashed install and the collection range at `collection.openshell`.

## Execution environment pins

`execution-environment.yml` installs
`execution-environment-requirements.txt`. These are the direct pins in
`execution-environment-requirements.in`, next to the runtime hashed
install. They have to match for the image's Python (3.12).
`ensure_provider_sdk` replaces any other version with the hashed pin,
and in the image that install runs as a non-root uid against
root-owned site-packages. `scripts/test_sdk_pins_match_image.py`
compares the two files and `uv.lock`.

| Package | Image pin | Runtime hashed install |
|---|---|---|
| anthropic | `anthropic[vertex]==2.20.0` | `anthropic==2.20.0` |
| claude-agent-sdk | `claude-agent-sdk==0.2.193` | `claude-agent-sdk==0.2.193` |
| google-genai | `google-genai==3.9.0` | `google-genai==3.9.0` (2.27.0 on Python 3.10) |
| openai | `openai==3.68.0` | `openai==3.68.0` |
| xai-sdk | `xai-sdk==1.21.0` | `xai-sdk==1.21.0` |
| openshell | `openshell==0.1.12` | `openshell==0.1.12` |

The base image, `registry.access.redhat.com/hi/python:3.12-builder`, is
pinned by its index digest in `execution-environment.yml` and quoted in
`scripts/test_ee_image.py`. `bump-ee-base.yml` moves both with
`scripts/bump_ee_base.py` once Red Hat's signature on the new digest
verifies, and opens the pull request as plai-crew. The check runs in
a job with no credentials. A second job commits the two files through
the GitHub API, so the commit is signed.

`plai review --ee` adds no pin. Its default image is
`ghcr.io/aknochow/plaibook-ee:<plaibook version>`, computed from
`plaibook.__version__`, which is the image built from the same release.
A release's digest does not exist until it is published, so the package
cannot record it, so `plai` verifies the signature with `cosign` and runs
the verified digest. `--ee-image` takes a digest. See
[Execution environment](execution-environment.md#which-image).
`ansible-navigator` and `cosign` are host tools the operator installs. They
are not plaibook dependencies.

## Review workflow pins

| Id | What | SHA | Where |
|---|---|---|---|
| `review.caller` | `plai-review.yml` calls the reusable workflow | `0ec61fb85b0ed4c009ebcf380bff481f2db27494` | `.github/workflows/plai-review.yml` `uses:` |
| `review.checkout` | Both checkouts inside the reusable workflow | `93fc8fcfc1a0386721f00a4f8c17b33aaca5f1c6` | `.github/workflows/plai-review-run.yml` `ref:` |

Move `review.checkout` first. Then set `review.caller` to the commit
that contains those checkout refs. The caller file on the default
branch is the one `pull_request_target` runs. Do not point the caller
at a commit whose workflow still checks out the previous tree.
`93fc8fcfc1a0386721f00a4f8c17b33aaca5f1c6` is the commit tagged
`v0.1.36`, the merge of the 0.1.36 release pull request. It includes
the review gate fix that ignores the review workflow's own empty suite.
`review.caller` is `0ec61fb85b0ed4c009ebcf380bff481f2db27494`.
That commit's workflow file still checks out `efe722f`, the previous
`review.checkout`. Reviews keep running `efe722f` until a follow-up
pull request moves `review.caller` to the merge of this change.
Dependabot ignores `plai-review-run.yml` in `.github/dependabot.yml`:
it would otherwise propose every new main commit as the caller, out
of this order. `scripts/move_review_pin.py` moves both pins.

## CI edges

| Id | From | To | Ref |
|---|---|---|---|
| `ci.collection` | ansible-claude, ansible-gemini, ansible-openai, ansible-openshell | `ansible-plaibook/.github/workflows/collection-ci.yml` | `@main` (floats) |
| `ci.review` | those same repositories, when they call the review check | `review.caller` | full SHA, not `@main` |

## What to flag

A dependency watcher should open a bump when any of these is true:

- A hashed `==` version does not satisfy the collection range at that collection's SHA.
- An aknochow collection SHA is not an ancestor of the collection's default branch.
- An ansible-collections SHA no longer matches the release named in its comment.
- The OpenShell Python SDK and `openshell.gateway` are on different major versions.
- `review.caller` moved without `review.checkout`, or the caller is `@main`.
- An image pin in `execution-environment-requirements.in` does not satisfy the collection range. A difference from the runtime hashed install already fails `scripts/test_sdk_pins_match_image.py`.
