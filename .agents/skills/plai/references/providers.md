# Providers, models and cost

## Which provider ran, and the cost

Read these top-level fields from the `--json` output:

- `agent_family`: provider family.
- `models`: model ids.
- `effort`: reasoning effort.
- `cost_usd`: cost in US dollars. `0` with `cache_hit: true` means no model ran.
- `cost_basis`: `api_equivalent` for `claude_cli`, which means the API price of
  the calls, not a bill. Say so when you report it.
- `unpriced_models`: models with no price on file. `cost_usd` leaves out their
  calls that report no cost of their own, so it is too low; name them.
- `total_input_tokens`, `total_output_tokens`: tokens. Add
  `total_cache_write_tokens` and `total_cache_read_tokens` for prompt-cache use.
- `rate_limit` (`claude_cli` only): the last subscription limit event, with
  `rate_limit_type` (the window), `status`, `utilization` (0 to 1, often
  `null`) and `resets_at` (Unix time). `status: rejected` means the limit
  was reached; tell the user the reset time.

Report them as: provider, model, cost. Example:
`openai, gpt-6-luna, $0.0055`.

## Providers

| `--provider` | Key it needs | Notes |
|---|---|---|
| `openai` | `OPENAI_API_KEY`, or `XAI_API_KEY` / `GROK_API_KEY` for Grok | Cheapest. |
| `xai` | `GROK_API_KEY` | Deeper, costs more. |
| `gemini` | `GEMINI_API_KEY` or Vertex | |
| `claude` | `ANTHROPIC_API_KEY` or Vertex | |
| `claude_cli` | the user's own Claude Code login | Uses the user's Claude subscription. Use only when the user asks. |

`claude_cli` is for the user's own reviews only. For anyone else, and for
CI shared across repositories or contributors, use `claude` with an API
key. plaibook never stores or forwards the login token; the Claude Code
binary reads it. The provider prompt cannot see a keychain login, so pass
`-e agent_family=claude_cli` for a run.

Never print, echo or log a key. Check that a key is set with
`test -n "$NAME" && echo set`, never by printing it.

## Choosing a provider

- The saved default is `agent_family` in
  `~/.config/ansible-plaibook/vars.yml`. Use it.
- `--provider <family>` changes the provider for this run and saves it as
  the new default. Ask the user before you pass it.
- `-e agent_family=<family>` changes it for this run only.

## Cost

A review costs from under a cent to tens of cents, depending on the
provider, the model and the size of the diff. A PR review costs more than
a commit review. Before a paid run, tell the user the provider and that
it will cost money, and wait for a yes.
