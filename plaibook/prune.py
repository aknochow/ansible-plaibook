# -*- coding: utf-8 -*-
"""``plai prune``: show and remove plaibook leftovers, and move old reports.

Nothing is removed without ``--yes``. Without it, ``plai prune`` lists what
it would remove, grouped by kind, with sizes.

Default scope, all in the cache (:func:`plaibook.paths.cache_dir`):

- scratch: run directories under ``tmp/`` (clones from runs that were
  killed) and ``ee-runs/`` entries, older than the playbook timeout, so no
  running review can still hold one;
- logs and results: task-failure logs, ``debug_prompts/<target>``, paired
  diff files, and ``last_run.<run_id>.json``, older than
  ``review_log_retention_days``;
- nothing in ``worktree-*`` directories: one can hold uncommitted or
  unpushed work even after its repository is gone, so each is listed as
  kept with the reason, for deleting by hand.

``--reports --older-than AGE`` also removes review directories in
``review_output_base`` whose date is older than AGE, and appends a
``pruned`` record to the ledger for each one. The ledger itself is never
removed.

``--migrate`` moves reports from ``~/reviews`` and ledger files from
``~/.cache/ansible-plaibook/ledger`` into the XDG data directory. A file
that already exists at the destination is left where it is.

``--yes`` takes the run lock that every ``plai review`` holds shared, so it
refuses to start while a review is running.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import shutil
import socket
import stat
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Mapping

from plaibook import paths
from plaibook.playbook import RUNTIME_TMP_DIRNAME
from plaibook.retention import (
    _LAST_RUN,
    DEBUG_PROMPTS_DIRNAME,
    RUN_LOCK_NAME,
    _open_dir,
    _remove_old,
)

EE_RUNS_DIRNAME = "ee-runs"
WORKTREE_PREFIX = "worktree-"
_RUN_SCRATCH = re.compile(r"run-[A-Za-z0-9_.-]+")
_TASK_FAILURES = re.compile(r"plaibook-task-failures-[A-Za-z0-9_]+(\.log)?")
_DIFF_PAIR = re.compile(r"diff\.(full|screened)\.[A-Za-z0-9_-]+\.patch")
# The same closed pattern find_latest_prior_review accepts.
_REVIEW_DIR = re.compile(r"(\d{4}-\d{2}-\d{2})-[0-9a-f]{7,40}")
_AGE = re.compile(r"(\d+)\s*([dw]?)")
_MAX_REPORT_DEPTH = 12
_HOST_CHARS = re.compile(r"[^a-z0-9_.-]")

KIND_LABELS = {
    "scratch": "Leaked clones and run scratch",
    "logs": "Logs and debug prompts",
    "last_run": "last_run result files",
    "reports": "Reports",
}


class PruneError(RuntimeError):
    """plai prune could not run."""


@dataclass
class Item:
    kind: str
    path: Path
    size: int
    note: str = ""


@dataclass
class Move:
    source: Path
    dest: Path
    size: int
    rewrite_from: Path | None = None  # summary*.json: rewrite *_path values under this root


@dataclass
class Plan:
    remove: list[Item] = field(default_factory=list)
    kept: list[Item] = field(default_factory=list)
    moves: list[Move] = field(default_factory=list)
    conflicts: list[Path] = field(default_factory=list)
    ledger_merges: list[tuple[Path, Path, int]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def total(self) -> int:
        return sum(item.size for item in self.remove)


@dataclass
class Result:
    removed: list[Item] = field(default_factory=list)
    moved: int = 0
    errors: list[str] = field(default_factory=list)


def parse_age(text: str) -> int:
    """Days in ``30``, ``30d`` or ``4w``. At least one day."""
    match = _AGE.fullmatch(text.strip().lower())
    if not match:
        raise ValueError(f"--older-than {text!r}: use a number of days, like 30, 30d or 4w")
    days = int(match.group(1)) * (7 if match.group(2) == "w" else 1)
    if days < 1:
        raise ValueError("--older-than must be at least 1 day")
    return days


def tree_size(path: Path) -> int:
    """Bytes in a file or directory tree. Symlinks count as themselves."""
    try:
        info = os.lstat(path)
    except OSError:
        return 0
    if not stat.S_ISDIR(info.st_mode):
        return info.st_size
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in (*files, *dirs):
            try:
                entry = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if not stat.S_ISDIR(entry.st_mode):
                total += entry.st_size
    return total


def _newest_mtime(path: Path) -> float:
    """The newest mtime in a tree, so a directory is old only if all of it is."""
    try:
        newest = os.lstat(path).st_mtime
    except OSError:
        return time.time()
    if not path.is_dir() or path.is_symlink():
        return newest
    unreadable: list[OSError] = []
    for root, dirs, files in os.walk(path, followlinks=False, onerror=unreadable.append):
        for name in (*files, *dirs):
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                continue
    if unreadable:
        return time.time()  # part of it cannot be read, so it cannot be shown to be old
    return newest


def _entries(path: Path, errors: list[str] | None = None) -> list[os.DirEntry]:
    """A directory's entries. A missing one is empty; one that cannot be read is an error."""
    if path.is_symlink() or not path.is_dir():
        return []
    try:
        with os.scandir(path) as it:
            return list(it)
    except FileNotFoundError:
        return []
    except OSError as exc:
        if errors is not None:
            errors.append(f"cannot read {path}: {exc.strerror or exc}")
        return []


