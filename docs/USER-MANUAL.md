# zdd-fleet: owner manual

## 1. What zdd is

zdd (zdd-fleet, formerly agy-fleet) lets AI coding workers run on your Linux servers and be driven only through GitHub. Claude Code is the boss: it files tasks as GitHub issues, reviews the pull requests that come back, and merges them. The worker is the Antigravity CLI (agy). It codes each task inside a sandbox, with no credentials, and never pushes. Any change to a server itself needs your approval first.

For a 10-step setup guide (including the Claude Code boss plugin and `~/.config/zdd-fleet/boss.env`), see [docs/QUICKSTART.md](QUICKSTART.md).

## 2. Goals

- Let agy work on tasks on your Linux worker hosts, driven only through GitHub issues and PRs.
- Keep server changes behind your explicit yes, shown as an exact command list.
- Keep the cost to the boss (Claude) low: short briefs, one fresh conversation per task, one summary per turn.
- Let you watch any worker live.

## 3. Benefits

- Workers cannot push to any branch and hold no GitHub token. The bot account works in its own fork.
- Server changes run only after you approve the exact text (sha256 check).
- Worker code reaches `main` only through a PR that Claude reviews first (`README.md`, "How a task flows").
- In the 2026-11-12 benchmark, a delivered task cost the boss about 5,000 tokens of context growth through `boss/fleet-run.sh`, against about 4,000 for local dispatch (an estimate). The manual fleet way cost about 9,000 and delivered nothing because of model errors.
- agy token counts are not comparable between the benchmark arms (same report, "Caveats"). They are left out here.

## 4. Who does what

| Part | Runs where | Job |
|---|---|---|
| Owner (you) | GitHub, chat | Says yes or no to approvals, sets direction |
| Claude (boss) | Owner's machine | Files tasks, reviews PRs and merges them when the review passes, builds approval cards, adds lessons |
| Worker (agy) | Worker host, sandboxed user `agyw` | Codes one task on a branch, commits, asks for server changes |
| Watcher | Worker host, service user `agyfleet` | Polls issues with the bot token, starts the worker, pushes the bundle, opens the PR |
| Helper | Worker host, root | Shows approval cards, runs approved commands, watches hook files |
| Bot account | GitHub | Configured via `FLEET_BOT`, triage on org repos, works in its own fork |

## 5. Daily use

Run these commands from the repo root on the owner's machine (where `gh` is logged in as the owner), or use the Claude Code plugin slash commands (`/fleet-task`, `/fleet-run`, `/fleet-status`, `/fleet-lesson`, `/fleet-approve`). Shared defaults (`FLEET_ORG`, `FLEET_BOT`, `FLEET_DEFAULT_HOST`, `FLEET_DEFAULT_MODEL`) are read from `~/.config/zdd-fleet/boss.env` (see `boss.env.example`).

**5.1 File a task**
1. Copy `boss/task-template.md` to a file, for example `task.md`. Fill in Goal, Files, Steps, Server commands, Done when and Limits. Delete the comment lines.
2. Run: `boss/fleet-task.sh -R <org>/<repo> -H <host> -t "title" -f task.md` (or omit `-H` if `FLEET_DEFAULT_HOST` is set, and pass `-R <repo>` if `FLEET_ORG` is set).
3. Read the warnings. A missing "## Files" or "## Done when" section means the worker will explore, which costs tokens. A line starting with "<" means a placeholder is left.
4. To wait for the result in the same command, use `boss/fleet-run.sh` with the same flags (requires `--bot` or `FLEET_BOT`). It exits 0 when the turn ends, 3 when an approval waits, and 4 on timeout (`--timeout <minutes>`, `--interval <seconds>`). It never merges or closes.
5. Optional: `-w "#N"` starts the task only after issue or PR N is closed or merged. Use it when one task depends on another.
6. Optional: `-p "<command>"` pre-approves one exact server command. The worker's request must match it exactly.

**5.2 Who does the work**
1. Coding goes to a local worker on the owner's machine by default (agy or dsh through the agent-comms skill). Use a fleet worker (step 5.1) when the task must run on a worker host. If the brief cannot name the files and a done check, sharpen it first.
2. Claude does the work itself only for live server changes and small exact edits where a wrong change is costly.
3. The full rule is in `boss/ROUTING.md` (a few lines).

