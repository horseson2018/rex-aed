# rex-aed

**Rex Snapshot & Disaster Recovery ("Automated External Defibrillator")** — an agent skill and CLI toolkit for taking protected periodic snapshots of a Rex server and restoring sessions, tabs, tiled/floating layouts, working directories, and running programs (`agy`, `codex`, `lazyvim`/`nvim`, dev servers, `ssh`) after a Rex restart or accidental close.

## Features

- **Full-server snapshots**: Captures sessions, tabs, split ratios, floating layers, labels, working directories, active processes, ports, and resume commands into JSON + human/AI-readable Markdown (`~/.local/state/rex/snapshots/latest.json` & `latest.md`).
- **Three-layer anti-clobber protection**:
  1. **Zero-active guard**: Refuses to overwrite a populated `latest.json` with an all-idle-shell server state; writes `latest-live.json` instead.
  2. **Post-restart regression guard**: When `server.instance_id` changes and live active programs are fewer than before, protects `latest.json` until recovery catches up or `--force` is used.
  3. **Permanent `pre-restart/` archive**: Automatically freezes the pre-restart `latest.json` on the first snapshot after an instance change (never pruned).
- **Safe & flexible recovery**:
  - `--into-existing`: Matches live sessions/tabs/panes and only resumes idle panes (busy panes are skipped).
  - Full rebuild mode: Recreates missing sessions, tabs, split trees, floating layers, cwds, focus, and tools.
  - `--resume-mode safe|all|none` and `--dry-run` preview.
- **Built-in health check & macOS `launchd` scheduling**: `rex-aed-schedule.sh doctor` verifies `rex`, timer installation, plist path integrity, and snapshot guard state; `install` enables 5-minute periodic snapshots with immediate initial capture.

## Installation

### Via `skills` CLI

```bash
npx skills add horseson2018/rex-aed
```

### Manual Clone

```bash
git clone https://github.com/horseson2018/rex-aed.git ~/.agents/skills/rex-aed
```

## Quick Start

After installing the skill, enable the periodic timer right away (or ask your AI agent to "set up rex-aed") so snapshots are ready before a crash happens:

```bash
# 1. Install 5-minute periodic snapshots (macOS launchd; takes first snapshot immediately)
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh install --interval 300

# 2. Run health check & list snapshots
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh doctor
~/.agents/skills/rex-aed/scripts/rex-restore.py --list

# 3. Take a manual protected snapshot (or accept current state as baseline with --force)
~/.agents/skills/rex-aed/scripts/rex-snapshot.py

# 4. Preview in-place restore after a Rex restart
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe --dry-run

# 5. Execute restore (use --resume-mode all to also start dev servers & ssh)
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe
```

See [SKILL.md](./SKILL.md) for the complete agent workflow, onboarding policy, and recovery playbook.

## Requirements

- `rex` CLI installed and available in `PATH`
- Python 3
- macOS (`launchd`) for `rex-aed-schedule.sh` (snapshot & restore scripts can also be run manually or via cron)
