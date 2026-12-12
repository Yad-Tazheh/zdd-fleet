# Quickstart: zero to first merged PR

Follow these 10 steps to set up `zdd-fleet` as a Claude Code boss plugin and connect your own Linux worker host.

## 1. Check prerequisites

- **Workstation**: [GitHub CLI (`gh`)](https://cli.github.com/) authenticated as the repository owner (`gh auth login`), plus Claude Code.
- **Bot GitHub account**: a dedicated machine account with **triage** access on target org repos (allows opening PRs from its own fork without pushing to protected branches). Create a classic PAT for it with **`repo` + `read:org`** scopes (omit `workflow` so workers cannot edit CI files).
- **Linux worker host**: `systemd`, `git`, `gh`, `python3 >= 3.8` (Python `3.10`–`3.14` with `venv` for graphify, or pass `--install-python`), and the `agy` CLI installed.

## 2. Prepare your GitHub org

Enable private repository forking (if using private repos), create a team (default: `agy-fleet`), and add your bot account to that team so `boss/new-repo.sh` can grant triage automatically.

## 3. Install the Claude Code plugin

In Claude Code, add this repository as a marketplace and install the plugin:

```text
/plugin marketplace add <owner-or-org>/zdd-fleet
/plugin install zdd-fleet
```

## 4. Configure boss settings

Create `~/.config/zdd-fleet/boss.env` from [`boss.env.example`](../boss.env.example):

```bash
mkdir -p ~/.config/zdd-fleet
cp boss.env.example ~/.config/zdd-fleet/boss.env
```

Set the four keys to match your environment:

```ini
FLEET_ORG=my-org
FLEET_BOT=my-fleet-bot
FLEET_DEFAULT_HOST=worker-1
FLEET_DEFAULT_MODEL=gemini-4-hydrogen-high
```

## 5. Prepare a target repository

Create a new private org repo with the fleet labels and bot triage access (or create the labels on an existing repo and grant the bot triage):

```bash
boss/new-repo.sh my-app "Test repo for zdd-fleet"
```

## 6. Dry-run the host installer

On your Linux worker host (as `root`), clone `zdd-fleet` and preview every install step without modifying anything:

```bash
git clone https://github.com/<owner-or-org>/zdd-fleet.git /opt/zdd-fleet-src
cd /opt/zdd-fleet-src
install/install.sh --org my-org --host worker-1 --owner <owner-login> \
  --bot my-fleet-bot --agy-bin /home/agyw/.local/bin/agy \
  --hide "/opt/private /var/backups"
```

## 7. Apply the install and complete owner sign-ins

Re-run the same command with `--apply`, then run the three printed owner steps on the host:

1. `sudo -u agyfleet -i gh auth login` (bot classic PAT) and `sudo -u agyfleet -i gh auth setup-git`
2. `install -m 600 -o root /dev/stdin /etc/agy-fleet/helper.token` (paste the same PAT, then Ctrl+D)
3. `sudo -u agyw -i /home/agyw/.local/bin/agy` (sign in, then `/exit`)

## 8. Run the self-test and start the services

Verify the systemd sandbox, sudoers boundary, and graphify setup before starting:

```bash
install/selftest.sh
# Optional: also verify one real agy turn and gate request filing
install/selftest.sh --agy
```

Once `ALL PASS` is printed, start the watcher and helper by adding `--apply --start` to your `install/install.sh` command.

## 9. File your first task

In Claude Code (with the plugin installed), write a short brief from `boss/task-template.md` and run:

```text
/fleet-task -R my-org/my-app -H worker-1 -t "Add README" -f task.md
```

Monitor progress with `/fleet-status` or `/fleet-run -R my-org/my-app --issue <N>`. If the worker needs a server command, approve it only after verifying with `/fleet-approve show my-org/my-app <issue> <id>`.

## 10. Review, merge, and record lessons

Inspect the bot's PR diff, summary comment, and `📊 this turn:` token tally on GitHub. Merge the PR when satisfied (it closes the issue automatically), and add any reusable repo gotchas with `/fleet-lesson -R my-org/my-app "<one line>"`.