**5.3 Pick a model for a task**
1. Add `-m <model>` to the `fleet-task.sh` or `fleet-run.sh` command (or set `FLEET_DEFAULT_MODEL` in `boss.env`). The script adds a `model:<name>` label.
2. The model must be on the host's allow-list in `fleet/common.py`: `gemini-4-hydrogen-high` (default), `gemini-4-hydrogen-xhigh`, `gemini-4-hydrogen-medium`, `gemini-4-hydrogen-low`, `claude-sonnet-4-6`, `claude-opus-4-6-thinking`, `gpt-oss-120b-medium`.
3. Any other name is ignored by the watcher, which logs `ignoring label`. The task then runs on the default model.

**5.3b Pick the dsh worker for a task**
1. Add `-W dsh` to the `fleet-task.sh` or `fleet-run.sh` command. The script adds a `worker:dsh` label. Without `-W` the task runs on agy.
2. dsh (DeepSeek Harness) does code-only tasks. It files no approval cards, so `-p` is refused with `-W dsh`. If the task needs a server command, dsh ends its summary with `Needs approval: <command>` and the boss runs it.
3. The PR, the summary comment and the token line come back the same way, signed `dsh@<host>`. The branch is still `agy/issue-N`.
4. `-m <model>` with `-W dsh` picks from the host's `dsh_models` list (set by `install/dsh.sh`), not from the agy list.
5. A host without dsh refuses the task with a comment and the `agy-failed` label.
6. Install or remove dsh on a host: `install/dsh.sh` (dry run by default, `--uninstall` to remove). The owner types the API key into `/home/agyw/.dsh/.env`.

**5.4 Approve or reject a server-change card**
1. The worker asks for a server change, and the issue gets the `needs-approval` label. Check with `boss/fleet-status.sh`.
2. Run: `boss/fleet-approve.sh show <org>/<repo> <issue> <id> [--bot <bot>]` (omit `--bot` to use `FLEET_BOT` from `boss.env`). The output lists the verified commands and the sha256.
3. Show that text to the owner and ask for a yes or no. Read only the output of `show`, not the comment text.
4. If the owner says yes, run: `boss/fleet-approve.sh approve <org>/<repo> <issue> <id> [--bot <bot>]`. The script posts `/approve <id> <sha16>` on the issue. The helper then runs its own copy of the commands, in order, and stops at the first failure.
5. If the owner says no, run: `boss/fleet-approve.sh reject <org>/<repo> <issue> <id>`. The script posts `/reject <id>`.
6. The owner can also type `/approve <id> <sha16>` or `/reject <id>` directly on the issue.
7. Requests wait 6 hours, then expire. The worker is told and may file again.

