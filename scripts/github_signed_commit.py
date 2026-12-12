#!/usr/bin/env python3
"""Commit files to a bot-owned branch through the GitHub API, so GitHub signs the commit.

A commit pushed with git from a workflow is unsigned. A commit made with the
GraphQL createCommitOnBranch mutation and an App installation token is signed
by GitHub and shows as Verified. This script points the branch at --base,
creating it if needed, then commits the named paths from the working tree on
top. A named path that no longer exists on disk is committed as a deletion.
--root reads the files from another directory, such as a downloaded artifact,
and each --allow names a path the commit may touch. --no-delete makes a
missing path an error instead of a deletion.
The token comes from GH_TOKEN and is never printed.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Callable

TIMEOUT_SECONDS = 60
MUTATION = """
mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid url } }
}
"""

Request = Callable[[str, str, dict[str, Any] | None], Any]


def _api_request(token: str, api: str) -> Request:
    def request(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{api}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            text = response.read().decode("utf-8")
        return json.loads(text) if text else None

    return request


def check_path(name: str) -> str:
    """Refuse an absolute path or one that leaves the working tree."""
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name:
        raise ValueError(f"not a repository-relative path: {name!r}")
    return str(path)


def file_changes(
    paths: list[str], root: Path, allowed: frozenset[str] | None = None, delete: bool = True
) -> dict[str, list[dict[str, str]]]:
    additions, deletions = [], []
    for name in paths:
        name = check_path(name)
        if allowed is not None and name not in allowed:
            raise ValueError(f"{name} is not an allowed path")
        local = root / name
        if local.is_symlink():
            raise ValueError(f"{name} is a symbolic link")
        if local.is_file():
            # GitHub's schema types FileAddition.contents as Base64String ("The base64
            # encoded contents of the file"), so the bytes are sent encoded, not as text.
            contents = base64.b64encode(local.read_bytes()).decode("ascii")
            additions.append({"path": name, "contents": contents})
        elif local.exists():
            raise ValueError(f"{name} is not a regular file")
        elif not delete:
            raise ValueError(f"{name} is missing and deletions are refused")
        else:
            deletions.append({"path": name})
    if not additions and not deletions:
        raise ValueError("no paths to commit")
    return {"additions": additions, "deletions": deletions}


def reset_branch(request: Request, repo: str, branch: str, base: str) -> None:
    """Point the bot-owned branch at base, creating it if it does not exist."""
    try:
        request("GET", f"/repos/{repo}/git/ref/heads/{branch}", None)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        request("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": base})
        return
    request("PATCH", f"/repos/{repo}/git/refs/heads/{branch}", {"sha": base, "force": True})


def commit_input(repo: str, branch: str, base: str, headline: str, body: str, changes: dict) -> dict:
    return {
        "branch": {"repositoryNameWithOwner": repo, "branchName": branch},
        "expectedHeadOid": base,
        "message": {"headline": headline, "body": body},
        "fileChanges": changes,
    }


def signed_commit(
    request: Request,
    repo: str,
    branch: str,
    base: str,
    headline: str,
    body: str,
    paths: list[str],
    root: Path,
    allowed: frozenset[str] | None = None,
    delete: bool = True,
) -> str:
    changes = file_changes(paths, root, allowed, delete)
    reset_branch(request, repo, branch, base)
    variables = {"input": commit_input(repo, branch, base, headline, body, changes)}
    result = request("POST", "/graphql", {"query": MUTATION, "variables": variables})
    if result.get("errors"):
        messages = "; ".join(str(error.get("message")) for error in result["errors"])
        raise RuntimeError(f"createCommitOnBranch failed: {messages}")
    return result["data"]["createCommitOnBranch"]["commit"]["oid"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--branch", required=True, help="bot-owned branch to reset and commit to")
    parser.add_argument("--base", required=True, help="full SHA the branch starts from")
    parser.add_argument("--headline", required=True, help="commit subject")
    parser.add_argument("--body", default="", help="commit body")
    parser.add_argument("--root", type=Path, help="directory to read the files from (default: the current one)")
    parser.add_argument(
        "--allow", action="append", default=None, help="a path the commit may touch (repeatable; default: any)"
    )
    parser.add_argument(
        "--no-delete", action="store_true", help="fail on a missing path instead of committing a deletion"
    )
    parser.add_argument("paths", nargs="+", help="repository-relative paths to commit")
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("error: GH_TOKEN is not set", file=sys.stderr)
        return 1
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    try:
        oid = signed_commit(
            _api_request(token, api),
            args.repo,
            args.branch,
            args.base,
            args.headline,
            args.body,
            args.paths,
            args.root or Path.cwd(),
            frozenset(args.allow) if args.allow is not None else None,
            not args.no_delete,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"committed {oid} to {args.branch}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
