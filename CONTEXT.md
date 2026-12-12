# Project context: agent fleet

Paste this at the start of a chat so the model knows the project. It holds no
secrets, account names, host names or server paths on purpose. Do not add any.

## What it is

A small system that lets AI coding workers (the Antigravity CLI, "agy") run on
Linux servers and be driven only through GitHub. A boss agent files tasks as
GitHub issues, a worker codes the task in a sandbox, and the result comes back
as a pull request. Any change to the server itself needs the owner's approval
first.

## How a task flows

1. The boss opens an issue from a fixed brief template, labelled as a worker
   task for one host.
2. A watcher service on that host polls GitHub, picks the issue up and feeds it
   to the worker in a fresh conversation.
3. The worker commits on a task branch inside its sandbox. It has no
   credentials and never pushes.
4. A sandboxed export step packs the branch as a git bundle.
5. The watcher pushes the bundle to a bot fork, opens a PR that closes the
   issue, and posts the worker's summary and token count as a comment.
6. The boss reviews the diff and merges.

Server changes: the worker cannot run them. It files a plan of 1 to 20 one-line
commands. A root helper posts the plan as a card with a hash. The owner
approves that exact hash, then the helper runs it. Requests expire after 6 h.

## Parts

| Dir | Holds |
|---|---|
| `fleet/` | Python services: watcher, session runner, export, root helper, shared code |
| `hooks/` | Worker hooks (gate, stop, audit, session start) and the worker rules file |
| `boss/` | Boss-side scripts: open task, build approval card, status, lessons, new repo setup, brief template, routing rule |
| `install/` | Installer (dry run by default), self test, code-graph setup, systemd units |
| `bin/` | Live view tool and the one command the service user may run with sudo |
| `tests/` | Unit tests, 9 files, run with `python -m unittest discover -s tests` |
| `docs/` | Design brief with phase table, benchmark reports, deploy logs |

Languages: Python and Bash. Runs on Linux with systemd, git and the GitHub CLI.

## Worker rules (short form)

1. Work only inside the task checkout.
2. Fetch and check out the task branch first.
3. Commit, never push.
4. Never touch hook or fleet config files.
5. Server changes become approval requests: one line, plain commands, no retry.
6. Never read mail data, credentials or keys.
7. Use the code graph before opening files; never commit it.
8. Be frugal: do exactly the listed steps, at most 3 checks on small tasks.
9. Follow the lessons given in the task; never edit the lessons file.
10. End each turn with a summary under 15 lines.

## Who does the work

Coding goes to a worker from a brief. The boss does the work itself only for
live server changes and small exact edits.

## Design choices already made

- Hooks are for convenience and audit only. The real wall is the systemd
  sandbox plus the worker having no credentials.
- The worker pushes nothing; only the watcher holds the bot token.
- One fresh worker conversation per task, short exact briefs, a lessons file
  injected into each task. These cut tokens per task by more than half in
  trials.
- The fleet refuses tasks on its own repo.

## Status

Built, installed and running on two worker hosts. Trial tasks merged.

## Open items

- The second worker type (DeepSeek Harness CLI) does code-only tasks: no gate hook, no approval requests.
- Resuming a worker conversation after an error is untested on Linux.
- The live view tool is untested.
- Token savings are measured only on tiny repos so far.
- Worker backend often returns 503s and turns are slow; the watcher retries.

## How to help in this chat

Give design options with trade-offs, keep answers short, and end with a clear
decision or a task list. A task should name the files to change and a check
that proves it is done, so it can be filed as a worker brief.