**5.5 Review and merge a PR**
1. Run `boss/fleet-status.sh` to list open tasks and open agy PRs.
2. Open the PR. Read the diff, the summary comment (the worker's text, shown as data) and the `📊 this turn:` line (tokens, steps, tool calls).
3. Check any change to `.github/workflows` and to install or deploy scripts closely. Merged code is not covered by the approval gate.
4. Claude merges on GitHub when the review passes (you can also merge yourself). The repo scripts do not merge. The issue closes with the PR (`Closes #N`).
5. To ask for changes, comment on the issue or on the agy PR as the owner. The watcher sends each owner comment to the worker as a follow-up on the same branch.
6. Review again when the worker's new turn finishes. Each review is one PR diff and one summary, never the worker transcript.

**5.6 Add a lesson**
1. Read the current lessons: `boss/fleet-lesson.sh -R <org>/<repo> --show`.
2. Add one line (max 200 characters, no line breaks): `boss/fleet-lesson.sh -R <org>/<repo> "<lesson>"`.
3. The file lives at `.agents/LESSONS.md` on the default branch. Each new task gets its newest lines (up to 2000 characters). Keep old lessons short or remove them.
4. Workers never edit this file. A worker may add a line starting with `Lesson:` to its summary, and you decide whether it goes in.

**5.7 Check status**
1. Run `boss/fleet-status.sh [<org>]` (defaults to `FLEET_ORG` from `boss.env`).
2. It lists open `agy-task` issues, issues waiting for approval, and open agy PRs.

**5.8 Watch a worker live**
1. Log in to the host over SSH.
2. Run `agent-watch`. It opens one tmux window per repo (Ctrl+B n for next, Ctrl+B d to detach).
3. Run `agent-watch --plain` for one stream. The tool only reads log files.

**5.9 Set up a new repo for the fleet**
1. Run `boss/new-repo.sh [--org <org>] [-H <host>] <name> "<description>"`. It creates a private repo under `<org>` (default `FLEET_ORG`) with a README, gives team `agy-fleet` triage, and creates the fleet labels.
2. The fleet refuses tasks on its own repo (`<org>/zdd-fleet`, or `fleet_repo` in `fleet.json`).

**5.10 Use CONTEXT.md with a chat model**
1. Open `CONTEXT.md` and paste it at the start of the chat. It holds no secrets or host names.
2. Chats are not tracked. If a chat ends in a task, tell Claude to file it and paste the few lines that describe it.

**5.11 Run the fleet's own tests**
1. From the repo root, run: `python -m unittest discover -s tests`.
2. Run this after any change to the fleet code, before you deploy it to a host.

## 6. Rules the workers follow

The full text is in `hooks/RULES.md`. The short form:

1. Work only in the task checkout. Fetch and check out the task branch first.
2. Commit on that branch. Never push.
3. Never touch hook or fleet config files.
4. Server changes become approval requests. One line, plain commands, no retry, no `$(...)`, backticks, `eval` or `source`.
5. Do not read sensitive host data, credentials or keys.
6. Use the code graph (graphify) before opening files. Never commit it.
7. Be frugal: do exactly the listed steps, with at most 3 checks on a small task.
8. Follow the lessons in the task. Never edit the lessons file.
9. End each turn with a summary under 15 lines.

## 7. Safety model

- **Systemd sandbox.** Each agy process runs in a sandboxed unit with a read-only system, a private home, write access only to its own workspace, no capabilities and CPU and memory caps. Host paths are hidden with `--hide` at install time.
- **No credentials for the worker.** agy has no sudo and no GitHub token. Only the watcher holds the bot token.
- **Bot with triage only.** The bot cannot push to org branches. It works in its own fork.
- **Approval by hash.** A plan is 1 to 20 one-line ASCII commands. You see the commands and the sha256. Nothing runs until `/approve <id> <sha16>` from the owner.
- **Pre-approved commands.** A `-p "<cmd>"` line in a task skips the card for that exact command only if the issue author and every editor is the owner.
- **Watchdog.** If a hook file changes, the helper pauses all sessions (`PAUSED`). It posts an alert on an issue only if `alert_issue` is set (default 0: log only).
- **Hooks are not a wall.** The hooks (`hooks/gate.py` and others) turn server-change attempts into approval requests and keep agy in its folder. agy can switch off a hook through a `hooks.json` it can write. The sandbox and the missing credentials are the real protection.

## 8. When something goes wrong

- **Backend error (503, "no capacity") before any commit.** The watcher retries the task after 5, 15 and 30 minutes, up to 3 times. Then it comments on the issue, adds the `agy-failed` label and stops.
- **Error after commits.** The new commits are exported and a PR is opened. The comment says the turn ended with an error, and the task is not retried. Check the work before merging.
- **No result within 4 hours.** The watcher treats the turn as failed and uses the retry path.
- **Approval expired (6 hours).** The worker is told and may ask again. Re-check with `boss/fleet-status.sh`.
- **Task with a missing section.** `fleet-task.sh` prints a warning. The task still files.
- **Model label not allowed.** The watcher ignores it and logs `ignoring label`. Use a name from section 5.3.
- **Worker says "waiting for approval".** This is normal. The request is on the issue. Follow section 5.4.
- **Owner comments are not picked up.** The watcher reads only comments from the owner login, set by `owner_login` in `/etc/agy-fleet/fleet.json` (`fleet/common.py` for the defaults).
- **Watchdog paused the host.** The helper writes `PAUSED` and stops the sessions. The docs do not describe the restart step. Find out which hook file changed before you restart.
- **Before turning a host on.** Run `install/selftest.sh` (as root) after `install.sh --apply` and before `--start`. Add `--agy` to run one real agy turn. Dry run is the default for `install/install.sh`.
- **Undo the install.** `install/install.sh --uninstall --apply`. Add `--purge` to also delete state and users.

## 9. Limits and open items

From `CONTEXT.md` and the original design notes:

- Not yet confirmed on Linux: the tmux live view and resuming a worker conversation (`--conversation`).
- Resuming a worker conversation after an error is untested on Linux (CONTEXT.md).
- Token savings are measured only on tiny repos so far (CONTEXT.md).
- The dsh worker has no gate hook and no approval cards. Its only wall is the systemd sandbox. Its token count adds up every step's full context, so it reads higher than agy's.
- The worker backend often returns 503 and turns are slow. The watcher retries, but no model fallback exists yet. Using the next model on a capacity error is a proposed step in the benchmark report, not built.
- Having `boss/fleet-run.sh` report a failed turn to the boss is a proposed step in the benchmark report (next step 3). Whether it is built is not verified.
- Pre-existing agy installs on a host sit outside the new walls. Decide whether to keep them.
- Code reaches `main` after your review and merge. The approval gate does not cover what is deployed after a merge.