def _worktree_note(path: Path) -> str:
    """Why a ``worktree-*`` directory is kept: what it is, and whether its repository is still there."""
    marker = path / ".git"
    if marker.is_symlink():
        return "its .git is a symlink"
    if marker.is_dir():
        return "a git checkout with its own history, which can hold unpushed work"
    if not marker.is_file():
        return "not a git worktree"
    try:
        text = marker.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        return f"cannot read .git: {exc}"
    if not text.startswith("gitdir:"):
        return "its .git file is not a worktree link"
    gitdir = Path(text.split(":", 1)[1].strip())
    if not gitdir.is_absolute():
        gitdir = path / gitdir
    try:
        os.stat(gitdir)
    except (FileNotFoundError, NotADirectoryError):  # NotADirectoryError: a parent is now a file
        return (
            f"its repository ({gitdir}) no longer exists; it can still hold uncommitted work, "
            "so check it and delete it by hand"
        )
    except OSError as exc:
        return f"cannot check its repository ({gitdir}): {exc.strerror or exc}"
    return f"a git worktree still registered in {gitdir.parent.parent}"


def plan_cache(cache: Path, *, retention_days: int, scratch_seconds: float, now: float) -> Plan:
    plan = Plan()
    if cache.is_symlink():
        plan.errors.append(f"{cache} is a symlink; plai prune leaves it alone.")
        return plan
    log_cutoff = now - retention_days * 86400 if retention_days > 0 else None
    scratch_cutoff = now - scratch_seconds

    def consider(kind: str, path: Path, cutoff: float | None, note: str = "") -> None:
        if cutoff is None or path.is_symlink():
            return
        if _newest_mtime(path) < cutoff:
            plan.remove.append(Item(kind, path, tree_size(path), note))

    tmp = cache / RUNTIME_TMP_DIRNAME
    for entry in _entries(tmp, plan.errors):
        if _RUN_SCRATCH.fullmatch(entry.name):
            consider("scratch", Path(entry.path), scratch_cutoff)
        elif _TASK_FAILURES.fullmatch(entry.name):
            consider("logs", Path(entry.path), log_cutoff)
    for entry in _entries(cache / EE_RUNS_DIRNAME, plan.errors):
        consider("scratch", Path(entry.path), scratch_cutoff)
    for entry in _entries(cache / DEBUG_PROMPTS_DIRNAME, plan.errors):
        consider("logs", Path(entry.path), log_cutoff)
    for entry in _entries(cache, plan.errors):
        path = Path(entry.path)
        if _LAST_RUN.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
            consider("last_run", path, log_cutoff)
        elif _DIFF_PAIR.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
            consider("logs", path, log_cutoff)
        elif entry.name.startswith(WORKTREE_PREFIX) and entry.is_dir(follow_symlinks=False):
            # Never removed: a worktree can hold uncommitted work whether or not its repository is gone.
            plan.kept.append(Item("worktree", path, tree_size(path), _worktree_note(path)))
    return plan


def _review_dirs(base: Path, errors: list[str], depth: int = 0) -> Iterator[Path]:
    """Directories named ``YYYY-MM-DD-<sha>`` under ``base``, without following symlinks."""
    if depth > _MAX_REPORT_DEPTH:
        return
    for entry in _entries(base, errors):
        if not entry.is_dir(follow_symlinks=False):
            continue
        if _REVIEW_DIR.fullmatch(entry.name):
            yield Path(entry.path)
        else:
            yield from _review_dirs(Path(entry.path), errors, depth + 1)


