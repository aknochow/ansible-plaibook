# -*- coding: utf-8 -*-
"""plaibook CLI (also installed as `plai`). Thin wrapper around review.yml."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

from plaibook import ee, operator_config, paths, retention, version_text
from plaibook import prune as prune_mod
from plaibook import skill as review_skill
from plaibook.collections import CollectionInstallError, ensure_collections
from plaibook.config import (
    FAMILIES,
    ConfigError,
    load_vars,
    openshell_available,
    resolve_family,
    running_inside_openshell,
    save_vars,
    unknown_provider_message,
    vars_path,
)
from plaibook.openshell_sdk import OpenshellSdkError, reexec_sandbox_runtime
from plaibook.playbook import (
    PlaybookInterruptedError,
    PlaybookNotFoundError,
    PlaybookTimeoutError,
    ScratchDirError,
    build_ansible_command,
    find_playbook_root,
    generate_run_id,
    last_run_path,
    playbook_timeout_seconds,
    run_ansible_playbook,
    run_process_group,
    run_scratch_dir,
    runtime_tmp_dir,
)
from plaibook.progress import create_progress_file
from plaibook.provider_sdk import ProviderSdkError, ensure_provider_sdk
from plaibook.runtime import UnsupportedPythonError, require_supported_python
from plaibook.summary import (
    SummaryError,
    dump_json,
    dump_yaml,
    enrich_last_run,
    format_pretty,
    load_json,
    sanitize_display_line,
)
from plaibook.task_failures import (
    create_task_failures_log,
    discard_task_failure_log,
    read_task_failures_log,
)
from plaibook.update import (
    NetworkError,
    UpdateError,
    VersionError,
    current_version,
    fetch_pypi_latest_version,
    pipx_install_git_ref,
    pipx_install_pypi,
    pipx_installed_version,
    pipx_package_spec,
    pipx_spec_is_pypi,
    prompt_confirm,
    recorded_spec_is_pypi,
    running_install_kind,
    spec_matches_git_ref,
    uv_install_git_ref,
    uv_install_pypi,
    uv_installed_version,
    uv_recorded_spec,
    venv_install_git_ref,
    venv_install_pypi,
    venv_installed_version,
    venv_recorded_spec,
)
from plaibook.wait import WaitSpinner, spinner_enabled

USAGE_EPILOG = """\
plai and plaibook are the same program. The pip/uv distribution name is plaibook
(not plai, which is taken on PyPI, and not ansible-plaibook).

pip install plaibook vendors review.yml into the wheel. plai review with no
arguments reviews HEAD in the current directory. First run installs Galaxy
collections into ~/.cache/ansible-plaibook/collections (never ~/.ansible).
That install is the playbook; --root points at a local checkout instead.
The CLI shells out
to ansible-playbook and reads last_run.<run_id>.json. It does not rescore
findings or scrape playbook stdout. It does not yet run ansible-playbook
aknochow.plaibook.review (that FQCN lands when plaibook is a collection).

Default stdout is a readable review (target, verdict, 0-100 scores,
Critical/Major with file:line + why). Quiet TTY waits show a spinner on
stderr (PLAIBOOK_SPINNER=0 to disable), with a second line for the current
stage (setup, checkout, scan, lenses, merge, explore, verify, persist).
--json / --yaml emit the structured last_run + summary fields. -v passes
-v to ansible-playbook (task names). Combined with --json/--yaml, ansible
output goes to stderr so stdout stays parseable. -vv / --debug passes -vv
(task names and module args) and skips the spinner. --full (or -v) adds
the findings.md report. A score line plus finding counts is not a review.
Same-commit cache hits print that they reused the prior review (why cost
is $0.00). -f / --force disables that fast path and re-runs the lenses.
A SKIPPED verdict (CI failing on the PR head) prints why and the failing
check names. `--ignore-ci` (`-e review_require_ci_passing=false`) reviews
anyway. `--triage-ci` (`-e review_triage_ci_failures=true`) explains the
failures and does not dispatch lenses. Passing both is an error.

First review with no operator config prompts for a provider and writes
~/.config/ansible-plaibook/vars.yml.
OpenAI-compatible reviews use grok-4.7 at https://api.x.ai/v1 when
XAI_API_KEY or GROK_API_KEY is set and OPENAI_API_KEY is not, or when
-e review_openai_model=grok-4.7 and OPENAI_BASE_URL is unset.
PR/branch reviews skip nested OpenShell when this process is already
inside an OpenShell sandbox. They fail closed if the SDK is not
importable from this interpreter (--no-sandbox to review on the host,
--sandbox to require it).

AAP / execution-environment jobs keep calling ansible-playbook review.yml.

Examples:
  pip install plaibook
  plai review
  plai review org/repo/123
  plai review org/repo/pull/123
  plaibook review org/repo/123
  plai review --commit
  plai review --commit --repo /path/to/repo --sha abc1234
  plai review --commit --sha abc1234..def5678
  plai review org/repo/123 --json
  plai review org/repo/123 --yaml
  plai review org/repo/123 -v
  plai review org/repo/123 -vv
  plai review org/repo/123 --debug
  plai review org/repo/123 --full
  plai review org/repo/123 -f
  plai review org/repo/123 --provider xai
  plai review org/repo/123 --no-sandbox
  plai review org/repo/123 --ee
  plai update
  plai update --check
  plai update --branch main
  plai update --branch v0.1.26
  plai skill
  plai skill output
  plai skill --list
  plai skill status
  plai skill enable
