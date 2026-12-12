# 🚀 zdd-fleet

[![Made in co-op with Claude](https://img.shields.io/badge/made%20in%20co--op%20with-Claude-D97757?logo=claude&logoColor=white)](https://claude.com/claude-code)
[![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-D97757?logo=claude&logoColor=white)](#-install-as-a-plugin) [![License: MIT](https://img.shields.io/github/license/Yad-Tazheh/zdd-fleet?color=blue)](LICENSE) [![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org) [![Linux + systemd](https://img.shields.io/badge/runs%20on-Linux%20%2B%20systemd-FCC624?logo=linux&logoColor=black)](install/install.sh) [![Last commit](https://img.shields.io/github/last-commit/Yad-Tazheh/zdd-fleet)](https://github.com/Yad-Tazheh/zdd-fleet/commits/main)

A crew of AI coding agents with **Claude Code as the boss**. Claude plans the work, files GitHub issues, reviews every pull request and merges. Sandboxed workers on your Linux hosts write the code and send it back as PRs from a bot fork. Nothing changes on a server until the owner approves the exact commands.

<p align="center"><img src="docs/assets/fleet-crew.png" alt="zdd-fleet crew: Claude Code boss, agy, omp and dsh workers, GitLab CI" width="100%"></p>

## 👥 The crew

| Agent | Role |
|---|---|
| 🧠 **Claude Code** | Boss: plans, files issues, reviews PRs, merges, asks the owner for approvals |
| 🤖 **agy** (Gemini) | Main worker on the Linux hosts, one sandboxed worker per host |
| 🔀 **omp** | Local worker on the boss machine through a self-hosted LLM gateway (~290 models); dispatched outside this repo |
| 🐋 **dsh** (DeepSeek harness) | Second worker type on the hosts (`-W dsh`), with the token saver built in |
| 🏗️ **CI** | Every build and test runs on CI, never on the boss's machine |

## 🔌 Install as a plugin

Use `zdd-fleet` inside Claude Code as a boss plugin:

```text
/plugin marketplace add Yad-Tazheh/zdd-fleet
/plugin install zdd-fleet
```

Then copy [`boss.env.example`](boss.env.example) to `~/.config/zdd-fleet/boss.env` and follow the 10-step [Quickstart](docs/QUICKSTART.md) to connect your first worker host.

---

## ✨ What it is

- 🤖 **agy workers** run on each worker host, one worker per host.
- 📋 **Tasks are GitHub issues** labelled `agy-task` and `host:<h>`, filed only by the owner.
- 🍴 **Work comes back as a PR** from the bot's fork, with `Closes #N` in the body.
- 🧠 **Claude Code is the boss**: it files tasks, reviews PRs, merges, and asks the owner for approvals.
- 🔭 **Live view**: the owner can watch any worker over SSH with `agent-watch`.
- 🏷️ **Per-task model**: a `model:<name>` label picks a model from the host's allow-list (`fleet/common.py`).
- 🆕 **Fresh start**: each task begins a new agy conversation. Retries of the same task continue it.
- 📊 **Token tally**: every finished turn posts a `📊 this turn:` line (tokens, steps, tool calls).
- 📚 **Lessons**: `.agents/LESSONS.md` in each repo is added to the task message (see below).
- 🕸️ **Code graph**: workers query a graphify code graph of the repo before opening files.
- ✂️ **Token saver**: long test and build logs are compacted before they reach a model, prompts use terse rules and a stable cache-friendly prefix (`fleet/tokensaver.py`).

## 🧭 How a task flows

1. 📝 **Issue**: `boss/fleet-task.sh` (or `/fleet-task`) opens an issue `[agy-task][host:<h>]`, with a `model:<name>` label if `-m` (or `FLEET_DEFAULT_MODEL`) is set.
2. 👀 **Pickup**: the watcher (`fleet/watcher.py`, bot token) sees the issue, adds the repo's lessons, and feeds it to agy in a fresh conversation.
3. 🌿 **Branch**: agy commits on `agy/issue-N` inside its own sandboxed workspace. agy never pushes. If a turn errors after committing, the commits are kept and exported, with no retry.
4. 📦 **Export**: a sandboxed export unit (`fleet/export.py`) packs the branch as a git bundle.
5. 🔀 **PR**: the watcher copies the bundle into its own mirror and pushes it to the bot fork, then opens the PR.
6. 🔍 **Review**: Claude reviews the PR. The watcher posts agy's summary and the token tally as comments.
7. ✅ **Merge**: Claude merges after the review passes, and the issue closes.

🔐 **Approval step**: if agy needs a server change, it files a plan. The helper (root) posts a card with the plan's sha256, and the owner replies `/approve <id> <sha16>`. Nothing runs until then. Requests expire after 6 hours. A failed turn with no commits is retried up to 3 times (after 5, 15 and 30 minutes).

## 🔐 Security walls

1. 🧱 **Systemd sandbox**: every agy process runs in a sandboxed unit (`agy-session@` or `agy-export@`) with `ProtectSystem=strict`, a private home, write access only to its own workspace, `NoNewPrivileges`, no capabilities, `CPUQuota` 50 %, and `MemoryMax` 2G. Host paths are hidden with `--hide`.
2. 👤 **Unprivileged users**: agy runs as a dedicated worker user with no sudo and no GitHub token. The watcher and helper run as a separate service user and root.
3. 🤖 **Triage-only bot**: the bot account has triage on org repos, so it cannot push to org branches and works in its own fork.
4. 🔏 **Approval by hash**: a plan is 1 to 20 one-line ASCII commands. The helper shows every command and the sha256 on one card, and runs only on the owner's `/approve`. Each step runs as a transient `systemd-run` unit with `PrivateTmp`, in order, from the helper's own spooled copy, and stops at the first failure.
5. 🧾 **Card checks**: sessions can file requests only into their own `requests-in/<slug>/` directory. The helper takes repo and issue from the watcher's state, not from agy. Agent summaries are fenced and their approval markers are defused.
6. 🐕 **Watchdog**: the root watchdog pauses all sessions if a hook file changes.

🪝 **Hooks are convenience and audit only.** Phase 0 showed that agy can disable any hook through a `hooks.json` it can write, so the real protection is the walls above.

## 📁 Repo layout

| Folder | Purpose |
|---|---|
| `.claude-plugin/` | 🔌 Claude Code plugin manifest (`plugin.json`) and marketplace (`marketplace.json`) |
| `commands/` | ⚡ Boss slash commands (`/fleet-task`, `/fleet-run`, `/fleet-status`, `/fleet-lesson`, `/fleet-approve`) |
| `skills/fleet-boss/` | 🧠 Boss workflow skill (`SKILL.md`) |
| `fleet/` | 🐍 Python services: `watcher.py`, `session.py`, `export.py`, `helper.py`, plus shared `common.py` and `fmt.py` |
| `hooks/` | 🪝 agy hooks (`gate.py`, `stop.py`, `audit.py`, `session_start.py`), `hooks.json`, and the standing rules in `RULES.md` |
| `install/` | ⚙️ `install.sh` (installer), `graphify.sh` (code-graph dependency), `selftest.sh` (host checks), and `systemd/` unit files |
| `boss/` | 👔 Owner-side scripts: `fleet-task.sh` (with `task-template.md`), `fleet-run.sh`, `fleet-lesson.sh`, `fleet-approve.sh`, `fleet-status.sh`, `new-repo.sh`, `fleet_approve.py`, and `ROUTING.md` |
| `bin/` | 🔧 `fleet-unit` (the only command the service user may sudo) and `agent-watch` (live view) |
| `tests/` | 🧪 Unit tests for the gate, helper, session, watcher, lessons, graphify, fleet-run, plugin kit and efficiency |
| `docs/` | 📚 `QUICKSTART.md`, `USER-MANUAL.md`, `assets/` |
| root | 📄 `boss.env.example` (boss config defaults template) and `CONTEXT.md` (paste-in project summary) |

## ⚙️ Install

Run as root on a worker host, using `install/install.sh`:

```bash
git clone <repo-url> <install-dir> && cd <install-dir>
install/install.sh --org <org> --host <host-name> --owner <owner-login> --bot <bot-login> --agy-bin <path-to-agy> --hide "<paths-to-hide>"
```

- 🧪 **Dry run is the default.** It prints every step and changes nothing.
- ▶️ Add `--apply` to make the changes, then do the printed owner steps.
- 🚀 Add `--start` (with `--apply`) to enable the watcher and helper.
- ↩️ Undo with `install/install.sh --uninstall --apply`. Add `--purge` to also delete state and users.
- 🩺 Check a host with `install/selftest.sh` after `--apply` and before `--start`. Add `--agy` to also run one real agy turn.
- 🕸️ The install also runs the graphify step (3b). `install/graphify.sh` can run alone; it is a dry run by default too.

## ✅ Approvals

The owner approves a plan by replying on the issue:

```
/approve <id> <sha16>
```

Claude builds the owner's question card with `boss/fleet-approve.sh` (or `/fleet-approve`, calling `boss/fleet_approve.py`):

```bash
boss/fleet-approve.sh show <owner>/<repo> <issue> <id> [--bot <bot>]     # verified text for the owner's card
boss/fleet-approve.sh approve <owner>/<repo> <issue> <id> [--bot <bot>]  # only after the owner said yes
boss/fleet-approve.sh reject <owner>/<repo> <issue> <id>
```

`fleet_approve.py` checks that the card was written by the bot and that its sha256 matches the shown commands before it posts anything. The owner can also type `/reject <id>` on the issue.

## 👔 Boss commands

Defaults for `FLEET_ORG`, `FLEET_BOT`, `FLEET_DEFAULT_HOST`, and `FLEET_DEFAULT_MODEL` come from `~/.config/zdd-fleet/boss.env` (see [`boss.env.example`](boss.env.example)).

| Command / Plugin | Use |
|---|---|
| `boss/fleet-task.sh -R <org/repo> -H <host> -t "title" -f task.md` (`/fleet-task`) | File a task. Optional: `-m <model>`, `-w "#N"` (wait for an issue or PR), `-p "<cmd>"` (pre-approved command) |
| `boss/fleet-run.sh` (`/fleet-run`, same flags) | File a task and wait until its turn ends (`--timeout`, `--interval`, `--bot`) |
| `boss/fleet-status.sh [org]` (`/fleet-status`) | Open tasks, pending approvals, open agy PRs |
| `boss/fleet-lesson.sh -R <org/repo> "<one line>"` (`/fleet-lesson`) | Add a lesson (`--show` prints the current file) |

Who does the work (worker or Claude): [boss/ROUTING.md](boss/ROUTING.md).

## 🧪 Tests

```bash
python -m unittest discover -s tests
```

## 🗺️ Roadmap

| # | Phase | Status |
|---|---|---|
| 0 | 🧪 agy behaviour tests on Windows | ✅ done |
| 1 | 🏗️ Build the fleet and its tests | ✅ done |
| 2 | 📬 Install on first worker host (dry run, apply, selftest) | ✅ running |
| 3 | 🖥️ Install on second worker host (dry run, apply, selftest) | ✅ running |
| 4 | 🎯 First trial tasks across both hosts | ✅ done, trial PRs merged |
| 4b | ⚡ Efficiency: token tally, trimmed approval output, task template, graphify dependency | ✅ live |
| 5 | 🧩 dsh adapter as a second worker type (`-W dsh`, `install/dsh.sh`) | ✅ built |
| 6 | 🔌 Installable Claude Code plugin kit & generic host installer | ✅ built |
| 7 | ✂️ Token saver for dsh, exports and PR comments | ✅ built |

## 📚 Docs

- 🚀 [docs/QUICKSTART.md](docs/QUICKSTART.md): 10-step setup from zero to first merged PR
- 📖 [docs/USER-MANUAL.md](docs/USER-MANUAL.md): how the owner uses zdd
- 🧭 [boss/ROUTING.md](boss/ROUTING.md): who does the work, worker or Claude
- 📄 [CONTEXT.md](CONTEXT.md): project summary to paste into a chat model
- 🪝 [hooks/RULES.md](hooks/RULES.md): the standing protocol injected at session start

## 📄 License

MIT
