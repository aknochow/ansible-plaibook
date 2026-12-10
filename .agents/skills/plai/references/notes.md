# Notes and re-reviews

## Re-review after a fix

1. Commit the fix.
2. Run the same command again with `--json`.
   - Local commit: `plai review --commit --json`
   - PR: `plai review <org>/<repo>/<N> --json` (the PR must have the new commit pushed)
3. Compare the new `findings` with the earlier ones. Report which are gone
   and which remain.

## Pass a note

Use `--notes` with the text in double quotes:

```bash
plai review --commit --notes "Note: the retry loop is intentional." --json
```

- A colon inside `--notes` is kept.
- Do not use `-e review_extra_notes=...`. Do not pass JSON to `-e`; plai
  rejects it with `must be KEY=VALUE`.
- The note applies to this run only. It is not saved.
- The note is guidance to the reviewer, not an override. A real problem
  can still be reported.

Write the note about the outcome the user accepted, not about function
names. Good: "Timestamps in the footer may use different formats;
accepted, do not flag this." Weak: "parse_date() is fine."

## A note had no effect

1. Check `cache_hit`. If `true`, no model ran, so the note was not used.
   Re-run with `-f`:
   `plai review --commit -f --notes "..." --json`
2. The independent re-check of Critical and Major findings never sees
   notes, by design. A finding it confirms stays.
3. To see the exact prompt, add `-e review_debug_dump_prompts=true`. Files
   go to `~/.cache/ansible-plaibook/debug_prompts/`.

## A finding looks wrong

- Read its `evidence` and the code at `file`:`line` before you agree or
  disagree with it.
- Do not dismiss a finding because `confidence` is low.
- A finding whose `description` or `fix` says it is not a real problem was
  missed by plai's filter. Report it as retracted by the reviewer.
- Two runs on the same diff can give different findings. A borderline
  `NEEDS_CHANGES` is worth a second run, after the user agrees to the cost.
