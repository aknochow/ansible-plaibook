---
type: Guide
title: Models and reasoning effort
description: The default model and effort for each provider, which calls each effort setting reaches, and how to change them.
tags: [models, reasoning-effort, openai, gemini, xai, claude, claude_cli]
status: stable
---

# Models and reasoning effort

Each provider has its own model and effort variables. A setting for one
provider does nothing for another: `review_openai_lens_reasoning_effort`
has no effect on an xAI review.

A review makes three kinds of model call:

- **Lenses.** Two structured calls, Security and Functionality/Quality, that read the diff and return findings. Most of the cost is here.
- **Explore.** Up to `review_explore_max_turns` turns that read files beyond the diff with read-only tools. PR reviews only.
- **Verify.** An independent re-check of each Critical and Major finding.

Verify sometimes makes a fourth call, the **continuity audit**. When a
re-review claims a finding continues one from the previous round, a
separate single call checks that the claim matches the real prior
finding. Every provider runs it, and it uses the verify model.

Some providers apply the effort setting to all of these, and some only
to the lenses. The tables below say which.

## Starting settings

| Provider (`agent_family`) | Model | Effort | Start here when |
|---|---|---|---|
| `openai` | `gpt-6-luna` | API default for the lenses | You want the cheapest reliable review. The GitHub review check uses it with `high` lens effort. |
| `xai` | `grok-4.7` | `high` | You want a deeper review and accept a higher cost per run. |
| `gemini` | `gemini-3.6-flash` | thinking `high` | You use the AI Studio free tier or Vertex. |
| `claude` | `claude-opus-4-6`, verify `claude-haiku-4-5` | no effort setting | You use the Anthropic API or Vertex. |
| `claude_cli` | the Claude Code default for your plan | `high` | You review your own changes on your own Claude subscription. See [Your own Claude Code login](#your-own-claude-code-login-agent_family-claude_cli). |

On this repository's pull requests, a `gpt-6-luna` review at these
defaults costs about 0.1 to 1 cent.

Save a provider once, and `plai review` uses it from then on:

```bash
plai review org/repo/123 --provider openai
```

That writes `agent_family` to `~/.config/ansible-plaibook/vars.yml`. Put
any variable on this page in the same file to keep it, or pass it with
`-e` for one run. `-e` wins.

Reviews read `review_agent_family`, which defaults to `agent_family` —
so the setting above keeps working unchanged. Set
`review_agent_family` alone in the same file to run reviews on a
different family than the global default.

## OpenAI (`agent_family: openai`)

| Call | Model | Effort |
|---|---|---|
| Lenses | `review_openai_model` | `review_openai_lens_reasoning_effort`. Empty sends no effort, so the API default applies. |
| Explore and verify | `review_explore_openai_model`, `review_verify_openai_model` (both default to `review_openai_model`) | `none` for `gpt-6-luna` and `gpt-5.6`, because Chat Completions refuses function tools with any other effort. The API default for other models. |
| Continuity audit | `review_verify_openai_model` | `review_openai_continuity_reasoning_effort`, which defaults to the lens effort. |

The lens effort accepts `low`, `medium`, `high`, `xhigh`, or `max`.
Higher effort costs more and takes longer. It does not reliably find
more: the same diff can produce different findings at different levels,
so run it twice before you decide one level is better.

### Multi-model lenses (`review_lens_models`)

Set `review_lens_models` to a list of model ids to dispatch both lenses
once per model and merge the findings:

```yaml
# ~/.config/ansible-plaibook/vars.yml
agent_family: openai
review_lens_models:
  - grok-4.7
  - gpt-6-luna
```

A list may mix xAI grok models and hosted OpenAI models; each entry
resolves its own base URL and API key the way `review_openai_model`
does — the key is chosen from the resolved endpoint's host, so an xAI
credential is only ever sent to `api.x.ai`. Unset or empty means the
single-model behavior, exactly.

One limit: there is no per-entry endpoint. Each entry's base URL is
its provider default (api.x.ai for grok models, api.openai.com for
everything else) or, when `OPENAI_BASE_URL` (or
`ANSIBLE_OPENAI_BASE_URL`) is set, that one URL for every entry. That
covers a single server or router serving every model (LiteLLM, Ollama,
vLLM); it does not cover different servers per model. Supporting
per-entry endpoints (for example `{model: ..., base_url: ...,
api_key_env: ...}`) is a planned follow-up.

A loopback endpoint (localhost, 127.x, ::1) never receives a real
provider credential: the dispatch sends a non-secret local key
automatically, so a local router that logs requests cannot capture
your OpenAI key. Set `ANSIBLE_OPENAI_LOCAL_API_KEY` if your local
server needs a real key of its own.

Merging is **union + verify**: every finding survives dedup (keyed on
file, line, and normalised description), and the verify stage re-checks
Critical and Major findings as usual. This is deliberately not a
consensus vote: on the measurement that motivated this feature, four
models reviewed the same CI pipeline and the central finding was
reported by exactly one of them, while another certified the affected
control as clean. A majority gate would have discarded the true finding
3-to-1. Each finding carries the `model` that reported it, and
`summary.json` lists the lens models that ran.

If one model errors, the review continues with the rest and records the
failure in `lens_model_failures` in `summary.json` and `last_run.json`
(and the CLI prints it). A run that lost a model is never presented as
full coverage. Only the lenses are multiplied — explore and verify keep
their own single models.

```yaml
# ~/.config/ansible-plaibook/vars.yml
agent_family: openai
review_openai_model: gpt-6-luna
review_openai_lens_reasoning_effort: medium
```

```bash
plai review org/repo/123 -e review_openai_lens_reasoning_effort=high
```

`grok-4.7` works with this family too. It goes to the OpenAI-compatible
endpoint at `https://api.x.ai/v1`, not through the xAI SDK. Prefer
`agent_family: xai` for Grok.

### Moving from gpt-5.6 to gpt-6-luna

- `gpt-5.6` lenses ran at effort `none` unless you set one. `gpt-6-luna` lenses use the API default, so with no setting a review reasons more, and takes longer and costs more, than it did on `gpt-5.6`.
- A `review_openai_lens_reasoning_effort` you already saved carries over unchanged.
- Explore and verify stay at `none` on both models.
- `gpt-5.6` with no suffix resolves to the larger, more expensive `gpt-5.6-sol`.

## xAI (`agent_family: xai`)

| Call | Model | Effort |
|---|---|---|
| Lenses, explore, verify | `review_xai_model`, `review_explore_xai_model`, `review_verify_xai_model` | `review_xai_lens_reasoning_effort`, default `high`, for all three. |
| Continuity audit | `review_verify_xai_model` | `review_xai_continuity_reasoning_effort`, which defaults to the lens effort. |

Calls go through `aknochow.xai.chat`, which uses the xAI SDK's
`chat.stream`. A high-effort lens on a large diff can run for many
minutes. `xai_timeout` (default 1800 seconds) bounds each call,
including the module's own retries.

```yaml
agent_family: xai
review_xai_model: grok-4.7
review_xai_lens_reasoning_effort: high
```

## Gemini (`agent_family: gemini`)

| Call | Model | Effort |
|---|---|---|
| Lenses, explore, verify | `review_gemini_model`, `review_explore_gemini_model`, `review_verify_gemini_model` (verify defaults to `gemini-3.5-flash`) | `review_gemini_thinking_level`, default `high`, for all three and the continuity audit. |

Thinking and visible output share Gemini's output budget, so a higher
thinking level needs the larger completion budget the defaults already
set. In one measured run, `minimal` spent no thinking tokens and `high`
spent about 3,250. Both found the same Critical finding, so the level
trades cost and output headroom rather than correctness. On the AI
Studio free tier, thinking tokens cost nothing.

```yaml
agent_family: gemini
review_gemini_model: gemini-3.6-flash
review_gemini_thinking_level: high
```

## Claude (`agent_family: claude`)

| Call | Model | Effort |
|---|---|---|
| Lenses and explore | `review_agent_model`, default `claude-opus-4-6` | None. Extended thinking is not enabled on this path. |
| Verify and the continuity audit | `review_verify_model`, default `claude-haiku-4-5` | None. |

## Your own Claude Code login (`agent_family: claude_cli`)

`claude_cli` runs Claude Code through the Claude Agent SDK, signed in with
your own Claude Code login, instead of an API key. It is for your own
reviews, on your own machine or in CI on your own repositories with your
own token. This repository's [GitHub review check](github-review-check.md)
runs openai only; it has no `claude_cli` option.

- **Anyone else, and shared CI, use an API key.** Give other people, and a
  CI secret shared across repositories or contributors, `agent_family:
  claude` with `ANTHROPIC_API_KEY` or Vertex. A Claude Code login is tied
  to the person who signed in.
- **plaibook never stores, copies or forwards your token.** It does not
  read your login. The SDK starts the Claude Code binary with your
  environment, and that binary reads your keychain login or
  `CLAUDE_CODE_OAUTH_TOKEN` itself. plaibook clears `ANTHROPIC_API_KEY`
  for these calls, so an API key in your shell cannot bill them.
- **Choose it explicitly.** The provider prompt only suggests `claude_cli`
  when `CLAUDE_CODE_OAUTH_TOKEN` is set; it cannot see a keychain login.
  Set `agent_family: claude_cli` in `~/.config/ansible-plaibook/vars.yml`,
  or pass `-e agent_family=claude_cli` for one run.
  `--provider claude_cli` also works, but it saves `claude_cli` as your
  default in `vars.yml`.
- **Usage limits.** Calls count against your plan's five-hour and weekly
  limits, which the Claude apps share. A review that reaches a limit stops
  with one line naming the window and reset time, and calls no other
  provider. The footer's `quota:` line shows the last limit event the run
  saw.
- **Cost.** `cost_usd` is what the calls would cost on the API
  (`cost_basis: api_equivalent`). Your subscription is not billed per call.
- **Thinking tokens.** The SDK counts thinking as output, so
  `total_thinking_tokens` stays `0`.
- **Tools and scope.** The lenses and the continuity audit get no tools.
  Explore and verify get Claude Code's own Read, Grep and Glob, with the
  checkout under review as the working directory; Claude Code refuses
  reads outside it. Those tools run on your machine, not in the OpenShell
  sandbox: see [Sandboxes and agent safety](sandbox-and-agent-safety.md#claude_cli-tools-run-on-the-controller).
  Every call turns off your login's claude.ai connectors. By default it
  loads no Claude Code settings (`review_claude_cli_setting_sources: []`),
  so the reviewed repository's `CLAUDE.md`, hooks and skills do not reach
  the session.

How it differs from the API providers (`openai`, `xai`, `gemini`,
`claude`):

| | API providers | `claude_cli` |
|---|---|---|
| Credential | an API key or Vertex | your Claude Code login (keychain or `CLAUDE_CODE_OAUTH_TOKEN`) |
| What a run costs | billed per token; `cost_basis: api` | nothing per call; `cost_usd` is the API equivalent |
| Limits | the provider's API rate limits | your plan's five-hour and weekly limits; a lens, explore or continuity call that reaches one stops the run; a verify call that reaches one leaves that finding inconclusive |
| Explore and verify tools | plaibook's own read and search tools | Claude Code's Read, Grep and Glob, inside the SDK |
| Where those tools run | the OpenShell sandbox when it is on | your machine, in the checkout under review |
| Tool-call budget | `review_explore_max_tool_calls` | `review_explore_claude_cli_max_turns` and `review_verify_claude_cli_max_turns` |
| GitHub review check | `openai` | not available |

Its effort is `review_claude_cli_effort`, default `high`, and it applies to
the continuity audit too. The model variables are
`review_claude_cli_model`, `review_explore_claude_cli_model` and
`review_verify_claude_cli_model`. Each is unset by default, so each step
uses the CLI's default model for your plan.

## Check what a run used

The review summary names the provider, collection, model, and effort.
When every stage used the same model, the line shows that one model:

```text
openai · aknochow.openai@3657a67 · gpt-6-luna · effort lens default, tools none · 5 agents · $0.0055
```

When the stages used different models, each is named with its stage:

```text
openai · aknochow.openai@3657a67 · lens/explore gpt-6-luna, verify claude-haiku-4-5 · effort lens default, tools none
```

Stages that share a model collapse into one slash-joined group
(`lens/explore` above). An empty stage list means that stage did not
run. These are the models the provider actually served, read back from
the run's own dispatch record, not the configured aliases.
`summary.json` carries the same attribution in its `models` key
(`lens`, `verify`, `explore`, `agent`), and every finding in it carries
a `model` field naming the model that reported it.

`effort lens default` means no lens effort was sent. `tools none` is the
effort explore and verify used. Every variable on this page, with its
environment variable, is in the [variable reference](reference.md#model-selection).
