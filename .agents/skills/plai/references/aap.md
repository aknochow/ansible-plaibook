# AAP, execution environments and `ansible-playbook`

Use this only when the user runs the playbook directly, in AAP, or in an
execution environment. Otherwise use `plai review`.

## Commands

```bash
ansible-playbook review.yml -e review_targets_raw=org/repo/123
ansible-playbook review.yml -e review_type=commit
ansible-playbook review.yml -e review_type=commit -e commit_sha=abc1234..def5678
ansible-playbook review.yml -e review_type=branch -e branch_review_target=org/repo@main
ansible-playbook review.yml -e '{"review_targets": ["org/repo/1", "org/repo/2"]}'
```

- `post_results` defaults to `false`. Do not set it to `true` unless the
  user asks.
- `use_sandbox=false` skips the sandbox. See the `sandbox` topic.
- Pass a note with a colon as JSON:
  `-e '{"review_extra_notes": "Note: this is intentional"}'`.
  `-e review_extra_notes=Note: ...` cuts the text at the first colon.
  This applies to `ansible-playbook` only; `plai` uses `--notes`.

## Reading the result

1. Find the line `RESULT_SUMMARY_RUN_SCOPED: <path>` in the output.
2. Read that file. Its fields are listed in the `output` topic.
3. Never read `RESULT_SUMMARY: ~/.cache/ansible-plaibook/last_run.json`.

After `PLAY RECAP`, a Review Summary lists each target and its report
path. In an AAP Job Template, add `plaibook_review_summary` to Ansible
Callback Plugins and put this repository's `callback_plugins/` on the
callback path to get it.

`review_type=commit` fails the job on `NEEDS_CHANGES`. Set
`fail_on_regressions=false` to always pass.
