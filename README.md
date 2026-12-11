<div align="center">

<img src="./assets/logo.png" alt="Rex-AED Logo" width="112" />

<h1>Rex-AED</h1>

<p>
  <strong>
    Disaster recovery ("Automated External Defibrillator") for <a href="https://www.superlogical.com/rex">Rex</a> servers — take protected periodic snapshots and resuscitate sessions, tabs, tiled/floating layouts, working directories, and running tools (<code>agy</code>, <code>Codex</code>, <code>LazyVim</code>, <code>pnpm</code>, <code>SSH</code>) after a restart or accidental close.
  </strong>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-%3E%3D3.9%20stdlib-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python >=3.9 stdlib" />
  <img src="https://img.shields.io/badge/Rex-CLI-8B5CF6?style=flat-square" alt="Rex CLI" />
  <img src="https://img.shields.io/badge/Platform-macOS%20launchd-334155?style=flat-square&logo=apple&logoColor=white" alt="Platform macOS launchd" />
  <img src="https://img.shields.io/badge/Agent%20Skill-npx%20skills-16A34A?style=flat-square" alt="Agent Skill" />
</p>

<p>
  <strong>English</strong> · <a href="./README.zh-CN.md">简体中文</a>
</p>

</div>

---

## Why Rex-AED?