def plan_reports(reviews: Path, *, older_than_days: int, now: float) -> Plan:
    plan = Plan()
    if reviews.is_symlink():
        plan.errors.append(f"{reviews} is a symlink; plai prune leaves it alone.")
        return plan
    try:
        cutoff = datetime.fromtimestamp(now - older_than_days * 86400, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        plan.errors.append(f"--older-than {older_than_days} days reaches back past the earliest date plai can handle.")
        return plan
    for path in _review_dirs(reviews, plan.errors):
        match = _REVIEW_DIR.fullmatch(path.name)
        try:
            day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
        except ValueError:
            continue
        if day < cutoff:
            plan.remove.append(Item("reports", path, tree_size(path)))
    return plan


def plan_migration(legacy_reviews: Path, reviews: Path, legacy_ledger: Path, ledger: Path) -> Plan:
    plan = Plan()
    if legacy_reviews.is_dir() and not legacy_reviews.is_symlink() and legacy_reviews.resolve() != reviews.resolve():
        def unreadable(exc: OSError) -> None:
            plan.errors.append(f"cannot read {exc.filename}: {exc.strerror or exc}")

        for root, dirs, files in os.walk(legacy_reviews, followlinks=False, onerror=unreadable):
            dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(root, name))]
            for name in files:
                source = Path(root) / name
                relative = source.relative_to(legacy_reviews)
                # Only files inside a YYYY-MM-DD-<sha> review directory: ~/reviews is
                # a common folder name, and anything else in it is not plaibook's.
                in_review = any(_REVIEW_DIR.fullmatch(part) for part in relative.parts[:-1])
                if source.is_symlink() or not in_review:
                    plan.conflicts.append(source)
                    continue
                dest = reviews / relative
                if dest.exists() or dest.is_symlink():
                    plan.conflicts.append(source)
                    continue
                rewrite = legacy_reviews if name.startswith("summary") and name.endswith(".json") else None
                plan.moves.append(Move(source, dest, tree_size(source), rewrite))
    if legacy_ledger.is_dir() and not legacy_ledger.is_symlink() and legacy_ledger.resolve() != ledger.resolve():
        for entry in _entries(legacy_ledger, plan.errors):
            if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                source = Path(entry.path)
                plan.ledger_merges.append((source, ledger / entry.name, tree_size(source)))
    return plan


def merge(*plans: Plan) -> Plan:
    out = Plan()
    for plan in plans:
        out.remove.extend(plan.remove)
        out.kept.extend(plan.kept)
        out.moves.extend(plan.moves)
        out.conflicts.extend(plan.conflicts)
        out.ledger_merges.extend(plan.ledger_merges)
        out.errors.extend(plan.errors)
    return out


