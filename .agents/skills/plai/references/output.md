# plai output

## The `--json` document

`plai review ... --json` prints one JSON object on stdout. Progress and
errors go to stderr. Parse stdout only.

Top level:

| Field | Meaning |
|---|---|
| `run_id` | This run's id. |
| `status`, `error` | `ok` and an empty string when the run finished. Otherwise report `error`. |
| `agent_family` | Provider family: `claude`, `gemini`, `openai`, `xai` or `claude_cli`. |
| `collection` | The provider collection and its commit. |
| `models` | Model ids this run called. |
| `effort` | Reasoning effort used. |
| `cost_usd` | Cost of this run in US dollars. |
| `cost_basis` | `api`: priced at API rates. `api_equivalent` (`claude_cli`): what the calls would cost on the API; the subscription is not billed per call. |
| `unpriced_models` | Models with no price on file. Their calls that report no cost of their own add nothing to `cost_usd`. |
| `total_input_tokens`, `total_output_tokens`, `total_thinking_tokens` | Token counts. |
| `total_cache_write_tokens`, `total_cache_read_tokens` | Prompt-cache token counts. A cached prompt can leave `total_input_tokens` near zero. |
| `agents_dispatched` | Number of model calls. |
| `explore_tool_calls`, `verify_tool_calls` | File reads and searches the explore and verify agents made. |
| `rate_limit` | `claude_cli` only, else `null`: the last subscription limit event. `rate_limit_type` is the window, `status` is `allowed`, `allowed_warning` or `rejected`, `utilization` is 0 to 1 or `null`, `resets_at` is Unix time. |
| `duration_seconds` | Wall time. |
| `last_run_path` | This run's own file, `~/.cache/ansible-plaibook/last_run.<run_id>.json`. |
| `targets` | One entry per reviewed PR, MR, commit or range. |

Each entry in `targets`:

| Field | Meaning |
|---|---|
| `target` | What was reviewed, for example `org/repo#123`. |
| `title`, `url` | PR or MR title and link (PR reviews). |
| `commit`, `branch` | Reviewed commit and branch. |
| `verdict` | See "Verdicts" below. |
| `score`, `score_overall` | 0 to 100. |
| `scores` | Per lens: `functionality`, `security`, `quality`. |
| `models` | Models each stage actually ran on: `lens`, `verify`, `explore` lists, plus `agent` (the requested model). An empty stage list means that stage did not run. |
| `findings_count` | `critical`, `major`, `minor`, `nit`. |
| `findings` | The findings. See below. |
| `cache_hit` | `true`: an earlier result for the same commit was replayed. No model ran. |
| `skip_reason` | Why a `SKIPPED` review did not run. |
| `merge_state` | PR and MR reviews: `state` is `clean`, `behind`, `conflicts`, `blocked`, `unstable`, `draft` or `unknown`. `behind_by` is how many base commits the head lacks, or `null`. `base` is the target branch. Informational: it never changes the verdict. Tell the user when the state is not `clean` or `unknown`, and whenever `behind_by` is above 0. |
| `exploration_incomplete` | `true`: a file search did not finish. Say so in your report. |
| `lens_model_failures` | Models that errored during a multi-model lens run (`review_lens_models`). Each entry names the model, the failed `lens` (`security`, `review`, or `both`), and the error. Findings from the failed lens(es) are absent; a salvaged sibling lens's findings are present. Say so in your report. |
| `report` | The full findings.md text. |
| `summary_run_scoped_path` | This run's `summary.json`. |
| `findings_run_scoped_path` | This run's `findings.md`. |

Each finding:

| Field | Meaning |
|---|---|
| `severity` | `Critical`, `Major`, `Minor` or `Nit`. |
| `file`, `line`, `start_line` | Location. |
| `lens` | Which reviewer found it. |
| `model` | The model that reported this finding. |
| `description` | What is wrong. |
| `evidence` | Code or text the finding is based on. |
| `fix` | Suggested change. |
| `confidence` | The model's own confidence. Do not use it to dismiss a finding. |
| `evidence_status` | `refuted`: the evidence did not match the diff. The finding does not count. |
| `severity_status` | Result of the independent re-check of a Critical or Major finding. |
| `original_severity` | Severity before the re-check changed it. |

## Verdicts

| Verdict | Meaning | What to report |
|---|---|---|
| `READY_FOR_HUMAN_REVIEW` | No Critical or Major finding. | Score, counts, any Minor findings worth reading. |
| `NEEDS_CHANGES` | At least one Critical or Major finding. | Each Critical and Major finding. |
| `SKIPPED` | No review ran. Usually failing CI on the PR. | `skip_reason`. Ask before passing `--ignore-ci`. |
| `NOTHING_TO_REVIEW` | The commit range was empty. | That nothing was reviewed. |
| `CI_TRIAGE` | `--triage-ci` explained failing checks. | The diagnosis. |

Scores are computed from the surviving findings, not reported by the
model. Do not recompute them.

## Exit codes

Read the JSON on stdout first. The exit code alone cannot tell a
`NEEDS_CHANGES` commit review from a failed run: both exit 2.

| Code | Meaning |
|---|---|
| 0 | Review finished. |
| 2, JSON on stdout with `status: ok` | `--commit` found `NEEDS_CHANGES`. Read the JSON. |
| 2, JSON on stdout, `status` not `ok` | The run failed. `error` says why; stderr has the failed task. |
| 2, no JSON on stdout | Usage, config or setup error. Read stderr. |
| 130 | Interrupted. |

## Files

- `last_run.<run_id>.json`: this run's result. Same content as `--json`
  without the `summary.json` fields.
- `summary.json` (path in `summary_run_scoped_path`): all findings and
  scores for one target.
- `findings.md` (path in `findings_run_scoped_path`): prose report. Read
  it only when the JSON is not enough.
- `~/.cache/ansible-plaibook/last_run.json`: shared by every run on the
  machine. Never read it.

## A result from an earlier session

You do not have the run's stdout. Do this:

1. List `~/.cache/ansible-plaibook/last_run.*.json`, newest first.
2. Open each and check its `targets[].target` and `commit` match what the
   user asked about.
3. Use the first file that matches. If none match, say so. Do not guess.
