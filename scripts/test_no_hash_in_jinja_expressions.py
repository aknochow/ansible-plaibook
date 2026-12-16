# -*- coding: utf-8 -*-
"""No '#' comments inside Jinja {{ ... }} expressions in task templates.

A '#' inside a {{ ... }} expression region is a Jinja parse error
("unexpected char '#'") that kills the task at finalization. This trap
has shipped three times in this repo -- twice caught by fixtures before
push (persist.yml, the multi-model wrapper) and once all the way to
merged main (write_last_run_files.yml, in the #333 merge), where it
broke every review run from a checkout while released plaibook installs
kept working because they run the released playbook.

Detection uses Jinja's own parser over each whole string value -- never
a hand-rolled region scanner, which two review rounds proved wrong
(regex token heuristics first, then a balanced-brace scanner that a
quoted '}}' could truncate, hiding a '#' from inspection). Jinja's
lexer is quote-aware by construction: every string value in every
role/tests YAML file (folded scalars, literal blocks, inline strings,
!unsafe-tagged values) is parsed whole, and a TemplateSyntaxError
matching "unexpected char '#'" is an offender. Other parse errors are
deliberately ignored -- Ansible's template environment legitimately
differs from bare jinja2 in ways this guard does not adjudicate; it is
scoped to the '#' trap specifically.

Run with: uv run pytest scripts/test_no_hash_in_jinja_expressions.py
"""

from __future__ import annotations

import glob
import os
from typing import Iterator

import jinja2
import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_GLOBS = ("roles/**/*.yml", "tests/**/*.yml")


class _TagTolerantLoader(yaml.SafeLoader):
    """SafeLoader that treats unknown !tags as their underlying value.

    Ansible-specific tags (!unsafe, !vault, collection custom tags) must
    not abort the scan: their scalar text is exactly what needs
    scanning.
    """


def _construct_ignored(loader: yaml.Loader, tag_suffix: str, node: yaml.Node) -> object:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return [loader.construct_object(child) for child in node.value]
    if isinstance(node, yaml.MappingNode):
        return {loader.construct_object(k): loader.construct_object(v) for k, v in node.value}
    return ""


yaml.add_multi_constructor("!", _construct_ignored, Loader=_TagTolerantLoader)


def _walk_strings(node: object) -> Iterator[str]:
    """Yield every string in a parsed YAML document -- keys included.

    Mapping keys can be quoted strings carrying Jinja templates too
    (e.g. templated task-argument names), so both sides of a mapping
    are walked.
    """
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _walk_strings(key)
            yield from _walk_strings(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk_strings(item)


def _has_hash_parse_error(value: str) -> bool:
    """True when Jinja's own parser rejects the value over a '#'.

    The whole value is parsed, so quoted strings containing '}}' or '{{'
    are lexed correctly and can never hide a '#' from inspection. Only
    "unexpected char '#'" errors are flagged (the trap this guard
    exists for); other syntax errors are out of scope.
    """
    try:
        jinja2.Environment().parse(value)
    except jinja2.TemplateSyntaxError as exc:
        return "unexpected char '#'" in str(exc)
    return False


def _offenders_for_text(path: str, text: str) -> list[str]:
    offenders = []
    try:
        strings = list(_walk_strings(_TagTolerantLoader(text).get_single_data() or {}))
    except yaml.YAMLError:
        # Unparseable-as-YAML (e.g. templates in keys): scan the raw
        # text so the file is still covered.
        strings = [text]
    for value in strings:
        if "#" in value and _has_hash_parse_error(value):
            offenders.append(f"{path}: ...{value.strip()[:100]}...")
    return offenders


def test_detection_controls():
    """Positive and negative controls: the detector must actually detect.

    Without these, a detection regression to always-false would pass
    the main scan silently (a review caught this gap after the first
    push -- the proofs had lived in ad-hoc scripts, not assertions).
    """
    # Known-bad forms must be flagged: unquoted '#' comments in
    # expressions -- including the dict-literal style that shipped to
    # main, and the quoted-braces form that defeats naive scanners.
    assert _has_hash_parse_error("{{ { 'a': 1, # comment 'b': 2 } | to_json }}")
    assert _has_hash_parse_error(
        "{{ { 'run_id': last_run_id,\n# comment\n'status': 'ok' } | to_nice_json }}"
    )
    assert _has_hash_parse_error("{{ x ~ '}}' # comment }}")
    # Known-good forms must stay clean: quoted '#' literals, Jinja
    # comment blocks, '#' in text outside expressions.
    assert not _has_hash_parse_error("{{ 'a#b' ~ repo ~ '#' ~ num }}")
    assert not _has_hash_parse_error("prefix {# a legal jinja comment #} {{ var }}")
    assert not _has_hash_parse_error("# a markdown heading with {{ var }} inside")


def test_reinsertion_control_catches_the_original_bug():
    """Re-inserting the exact merged-main bug into its own file is caught.

    The strongest control: the real file, the real comment, the real
    scan path.
    """
    path = os.path.join(REPO, "roles/review/tasks/write_last_run_files.yml")
    text = open(path, encoding="utf-8").read()
    marker = (
        "'lens_model_failures': (pipeline_lens_model_failures | default([])) "
        "+ (review_lens_model_failures | default([])),"
    )
    assert marker in text, "the marked line moved; update this control"
    bad = text.replace(
        marker,
        "'lens_model_failures': (pipeline_lens_model_failures | default([]))\n"
        "        # reintroduced comment\n"
        "        + (review_lens_model_failures | default([])),",
    )
    assert bad != text
    offenders = _offenders_for_text(os.path.relpath(path, REPO), bad)
    assert offenders, "re-inserting the original bug was NOT caught"
    assert not _offenders_for_text(os.path.relpath(path, REPO), text)


def test_no_hash_comments_inside_jinja_expressions():
    offenders = []
    scanned = []
    for pattern in SCAN_GLOBS:
        # recursive=True is what makes ** match nested directories;
        # without it roles/**/*.yml never reaches roles/review/tasks/ --
        # the exact file this guard exists for (a review caught the
        # missing flag after the first push).
        for path in glob.glob(os.path.join(REPO, pattern), recursive=True):
            text = open(path, encoding="utf-8").read()
            rel = os.path.relpath(path, REPO)
            scanned.append(rel)
            offenders += _offenders_for_text(rel, text)
    # Coverage self-check: the scan must actually reach the original
    # bug site, or it can pass silently while scanning nothing useful.
    assert "roles/review/tasks/write_last_run_files.yml" in scanned, (
        "the scan no longer covers write_last_run_files.yml -- the "
        "original bug site"
    )
    assert "roles/review/tasks/merge.yml" in scanned, (
        "the scan no longer covers merge.yml"
    )
    assert offenders == [], (
        "'#' inside a Jinja {{ }} expression is a parse error at "
        "finalization. Move the comment outside the template:\n"
        + "\n".join(offenders)
    )
