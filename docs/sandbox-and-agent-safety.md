---
type: Concept
title: Sandboxes and LLM Calls
description: The production-verified pattern for combining OpenShell sandboxes with Claude/Gemini calls, and the pattern deliberately not used.
tags: [sandbox, security, architecture, openshell]
status: stable
---

# Sandboxes and LLM calls: how to structure playbooks safely

This documents the pattern `review.yml` already runs in production
(verified live against two separate real OpenShift clusters) for
combining OpenShell sandboxes with Claude/Gemini calls, and, just as
importantly, the pattern it deliberately does NOT use. Follow this when
adding a new sandboxed capability rather than re-deriving it from
OpenShell's own community examples, which demonstrate a different,
not fully working, approach. See "What we don't do" below.

## The core principle

**LLM decision-making stays on the controller. Sandboxes are for
isolated, non-agentic script/tool execution only.**

`aknochow.claude.message` and `aknochow.gemini.generate` are thin
wrappers around the raw Anthropic/Google GenAI SDKs: a single
request-in, text-out API call. They have no filesystem access, no
shell execution, no tool-use loop of their own. Whatever the model
returns is just a string; the *playbook* decides what to do with it.
That's what "narrow blast radius" means concretely: even if a call's
input includes untrusted content (a PR description, a diff, a file
from the sandbox), the worst case is a bad string coming back, not an
autonomous process taking further action with real credentials.

Contrast that with running a full agent CLI (`claude`, `opencode`,
`goose`, ...) autonomously *inside* a sandbox, wired to real API
credentials via OpenShell's provider-injection mechanism. That agent
can read files, run commands, and make further decisions based on
content it encounters, a much larger blast radius, and (see below)
not something this codebase actually relies on.

## The proven pattern

Reference implementation: `roles/review/tasks/setup_sandbox.yml`,
`roles/review/tasks/teardown_sandbox.yml`, `roles/review/tasks/explore_turn.yml`,
and `review.yml`'s `review_delegate_host` computation.

1. **Create the sandbox** via `aknochow.openshell.sandbox` (`state:
   present`). No `delegate_to`: this and every other `aknochow.openshell.*`
   module call talks directly to the gateway's gRPC API from the
   controller; there's nothing to delegate.

2. **Register the sandbox as a real Ansible inventory host**, over SSH,
   using the gateway's own `ssh_proxy.py` as the `ProxyCommand` (it
   speaks the sandbox's gRPC exec channel underneath, not a real SSH
   daemon):

   ```yaml
   - ansible.builtin.add_host:
       name: sandbox_target
       ansible_host: "{{ sandbox.sandbox.name }}"
       ansible_user: sandbox
       ansible_connection: ssh
       ansible_python_interpreter: auto_silent   # see gotcha below
       ansible_ssh_common_args: >-
         -o ProxyCommand="{{ ssh_proxy_python | quote }} {{ ssh_proxy_script | quote }}
         --gateway {{ sandbox_gateway | quote }} ...
         --sandbox {{ sandbox.sandbox.name | quote }} --workspace {{ sandbox.sandbox.workspace | quote }}"
         -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null ...
   ```

   This is what actually unlocks "safe agent interaction" as a
   *practical* matter: once the sandbox is a normal inventory host, any
   ordinary Ansible module (`ansible.builtin.command`,
   `ansible.builtin.git`, `ansible.builtin.copy`, whatever the task
   needs) works inside it via plain `delegate_to`, with no bespoke
   wrapper module required per operation.

3. **Delegate individual tasks to it conditionally**, via a single
   computed variable:

   ```yaml
   review_delegate_host: "{{ 'sandbox_target' if (use_sandbox | bool) else '' }}"
   ...
   delegate_to: "{{ review_delegate_host | default(omit, true) }}"
   ```

   The `default(omit, true)` second argument matters: it treats an
   *empty string* (the unsandboxed case) the same as undefined,
   omitting `delegate_to` entirely so the task runs on the controller.
   One variable, one pattern, reused on every task that needs to run
   "wherever the sandbox is, if there is one."

