---
description: File a zdd-fleet task as a GitHub issue for a worker host
argument-hint: -R <org/repo> [-H <host>] -t "<title>" -f <task.md> [-m <model>] [-W agy|dsh] [-w "#N"] [-p "<cmd>"]
---

File a task for a zdd-fleet worker host using `boss/fleet-task.sh`.

Defaults for `-H` (`FLEET_DEFAULT_HOST`), `-m` (`FLEET_DEFAULT_MODEL`), and `<org>` (`FLEET_ORG`, when `-R` omits the org) are read from `~/.config/zdd-fleet/boss.env` if present.

1. If the user did not supply a `-f <task.md>` file yet, draft a concise task file following `${CLAUDE_PLUGIN_ROOT}/boss/task-template.md` (with `## Goal`, `## Files`, `## Steps`, `## Server commands`, `## Done when`, and `## Limits`) and remove template comment/placeholder lines.
2. Run:
   ```bash
   bash "${CLAUDE_PLUGIN_ROOT}/boss/fleet-task.sh" $ARGUMENTS
   ```
3. Report the created GitHub issue URL back to the user.
