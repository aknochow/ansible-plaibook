# Install, update and this skill

## Install

```bash
pipx install plaibook
plai --version
```

`pip install plaibook` inside a virtualenv also works. Homebrew and
Debian Python refuse a system-wide `pip install`.

The first `plai review` asks for a provider on a terminal, then saves it
in `~/.config/ansible-plaibook/vars.yml`. Without a terminal, pass
`--provider <family>`. See the `providers` topic.

## Update

```bash
plai update --check   # compare versions, change nothing
plai update --yes     # install the latest release
```

Ask the user before `plai update` without `--check`.

## Settings

`plai config list` prints the saved settings and is safe to run. Ask the
user before `plai config set`, `add` or `remove`: they change every later
review.

## This skill

| Command | Does |
|---|---|
| `plai skill` | Print this skill's SKILL.md. |
| `plai skill <topic>` | Print one reference file, for example `plai skill output`. |
| `plai skill --list` | List the topics. |
| `plai skill status` | Show each agent tool's copy and whether it is current. |
| `plai skill enable` | Turn on managed copies and install them. |
| `plai skill disable` | Stop managing copies. Existing copies stay. |
| `plai skill install` | Install or refresh the copies now. |

`plai skill` and `plai skill <topic>` work in any agent with a shell, with
nothing installed.

Copies plai manages:

| Folder | Read by |
|---|---|
| `~/.claude/skills/plai` | Claude Code (also Cursor and OpenCode) |
| `~/.gemini/config/skills/plai` | Antigravity (`agy`) |
| `~/.agents/skills/plai` | Codex, Cursor, OpenCode, pi |

plai only replaces a copy it wrote and nobody edited. It reports any
other copy and leaves it alone.