"""


def _prog_name() -> str:
    name = Path(sys.argv[0]).name
    if not name or name.endswith(".py") or name == "-c":
        return "plaibook"
    return name



SKILL_ACTIONS = ("status", "enable", "disable", "install")


def _provider_arg(value: str) -> str:
    if value not in FAMILIES:
        raise argparse.ArgumentTypeError(unknown_provider_message(value))
    return value

def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    program = prog or _prog_name()
    parser = argparse.ArgumentParser(
        prog=program,
        description="plaibook CLI (also installed as plai).",
        epilog=USAGE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=version_text(),
    )
    sub = parser.add_subparsers(dest="command")

    review = sub.add_parser(
        "review",
        help="Run review.yml (pr / commit / branch).",
        description="Wrap ansible-playbook review.yml and print a readable review.",
    )
    review.add_argument(
        "target",
        nargs="?",
        help="PR/MR identifier: org/repo/N, org/repo/pull/N, gitlab:org/repo/N, or a full GitHub/GitLab URL.",
    )
    mode = review.add_mutually_exclusive_group()
    mode.add_argument(
        "--commit",
        action="store_true",
        help=("review_type=commit. Default when no PR/MR target is given (reviews HEAD in the current directory)."),
    )
    mode.add_argument(
        "--branch",
        metavar="TARGET",
        dest="branch_target",
        help="review_type=branch with this branch_review_target.",
    )
    review.add_argument(
        "--repo",
        dest="repo_path",
        help="Local repo path for --commit (default: current directory).",
    )
    review.add_argument(
        "--sha",
        dest="commit_sha",
        help="Commit SHA, or a two-dot range BASE..TIP, for --commit (default: HEAD).",
    )
    review.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help=("Pass -v to ansible-playbook (task names). Repeat for more (-vv / --debug shows module args)."),
    )
    review.add_argument(
        "--debug",
        action="store_true",
        help="Debug mode: ansible-playbook -vv (task names and args). No spinner.",
    )
    fmt = review.add_mutually_exclusive_group()
    fmt.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Write the structured summary to stdout (no pretty block).",
    )
    fmt.add_argument(
        "--yaml",
        action="store_true",
        dest="as_yaml",
        help="Write the structured summary to stdout as YAML (no pretty block).",
    )
    review.add_argument(
        "--full",
        action="store_true",
        help="Include the full findings.md report after the pretty review.",
    )
    review.add_argument(
        "-f",
        "--force",
        action="store_true",
        help=(
            "Force a full review even when this commit was already reviewed "
            "(sets review_same_commit_fast_path_enabled=false)."
        ),
    )
    review.add_argument(
        "--notes",
        dest="review_extra_notes",
        help="Trusted operator notes for this run. A colon in the text is kept.",
    )
    review.add_argument(
        "--ignore-ci",
        dest="ignore_ci",
        action="store_true",
        help="Review even when CI is failing (sets review_require_ci_passing=false).",
    )
    review.add_argument(
        "--triage-ci",
        dest="triage_ci",
        action="store_true",
        help=(
            "Explain failing CI checks and do not dispatch lenses "
            "(sets review_triage_ci_failures=true)."
        ),
    )
    review.add_argument(
        "--post",
        action="store_true",
        help="Set post_results=true (write back to the PR/MR).",
    )
    review.add_argument(
        "--fail-on-regressions",
        dest="fail_on_regressions",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override fail_on_regressions (commit defaults to true).",
    )
    review.add_argument(
        "--provider",
        dest="provider",
        metavar="FAMILY",
        # A type check, not choices=, so a removed provider such as cursor
        # gets the same "was removed" message as a saved vars.yml.
        type=_provider_arg,
        help=(
            f"One of: {', '.join(FAMILIES)}. "
            "Set agent_family and save it to ~/.config/ansible-plaibook/vars.yml. "
            "openai uses grok-4.7 at https://api.x.ai/v1 when XAI_API_KEY or "
            "GROK_API_KEY is set and OPENAI_API_KEY is not."
        ),
    )
    review.add_argument(
        "--sandbox",
        dest="use_sandbox",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Run PR/branch briefing in an OpenShell sandbox. Default is on for "
            "pr/branch when this process is not already inside OpenShell. "
            "Python 3.10 switches to ~/.cache/ansible-plaibook/sandbox-runtime "
            "(Python 3.11+). --no-sandbox stays on this interpreter."
        ),
    )
    review.add_argument(
        "--ee",
        action="store_true",
        help=(
            "Experimental. Run this PR/MR or branch review in one execution-environment container "
            "with ansible-navigator. Keeps ~/.ssh, the SSH agent, and other provider "
            "keys out of the review. The key this review uses is still inside the "
            "container with the commands that read PR content. See docs/execution-environment.md."
        ),
    )
    review.add_argument(
        "--ee-image",
        metavar="REF",
        help=(
            "Image for --ee, preferably by digest. "
            "Default: PLAIBOOK_EE_IMAGE, then ghcr.io/aknochow/plaibook-ee:<plaibook version>."
        ),
    )
    review.add_argument(
        "-e",
        "--extra-var",
        action="append",
        default=[],
        dest="cli_extra_vars",
        metavar="KEY=VALUE",
        help="Pass extra-vars to ansible-playbook (repeatable). true/false become booleans.",
    )
    review.add_argument(
        "--root",
        dest="playbook_root",
        help="Use a local playbook checkout instead of this pip install.",
    )

    update = sub.add_parser(
        "update",
        help="Upgrade the plaibook install that is running (or install a GitHub ref).",
        description=(
            "Upgrade the plaibook install that is running: pipx, uv tool, "
            "or a virtualenv. An editable checkout is left alone. "
            "With no flags this installs the current PyPI release. "
            "--branch installs that git ref and checks the recorded spec. "
            "--check compares versions and does not install. "
            "Without a terminal, pass --yes."
        ),
    )
    update.add_argument(
        "--branch",
        metavar="REF",
        help=(
            "Install this GitHub ref into the running install "
            "(pipx, uv tool, or the current virtualenv; branch, tag, or commit SHA) "
            "instead of the PyPI release."
        ),
    )
    update.add_argument(
        "--check",
        action="store_true",
        help="Check for updates without installing.",
    )
    update.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip confirmation prompt.",
    )
    update.add_argument(
        "--skill",
        choices=(review_skill.ENABLED, review_skill.DISABLED),
        help="Same as plai config set plai_skill enabled|disabled (or plai skill enable/disable).",
    )

    config = sub.add_parser(
        "config",
        help="Show or change operator settings in vars.yml.",
        description=(
            "Operator settings live in $XDG_CONFIG_HOME/ansible-plaibook/vars.yml "
            "(default ~/.config/ansible-plaibook/vars.yml). review.yml loads them, "
            "and -e extra-vars still win. A setting whose name looks secret is never "
            "printed and cannot be set here: keep secrets in the environment."
        ),
    )
    config_sub = config.add_subparsers(dest="config_command", metavar="ACTION")
    config_sub.add_parser("list", help="Print every setting.")
    config_set = config_sub.add_parser("set", help="Store one value, read as YAML (true, 14, openai).")
    config_set.add_argument("key", metavar="KEY")
    config_set.add_argument("value", metavar="VALUE")
    config_add = config_sub.add_parser("add", help="Append a value to a list setting.")
    config_add.add_argument("key", metavar="KEY")
    config_add.add_argument("value", metavar="VALUE")
    config_remove = config_sub.add_parser("remove", help="Unset KEY, or remove VALUE from a list setting.")
    config_remove.add_argument("key", metavar="KEY")
    config_remove.add_argument("value", metavar="VALUE", nargs="?")

    prune = sub.add_parser(
        "prune",
        help="Show and remove plaibook leftovers: old scratch, logs, results, and reports.",
        description=(
            "Lists what it would remove, grouped by kind, with sizes. Nothing is "
            "removed without --yes. By default: run scratch and leaked clones "
            "older than the playbook timeout, logs and last_run files older than "
            "review_log_retention_days, and orphaned worktree-* directories in the "
            "cache. Reports only with --reports --older-than. The ledger is never "
            "removed. Refuses to remove anything while a plai review is running."
        ),
    )
    prune.add_argument("-y", "--yes", action="store_true", help="Remove (and move) what is listed.")
    prune.add_argument(
        "--reports",
        action="store_true",
        help="Also remove review reports older than --older-than. Each one gets a ledger record.",
    )
    prune.add_argument(
        "--older-than",
        metavar="AGE",
        help="With --reports: days, like 90, 90d or 12w.",
    )
    prune.add_argument(
        "--migrate",
        action="store_true",
        help=(
            "Move reports from ~/reviews and the ledger from ~/.cache/ansible-plaibook/ledger "
            "into the XDG data directory."
        ),
    )

    skill = sub.add_parser(
        "skill",
        help="Print the plai skill for agents, or manage its installed copies.",
        description=(
            "With no argument, print SKILL.md. With a topic, print that "
            "reference file. Both are the files this install ships, the same "
            "bytes an installed copy has. status, enable, disable and install "
            "manage the copies plai keeps for each agent CLI it finds."
        ),
    )
    skill.add_argument(
        "name",
        nargs="?",
        metavar="TOPIC|ACTION",
        help=f"A topic from --list, or one of: {', '.join(SKILL_ACTIONS)}.",
    )
    skill.add_argument(
        "--list",
        action="store_true",
        dest="list_topics",
        help="List the reference topics.",
    )

    return parser


def _parse_extra_var(item: str) -> tuple[str, object]:
    key, sep, value = item.partition("=")
    key = key.strip()
    if not sep or not key:
        raise ValueError(f"extra-var {item!r} must be KEY=VALUE")
    lowered = value.lower()
    if lowered == "true":
        return key, True
    if lowered == "false":
        return key, False
    return key, value


def extra_vars_from_args(args: argparse.Namespace, run_id: str) -> dict:
    extras: dict = {"last_run_id": run_id}
    if args.commit:
        extras["review_type"] = "commit"
        if args.repo_path:
            extras["repo_path"] = os.path.abspath(os.path.expanduser(args.repo_path))
        if args.commit_sha:
            extras["commit_sha"] = args.commit_sha
    elif args.branch_target:
        extras["review_type"] = "branch"
        extras["branch_review_target"] = args.branch_target
    else:
        extras["review_type"] = "pr"
        extras["review_targets_raw"] = args.target
    if args.review_extra_notes:
        extras["review_extra_notes"] = args.review_extra_notes
    if args.post:
        extras["post_results"] = True
    if args.fail_on_regressions is not None:
        extras["fail_on_regressions"] = bool(args.fail_on_regressions)
    if getattr(args, "use_sandbox", None) is not None:
        extras["use_sandbox"] = bool(args.use_sandbox)
    if getattr(args, "force", False):
        extras["review_same_commit_fast_path_enabled"] = False
    if getattr(args, "ignore_ci", False):
        extras["review_require_ci_passing"] = False
    if getattr(args, "triage_ci", False):
        extras["review_triage_ci_failures"] = True
    for item in getattr(args, "cli_extra_vars", None) or []:
        key, value = _parse_extra_var(item)
        if key == "last_run_id":
            raise ValueError(
                "last_run_id is owned by the CLI; omit -e last_run_id= (the wrapper already generates one)."
            )
        extras[key] = value
    return extras


def ansible_verbosity(args: argparse.Namespace) -> int:
    """How many -v flags to pass to ansible-playbook.

    ``--debug`` is at least 2 (ansible -vv). ``-v`` as a boolean (tests)
    counts as 1.
    """
    raw = getattr(args, "verbose", 0)
    if raw is True:
        level = 1
    elif raw is False or raw is None:
        level = 0
    else:
        level = int(raw)
    if getattr(args, "debug", False):
        level = max(level, 2)
    return level


def _validate_review_args(args: argparse.Namespace) -> str | None:
    if args.commit:
        if args.target:
            return "review --commit does not take a PR/MR target"
        return None
    if args.branch_target:
        if args.target:
            return "review --branch does not take a positional PR/MR target"
        return None
    if args.target:
        return None
    args.commit = True
    return None


def ci_modes_conflict(args: argparse.Namespace, extras: dict) -> str | None:
    """Both ignore-CI and triage-CI stop the run before a review or a diagnosis."""
    ignore = bool(getattr(args, "ignore_ci", False)) or extras.get("review_require_ci_passing") is False
    triage = bool(getattr(args, "triage_ci", False)) or extras.get("review_triage_ci_failures") is True
    if ignore and triage:
        return (
            "Pass only one of --ignore-ci and --triage-ci "
            "(-e review_require_ci_passing=false or -e review_triage_ci_failures=true)."
        )
    return None


def _wants_sandbox(extras: dict) -> bool:
    """True when this run will create an OpenShell sandbox."""
    if extras.get("use_sandbox") is False:
        return False
    if running_inside_openshell() and extras.get("use_sandbox") is not True:
        return False
    if extras.get("use_sandbox") is True:
        return True
    return extras.get("review_type") != "commit"


def _apply_sandbox_fallback(args: argparse.Namespace, extras: dict) -> str | None:
    """Fail closed when a PR/branch review cannot create the default sandbox."""
    if extras.get("review_type") == "commit" and "use_sandbox" not in extras:
        return None
    if extras.get("use_sandbox") is True and not openshell_available():
        return (
            "OpenShell SDK is not importable from "
            f"{sys.executable}. Pass --no-sandbox to review on this interpreter."
        )
    if "use_sandbox" in extras:
        return None
    if extras.get("review_type") == "commit":
        return None
    if running_inside_openshell():
        extras["use_sandbox"] = False
        return None
    if openshell_available():
        return None
    return (
        "OpenShell SDK is not importable from "
        f"{sys.executable}. PR/branch reviews run untrusted checklist "
        "commands and require a sandbox. Pass --no-sandbox to review on "
        "this interpreter."
    )


def _playbook_env(failures_path: str, extra: dict[str, str] | None = None) -> dict[str, str] | None:
    """Env for ansible-playbook. Empty means leave the subprocess env unchanged."""
    env: dict[str, str] = {}
    if failures_path:
        env["PLAIBOOK_TASK_FAILURES_LOG"] = failures_path
    if extra:
        env.update(extra)
    return env or None


_FAILURE_LOG_UNAVAILABLE = (
    "task-failure log unavailable; rerun with -v to see failed tasks\n"
)


def _emit_task_failures(
    path: str,
    args: argparse.Namespace,
    *,
    captured_already_shown: bool,
    playbook_rc: int = 0,
    log_unavailable: bool = False,
) -> None:
    """Reprint the failure log when quiet mode discarded callback display.

    Verbose runs already showed it. A dumped ansible transcript already
    contains it. The private directory is removed after this read: the
    reprint is the last use of the file. Quiet mode does not fall back
    to that transcript. It says the log is unavailable instead.
    """
    quiet = ansible_verbosity(args) == 0
    if log_unavailable or not path:
        if quiet and (log_unavailable or playbook_rc != 0):
            sys.stderr.write(_FAILURE_LOG_UNAVAILABLE)
        return
    text = read_task_failures_log(path)
    if text and not captured_already_shown and quiet:
        sys.stderr.write(text)
        if not text.endswith("\n"):
            sys.stderr.write("\n")
    elif quiet and playbook_rc != 0 and not text:
        sys.stderr.write(_FAILURE_LOG_UNAVAILABLE)
    discard_task_failure_log(path)


def _emit_summary(document: dict, args: argparse.Namespace) -> None:
    if args.as_json:
        dump_json(document, sys.stdout)
        return
    if args.as_yaml:
        dump_yaml(document, sys.stdout)
        return
    sys.stdout.write(
        format_pretty(
            document,
            full=bool(getattr(args, "full", False) or ansible_verbosity(args)),
        )
    )


def _progress_line(args: argparse.Namespace) -> str:
    if args.commit:
        repo = sanitize_display_line(args.repo_path or ".")
        sha = sanitize_display_line(args.commit_sha or "HEAD")
        kind = "commits" if ".." in sha else "commit"
        return f"Reviewing {kind} {sha} in {repo}\n"
    if args.branch_target:
        return f"Reviewing branch {sanitize_display_line(args.branch_target)}\n"
    return f"Reviewing {sanitize_display_line(args.target)}\n"


def cmd_review(args: argparse.Namespace) -> int:
    try:
        require_supported_python()
    except UnsupportedPythonError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    error = _validate_review_args(args)
    if error:
        print(error, file=sys.stderr)
        return 2

    try:
        root = Path(args.playbook_root).expanduser().resolve() if args.playbook_root else find_playbook_root()
        if args.playbook_root and not ((root / "review.yml").is_file() and (root / "ansible.cfg").is_file()):
            print(
                f"--root {root} does not contain review.yml and ansible.cfg",
                file=sys.stderr,
            )
            return 2
    except PlaybookNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    run_id = generate_run_id()
    try:
        extras = extra_vars_from_args(args, run_id)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    conflict = ci_modes_conflict(args, extras)
    if conflict:
        print(conflict, file=sys.stderr)
        return 2
    try:
        _prune_old_run_files(extras)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if getattr(args, "ee", False):
        return _cmd_review_ee(args, root, run_id, extras)
    if getattr(args, "ee_image", None):
        print("--ee-image needs --ee.", file=sys.stderr)
        return 2
    from plaibook.runtime import controller_python

    wrapper = controller_python()
    if wrapper:
        extras["controller_python"] = wrapper
    if _wants_sandbox(extras):
        try:
            reexec_sandbox_runtime(stderr=sys.stderr)
        except OpenshellSdkError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    try:
        ensure_collections(root, stderr=sys.stderr)
    except CollectionInstallError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if getattr(args, "provider", None) or "agent_family" not in extras:
        try:
            resolve_family(
                cli_family=getattr(args, "provider", None),
                stdin=sys.stdin,
                stderr=sys.stderr,
            )
        except (ValueError, ConfigError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    family = extras.get("agent_family") or load_vars().get("agent_family")
    if not family:
        family = (os.environ.get("ANSIBLE_REVIEW_AGENT_FAMILY") or "").strip() or None
    if family:
        try:
            ensure_provider_sdk(str(family), stderr=sys.stderr)
        except ProviderSdkError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    sandbox_error = _apply_sandbox_fallback(args, extras)
    if sandbox_error:
        print(sandbox_error, file=sys.stderr)
        return 2
    try:
        command = build_ansible_command(
            extra_vars=extras,
            playbook_root=root,
            verbosity=ansible_verbosity(args),
        )
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    keep_scratch = not _cleanup_clone_enabled(extras)

    def run_playbook(*, verbose: bool, env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
        # The run's clones live in its own scratch directory, removed here
        # after a failure, a timeout, or Ctrl-C too. The playbook's own
        # cleanup does not run when the process group is killed.
        scratch = run_scratch_dir(run_id, runtime_tmp_dir())
        try:
            return run_ansible_playbook(
                command, playbook_root=root, verbose=verbose, env=env, tmp_dir=scratch
            )
        finally:
            if keep_scratch:
                print(
                    f"Kept this run's scratch directory at {scratch} (review_cleanup_clone=false)",
                    file=sys.stderr,
                )
            else:
                shutil.rmtree(scratch, ignore_errors=True)

    return _run_and_report(
        args,
        run=run_playbook,
        scratch_dir=runtime_tmp_dir,
        summary_file=last_run_path(run_id),
    )


# Shared lock held for the rest of this process, so another plai review
# does not prune while this one runs. See plaibook.retention.start_run.
_RUN_LOCK_FD: int | None = None


def _prune_old_run_files(extras: dict) -> None:
    """Remove cache run files older than review_log_retention_days. Raises ValueError on a bad setting."""
    global _RUN_LOCK_FD
    if _RUN_LOCK_FD is not None:
        return
    try:
        operator_vars = load_vars()
    except ConfigError:
        operator_vars = {}
    days = retention.retention_days(extras, operator_vars)
    result, _RUN_LOCK_FD = retention.start_run(days)
    if result.removed:
        print(
            f"Removed {len(result.removed)} run files older than {days} days ({retention.SETTING}).",
            file=sys.stderr,
        )
    for error in result.errors:
        print(f"Could not prune old run files: {error}", file=sys.stderr)


def _cleanup_clone_enabled(extras: dict) -> bool:
    """review_cleanup_clone from extra-vars, then vars.yml; true unless set false."""
    if "review_cleanup_clone" in extras:
        value = extras["review_cleanup_clone"]
    else:
        try:
            value = load_vars().get("review_cleanup_clone", True)
        except ConfigError:
            value = True
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "no", "off", "0")


def _run_and_report(
    args: argparse.Namespace,
    *,
    run: Callable[..., subprocess.CompletedProcess[str]],
    scratch_dir: Callable[[], Path],
    summary_file: Path,
    finalize: Callable[[], None] | None = None,
) -> int:
    """Run the playbook with the spinner and failure log, then print last_run."""
    structured = args.as_json or args.as_yaml
    inherit_tty = (not structured) and ansible_verbosity(args) > 0
    failures_path = ""
    log_unavailable = False
    try:
        _, failures_path = create_task_failures_log(directory=str(scratch_dir()))
    except (OSError, ScratchDirError):
        failures_path = ""
        log_unavailable = True
    try:
        if inherit_tty:
            sys.stderr.write(_progress_line(args))
            sys.stderr.flush()
            result = run(
                verbose=True,
                env=_playbook_env(failures_path),
            )
        elif spinner_enabled(sys.stderr):
            progress_dir, progress_path = create_progress_file(directory=str(scratch_dir()))
            try:
                with WaitSpinner(
                    _progress_line(args).rstrip("\n"),
                    stream=sys.stderr,
                    progress_file=progress_path,
                ):
                    result = run(
                        verbose=False,
                        env=_playbook_env(failures_path, {"PLAIBOOK_PROGRESS_FILE": progress_path}),
                    )
            finally:
                Path(progress_path).unlink(missing_ok=True)
                try:
                    Path(progress_dir).rmdir()
                except OSError:
                    pass
        else:
            if not structured:
                sys.stderr.write(_progress_line(args))
                sys.stderr.flush()
            result = run(
                verbose=False,
                env=_playbook_env(failures_path),
            )
    except PlaybookInterruptedError:
        # On the spinner path, WaitSpinner.__exit__ has already restored
        # the terminal. Drop the unused failure log and exit 128+SIGINT.
        if failures_path:
            discard_task_failure_log(failures_path)
        return 130
    except (PlaybookTimeoutError, ScratchDirError, ee.EeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        _emit_task_failures(
            failures_path,
            args,
            captured_already_shown=False,
            playbook_rc=2,
            log_unavailable=log_unavailable,
        )
        return 2
    captured = "" if inherit_tty else ((result.stderr or "") + (result.stdout or ""))
    showed_structured_capture = False
    if structured and ansible_verbosity(args) > 0 and captured.strip():
        sys.stderr.write(captured)
        if not captured.endswith("\n"):
            sys.stderr.write("\n")
        captured = ""
        showed_structured_capture = True
    if finalize is not None:
        try:
            finalize()
        except (ee.EeError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            _emit_task_failures(
                failures_path,
                args,
                captured_already_shown=showed_structured_capture,
                playbook_rc=result.returncode,
                log_unavailable=log_unavailable,
            )
            return 2
    # Always last_run.<run_id>.json — never last_run.json. The playbook
    # always-block writes both (including same-commit cache hits); the
    # canonical path is last-write-wins and can belong to another run.
    if not summary_file.is_file():
        showed_capture = False
        if captured.strip():
            sys.stderr.write(captured)
            if not captured.endswith("\n"):
                sys.stderr.write("\n")
            showed_capture = True
        print(
            f"ansible-playbook exited {result.returncode} without writing {summary_file}",
            file=sys.stderr,
        )
        _emit_task_failures(
            failures_path,
            args,
            captured_already_shown=showed_capture or showed_structured_capture,
            playbook_rc=result.returncode,
            log_unavailable=log_unavailable,
        )
        return result.returncode if result.returncode else 2

    try:
        document = enrich_last_run(load_json(summary_file), last_run_file=summary_file)
    except SummaryError as exc:
        print(str(exc), file=sys.stderr)
        _emit_task_failures(
            failures_path,
            args,
            captured_already_shown=showed_structured_capture,
            playbook_rc=result.returncode,
            log_unavailable=log_unavailable,
        )
        return 2
    _emit_summary(document, args)
    _emit_task_failures(
        failures_path,
        args,
        captured_already_shown=showed_structured_capture,
        playbook_rc=result.returncode,
        log_unavailable=log_unavailable,
    )
    return result.returncode


def _ee_refusal(args: argparse.Namespace, extras: dict) -> str | None:
    if args.commit:
        return (
            "--ee reviews a PR/MR or a branch. A local commit is your own content, and "
            "the review writes into that checkout. Run it without --ee."
        )
    if args.branch_target and os.path.exists(os.path.expanduser(args.branch_target)):
        return "--ee cannot read a local path. Pass a remote branch reference, or run without --ee."
    if extras.get("use_sandbox") is True:
        return "--ee does not start an OpenShell sandbox inside the container. Pass one of --ee and --sandbox."
    return None


def _host_path_var(value: object, default: Path) -> Path:
    """An absolute host path from extra-vars or vars.yml, or *default*."""
    if isinstance(value, str) and value.strip() and "{{" not in value:
        return Path(value).expanduser().absolute()
    return default


def _cmd_review_ee(args: argparse.Namespace, root: Path, run_id: str, extras: dict) -> int:
    """One review in one container, started with ansible-navigator."""
    refusal = _ee_refusal(args, extras)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    if getattr(args, "provider", None) or "agent_family" not in extras:
        try:
            resolve_family(
                cli_family=getattr(args, "provider", None),
                stdin=sys.stdin,
                stderr=sys.stderr,
            )
        except (ValueError, ConfigError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    try:
        operator_vars = load_vars()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    family = (
        extras.get("agent_family")
        or operator_vars.get("agent_family")
        or (os.environ.get("ANSIBLE_REVIEW_AGENT_FAMILY") or "").strip()
        or None
    )
    if family == "claude_cli":
        print("--ee cannot use claude_cli. The claude binary is not in the image.", file=sys.stderr)
        return 2

    default_reviews = paths.reviews_dir()
    reviews_root = _host_path_var(
        extras.get("review_output_base") or operator_vars.get("review_output_base"),
        default_reviews,
    ).resolve()
    # The container's HOME is not yours, so the role cannot find the old
    # ~/reviews by itself. Mount it read-only while it exists, by the same
    # rule briefing.yml uses outside the container: review_output_base
    # resolves to the default path, and review_legacy_output_base is not
    # set to ''. A set review_legacy_output_base names the directory to use.
    legacy_reviews: Path | None = None
    legacy_setting = extras.get("review_legacy_output_base", operator_vars.get("review_legacy_output_base"))
    legacy_opted_out = legacy_setting is not None and not str(legacy_setting).strip()
    if reviews_root == default_reviews.resolve() and not legacy_opted_out:
        candidate = _host_path_var(legacy_setting, paths.legacy_reviews_dir())
        if candidate.is_dir() and not candidate.is_symlink() and candidate.resolve() != reviews_root:
            legacy_reviews = candidate.resolve()
    if legacy_setting is not None and not legacy_opted_out and legacy_reviews is None:
        # The default ~/reviews being absent is normal; a path you named is not.
        named = _host_path_var(legacy_setting, paths.legacy_reviews_dir())
        if reviews_root != default_reviews.resolve():
            reason = "review_output_base is not the default"
        elif named.is_symlink():
            reason = "it is a symlink"
        elif not named.is_dir():
            reason = "it is not a directory"
        else:
            reason = "it is the reports directory itself"
        print(f"review_legacy_output_base {named} is not mounted: {reason}.", file=sys.stderr)
    ledger_dir = _host_path_var(
        extras.get("review_run_ledger_dir")
        or operator_vars.get("review_run_ledger_dir")
        or os.environ.get("ANSIBLE_REVIEW_RUN_LEDGER_DIR"),
        paths.ledger_dir(),
    )
    ledger_name = ee.ledger_host_name()
    target = args.branch_target or args.target

    environ = dict(os.environ)
    try:
        navigator = ee.navigator_bin()
        engine = ee.find_engine()
        reviews_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        run_dirs = ee.prepare_run(run_id)
    except (ee.EeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        host_env = ee.engine_env(run_dirs)
        if not (environ.get("GITHUB_TOKEN") or environ.get("GH_TOKEN")):
            token = ee.github_token_from_cli()
            if token:
                environ["GH_TOKEN"] = token
        credentials = ee.credential_names(str(family) if family else None, target, environ)
        for name in credentials:
            host_env[name] = environ[name]
        options = ee.container_options(run_dirs, engine, host_env)
        extras = {
            **extras,
            "use_sandbox": False,
            "review_runtime_from_image": True,
            "ansible_python_interpreter": ee.IMAGE_PYTHON,
            "review_output_base": str(reviews_root),
            "review_default_output_base": str(reviews_root if legacy_reviews else default_reviews),
            "review_legacy_output_base": str(legacy_reviews) if legacy_reviews else "",
            "review_run_ledger_dir": str(run_dirs.ledger),
            "review_run_ledger_host": ledger_name,
        }
        image = ee.resolve_image(getattr(args, "ee_image", None))
        if image == ee.default_image():
            image = ee.verify_release_image(image)
        else:
            print(f"--ee is running {image}, which plai has not verified.", file=sys.stderr)
        package_dir = Path(__file__).resolve().parent
        mount_root = ee.stage_checkout(root, run_dirs)
        if mount_root != root.resolve() and package_dir.is_relative_to(root.resolve()):
            package_dir = mount_root / package_dir.relative_to(root.resolve())

        def run_container(*, verbose: bool, env: dict[str, str] | None) -> subprocess.CompletedProcess[str]:
            command = ee.build_navigator_command(
                navigator=navigator,
                engine=engine,
                image=image,
                run=run_dirs,
                playbook_root=mount_root,
                package_dir=package_dir,
                reviews_root=reviews_root,
                legacy_reviews_root=legacy_reviews,
                extra_vars=extras,
                credentials=credentials,
                options=options,
                extra_env=env,
                verbosity=ansible_verbosity(args),
            )
            try:
                return run_process_group(
                    command,
                    env=host_env,
                    verbose=verbose,
                    timeout=playbook_timeout_seconds(),
                    cwd=str(run_dirs.home),
                    stdin=subprocess.DEVNULL,
                )
            except (PlaybookTimeoutError, PlaybookInterruptedError):
                ee.stop_run_containers(engine, run_id, host_env)
                raise

        def publish() -> None:
            ee.publish_results(
                run_dirs,
                reviews_root=reviews_root,
                ledger_dir=ledger_dir,
                ledger_name=ledger_name,
                legacy_reviews_root=legacy_reviews,
            )

        return _run_and_report(
            args,
            run=run_container,
            scratch_dir=lambda: run_dirs.tmp,
            summary_file=last_run_path(run_id),
            finalize=publish,
        )
    except ee.EeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        ee.remove_run(run_dirs)


def _print_pipx_output(result: subprocess.CompletedProcess[str]) -> None:
    text = (result.stdout or "").strip()
    if text:
        print(text, file=sys.stderr)


def _pipx_failed(result: subprocess.CompletedProcess[str], label: str = "pipx") -> int:
    print(f"{label} failed:", file=sys.stderr)
    for stream in (result.stderr, result.stdout):
        tail = (stream or "")[-2000:].strip()
        if tail:
            print(tail, file=sys.stderr)
    return 2


def _confirmed(args: argparse.Namespace, message: str) -> bool:
    """Confirm an install. A non-interactive run must pass --yes."""
    if args.yes:
        return True
    if not sys.stdin.isatty():
        print("Pass --yes to update without a prompt.", file=sys.stderr)
        return False
    return prompt_confirm(message)


def _editable_refusal() -> int:
    print(
        "This plai is an editable install. plai update will not replace that checkout.",
        file=sys.stderr,
    )
    return 2


def _unknown_install_refusal() -> int:
    print(
        "plai update does not know how this plaibook was installed. "
        "Use `pipx install plaibook` or `uv tool install plaibook`.",
        file=sys.stderr,
    )
    return 2


def _skill_setting(*, ask: bool) -> str | None:
    """plai_skill from vars.yml. Asks once and saves when unset and ``ask``."""
    try:
        current = review_skill.setting(load_vars())
    except ConfigError:
        return None
    if current is not None or not ask:
        return current
    locations = review_skill.detected_locations()
    if not locations:
        return None
    chosen = (
        review_skill.ENABLED
        if review_skill.ask_to_enable(locations, stdin=sys.stdin, stderr=sys.stderr)
        else review_skill.DISABLED
    )
    try:
        path = save_vars({review_skill.SETTING: chosen})
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return None
    print(
        f"Saved plai_skill: {chosen} to {path}. Change it with plai skill enable|disable.",
        file=sys.stderr,
    )
    if chosen == review_skill.ENABLED:
        review_skill.sync_to_stderr()
    return chosen


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _skill_before_review() -> None:
    """The first interactive run asks once. When enabled, flag stale copies; only plai update rewrites them."""
    if _skill_setting(ask=_interactive()) != review_skill.ENABLED:
        return
    stale = review_skill.stale_copies()
    if stale:
        print(
            "Note: the plai skill copy for agent CLIs is out of date. This review is not affected. "
            "Run plai skill install to refresh it.",
            file=sys.stderr,
        )


def _skill_precheck(args: argparse.Namespace) -> str | None:
    """Print plai_skill before an update. Asks once when unset on a terminal."""
    chosen = _skill_setting(ask=_interactive() and not args.check)
    if chosen == review_skill.ENABLED:
        labels = ", ".join(location.label for location in review_skill.detected_locations())
        print(f"plai skill: enabled ({labels or 'no agent CLIs found'})", file=sys.stderr)
        if args.check:
            review_skill.print_results(review_skill.sync_skill(write=False), stderr=sys.stderr)
    elif chosen == review_skill.DISABLED:
        print("plai skill: disabled (plai skill enable turns it on)", file=sys.stderr)
    else:
        print("plai skill: not set (plai skill enable turns it on)", file=sys.stderr)
    return chosen


def _cmd_update_skill(choice: str) -> int:
    try:
        path = save_vars({review_skill.SETTING: choice})
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"Saved plai_skill: {choice} to {path}", file=sys.stderr)
    if choice == review_skill.ENABLED:
        return review_skill.sync_to_stderr()
    print("plai no longer updates the plai skill. Existing copies are left in place.", file=sys.stderr)
    return 0


def _sync_review_skill_from_install() -> None:
    """Load the skill from the install on disk after pipx or uv replaces it."""
    code = (
        "from plaibook.skill import sync_to_stderr\n"
        "raise SystemExit(sync_to_stderr())\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-c", code],
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Could not install the plai skill: {exc}", file=sys.stderr)
        return
    if result.returncode != 0:
        print(
            "plai skill sync did not complete successfully after update.",
            file=sys.stderr,
        )


def _skill_status() -> int:
    """Print the setting and each location's copy. Writes nothing.

    Exit 1 when the setting cannot be read or a copy cannot be checked.
    """
    config_error = False
    try:
        chosen = review_skill.setting(load_vars())
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        config_error = True
        chosen = None
    if config_error:
        print("plai skill: unknown (the settings file could not be read)")
    else:
        hint = {
            review_skill.ENABLED: "plai update keeps these copies current",
            review_skill.DISABLED: "plai does not update these copies; plai skill enable turns it on",
            None: "plai skill enable turns it on",
        }[chosen]
        print(f"plai skill: {chosen or 'not set'} ({hint})")
    results = review_skill.sync_skill(write=False)
    if not results:
        print("  no agent CLIs found")
    review_skill.print_results(results, stderr=sys.stdout)
    if config_error:
        return 1
    return 1 if any(item.state == review_skill.ERROR for item in results) else 0


def _skill_install() -> int:
    """Install or refresh the copies now, whatever plai_skill says."""
    if not review_skill.detected_locations():
        print("plai skill: no agent CLIs found; nothing installed", file=sys.stderr)
        return 0
    rc = review_skill.sync_to_stderr()
    if rc == 0:
        print("plai skill: every copy is in sync", file=sys.stderr)
    try:
        chosen = review_skill.setting(load_vars())
    except ConfigError:
        chosen = None
    if chosen != review_skill.ENABLED:
        print(
            "plai update will not keep these copies current. plai skill enable turns that on.",
            file=sys.stderr,
        )
    return rc


def cmd_skill(args: argparse.Namespace) -> int:
    """plai skill [TOPIC|ACTION] [--list]."""
    try:
        if args.list_topics:
            if args.name:
                print("plai skill --list takes no topic", file=sys.stderr)
                return 2
            for name, title in review_skill.topics():
                print(f"{name}\t{title}" if title else name)
            return 0
        if args.name == "status":
            return _skill_status()
        if args.name == "enable":
            return _cmd_update_skill(review_skill.ENABLED)
        if args.name == "disable":
            return _cmd_update_skill(review_skill.DISABLED)
        if args.name == "install":
            return _skill_install()
        sys.stdout.write(review_skill.read_topic(args.name))
        return 0
    except (review_skill.SkillError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def cmd_config(args: argparse.Namespace) -> int:
    """plai config list | set KEY VALUE | add KEY VALUE | remove KEY [VALUE]."""
    action = getattr(args, "config_command", None)
    try:
        if action in (None, "list"):
            settings = load_vars()
            print(f"# {vars_path()}")
            if settings:
                print(operator_config.render(settings))
            return 0
        if action == "set":
            if args.key == review_skill.SETTING:
                # Same as plai skill enable/disable: it also installs or stops managing copies.
                if args.value not in (review_skill.ENABLED, review_skill.DISABLED):
                    raise ConfigError(f"{review_skill.SETTING} is {review_skill.ENABLED} or {review_skill.DISABLED}.")
                return _cmd_update_skill(args.value)
            path, _value = operator_config.set_value(args.key, args.value)
            print(f"Saved {args.key} to {path}")
            return 0
        if action == "add":
            path, items, changed = operator_config.add_value(args.key, args.value)
            if changed:
                print(f"Saved {args.key} ({len(items)} item(s)) to {path}")
            else:
                print(f"{args.key} already has that item. Nothing changed.")
            return 0
        if action == "remove":
            path, changed = operator_config.remove_value(args.key, args.value)
            if not changed:
                what = f"{args.key} has no such item" if args.value is not None else f"{args.key} is not set"
                print(f"{what}. Nothing changed.")
            elif args.value is None:
                print(f"Removed {args.key} from {path}")
            else:
                print(f"Removed one item from {args.key} in {path}")
            return 0
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 2


def cmd_prune(args: argparse.Namespace) -> int:
    """plai prune [--yes] [--reports --older-than AGE] [--migrate]."""
    if args.reports != bool(args.older_than):
        print(
            "--reports and --older-than go together, for example: plai prune --reports --older-than 90d",
            file=sys.stderr,
        )
        return 2
    try:
        report_days = prune_mod.parse_age(args.older_than) if args.older_than else None
        operator_vars = load_vars()
        days = retention.retention_days({}, operator_vars)
        scratch_seconds = playbook_timeout_seconds()
    except (ValueError, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    where = prune_mod.default_paths()
    reviews = _host_path_var(operator_vars.get("review_output_base"), where["reviews"])
    ledger = _host_path_var(
        operator_vars.get("review_run_ledger_dir") or os.environ.get("ANSIBLE_REVIEW_RUN_LEDGER_DIR"),
        where["ledger"],
    )
    now = time.time()
    plans = [prune_mod.plan_cache(where["cache"], retention_days=days, scratch_seconds=scratch_seconds, now=now)]
    if report_days is not None:
        plans.append(prune_mod.plan_reports(reviews, older_than_days=report_days, now=now))
    if args.migrate:
        if reviews != where["reviews"]:
            print(
                f"--migrate moves reports into the default directory, but review_output_base is {reviews}. "
                "Move them by hand.",
                file=sys.stderr,
            )
            return 2
        plans.append(prune_mod.plan_migration(where["legacy_reviews"], reviews, where["legacy_ledger"], ledger))
    plan = prune_mod.merge(*plans)
    planning_failed = 1 if plan.errors else 0
    has_work = bool(plan.remove or plan.moves or plan.ledger_merges)
    lock = None
    if args.yes and has_work:
        try:
            lock = prune_mod.acquire_run_lock(where["cache"])
        except prune_mod.PruneError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    _print_prune_plan(plan, applied=lock is not None, retention_days=days)
    if lock is None:
        if has_work:
            print("Nothing was changed. Run plai prune again with --yes (and the same options) to do this.")
        return planning_failed
    try:
        result = prune_mod.apply(
            plan,
            ledger=ledger,
            host=prune_mod.ledger_host(configured=operator_vars.get("review_run_ledger_host")),
            reviews=reviews,
            legacy_reviews=where["legacy_reviews"],
            on_error=lambda message: print(f"  could not change {message}", file=sys.stderr),
        )
    finally:
        os.close(lock)
    freed = sum(item.size for item in result.removed)
    print(f"Removed {len(result.removed)} item(s), {prune_mod.human_size(freed)}.", end="")
    print(f" Moved {result.moved} file(s)." if (plan.moves or plan.ledger_merges) else "")
    return 1 if result.errors or planning_failed else 0


def _print_prune_plan(plan: "prune_mod.Plan", *, applied: bool, retention_days: int) -> None:
    verb = "Removing" if applied else "Would remove"
    if plan.remove:
        print(f"{verb}:")
        for kind, label in prune_mod.KIND_LABELS.items():
            items = [item for item in plan.remove if item.kind == kind]
            if items:
                size = prune_mod.human_size(sum(item.size for item in items))
                print(f"  {label:<32} {len(items):>5}  {size:>9}")
        print(f"  {'Total':<32} {len(plan.remove):>5}  {prune_mod.human_size(plan.total()):>9}")
    else:
        print("Nothing to remove.")
        if retention_days == 0:
            print("  review_log_retention_days is 0, so logs and last_run files are kept.")
    if plan.moves or plan.ledger_merges:
        size = sum(move.size for move in plan.moves) + sum(item[2] for item in plan.ledger_merges)
        print(f"{'Moving' if applied else 'Would move'} {len(plan.moves)} report file(s) and "
              f"{len(plan.ledger_merges)} ledger file(s), {prune_mod.human_size(size)}.")
    if plan.conflicts:
        print(
            "Left in place (not inside a review directory, already at the destination, or a symlink): "
            f"{len(plan.conflicts)} file(s)."
        )
        for path in plan.conflicts[:5]:
            print(f"  {path}")
    if plan.kept:
        print("Kept:")
        for item in plan.kept:
            print(f"  {item.path} ({prune_mod.human_size(item.size)}): {item.note}. Check it and delete it by hand.")
    for message in plan.errors:
        print(message, file=sys.stderr)


def cmd_update(args: argparse.Namespace) -> int:
    """Upgrade the install that is running, or install a GitHub ref into it."""
    if getattr(args, "skill", None):
        return _cmd_update_skill(args.skill)
    kind = running_install_kind()
    if kind == "editable" and not args.check:
        return _editable_refusal()
    if kind == "unknown" and not args.check:
        return _unknown_install_refusal()
    skill_setting = _skill_precheck(args)
    if kind == "uv":
        rc = _cmd_update_uv(args)
    elif kind == "venv":
        rc = _cmd_update_venv(args)
    else:
        rc = _cmd_update_pipx(args)
    if rc == 0 and not args.check and skill_setting == review_skill.ENABLED:
        _sync_review_skill_from_install()
    return rc


def _cmd_update_pipx(args: argparse.Namespace) -> int:
    """Upgrade the pipx install, or install a GitHub ref into pipx."""
    current = current_version()

    # Check mode: just report available version
    if args.check:
        if args.branch:
            print(f"Current version: {current}", file=sys.stderr)
            print(
                f"--check with --branch would install from GitHub ref: {args.branch}",
                file=sys.stderr,
            )
            return 0

        try:
            latest = fetch_pypi_latest_version()
        except NetworkError as exc:
            print(str(exc), file=sys.stderr)
            return 2

        print(f"Current version: {current}", file=sys.stderr)
        print(f"Latest version:  {latest}", file=sys.stderr)
        if current == latest:
            print("plaibook is already up to date.", file=sys.stderr)
            return 0
        else:
            print(f"Update available: {current} → {latest}", file=sys.stderr)
            return 0

    # GitHub branch install (issue #61: use git+https, not tarball)
    if args.branch:
        try:
            if not _confirmed(args, f"Install plaibook from git ref '{args.branch}'?"):
                print("Update cancelled.", file=sys.stderr)
                return 1

            print(f"Installing plaibook from git ref: {args.branch}", file=sys.stderr)
            print(
                "(pipx install --force --pip-args=--no-cache-dir "
                "git+https://github.com/aknochow/ansible-plaibook.git)",
                file=sys.stderr,
            )

            from plaibook.update import _exclusive_update_lock
            with _exclusive_update_lock():
                result = pipx_install_git_ref(args.branch)
                if result.returncode != 0:
                    return _pipx_failed(result)
                recorded = pipx_package_spec()
                _print_pipx_output(result)
                if not spec_matches_git_ref(recorded, args.branch):
                    print(
                        f"pipx recorded {recorded or 'no spec'}, expected git ref '{args.branch}'.",
                        file=sys.stderr,
                    )
                    return 2
                print(
                    f"Successfully installed plaibook from '{args.branch}' with pipx",
                    file=sys.stderr,
                )
                return 0

        except (UpdateError, NetworkError, VersionError) as exc:
            print(str(exc), file=sys.stderr)
            return 2

    # PyPI install (default)
    try:
        latest = fetch_pypi_latest_version()
    except NetworkError as exc:
        print(str(exc), file=sys.stderr)
        print(
            "Cannot check for updates. Use --branch to install from GitHub instead.",
            file=sys.stderr,
        )
        return 2

    try:
        # Hold the lock across the spec read and the install. A concurrent
        # --branch must not land between "already PyPI" and the return.
        from plaibook.update import _exclusive_update_lock
        with _exclusive_update_lock():
            # The process version can match PyPI while the pipx venv is older
            # or still a git spec. Read that venv before skipping.
            installed_now = pipx_installed_version() if current == latest else None
            spec = pipx_package_spec() if current == latest else None
            if (
                current == latest
                and installed_now == latest
                and pipx_spec_is_pypi(spec)
            ):
                print(f"plaibook is already up to date ({installed_now}).", file=sys.stderr)
                return 0
            if current != latest:
                print(f"Update available: {current} → {latest}", file=sys.stderr)
                prompt = f"Update plaibook from {current} to {latest}?"
            elif spec is not None and not pipx_spec_is_pypi(spec):
                print(
                    f"plaibook {installed_now or current} is installed from a git ref. "
                    f"Reinstalling {latest} from PyPI.",
                    file=sys.stderr,
                )
                prompt = f"Replace the git install of plaibook {current} with the PyPI release?"
            elif spec is None:
                print(
                    f"plaibook {current} is not installed with pipx. "
                    f"Installing {latest} from PyPI.",
                    file=sys.stderr,
                )
                prompt = f"Install plaibook {latest} into pipx from PyPI?"
            else:
                print(f"Update available: {installed_now} → {latest}", file=sys.stderr)
                prompt = f"Update plaibook from {installed_now} to {latest}?"
            if not _confirmed(args, prompt):
                print("Update cancelled.", file=sys.stderr)
                return 1

            print(f"Installing plaibook {latest} from PyPI with pipx...", file=sys.stderr)
            result = pipx_install_pypi(latest)
            if result.returncode != 0:
                return _pipx_failed(result)
            installed = pipx_installed_version()
            _print_pipx_output(result)
            if installed != latest:
                print(
                    f"pipx reports plaibook {installed or 'unknown'}, expected {latest}.",
                    file=sys.stderr,
                )
                return 2
            print(f"Successfully updated plaibook to {latest}", file=sys.stderr)
            return 0

    except (UpdateError, NetworkError, VersionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def _cmd_update_uv(args: argparse.Namespace) -> int:
    """Upgrade the uv tool install that is running."""
    return _cmd_update_tool(
        args,
        installer=uv_install_pypi,
        git_installer=uv_install_git_ref,
        version_of=uv_installed_version,
        spec_of=uv_recorded_spec,
        label="uv tool",
    )


def _cmd_update_venv(args: argparse.Namespace) -> int:
    """Upgrade the virtualenv pip install that is running."""
    return _cmd_update_tool(
        args,
        installer=venv_install_pypi,
        git_installer=venv_install_git_ref,
        version_of=venv_installed_version,
        spec_of=venv_recorded_spec,
        label="virtualenv",
    )


def _cmd_update_tool(args, installer, git_installer, version_of, spec_of, label: str) -> int:
    """Shared PyPI and git-ref update for uv tool and virtualenv installs."""
    current = version_of() or current_version()
    if args.check:
        if args.branch:
            print(f"Current version: {current}", file=sys.stderr)
            print(
                f"--check with --branch would install from GitHub ref: {args.branch}",
                file=sys.stderr,
            )
            return 0
        try:
            latest = fetch_pypi_latest_version()
            recorded = spec_of()
        except (UpdateError, NetworkError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(f"Current version: {current}", file=sys.stderr)
        print(f"Latest version:  {latest}", file=sys.stderr)
        if current == latest and recorded_spec_is_pypi(recorded):
            print("plaibook is already up to date.", file=sys.stderr)
        elif not recorded_spec_is_pypi(recorded):
            print(
                f"plaibook {current} is installed from {recorded}, not PyPI.",
                file=sys.stderr,
            )
        else:
            print(f"Update available: {current} → {latest}", file=sys.stderr)
        return 0

    try:
        if args.branch:
            if not _confirmed(args, f"Install plaibook from git ref '{args.branch}'?"):
                print("Update cancelled.", file=sys.stderr)
                return 1
            from plaibook.update import _exclusive_update_lock
            with _exclusive_update_lock():
                result = git_installer(args.branch)
                if result.returncode != 0:
                    return _pipx_failed(result, label)
                recorded = spec_of()
                if not spec_matches_git_ref(recorded, args.branch):
                    print(
                        f"{label} recorded {recorded or 'no spec'}, "
                        f"expected git ref '{args.branch}'.",
                        file=sys.stderr,
                    )
                    return 2
                print(
                    f"Successfully installed plaibook from '{args.branch}' with {label}",
                    file=sys.stderr,
                )
                return 0

        latest = fetch_pypi_latest_version()
        recorded = spec_of()
        if current == latest and recorded_spec_is_pypi(recorded):
            print(f"plaibook is already up to date ({current}).", file=sys.stderr)
            return 0
        if not recorded_spec_is_pypi(recorded):
            print(
                f"plaibook {current} is installed from {recorded}. "
                f"Reinstalling {latest} from PyPI.",
                file=sys.stderr,
            )
        else:
            print(f"Update available: {current} → {latest}", file=sys.stderr)
        if not _confirmed(args, f"Update plaibook from {current} to {latest}?"):
            print("Update cancelled.", file=sys.stderr)
            return 1
        from plaibook.update import _exclusive_update_lock
        with _exclusive_update_lock():
            result = installer(latest)
            if result.returncode != 0:
                return _pipx_failed(result, label)
            installed = version_of()
            if installed != latest:
                print(
                    f"{label} reports plaibook {installed or 'unknown'}, expected {latest}.",
                    file=sys.stderr,
                )
                return 2
            print(f"Successfully updated plaibook to {latest} with {label}", file=sys.stderr)
            return 0
    except (UpdateError, NetworkError, VersionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def main(argv: Sequence[str] | None = None) -> int:
    try:
        parser = build_parser()
        args = parser.parse_args(list(argv) if argv is not None else None)
        if args.command == "review":
            _skill_before_review()
            return cmd_review(args)
        elif args.command == "update":
            return cmd_update(args)
        elif args.command == "skill":
            return cmd_skill(args)
        elif args.command == "config":
            return cmd_config(args)
        elif args.command == "prune":
            return cmd_prune(args)
        else:
            parser.print_help()
            return 2
    except PlaybookInterruptedError:
        return 130
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
