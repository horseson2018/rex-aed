---
name: rex-aed
description: >-
  Rex disaster-recovery ("Automated External Defibrillator") for taking protected periodic
  snapshots of the entire Rex server and restoring sessions, tabs, tiled/floating layouts,
  working directories, and running programs (agy, codex, lazyvim/nvim, pnpm/dev servers, ssh)
  after a Rex server restart or accidental close. Use when the user asks to set up or enable
  Rex auto-backup, protect Rex sessions from loss, snapshot Rex, restore Rex sessions/tabs/panes
  from a snapshot, check rex-aed backup status, configure the periodic snapshot schedule, or
  recover after Rex server stops.
---

# rex-aed (Rex Snapshot & Disaster Recovery)

Use this skill to back up, inspect, and resuscitate a Rex server (sessions, tabs, split ratios,
floating layers, working directories, and running tools).

All helper scripts live in the `scripts/` directory **next to this `SKILL.md`** (`<skill-dir>/scripts/`):
- [rex-snapshot.py](./scripts/rex-snapshot.py) — take a protected snapshot
- [rex-restore.py](./scripts/rex-restore.py) — list snapshots & restore (full rebuild or in-place)
- [rex-aed-schedule.sh](./scripts/rex-aed-schedule.sh) — diagnose (`doctor`) and manage the macOS `launchd` periodic timer

Always resolve `<skill-dir>` from the location of this `SKILL.md` file (e.g. `~/.agents/skills/rex-aed`, `~/.claude/skills/rex-aed`, or a project-local skill directory).

Snapshots are stored under `~/.local/state/rex/snapshots/` (private permissions: `0700` dirs / `0600` files, terminal `tail` capture disabled by default via `--tail-lines 0`):
- `latest.json` / `latest.md` — **protected** recovery baseline (machine JSON + human/AI Markdown)
- `latest-live.json` — live server view written only when protection blocks overwriting `latest.json`
- `pre-restart/` — archives frozen automatically whenever `server.instance_id` changes (retains latest 30 by default; `--keep-pre-restart 0` disables pruning)
- `history/` — deduplicated timestamped snapshots (retains latest 96)
- `launchd.log` — scheduled job output

## When to Start or Recommend the Periodic Snapshot Timer

Disaster recovery only works if snapshots exist **before** a crash. Follow this policy whenever `rex-aed` is invoked:

1. **Always start with a health check**: Run `<skill-dir>/scripts/rex-aed-schedule.sh doctor` during status checks, setup, or before/after recovery to verify `rex`, the `launchd` timer, plist path integrity, and snapshot freshness.
2. **Install immediately when setup/protection is requested**: If the user asks to set up `rex-aed`, enable automatic backups, or protect Rex sessions, run:
   ```bash
   <skill-dir>/scripts/rex-aed-schedule.sh install --interval 300
   ```
   (`RunAtLoad=true` takes the first baseline snapshot immediately.)
3. **Proactively offer (never silently mutate `launchd`)**: If the user invokes another workflow (inspect snapshots, manual snapshot, or right after a restore) and `doctor` reports `NEEDS_SETUP` (timer not installed) or `NEEDS_REPAIR` (plist points to a moved/missing script or is unloaded), explicitly notify the user and offer to run `install --interval 300` to enable/repair automatic 5-minute snapshots.
4. **Snapshot before risky Rex actions**: Before restarting or upgrading the Rex server, or closing multiple sessions, proactively run `<skill-dir>/scripts/rex-snapshot.py` so the latest state is captured.

## Three-Layer Anti-Clobber Protection

`rex-snapshot.py` automatically prevents post-restart idle shells from overwriting `latest.json`:
1. **Zero-active guard**: If `latest.json` has `active_program_count > 0` and the live server has `0` active programs (all idle shells), refuse to overwrite `latest.json` and write `latest-live.json` instead.
   - **Tradeoff note**: This guard is intentionally conservative and applies even if `server.instance_id` has not changed. If you intentionally close all programs at end of day and want to clear the old baseline, run `rex-snapshot.py --force` (otherwise `latest.json` stays frozen on your previous active state until you start at least 1 program or pass `--force`).
