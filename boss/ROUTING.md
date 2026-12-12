# Who does the work

Owner decisions 2026-11-12.

- Coding goes to a local worker on the owner's machine by default: agy or dsh,
  run headless through the agent-comms skill (`dispatch-agy.ps1`,
  `dispatch-dsh.ps1`). One local run at a time.
- The fleet (`boss/fleet-task.sh` from `boss/task-template.md`) is for tasks
  that must run on a worker host.
- On the fleet, agy is the default worker. Add `-W dsh` for a code-only task
  that should run on dsh (DeepSeek Harness). Keep agy for any task that needs
  a server change, because only agy files approval cards.
- Claude does the work itself only for live server changes and small exact
  edits where a wrong change is costly.
- Claude reviews the diff and the worker summary, never the transcript.
- Chats in an outside app are not tracked. Paste `CONTEXT.md` to start one. If a
  chat ends in a task, tell Claude to file it.
- Tracking: the agent-comms live feed and logs for local runs, the issue list
  (`boss/fleet-status.sh`) for fleet tasks.
