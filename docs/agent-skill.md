---
type: Guide
title: The plai skill for agents
description: How agent CLIs learn to run plai, what the skill contains, how plai skill prints and installs it, and why the skill text is written the way it is.
tags: [skill, agents, cli]
status: stable
---

# The plai skill for agents

The `plai` skill tells an agent CLI (Claude Code, OpenCode, Antigravity,
Codex, Cursor, pi, or a local model behind one of them) how to run
`plai review ... --json` and read the result. There is no MCP server: every
one of those tools loads a skill's `SKILL.md` on demand, and any agent with
a shell can run `plai skill` to print it.

## What it contains

The source is `.agents/skills/plai/` in this repository. Claude Code reads
it through the `.claude/skills/plai` link.

- `SKILL.md`: under 100 lines. When to use plai, six hard rules, the
  commands, the `--json` fields that matter, verdicts and exit codes, and a
  table of reference topics.
- `references/*.md`: one topic each, read only when the task needs it:
  `output`, `notes`, `providers`, `sandbox`, `parallel`, `setup`, `aap`,
  `contributing`.

The frontmatter `version:` is the package version. `scripts/release_version.py`
bumps it with the others.

## `plai skill`

| Command | Does |
|---|---|
| `plai skill` | Print `SKILL.md` on stdout. |
| `plai skill <topic>` | Print `references/<topic>.md`. `output`, `output.md` and `references/output.md` all work. |
| `plai skill --list` | List the topics and their titles. |
| `plai skill status` | Print the `plai_skill` setting and each location's copy. Writes nothing. |
| `plai skill enable` | Save `plai_skill: enabled` and install or refresh the copies. Same as `plai update --skill enabled`. |
| `plai skill disable` | Save `plai_skill: disabled`. Copies stay. Same as `plai update --skill disabled`. |
| `plai skill install` | Install or refresh the copies now, without changing the setting. |

The printed files are the ones this install ships in
`plaibook/share/skills/plai/`, so they match an installed copy byte for
byte. A checkout's `.agents/skills` is never the source.

## Installed copies

The locations, the opt-in setting, and when plai writes are in
[Getting started](getting-started.md#upgrade-an-installed-cli). Each copy
holds `SKILL.md`, `references/`, and `.plaibook-managed.json`, which records
the SHA-256 of every file plai wrote. plai replaces a copy only while every
file still matches. An edited file, an added file, a symlink inside the
copy, or a missing manifest make the copy the user's.

plai builds a new copy in a hidden sibling folder and swaps it in. An
interrupted sync leaves the old copy, no copy, or the new one. The next sync
removes leftover hidden folders.

When one location's folder is another's (for example
`~/.gemini/config/skills` linked to `~/.claude/skills`), status says
`shared` and names the copy it reads: `reads Claude Code's copy (same folder)`.

### The rename from `ansible-plaibook-review`

The skill used to be named `ansible-plaibook-review`. After the `plai` copy
is in place, plai removes an `ansible-plaibook-review` copy in the same
folder when its manifest still matches (status `migrated`). It never removes
one that was edited, has no manifest, or is a symlink. Those are reported as
`leftover`, because an agent would load them as a second skill. Remove them
by hand.

## Why the skill text reads the way it does

- **Short imperative steps and exact commands.** Small local models follow
  a numbered rule and a literal command far more reliably than a paragraph
  of rationale. The rationale lives here and in the linked docs.
- **`--json` first.** stdout from `--json` is this run's own result, so an
  agent never needs the shared `~/.cache/ansible-plaibook/last_run.json`,
  which concurrent runs overwrite.
- **Notes go in `--notes`.** `plai` keeps a colon in `--notes` and in
  `-e key=value`, but `ansible-playbook -e key=value` cuts at the first
  colon, and a JSON `-e` to `plai` is rejected. One form avoids all three.
- **Notes do not reach verify.** The independent re-check of Critical and
  Major findings never sees `review_extra_notes`. Given the note, the same
  fixture came back refuted, verified and inconclusive on three runs;
  without it, consistently verified.
- **Notes about outcomes, not functions.** A note naming two functions
  suppressed findings about them two runs out of three; the third found a
  real problem in a caller the note never named.
- **Low confidence is not a dismissal.** A confidence gate on findings was
  reverted. The self-refuted filter is a regex backstop, described in
  [Architecture](architecture.md).
- **One run is not an oracle.** The lens, explore and verify calls are model
  calls. The same diff can give different findings on a second run.
