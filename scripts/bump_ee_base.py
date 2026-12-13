#!/usr/bin/env python3
"""Move the execution environment's Hummingbird base to the registry's current digest.

The base stays pinned by its multi-arch index digest. This script only rewrites
the pin and the files that quote it. The workflow that runs it checks Red Hat's
signature on the new digest with scripts/ee_verify_base.sh before a pull request
is opened, and ee.yml builds and smokes the image on that pull request.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EE = "execution-environment.yml"
# Files that quote the digest, besides execution-environment.yml.
QUOTING = ("scripts/test_ee_image.py",)
# Every file a bump may change. bump-ee-base.yml commits nothing else.
COMMIT_PATHS = (EE, *QUOTING)
REGISTRY = "registry.access.redhat.com"
TIMEOUT_SECONDS = 60
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
)
_BASE = re.compile(
    r"(?m)^ *name: (registry\.access\.redhat\.com/(hi/python):([^@\s]+))@(sha256:[0-9a-f]{64})$"
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def read_base(root: Path = ROOT) -> tuple[str, str, str, str]:
    """Return (image, repository, tag, digest) for the pinned base."""
    found = _BASE.findall((root / EE).read_text(encoding="utf-8"))
    if len(found) != 1:
        raise ValueError(f"expected one digest-pinned {REGISTRY}/hi/python base in {EE}, found {len(found)}")
    return found[0]


def registry_digest(repository: str, tag: str) -> str:
    url = f"https://{REGISTRY}/v2/{repository}/manifests/{tag}"
    request = urllib.request.Request(url, method="HEAD", headers={"Accept": INDEX_TYPES})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        digest = response.headers.get("Docker-Content-Digest", "")
    if not _DIGEST.fullmatch(digest):
        raise ValueError(f"{REGISTRY}/{repository}:{tag} returned no index digest")
    return digest


def move_digest(old: str, new: str, root: Path = ROOT) -> list[str]:
    """Replace the old digest wherever it is quoted. Returns the changed paths."""
    changed = []
    for name in (EE, *QUOTING):
        path = root / name
        text = path.read_text(encoding="utf-8")
        if old in text:
            path.write_text(text.replace(old, new), encoding="utf-8")
            changed.append(name)
    return changed


def pr_body(image: str, old: str, new: str) -> str:
    return (
        f"`{image}` has a new index digest.\n\n"
        f"- from `{old}`\n"
        f"- to `{new}`\n\n"
        "The bump workflow checked Red Hat's signature on the new digest with "
        "`scripts/ee_verify_base.sh` and the vendored release key before opening this pull request. "
        "`ee.yml` builds and smokes the image for amd64 and arm64 here, and checks the signature again.\n"
    )


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="rewrite the pin and the files that quote it")
    parser.add_argument("--pr-body", metavar="PATH", help="write a markdown pull request body to PATH")
    args = parser.parse_args(argv)
    try:
        image, repository, tag, pinned = read_base(root)
        current = registry_digest(repository, tag)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if current == pinned:
        print(f"{image} is still {pinned}")
        return 0
    print(f"{image} moved from {pinned} to {current}")
    if args.write:
        for name in move_digest(pinned, current, root):
            print(f"updated {name}")
    if args.pr_body:
        Path(args.pr_body).write_text(pr_body(image, pinned, current), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
