---
description: File a zdd-fleet task (or wait on an existing issue) until the worker turn finishes
argument-hint: -R <org/repo> [-H <host> -t "<title>" -f <task.md> | --issue <N>] [--bot <login>] [--timeout <min>] [--interval <s>]
---

File a task (or wait on an existing issue) and monitor it until the worker finishes its turn, using `boss/fleet-run.sh`.

Defaults for `FLEET_ORG`, `FLEET_BOT`, `FLEET_DEFAULT_HOST`, and `FLEET_DEFAULT_MODEL` are read from `~/.config/zdd-fleet/boss.env` when not passed as flags.

1. Run:
   ```bash
   bash "${CLAUDE_PLUGIN_ROOT}/boss/fleet-run.sh" $ARGUMENTS
   ```
2. Handle the exit code:
   - `0` — Turn finished. Show the PR URL, changed files, `📊 this turn:` line, and summary. Review the diff before merging; never merge automatically without review.
   - `3` — A server-change approval card is waiting. Use `/fleet-approve show <org/repo> <issue> <id>` first and ask the human for confirmation before approving.
   - `4` — Timed out; report the last observed state and offer to resume waiting with `--issue <N>`.
   - `2` — Invalid or missing arguments (such as missing `-R` or `FLEET_BOT`); show the error and ask for the missing value.
