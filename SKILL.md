---
name: rex-aed
description: >-
  Rex disaster-recovery ("Automated External Defibrillator") for taking protected periodic
  snapshots of the entire Rex server and restoring sessions, tabs, tiled/floating layouts,
  working directories, and running programs (agy, codex, lazyvim/nvim, pnpm/dev servers, ssh)
  after a Rex server restart or accidental close. Use when the user asks to snapshot Rex,
  restore Rex sessions/tabs/panes from a snapshot, check rex-aed backup status, configure
  the periodic snapshot schedule, or recover after Rex server stops.
---

# rex-aed (Rex Snapshot & Disaster Recovery)

Use this skill to back up, inspect, and resuscitate a Rex server (sessions, tabs, split ratios,
floating layers, working directories, and running tools).

All helper scripts live in this skill's `scripts/` directory:
- [rex-snapshot.py](./scripts/rex-snapshot.py) — take a protected snapshot
- [rex-restore.py](./scripts/rex-restore.py) — list snapshots & restore (full rebuild or in-place)
- [rex-aed-schedule.sh](./scripts/rex-aed-schedule.sh) — manage the macOS `launchd` periodic timer

Snapshots are stored under `~/.local/state/rex/snapshots/`:
- `latest.json` / `latest.md` — **protected** recovery baseline (machine JSON + human/AI Markdown)
- `latest-live.json` — live server view written only when protection blocks overwriting `latest.json`
- `pre-restart/` — permanent archives frozen automatically whenever `server.instance_id` changes (never pruned)
- `history/` — deduplicated timestamped snapshots (retains latest 96)
- `launchd.log` — scheduled job output

## Three-Layer Anti-Clobber Protection

`rex-snapshot.py` automatically prevents post-restart idle shells from overwriting `latest.json`:
1. **Zero-active guard**: If `latest.json` has `active_program_count > 0` and the live server has `0` active programs (all idle shells), refuse to overwrite `latest.json` and write `latest-live.json` instead.
2. **Post-restart regression guard**: If `server.instance_id` changed and live `active_program_count < previous`, refuse to overwrite `latest.json` until recovery catches up (`>= previous`) or the user accepts the new baseline via `rex-snapshot.py --force`.
3. **Permanent pre-restart archive**: On the first snapshot after a `server.instance_id` change, automatically copy the old `latest.json` into `pre-restart/`.

Always uses `rex --autostart=false` so a stopped server is never silently started as an empty server.

## Workflows

### 1. Inspect Available Snapshots & Schedule Status

```bash
~/.agents/skills/rex-aed/scripts/rex-restore.py --list
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh status
```

Read `~/.local/state/rex/snapshots/latest.md` for a quick human/AI overview of every session, tab, pane, cwd, and detected resume command.

### 2. Take a Manual Snapshot (or Accept a New Baseline)

```bash
# Normal protected snapshot
~/.agents/skills/rex-aed/scripts/rex-snapshot.py

# Explicitly accept current live state as the new latest.json baseline (bypasses post-restart guard)
~/.agents/skills/rex-aed/scripts/rex-snapshot.py --force
```

### 3. Restore After Rex Server Restart or Crash

Always inspect snapshots first (`--list`) and run `--dry-run` before mutating Rex.

**Scenario A — Rex preserved sessions/tabs/layouts, but panes reset to idle `zsh`:**
```bash
# 1. Preview
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe --dry-run

# 2. Resume safe interactive tools (agy, codex, lazyvim + persistence.load + Snacks explorer)
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe

# Or resume everything including dev servers (pnpm dev) and ssh connections
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode all
```
`--into-existing` matches live sessions/tabs/panes and **only** sends commands to panes currently at an idle shell; busy panes are skipped.

**Scenario B — Rex server started completely empty (0 sessions) or missing sessions:**
```bash
# 1. Preview full rebuild
~/.agents/skills/rex-aed/scripts/rex-restore.py --resume-mode safe --dry-run

# 2. Rebuild sessions, tabs, split trees, floating layers, labels, cwds, focus + resume tools
~/.agents/skills/rex-aed/scripts/rex-restore.py --resume-mode safe
# Use --resume-mode all to also start pnpm/ssh commands, or --resume-mode none for layout only
```

**Targeted or historical restore options:**
- Filter by session or tab: `--session <label>` / `--tab <label>` (repeatable)
- Restore from a specific archive: `--snapshot ~/.local/state/rex/snapshots/pre-restart/<file>.json` (or `history/<file>.json`)

### 4. Post-Restore Verification & SSH Follow-Up

1. Check restored panes using `rex session inspect` / `rex capture` (see the `rex` skill) to confirm `agy`, `codex`, `lazyvim`, and dev servers started cleanly without errors.
2. For `ssh` panes (e.g. remote Windows hosts running remote Codex), inspect `tail` and `resume.details` in the snapshot JSON: after `--resume-mode all` reconnects `ssh`, manually or interactively `cd` to the remote path and run the remote resume command (such as `codex resume --last`).
3. If the user intentionally restored fewer programs than before the restart, run `rex-snapshot.py --force` once so periodic snapshots resume updating `latest.json`.

### 5. Manage the Periodic Schedule (macOS `launchd`)

```bash
# Install or update interval (default: 300 seconds = 5 minutes)
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh install --interval 300

# Check status and recent logs
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh status

# Uninstall
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh uninstall
```
