# OpenShell sandbox

## What it is

A review can run the commands in the project's `CHECKLIST.md` (read from
the target branch) against the PR's code. Those commands execute code the
PR author wrote, so for a PR or branch review plai runs them inside an
OpenShell sandbox. Model calls and API keys stay on the host, outside the
sandbox.

- PR and branch reviews: sandbox on by default.
- `plai review --commit`: no sandbox. The code is the user's own.
- Already inside an OpenShell sandbox: plai skips the nested sandbox.

## `--no-sandbox`

- Acceptable for the user's own branch, on the user's say-so.
- Not acceptable for a PR from someone else or from a fork.
- If a sandbox fails, never retry with `--no-sandbox` on your own. Report
  the error and ask the user.

## When a sandbox fails

1. Report the error text from stderr.
2. Check the gateway: `openshell status`.
3. List sandboxes: `openshell sandbox list`. Sandboxes stuck in `Deleting`
   point to a gateway problem.
4. If the openshell-cli or debug-openshell-cluster skill is available,
   use it for the next step.
5. To keep a failed sandbox for debugging, the user can re-run with
   `-e cleanup_sandbox_onfail=false`.

Python 3.11 or newer is needed for the sandbox. On 3.10, plai prepares
`~/.cache/ansible-plaibook/sandbox-runtime` and continues there.