def acquire_run_lock(cache: Path) -> int:
    """Hold review-runs.lock exclusively. Raises PruneError while a review runs."""
    try:
        cache.mkdir(parents=True, exist_ok=True)
        root = _open_dir(cache)
    except OSError as exc:
        raise PruneError(f"Cannot open the cache {cache}: {exc}") from exc
    try:
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(RUN_LOCK_NAME, flags, 0o600, dir_fd=root)
    except OSError as exc:
        raise PruneError(f"Cannot open {cache / RUN_LOCK_NAME}: {exc}") from exc
    finally:
        os.close(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise PruneError("A plai review is running. Run plai prune again when it finishes.") from None
    return fd


def _remove(item: Item) -> None:
    """Delete one planned item, relative to its open parent, never following a symlink."""
    parent = _open_dir(item.path.parent)
    try:
        # Everything inside counts: the plan already checked the age.
        if not _remove_old(parent, item.path.name, time.time() + 1):
            raise OSError(errno.ENOTEMPTY, "changed while pruning; kept", str(item.path))
    finally:
        os.close(parent)


def _open_ledger(ledger: Path, host: str) -> int:
    """Open <host>.jsonl for appending: the directory without following a symlink, then the file inside it."""
    _make_parents(ledger, ledger, 0o700)
    directory = os.open(ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return os.open(
            f"{host}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
    finally:
        os.close(directory)


def _ledger_record(ledger: Path, host: str, item: Item) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": "pruned",
        "host": host,
        "path": str(item.path),
        "bytes": item.size,
    }
    with os.fdopen(_open_ledger(ledger, host), "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")


def _rewrite_paths(data: bytes, old_root: Path, new_root: Path) -> bytes:
    try:
        document = json.loads(data)
    except ValueError:
        return data
    if not isinstance(document, dict):
        return data
    prefix = str(old_root).rstrip("/") + "/"
    changed = False
    for key, value in list(document.items()):
        if key.endswith("_path") and isinstance(value, str) and value.startswith(prefix):
            document[key] = str(new_root) + "/" + value[len(prefix):]
            changed = True
    if not changed:
        return data
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def _make_parents(root: Path, directory: Path, mode: int) -> None:
    """Create ``directory`` under ``root`` one level at a time, refusing a symlink at ``root`` or below.

    Anything above ``root`` is the user's own layout and is followed.
    """
    relative = directory.relative_to(root)
    current = root
    for part in (None, *relative.parts):
        if part is not None:
            current = current / part
        try:
            current.mkdir(mode=mode, parents=part is None)
        except FileExistsError:
            pass
        if current.is_symlink():
            raise OSError(errno.ELOOP, "is a symlink; kept the old copy", str(current))
        if not current.is_dir():
            raise NotADirectoryError(errno.ENOTDIR, "is not a directory; kept the old copy", str(current))


def _move(move: Move, new_root: Path) -> None:
    _make_parents(new_root, move.dest.parent, 0o700)  # reports can hold proprietary code
    if move.dest.exists() or move.dest.is_symlink():
        raise FileExistsError(errno.EEXIST, "exists; kept the old copy", str(move.dest))
    if move.rewrite_from is not None:
        data = move.source.read_bytes()
        rewritten = _rewrite_paths(data, move.rewrite_from, new_root)
        if rewritten != data:
            fd = os.open(move.dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(rewritten)
            shutil.copystat(move.source, move.dest)
            move.source.unlink()
            return
    try:
        os.link(move.source, move.dest)
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise
        # Another filesystem, or no hard links: copy without overwriting.
        with open(move.source, "rb") as src:
            fd = os.open(move.dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst)
        shutil.copystat(move.source, move.dest)
    move.source.unlink()


def _merge_ledger(source: Path, dest: Path) -> None:
    """Old lines first, then any already in the new file. Atomic replace, then unlink the old file."""
    _make_parents(dest.parent, dest.parent, 0o700)
    old = source.read_bytes()
    if old and not old.endswith(b"\n"):
        old += b"\n"
    current = dest.read_bytes() if dest.is_file() and not dest.is_symlink() else b""
    if dest.is_symlink():
        raise OSError(errno.ELOOP, "is a symlink; kept the old ledger", str(dest))
    temporary = dest.with_name(f".{dest.name}.migrate-{os.getpid()}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(old + current)
        os.replace(temporary, dest)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    source.unlink()


def _remove_emptied_dirs(root: Path, emptied: set[Path]) -> None:
    """Remove the directories that moving files out of left empty, from each up to ``root``.

    Other empty directories under ``root`` are the user's, and stay.
    """
    if not root.is_dir() or root.is_symlink():
        return
    for start in sorted(emptied, key=lambda path: len(path.parts), reverse=True):
        current = start
        while current == root or root in current.parents:
            if current.is_symlink():
                break
            try:
                os.rmdir(current)
            except OSError:
                break  # not empty, or not ours to remove
            if current == root:
                break
            current = current.parent


def apply(
    plan: Plan,
    *,
    ledger: Path,
    host: str,
    reviews: Path,
    legacy_reviews: Path,
    on_error: Callable[[str], None] | None = None,
) -> Result:
    result = Result()

    def fail(message: str) -> None:
        result.errors.append(message)
        if on_error:
            on_error(message)

    ledger_ok = True
    if any(item.kind == "reports" for item in plan.remove):
        try:
            os.close(_open_ledger(ledger, host))  # the same open each record uses
        except OSError as exc:
            ledger_ok = False
            fail(f"ledger {ledger}: {exc}. Reports were kept, since their removal could not be recorded.")
    for item in plan.remove:
        if item.kind == "reports" and not ledger_ok:
            continue
        try:
            _remove(item)
        except FileNotFoundError:
            continue
        except (OSError, RecursionError) as exc:
            fail(f"{item.path}: {exc}")
            continue
        result.removed.append(item)
        if item.kind == "reports":
            try:
                _ledger_record(ledger, host, item)
            except OSError as exc:
                fail(f"ledger record for {item.path}: {exc}")
    emptied: set[Path] = set()
    for move in plan.moves:
        try:
            _move(move, reviews)
        except OSError as exc:
            fail(f"{move.source}: {exc}")
            continue
        result.moved += 1
        emptied.add(move.source.parent)
    _remove_emptied_dirs(legacy_reviews, emptied)
    for source, dest, _size in plan.ledger_merges:
        try:
            _merge_ledger(source, dest)
        except OSError as exc:
            fail(f"{source}: {exc}")
            continue
        result.moved += 1
    return result


def ledger_host(env: Mapping[str, str] | None = None, configured: object = None) -> str:
    """The ledger file name for this machine, by review_run_ledger_host's rule.

    A review_run_ledger_host set in vars.yml (``configured``) wins, as it does
    over the role default. Then ANSIBLE_REVIEW_RUN_LEDGER_HOST, then the short
    host name. Lowered, with anything outside ``[a-z0-9_.-]`` replaced by ``-``.
    """
    environ = os.environ if env is None else env
    name = (
        (str(configured) if configured not in (None, "") else "")
        or environ.get("ANSIBLE_REVIEW_RUN_LEDGER_HOST")
        or socket.gethostname().split(".")[0]
    )
    return _HOST_CHARS.sub("-", name.lower()) or "localhost"


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def default_paths() -> dict[str, Path]:
    return {
        "cache": paths.cache_dir(),
        "reviews": paths.reviews_dir(),
        "ledger": paths.ledger_dir(),
        "legacy_reviews": paths.legacy_reviews_dir(),
        "legacy_ledger": paths.legacy_ledger_dir(),
    }