2. **Post-restart regression guard**: If `server.instance_id` changed and live `active_program_count < previous`, refuse to overwrite `latest.json` until recovery catches up (`>= previous`) or the user accepts the new baseline via `rex-snapshot.py --force`.
3. **Pre-restart archive**: On the first snapshot after a `server.instance_id` change, automatically copy the old `latest.json` into `pre-restart/` (retains latest 30 by default).

Always uses `rex --autostart=false` so a stopped server is never silently started as an empty server.

## Privacy & Permissions

- Snapshot directories and files are written with `umask 077` (`0700` dirs / `0600` files) so other OS users on the machine cannot read them.
- Terminal scrollback (`tail`) is **off by default** (`--tail-lines 0`) to avoid storing raw terminal output (tokens, IDs, logs) on disk. Pass `--tail-lines 25` or set `REX_AED_TAIL_LINES=25` if you explicitly want screen tails captured (e.g. for remote SSH context).

## Workflows

### 1. Health Check & Inspect Available Snapshots

```bash
<skill-dir>/scripts/rex-aed-schedule.sh doctor
<skill-dir>/scripts/rex-restore.py --list
```

Read `~/.local/state/rex/snapshots/latest.md` for a quick human/AI overview of every session, tab, pane, cwd, and detected resume command. If `doctor` reports `NEEDS_SETUP` or `NEEDS_REPAIR`, offer to install/repair the periodic timer.

### 2. Take a Manual Snapshot (or Accept a New Baseline)

```bash
# Normal protected snapshot
<skill-dir>/scripts/rex-snapshot.py

# Explicitly accept current live state as the new latest.json baseline (bypasses post-restart guard)
<skill-dir>/scripts/rex-snapshot.py --force
```

### 3. Restore After Rex Server Restart or Crash

Always inspect snapshots first (`doctor` + `--list`) and run `--dry-run` before mutating Rex.

**Scenario A — Rex preserved sessions/tabs/layouts, but panes reset to idle `zsh`:**
```bash
# 1. Preview
<skill-dir>/scripts/rex-restore.py --into-existing --resume-mode safe --dry-run

# 2. Resume safe interactive tools (agy, codex, lazyvim + persistence.load + Snacks explorer)
<skill-dir>/scripts/rex-restore.py --into-existing --resume-mode safe

# Or resume everything including dev servers (pnpm dev) and ssh connections
<skill-dir>/scripts/rex-restore.py --into-existing --resume-mode all
```
`--into-existing` matches live sessions/tabs/panes and **only** sends commands to panes currently at an idle shell; busy panes are skipped.

**Scenario B — Rex server started completely empty (0 sessions) or missing sessions:**
```bash
# 1. Preview full rebuild
<skill-dir>/scripts/rex-restore.py --resume-mode safe --dry-run

# 2. Rebuild sessions, tabs, split trees, floating layers, labels, cwds, focus + resume tools
<skill-dir>/scripts/rex-restore.py --resume-mode safe
# Use --resume-mode all to also start pnpm/ssh commands, or --resume-mode none for layout only
```

**Targeted or historical restore options:**
- Filter by session or tab: `--session <label>` / `--tab <label>` (repeatable)
- Restore from a specific archive: `--snapshot ~/.local/state/rex/snapshots/pre-restart/<file>.json` (or `history/<file>.json`)

### 4. Post-Restore Verification & SSH Follow-Up

1. Check restored panes using `rex session inspect` / `rex capture` (see the `rex` skill) to confirm `agy`, `codex`, `lazyvim`, and dev servers started cleanly without errors.
2. For `ssh` panes (e.g. remote Windows hosts running remote Codex), inspect `resume.details` (and `tail` if `--tail-lines` was enabled) in the snapshot JSON: after `--resume-mode all` reconnects `ssh`, manually or interactively `cd` to the remote path and run the remote resume command (such as `codex resume --last`).
3. If the user intentionally restored fewer programs than before the restart, run `rex-snapshot.py --force` once so periodic snapshots resume updating `latest.json`.

### 5. Manage the Periodic Schedule (macOS `launchd`)

```bash
# Install or update interval (default: 300 seconds = 5 minutes; takes initial snapshot on load)
<skill-dir>/scripts/rex-aed-schedule.sh install --interval 300

# Run health check
<skill-dir>/scripts/rex-aed-schedule.sh doctor

# Check launchd status and recent logs
<skill-dir>/scripts/rex-aed-schedule.sh status

# Uninstall
<skill-dir>/scripts/rex-aed-schedule.sh uninstall
```