When a **[Rex](https://www.superlogical.com/rex)** server restarts, crashes, or closes unexpectedly, your multi-session workspace — split layouts, floating panes, active AI coding agents, editors, and dev servers — either resets to idle shells or disappears completely.

**Rex-AED** continuously captures lightweight, deduplicated snapshots of your entire Rex server with **three-layer anti-clobber protection**, so post-restart empty shells can never overwrite your last healthy workspace. When disaster strikes, one command brings everything back.

## Key Features

- **Full-Server Snapshots**: Captures every session, tab, tiled split ratio, floating layer, pane label, working directory, active process, listening port, and resume command into JSON (`latest.json`) and readable Markdown (`latest.md`).
- **Three-Layer Anti-Clobber Protection**: Automatically guards `latest.json` against being overwritten by post-restart idle shells and freezes permanent pre-restart archives.
- **In-Place & Full-Rebuild Recovery**:
  - `--into-existing`: Matches live sessions/tabs/panes and resumes **only idle panes** (busy panes are untouched).
  - Full rebuild: Recreates missing sessions, tabs, split trees, floating layers, focus, and tools from scratch.
  - Safe `--dry-run` preview before making any changes.
- **Health Check & macOS `launchd` Timer**: Built-in `doctor` diagnostics and zero-dependency `launchd` scheduling (5-minute default interval, immediate baseline capture on install).
- **Agent-Ready Skill**: Works standalone from the terminal or as an AI Agent Skill ([SKILL.md](./SKILL.md)) with automatic setup checks and guided post-restore verification.

## Installation

### Via `skills` CLI (Recommended)

```bash
npx skills add horseson2018/rex-aed
```

### Manual Clone

```bash
git clone https://github.com/horseson2018/rex-aed.git ~/.agents/skills/rex-aed
```

> **Requirements**: `rex` CLI in `PATH`, Python 3.9+ (stdlib only, zero third-party packages), and macOS `launchd` for optional automatic scheduling.

## Quick Start

Enable the periodic timer right after installation (or ask your AI agent to *"set up rex-aed"*) so snapshots are ready **before** a crash happens:

```bash
# 1. Install 5-minute periodic snapshots (takes the first snapshot immediately)
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh install --interval 300

# 2. Run health check & inspect available snapshots
~/.agents/skills/rex-aed/scripts/rex-aed-schedule.sh doctor
~/.agents/skills/rex-aed/scripts/rex-restore.py --list

# 3. Preview in-place restore after a Rex restart
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe --dry-run

# 4. Execute restore (use --resume-mode all to also restart dev servers & ssh)
~/.agents/skills/rex-aed/scripts/rex-restore.py --into-existing --resume-mode safe
```

If Rex started completely empty (0 sessions), omit `--into-existing` to rebuild the entire layout and resume tools:

```bash
~/.agents/skills/rex-aed/scripts/rex-restore.py --resume-mode safe --dry-run
~/.agents/skills/rex-aed/scripts/rex-restore.py --resume-mode safe
```

## Three-Layer Anti-Clobber Protection

All snapshots are stored under `~/.local/state/rex/snapshots/`:

| Path | Role |
| --- | --- |
| `latest.json` / `latest.md` | **Protected** recovery baseline (machine JSON + human/AI Markdown overview) |
| `latest-live.json` | Live view written only when protection blocks overwriting `latest.json` |
| `pre-restart/` | Archives frozen automatically whenever `server.instance_id` changes (retains latest 30 by default; `--keep-pre-restart 0` disables pruning) |
| `history/` | Deduplicated timestamped snapshots (retains latest 96) |
| `launchd.log` | Periodic scheduler log output |

How protection works automatically in `rex-snapshot.py`:

1. **Zero-active guard**: If `latest.json` has active programs (`> 0`) and the live server has `0` active programs, refuses to overwrite `latest.json` and writes `latest-live.json` instead. *(Intentional tradeoff: if you manually close all programs at end of day and want to clear the old baseline, run `rex-snapshot.py --force`; otherwise `latest.json` stays frozen until you launch a new program or run `--force`.)*
2. **Post-restart regression guard**: If `server.instance_id` changed and live active programs are fewer than before, keeps `latest.json` protected until recovery catches up (or you explicitly accept the new baseline with `--force`).
3. **Pre-restart archive**: On the first snapshot after an instance change, copies the previous `latest.json` into `pre-restart/` (retains latest 30 by default).

Always invokes `rex --autostart=false` so a stopped server is never silently booted as an empty server.

## Privacy & Permissions

- **Strict file permissions**: Snapshots and logs are created with `umask 077` (`0700` directories, `0600` files), verified automatically by `rex-aed-schedule.sh doctor`.
- **No terminal scrollback by default**: `--tail-lines` defaults to `0` so raw terminal output (tokens, chat IDs, private logs) is never written to disk unless you opt in via `--tail-lines 25` or `REX_AED_TAIL_LINES=25`.
- **Bounded retention**: `history/` keeps the latest `96` snapshots (`--keep`) and `pre-restart/` keeps the latest `30` archives (`--keep-pre-restart`; pass `0` to disable pruning).

## Auto-Resume Support

| Tool / Process | Detection & Resume Action | `safe` | `all` |
| --- | --- | :---: | :---: |
| `agy` | Resumes exact `--conversation=<id>` | Yes | Yes |
| `codex` | Resumes exact `codex resume <session_id>` | Yes | Yes |
| `lazyvim` / `nvim` | Launches `lazyvim .` + `persistence.load` & `Snacks.explorer.reveal` | Yes | Yes |
| `pnpm` / dev servers | Re-runs detected dev server command (e.g. `pnpm dev`) | — | Yes |
| `ssh` | Reconnects `ssh <host>` (captures remote `tail` & context in snapshot JSON) | — | Yes |

## CLI Reference

| Script | Common Commands |
| --- | --- |
| `scripts/rex-aed-schedule.sh` | `doctor` · `install [--interval 300]` · `status` · `run [--force]` · `uninstall` |
| `scripts/rex-snapshot.py` | `[--force]` · `[--force-history]` · `[--keep 96]` · `[--keep-pre-restart 30]` · `[--tail-lines 0]` · `[--quiet]` |
| `scripts/rex-restore.py` | `--list` · `--dry-run` · `--into-existing` · `--resume-mode none\|safe\|all` · `--session <label>` · `--tab <label>` · `--snapshot <path>` |

See [SKILL.md](./SKILL.md) for the complete AI agent workflow, onboarding rules, and post-restore verification guide.
