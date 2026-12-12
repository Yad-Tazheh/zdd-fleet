---
description: Show or append a one-line lesson in a repo's .agents/LESSONS.md
argument-hint: -R <org/repo> [--show | "<one-line lesson>"]
---

Read or append to a repository's `.agents/LESSONS.md` on its default branch using `boss/fleet-lesson.sh`.

If `-R` passes only `<repo>`, `FLEET_ORG` from `~/.config/zdd-fleet/boss.env` is prefixed automatically.

1. Run:
   ```bash
   bash "${CLAUDE_PLUGIN_ROOT}/boss/fleet-lesson.sh" $ARGUMENTS
   ```
2. Keep each lesson to a single line of at most 200 characters. If the script warns that `.agents/LESSONS.md` exceeds 2000 characters, inform the user so older lessons can be pruned.