4. **Use `aknochow.openshell.sandbox_upload` for bulk file transfer**,
   not SSH. It goes over the sandbox's own gRPC exec channel (chunked
   stdin), not SSH/SFTP, confirmed live to drop a 290-file/4.2MB
   checkout from multiple minutes (SSH-delegated `ansible.builtin.copy`)
   to under a second. Also not delegated, same reasoning as sandbox
   create/delete: it talks directly to the gateway.

5. **`aknochow.claude.message`/`aknochow.gemini.generate` calls are
   never delegated.** They always run on the controller. This is the
   deliberate choice that keeps the "safe SDK" pattern's blast-radius
   guarantee intact. A task that needs both sandboxed context (e.g. a
   diff computed inside the sandbox) and a Claude call reads the
   sandboxed result back to the controller first (via `register` on the
   delegated task), then calls `aknochow.claude.message` as a normal,
   non-delegated task using that value.

6. **Secrets go into files, never argv or bare `env VAR=value`.** The
   sandbox bearer token is written to a `0600` file and passed via
   `--bearer-token-file`, not as a CLI arg (visible in `/proc/*/cmdline`
   for the process's whole lifetime) or an `env VAR=value` wrapper
   (narrows but doesn't eliminate exposure, see `roles/review/tasks/setup_sandbox.yml`'s
   inline comment for the full reasoning, including why this needed
   `ssh_proxy.py --bearer-token-file` support to exist at all).

7. **Tear down in `block`/`always`.** `roles/review/tasks/teardown_sandbox.yml`
   deletes the sandbox in the `block` and removes the bearer-token file
   in `always`, so a failed delete RPC (network blip, etc.) doesn't also
   leak the token file for the rest of the pod's lifetime.

### Gotcha: `ansible_python_interpreter: auto_silent`

Without it, `delegate_to: sandbox_target` tasks silently inherit the
*controller's* `ansible_python_interpreter` override (`host_vars/localhost.yml`,
play `set_fact`, or extra-vars) instead of discovering the sandbox's own
interpreter, a well-known Ansible gotcha where `ansible_python_interpreter`
doesn't automatically re-resolve per delegated host. `auto_silent` on
`add_host` plus a matching host fact on `sandbox_target` forces real
discovery inside the sandbox. Localhost still `set_fact`s
`ansible_python_interpreter: "{{ ansible_playbook_python }}"` so sandboxed
controller modules use the re-exec'd interpreter. `plai` does not pass
`ansible_python_interpreter` as extra-vars: extra-vars win over `add_host`,
and a controller venv path does not exist in the guest.

## `claude_cli` tools run on the controller

`agent_family: claude_cli` is the exception to the pattern above, where
model calls stay on the controller and tool work runs in the guest. Its
explore and verify agents use Claude Code's own Read, Grep and Glob
inside the Agent SDK, so those reads and searches run on the controller,
in the checkout under review, and never in the sandbox. What bounds them
instead:

- The checkout under review is the working directory. plaibook passes
  no `allowed_tools` and no `permission_mode`, so no read is
  pre-approved, and Claude Code's default permissions refuse a read
  outside the working directory, including through `../` paths and
  symlinks that point out of it. `scripts/test_claude_cli_session_scope.py`
  fails if a call adds either argument.
- The tools are read-only: Read, Grep and Glob. The lenses and the
  continuity audit get no tools.
- Every call sets `ENABLE_CLAUDEAI_MCP_SERVERS=false`, so the login's
  claude.ai connectors are not offered to a session that reads untrusted
  diff content.
- `review_claude_cli_setting_sources` defaults to `[]`, so no `CLAUDE.md`,
  hooks or skills load, from the reviewed repository or from your own
  config. Overriding it with `-e` loads them again, including the
  reviewed repository's own.

Briefing still runs in the sandbox for pull-request and branch reviews.
Use an API provider when explore and verify must also stay in the
sandbox.

## OpenShell network policy vs provider APIs

Default `review.yml` does **not** send OpenAI / Anthropic / Gemini / xAI
traffic from inside the sandbox. Lens, explore, and verify SDK calls stay
on the controller (step 5 above). Guest work is `grep`, `realpath`,
checklist commands, and similar. A failed explore `search` is a guest
command (or the SSH/gRPC session to that guest), not a missing
`api.openai.com` allow rule.

