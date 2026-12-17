---
type: Reference
title: Variable Reference
description: Every variable that controls a review.yml run, its default, and what it changes.
tags: [reference, configuration, variables]
status: stable
---

# Variable Reference

## Selecting what to review

| Variable | Default | Purpose |
|---|---|---|
| `review_type` | `pr` | `pr` \| `branch` \| `commit`. Selects which target-resolution path runs. |
| `review_targets_raw` | n/a | A PR/MR URL, `org/repo/N` / `gitlab:org/repo/N`, or a newline-separated list of them. `review_type: pr` only. |
| `commit_sha` | `HEAD` | `review_type: commit` only. One git ref, or a two-dot range `BASE..TIP`. The same commit on both sides records verdict `NOTHING_TO_REVIEW` and does not dispatch lenses. |
| `repo_path` | current directory | `review_type: commit` only. |
| `branch_review_target` | n/a | `review_type: branch` only. A local path or remote branch reference. |

## Run behavior

| Variable | Default | Purpose |
|---|---|---|
| `use_sandbox` | `true` for `pr`/`branch` on a normal host; skipped inside an OpenShell sandbox | Runs the target-repo checkout and checklist execution inside an OpenShell sandbox. Nested sandboxing is skipped only when `/etc/openshell/auth/sandbox.jwt` exists. `OPENSHELL_ENDPOINT`, `OPENSHELL_SANDBOX`, and `OPENSHELL_SANDBOX_ID` are not containment. `plai review --no-sandbox` skips it. The SDK requires Python 3.11+. On Python 3.10, `plai review` creates `~/.cache/ansible-plaibook/sandbox-runtime` from the first Python 3.11+ it finds, installs this plaibook build and the SDK there, and continues in that interpreter. The 3.10 install is not modified. |
| `review_runtime_from_image` | `true` when `PLAIBOOK_EE` is set (the plaibook execution environment sets `PLAIBOOK_EE=1`), otherwise `false`; `plai review --ee` sets `true` | Skips the run-time collection and provider SDK installs, because the [execution environment](execution-environment.md) carries both. An explicit `-e` wins. When the provider SDK install cannot change what the interpreter imports, for example because site-packages is not writable by the job's uid, the run stops with one line that names this variable. |
| `post_results` | `false` | Posts the rendered review back to the real PR/MR. Reviewing is safe to automate; posting is a write to shared state and needs explicit opt-in. |
| `fail_on_regressions` | `false` for `pr`/`branch`, `true` for `commit` | Whether a `NEEDS_CHANGES` verdict with a real Critical/Major finding makes the Ansible run itself exit non-zero. Lets a `commit_review` invocation gate a hook on the exit code directly. |
| `review_same_commit_fast_path_enabled` | `true` | Skips lens dispatch, merge, and persistence when the target's current commit matches the last-reviewed one. `plai review -f` / `--force` sets this `false`. Pretty stdout labels a cache hit so a $0.00 cost is not mistaken for a live run. |
| `review_explore_max_turns` | `3` for `pr`/`branch`, `0` for `commit` | How many additional turns the exploration pass gets to look beyond the diff itself. |
| `review_verify_light_severities` | `["Minor", "Nit"]` | Findings of these severities that the full verification pass does not cover get a light check: the same verify agent and read tools, fewer turns, and no severity change. A refuted one is left out of the score and the posted review. With no verdict, the finding stays in as inconclusive instead of failing the review. `[]` turns it off. |
| `review_verify_light_max_turns` | `2` | Turns for a light check: one round of reads, then the forced verdict. |

## Model selection

