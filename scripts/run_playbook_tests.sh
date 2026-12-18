#!/usr/bin/env bash
set -euo pipefail

# Runs all deterministic, offline Ansible playbook tests that require no live models,
# external API keys, or sandbox clusters.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"
export ANSIBLE_CONFIG="${REPO_ROOT}/ansible.cfg"
# CI sets this to the job's collection install. A local run uses the
# cache `plai` already populated, so the playbook tests do not depend
# on ~/.ansible/collections.
if [[ -z "${ANSIBLE_COLLECTIONS_PATH:-}" ]]; then
  # plai keys the cache by this checkout's pins: collections/<sha256>.
  # A keyed cache always wins, even with no collections in it. The flat
  # collections/ (what plai used before, any pins) is the fallback only
  # when this checkout has no keyed cache yet.
  _xdg_cache="${XDG_CACHE_HOME:-}"
  [[ "${_xdg_cache}" == /* ]] || _xdg_cache="${HOME}/.cache"
  _collections="${_xdg_cache}/ansible-plaibook/collections"
  _pins="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${REPO_ROOT}/collections-requirements.yml" 2>/dev/null || true)"
  if [[ -n "${_pins}" && -d "${_collections}/${_pins}" ]]; then
    export ANSIBLE_COLLECTIONS_PATH="${_collections}/${_pins}"
  elif [[ -d "${_collections}/ansible_collections" ]]; then
    export ANSIBLE_COLLECTIONS_PATH="${_collections}"
  fi
fi

# The suite is offline and builds throwaway git repositories. Keep it
# independent of the developer's global/system git config (commit and
# tag signing, hooks) and identity. Nothing here needs real credentials.
export GIT_CONFIG_GLOBAL=/dev/null
export GIT_CONFIG_SYSTEM=/dev/null
export GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME="Test Author"
export GIT_AUTHOR_EMAIL="test-author@example.com"
export GIT_COMMITTER_NAME="Test Committer"
export GIT_COMMITTER_EMAIL="test-committer@example.com"

PLAYBOOKS=(
  "tests/test_briefing_missing_summary.yml"
  "tests/test_briefing_legacy_reviews.yml"
  "tests/test_briefing_snapshot.yml"
  "tests/test_checklist_execution.yml"
  "tests/test_claude_cli_lens_jobs.yml"
  "tests/test_claude_cli_limit_stop.yml"
  "tests/test_clone_transient_retry.yml"
  "tests/test_commit_range.yml"
  "tests/test_continuity_audit_other_family.yml"
  "tests/test_explore_bad_tool_args.yml"
  "tests/test_explore_tool_limit.yml"
  "tests/test_guardian_cache.yml"
  "tests/test_guardian_not_installed.yml"
  "tests/test_guardian_scan.yml"
  "tests/test_guardian_scan_sandboxed.yml"
  "tests/test_merge_dedup.yml"
  "tests/test_merge_findings_string_encoding.yml"
  "tests/test_merge_self_refuted_filter.yml"
  "tests/test_multi_model_lens_dispatch.yml"
  "tests/test_multi_model_lens_timeout.yml"
  "tests/test_multi_model_single_lens.yml"
  "tests/test_multi_model_validation.yml"
  "tests/test_review_agent_family.yml"
  "tests/test_neutralization_check.yml"
  "tests/test_partial_clone_offline.yml"
  "tests/test_persist_sandbox_artifact.yml"
  "tests/test_persisted_path_collision.yml"
  "tests/test_pipeline_stats.yml"
  "tests/test_pr_ci_preflight.yml"
  "tests/test_pr_merge_base_diff.yml"
  "tests/test_regression_gate.yml"
  "tests/test_remove_async_lens_jobs.yml"
  "tests/test_resolve_target_pr_parsing.yml"
  "tests/test_sandbox_unreachable_teardown.yml"
  "tests/test_screen_diff_comments.yml"
  "tests/test_summary_models_attribution.yml"
  "tests/test_verify_boolean_stringification_note.yml"
  "tests/test_verify_forced_verdict_failure.yml"
  "tests/test_verify_provider_failure.yml"
  "tests/test_verify_light_check.yml"
  "tests/test_verify_score_recompute.yml"
  "tests/test_version_alignment.yml"
  "tests/test_xai_transport_failures.yml"
)

echo "Running ${#PLAYBOOKS[@]} offline Ansible playbook test(s)..."

# Verify and explore playbooks swap in tests/library/verify_provider_stub.py
# (no live provider) via ANSIBLE_LIBRARY.
STUB_LIBRARY="${REPO_ROOT}/tests/library"

# Each playbook gets its own HOME. plaibook's data and cache paths follow
# XDG_DATA_HOME and XDG_CACHE_HOME first, so a developer's own values
# would send test reports into their real directories.
unset XDG_DATA_HOME XDG_CACHE_HOME

# One playbook, called through xargs below. Its own HOME, TMPDIR, and stub
# files keep it from racing the others over last_run.json, the review output
# directory, and stub payloads. Async results need an explicit path, because
# async_status does not read the changed HOME.
run_playbook() {
  local pb="$1"
  local results="$2"
  local name work rc=0
  name="$(printf '%s' "${pb}" | tr '/' '_')"
  work="$(mktemp -d "${results}/work.XXXXXX")"
  mkdir -p "${work}/home" "${work}/tmp"
  set +e
  # The multi-model dispatch tests reach the wrapper's credential
  # assert, which requires SOME OpenAI key for the non-loopback default
  # endpoint; the stub never uses it, so any dummy value works.
  if [[ "${pb}" == "tests/test_explore_tool_limit.yml" || "${pb}" == "tests/test_verify_boolean_stringification_note.yml" || "${pb}" == "tests/test_verify_forced_verdict_failure.yml" || "${pb}" == "tests/test_verify_provider_failure.yml" || "${pb}" == "tests/test_verify_light_check.yml" || "${pb}" == "tests/test_multi_model_lens_dispatch.yml" || "${pb}" == "tests/test_multi_model_lens_timeout.yml" || "${pb}" == "tests/test_multi_model_single_lens.yml" || "${pb}" == "tests/test_review_agent_family.yml" ]]; then
    HOME="${work}/home" TMPDIR="${work}/tmp" ANSIBLE_ASYNC_DIR="${work}/async" \
      ANSIBLE_LIBRARY="${STUB_LIBRARY}${ANSIBLE_LIBRARY:+:${ANSIBLE_LIBRARY}}" \
      VERIFY_PROVIDER_STUB_FILE="${work}/verify_provider_stub.json" \
      OPENAI_CHAT_STUB_FILE="${work}/openai_chat_stub.json" \
      OPENAI_API_KEY="stub-not-used" \
      ansible-playbook "${pb}" >"${results}/${name}.log" 2>&1
  else
    HOME="${work}/home" TMPDIR="${work}/tmp" ANSIBLE_ASYNC_DIR="${work}/async" \
      ansible-playbook "${pb}" >"${results}/${name}.log" 2>&1
  fi
  rc=$?
  set -euo pipefail
  rm -rf "${work}"
  printf '%s\n' "${rc}" >"${results}/${name}.rc"
}

if [[ "${1:-}" == "--run-one" ]]; then
  run_playbook "$2" "$3"
  exit 0
fi

# Logs print in list order after the run, so output does not interleave.
# xargs, not `wait -n`: macOS runners have bash 3.2.
if [[ -z "${PLAYBOOK_TEST_JOBS:-}" ]]; then
  PLAYBOOK_TEST_JOBS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)"
fi
results="$(mktemp -d "${TMPDIR:-/tmp}/plaibook-playbook-tests-XXXXXX")"
printf '%s\n' "${PLAYBOOKS[@]}" |
  xargs -P "${PLAYBOOK_TEST_JOBS}" -I{} bash "${BASH_SOURCE[0]}" --run-one {} "${results}"

failed=0
for pb in "${PLAYBOOKS[@]}"; do
  name="$(printf '%s' "${pb}" | tr '/' '_')"
  echo "--- Running ${pb} ---"
  cat "${results}/${name}.log"
  rc="$(cat "${results}/${name}.rc" 2>/dev/null || echo 1)"
  if [[ "${rc}" -ne 0 ]]; then
    echo "::error file=${pb},title=Playbook test failed::${pb} exited ${rc}"
    failed=1
  fi
done
rm -rf "${results}"
if [[ "${failed}" -ne 0 ]]; then
  exit 1
fi

# Private dir + file the failure callback will accept. A clean play must
# leave the file empty. A planned ignored failure must name the task and
# the message, and must not keep a token from the failure text.
prepare_failure_log() {
  local dir log
  dir="$(mktemp -d "${TMPDIR:-/tmp}/plaibook-task-failures-XXXXXX")"
  chmod 700 "${dir}"
  log="${dir}/plaibook-task-failures-run.log"
  : >"${log}"
  chmod 600 "${log}"
  printf '%s\n' "${log}"
}

run_failure_log_playbook() {
  local pb="$1"
  local expect="$2"
  local log out rc=0
  log="$(prepare_failure_log)"
  out="$(mktemp)"
  cleanup_failure_log() {
    rm -f "${out}"
    if [[ -n "${log}" ]]; then
      rm -rf "$(dirname "${log}")"
    fi
  }
  set +e
  PLAIBOOK_TASK_FAILURES_LOG="${log}" ansible-playbook "${pb}" >"${out}" 2>&1
  rc=$?
  set -euo pipefail
  cat "${out}"
  if [[ "${rc}" -ne 0 ]]; then
    echo "::error file=${pb},title=Playbook test failed::${pb} exited ${rc}"
    cleanup_failure_log
    return "${rc}"
  fi
  if [[ "${expect}" == "empty" ]]; then
    if [[ -s "${log}" ]]; then
      echo "::error file=${pb},title=Failure log was not empty::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
  elif [[ "${expect}" == "content" ]]; then
    if ! grep -q "Record a planned failure for the error log" "${log}"; then
      echo "::error file=${pb},title=Failure log missing task name::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
    if ! grep -q "planned failure for the error log" "${log}"; then
      echo "::error file=${pb},title=Failure log missing message::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
    if grep -q "ghs_secret" "${log}"; then
      echo "::error file=${pb},title=Failure log leaked a token::${log}"
      cleanup_failure_log
      return 1
    fi
  elif [[ "${expect}" == "loop-failed" ]]; then
    if [[ "$(grep -c 'Fail each loop item' "${log}")" -ne 2 ]]; then
      echo "::error file=${pb},title=Loop failure count::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
    if grep -q "One or more items failed" "${log}"; then
      echo "::error file=${pb},title=Loop summary was recorded::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
  elif [[ "${expect}" == "loop-unreachable" ]]; then
    if [[ "$(grep -c '\[unreachable\]' "${log}")" -ne 2 ]]; then
      echo "::error file=${pb},title=Unreachable loop count::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
    if grep -q "All items completed" "${log}"; then
      echo "::error file=${pb},title=Unreachable loop summary was recorded::${log}"
      cat "${log}"
      cleanup_failure_log
      return 1
    fi
  fi
  cleanup_failure_log
}

echo "--- Running tests/test_task_failures_clean.yml ---"
run_failure_log_playbook "tests/test_task_failures_clean.yml" empty
echo "--- Running tests/test_task_failures_log.yml ---"
run_failure_log_playbook "tests/test_task_failures_log.yml" content
echo "--- Running tests/test_task_failures_loop.yml ---"
run_failure_log_playbook "tests/test_task_failures_loop.yml" loop-failed
echo "--- Running tests/test_task_failures_unreachable_loop.yml ---"
run_failure_log_playbook "tests/test_task_failures_unreachable_loop.yml" loop-unreachable

echo "--- Syntax-check review.yml without optional collections ---"
# AAP Vertex EEs ship only the collections their provider needs.
# Play-level FQCNs would fail at parse; this empty COLLECTIONS_PATH is
# that environment.
empty_collections="$(mktemp -d)"
ANSIBLE_COLLECTIONS_PATH="${empty_collections}" ANSIBLE_CALLBACKS_ENABLED="" \
  ansible-playbook "${REPO_ROOT}/review.yml" --syntax-check \
  -e agent_family=gemini -e use_sandbox=false
rmdir "${empty_collections}"

echo "All ${#PLAYBOOKS[@]} playbook tests passed successfully."