`--no-sandbox` is the split: if the same review finishes on the
controller, the provider path is fine and the failure is sandbox
isolation (policy, Landlock, russh/async, or the gateway).

Two different allow lists:

**Controller** (this Mac / EE / AAP pod). `plai` needs these for the
configured provider. That is a host firewall or proxy question, not an
OpenShell sandbox policy.

| Provider | Typical HTTPS hosts |
|---|---|
| OpenAI | `api.openai.com` |
| xAI (Grok, OpenAI-compatible) | `api.x.ai` |
| Anthropic | `api.anthropic.com` |
| Gemini | `generativelanguage.googleapis.com` |
| Vertex | `aiplatform.googleapis.com`, `oauth2.googleapis.com` |
| PR clone (already on the controller) | `github.com`, `api.github.com`, `gitlab.com` |

**Sandbox guest.** Only if you attach an OpenShell provider, run an
agent CLI in the guest, or a `CHECKLIST.md` command phones home. The
default `sandbox_policy` in `review.yml` lists filesystem paths and no
network rules, so guest commands have no egress. Setting `sandbox_policy`
**replaces** that policy, including `network_policies`. Re-state any needed
egress in that same object (see `examples/ai_guardian_scan.yml`).

If you do need guest egress to providers, start from the same host
table. Do not assume attaching a provider injects network rights — the
README gotcha still holds: sandbox network policy is separate from
provider attachment.

The PR/MR checkout copied into the sandbox is a blobless partial clone.
Before the copy, the controller downloads the head tree, both sides of
every changed file, and the base-side `CHECKLIST.md`, so the briefing and
checklist read them with no egress. A `CHECKLIST.md` command that reads
other history, such as `git log -p` or `git show <older commit>:<file>`,
needs file contents the clone does not have, and fails without egress to
the forge.

## `plai review --ee` is a different boundary

`plai review --ee` is experimental. It runs the whole review in one [execution environment](execution-environment.md#run-a-local-review-in-it) container with no OpenShell sandbox. That keeps the host out of reach, but the "controller" is now the container. Model calls and the commands that read PR content run there together, so those commands can read the provider key. Only a sandbox separates them.

## What we don't do

OpenShell's own community example (`ansible-openshell`'s
`examples/multi_agent.yml`) demonstrates a different pattern: attach a
`google-vertex-ai`-typed `aknochow.openshell.provider` to a sandbox and
run a pre-installed agent CLI (`claude`, `opencode`) inside it,
expecting it to pick up the injected credential automatically.

Verified live against a real gateway that this does not work out of
the box against the standard `base:latest` sandbox image:

- The injected credential is a resolve-placeholder
  (`service_account_json=openshell:resolve:env:v...`), not a real
  secret, confirmed this is a genuine network-layer credential relay
  (the sandbox process never sees the raw value), which is a sound
  design, but:
- `claude` CLI doesn't auto-detect it and asks for interactive login.
- `opencode` only lists its own built-in free-tier models, nothing
  vertex-backed is registered.
- `goose` (the tool the injected `GOOSE_PROVIDER=gcp_vertex_ai` env var
  actually targets) isn't installed in the base image at all.

None of this is what `review.yml` needs anyway. Per the principle
above, we never want an autonomous agent making its own tool-use
decisions inside a sandbox with live credentials. If a future use case
genuinely needs that, treat it as new platform-integration work (likely
requiring a different sandbox image and/or additional
provider-`config` keys not documented anywhere we've found), not an
extension of the pattern in this doc, and budget real live-testing
time for it, the same way this doc's own patterns were verified against
two separate real OpenShift clusters rather than assumed from source or
examples.

## Quick checklist for a new sandboxed task

- [ ] Sandbox create/delete/upload: `aknochow.openshell.*`, no `delegate_to`
- [ ] Anything else that needs to run "in the sandbox": plain Ansible
      module + `delegate_to: "{{ review_delegate_host | default(omit, true) }}"`
- [ ] Claude/Gemini calls: `aknochow.claude.message`/`aknochow.gemini.generate`,
      never delegated, always controller-side
- [ ] Secrets: file + path argument, `mode: "0600"`, cleaned up in `always`
- [ ] Sandboxed result needed by a Claude call? `register` it on the
      delegated task, read the registered var back on the controller