| Variable | Default | Purpose |
|---|---|---|
| `agent_family` | `claude` (or operator config) | Provider dispatch family: `claude`, `claude_cli`, `gemini`, `openai`, or `xai`. An unknown family fails before checkout; `cursor` was removed. Committed fallback is `claude`. First `plai review` prompts (TTY) or `--provider` writes `$XDG_CONFIG_HOME/ansible-plaibook/vars.yml` (or `~/.config/ansible-plaibook/vars.yml`); gitignored `host_vars/localhost.yml` and `ANSIBLE_REVIEW_AGENT_FAMILY` also work. Extra-vars (`-e`) still win. |
| `review_agent_family` | `agent_family` | The family the review pipeline dispatches its agents with. Defaults to `agent_family`, so every existing configuration behaves exactly as before; set it alone to run reviews on a different family than the global default without touching anything else. The multi-provider review feature overrides it per provider entry. |
| `review_agent_model` | `claude-opus-4-6` | Model used for the Security and Functionality/Quality lens dispatch. |
| `review_openai_model` | `grok-4.7` when `XAI_API_KEY` or `GROK_API_KEY` is set and `OPENAI_API_KEY` is not; otherwise `gpt-6-luna` when `review_agent_family=openai` | OpenAI-compatible model for both lenses. `grok-4.7` calls `https://api.x.ai/v1` unless `OPENAI_BASE_URL` is set. The unsuffixed GPT-5.6 alias resolves to Sol on `api.openai.com`. Luna is not an xAI model. See [Models and reasoning effort](models.md). |
| `review_lens_models` | `[]` | Optional list of OpenAI-compatible model ids (`review_agent_family=openai` only). Both lenses dispatch once per model; findings merge with union semantics and dedup keyed on file, line, and normalised description; every finding carries its producing model. Unset means single-model dispatch, exactly. A model that errors does not stop the run: the failure is recorded in `lens_model_failures`. See [Models and reasoning effort](models.md#multi-model-lenses-review_lens_models). |
| `review_openai_max_completion_tokens` | `32768` | Hosted OpenAI completion budget for lens, exploration, and verification calls. Reasoning tokens count against it, so a high-effort lens on a large diff needs the headroom. |
| `review_xai_model` | `grok-4.7` | Model for lens, explore, and verify when `agent_family=xai`. Calls `aknochow.xai.chat` (`xai-sdk` `chat.stream`), not the OpenAI-compatible endpoint. |
| `review_xai_lens_reasoning_effort` | `high` | `reasoning_effort` for xAI lens, explore, verify, and the continuity audit unless `review_xai_continuity_reasoning_effort` is set. |
| `review_xai_max_tokens` | `16384` | Completion budget passed as `max_tokens` to `aknochow.xai.chat`. |
| `xai_timeout` | `1800` | Seconds one `aknochow.xai.chat` call may spend, including the module's own retries. Env `ANSIBLE_XAI_TIMEOUT`. |
| `review_openai_lens_reasoning_effort` | API default | Optional explicit `reasoning_effort` for hosted OpenAI lens calls, such as `low`, `medium`, `high`, `xhigh`, or `max`. When this is empty and the model is `gpt-5.6`, lens calls use `none`. Explore/verify tool calls use `none` for `gpt-5.6` and `gpt-6-luna`. |
| `review_openai_instruction_role` | from `openai_base_url` | Role of the instruction message on every OpenAI-compatible call: `developer` or `system`. Empty picks `developer` for `api.openai.com` and `api.x.ai` and `system` for any other base URL. Ollama, llama.cpp, and vLLM chat templates drop a `developer` message, so the model gets no instructions. |
| `review_openai_llama_server_mode` | `false` | `true` adds llama.cpp's `chat_template_kwargs` extension to each request. Set it only for a llama.cpp server; hosted APIs reject the field. |
| `review_openai_continuity_max_completion_tokens` | `review_openai_max_completion_tokens` | Completion budget for the no-tool continuity audit; prevents reasoning models from exhausting a small structured-output budget before returning JSON. |
| `review_omit_generated_diff_files` | `true` | Replace generated lockfile hunks (`uv.lock`, `plaibook/hashed/*-requirements.txt`, and the other built-in lockfile names) with a path and line-count stub in `review_lens_diff`. Quoted git headers are parsed too, including `core.quotePath` octal escapes and a rename with one quoted path. A rename is stubbed only when both paths are lockfiles, so a rename from `uv.lock` to a source file stays in the lens diff. A header that cannot be parsed stays in the lens diff and Ansible warns. `review_full_diff` is unchanged, so verify and findings still see the real diff. |
| `review_explore_tool_timeout_seconds` | `120` | Per-search wall-clock ceiling, enforced with `subprocess.run(timeout=)` so ansible-core 2.16 (Python 3.10) still caps grep. A failed or timed-out search is an error tool result, never an empty result. |
| `review_explore_max_tool_calls` | `12` | Total read-only exploration tool calls per target. Does not cap `claude_cli`, whose tools run inside the Agent SDK; `review_explore_claude_cli_max_turns` bounds that agent instead. |
| `review_verify_model` | `claude-haiku-4-5` | Model used for the independent Critical/Major verification pass, deliberately a cheaper tier than the lens dispatch, since verification is lower-stakes per call and runs more often. |
| `review_claude_cli_model` | unset: the Claude Code default for your plan | Lens model when `agent_family=claude_cli`. Env `ANSIBLE_REVIEW_CLAUDE_CLI_MODEL`. Explore and verify do not inherit it. See [Your own Claude Code login](models.md#your-own-claude-code-login-agent_family-claude_cli). |
| `review_explore_claude_cli_model` | unset: the Claude Code default | Explore model for `claude_cli`. Env `ANSIBLE_REVIEW_EXPLORE_CLAUDE_CLI_MODEL`. |
| `review_verify_claude_cli_model` | unset: the Claude Code default | Verify and continuity audit model for `claude_cli`. Env `ANSIBLE_REVIEW_VERIFY_CLAUDE_CLI_MODEL`. |
| `review_claude_cli_effort` | `high` | Effort for every `claude_cli` call: lenses, explore, verify and the continuity audit. Env `ANSIBLE_REVIEW_CLAUDE_CLI_EFFORT`. |
| `review_claude_cli_max_turns` | `2` | Turns for one `claude_cli` lens call. Two lets the model retry a declined structured-output call. Env `ANSIBLE_REVIEW_CLAUDE_CLI_MAX_TURNS`. |
| `review_explore_claude_cli_max_turns` | `25` | Turns for the `claude_cli` explore agent, including its file reads and searches. Env `ANSIBLE_REVIEW_EXPLORE_CLAUDE_CLI_MAX_TURNS`. |
| `review_verify_claude_cli_max_turns` | `25` | Turns for one `claude_cli` verify agent. Env `ANSIBLE_REVIEW_VERIFY_CLAUDE_CLI_MAX_TURNS`. |
| `review_claude_cli_timeout` | `900` | Seconds one `claude_cli` call may run. Env `ANSIBLE_REVIEW_CLAUDE_CLI_TIMEOUT`. |
| `review_claude_cli_setting_sources` | `[]` | Claude Code settings the review session loads. `[]` loads none, so the reviewed repository's `CLAUDE.md`, hooks and skills cannot steer its own review. Change it only with `-e`; it has no environment variable. |

## Operator context

| Variable | Default | Purpose |
|---|---|---|
| `review_extra_notes` | n/a | Free-text, run-only, **trusted** operator context threaded into every lens's system prompt (unlike the diff itself, which is untrusted). Not persisted anywhere. Guidance, not an override. A note claiming something is fine doesn't exempt it from the validation chain if it plainly isn't. |

## Where files go

plaibook follows the XDG Base Directory spec, on macOS too. An XDG variable that is unset or not an absolute path is ignored.

| Variable | Default | Purpose |
|---|---|---|
| `review_output_base` | `$XDG_DATA_HOME/ansible-plaibook/reviews` (`~/.local/share/ansible-plaibook/reviews`) | Reports: one directory per target, then one per review, with `findings.md` and `summary.json`. The next round's briefing and the same-commit fast path read the latest one. |
| `review_legacy_output_base` | `~/reviews` | Where reports went before 0.1.37. While `review_output_base` is the default directory and has no prior review for a target, the briefing reads that target's latest review from here. A `review_output_base` set to any other directory never reads it. `''` turns it off, including when `review_output_base` is set to the default path. `plai review --ee` never reads it, because the container would see every repository's old reports. |
| `review_run_ledger_dir` | `ANSIBLE_REVIEW_RUN_LEDGER_DIR`, then `$XDG_DATA_HOME/ansible-plaibook/ledger` | One `<host>.jsonl` per machine, one line per run. It was in `~/.cache/ansible-plaibook/ledger` before 0.1.37; new lines go to the new directory. |
| `review_write_artifact` | `false` | Also writes the report to `artifacts/` in the reviewed checkout, for a CI job that uploads files from its workspace. Off by default, so a local review leaves no files in the repository. |

The cache is `$XDG_CACHE_HOME/ansible-plaibook` (`~/.cache/ansible-plaibook`): clones, logs, collections, the sandbox runtime, and `last_run.<run_id>.json`. Deleting it loses no report and no ledger line. `plai prune` lists and removes old files from the cache, and old reports with `--reports --older-than`; see [Cleaning up](getting-started.md#cleaning-up).

## Sandbox/cleanup

| Variable | Default | Purpose |
|---|---|---|
| `cleanup_sandbox_onfail` | `true` | Tears the sandbox down even after a failed run. Set `false` to leave a failed run's sandbox up for debugging. |
| `review_clone_timeout` | `600` | Seconds one clone step may run before Ansible stops it. A branch review clones in one step. A PR/MR review makes a blobless partial clone in four steps, each with this limit: the clone, the head-ref fetch, the checkout, and the download of the base-side files the review reads. A timeout fails the run and is not retried. Network errors that match `review_clone_transient_pattern` are retried `review_clone_retries` times. |
| `review_cleanup_clone` | `true` | Deletes the PR or branch review clone when the review ends, including after a failure. `plai review` also deletes the run's scratch directory after Ctrl-C or a timeout. Set `false` to keep the clone and print its path. |
| `review_log_retention_days` | `14` | `plai review` only. Before each run, removes `last_run.<run_id>.json` files, task-failure logs, leftover scratch and clones, and `debug_prompts/<target>` directories (each run of a target rewrites its own) older than this many days from the cache (`~/.cache/ansible-plaibook`). Skipped while another `plai review` is running. Reports, the ledger, and collections are never removed. `0` keeps everything; the maximum is `36500`. |
| `sandbox_policy` | Filesystem paths, no network rules | Passed to `aknochow.openshell.sandbox`. Sandbox commands have no egress. Any explicit policy **replaces** this one, including `network_policies`. `{}` keeps the image's own policy, which may never activate. |
| `sandbox_workspace` | `OPENSHELL_WORKSPACE`, then `default` | OpenShell workspace for the review sandbox. |
| `sandbox_tls_source` | n/a | Overrides the sandbox's TLS source when the default doesn't apply. |
