---
description: Show open zdd-fleet tasks, pending approvals, and open worker PRs
argument-hint: [<org>]
---

List open fleet tasks, issues waiting on owner approval, and open worker PRs across the configured GitHub organization.

If no `<org>` argument is provided, `boss/fleet-status.sh` reads `FLEET_ORG` (and `FLEET_BOT`) from `~/.config/zdd-fleet/boss.env`.

1. Run:
   ```bash
   bash "${CLAUDE_PLUGIN_ROOT}/boss/fleet-status.sh" $ARGUMENTS
   ```
2. Present the open tasks, pending approvals, and open PRs clearly to the user.
