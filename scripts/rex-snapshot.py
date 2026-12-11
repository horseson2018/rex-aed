#!/usr/bin/env python3
"""
rex-snapshot.py (Rex-AED) — Take a protected recovery snapshot of the entire Rex server.

Captures:
  - All sessions (order, label, active_window_id)
  - All windows/tabs (order, label, focused_block_id, tiled & floating layers, split ratios)
  - All blocks/panes (label, flavor, cwd, title, size, ports, program_status, resume hint, screen tail)
  - Smart resume command detection for:
      * agy (Antigravity CLI: CLI args or lsof brain/<uuid>)
      * codex (OpenAI Codex: CLI args or ~/.codex/session_index.jsonl + state_5.sqlite)
      * lazyvim / nvim (NVIM_APPNAME env + LazyVim persistence session detection)
      * ssh (full command line + remote hint from screen tail)
      * pnpm / npm / yarn / general foreground CLI commands
      * idle shells

Three-layer anti-clobber protection for `latest.json` / `latest.md`:
  1. Zero-active guard: If existing latest.json has active programs (>0) and the live server
     has 0 active programs (all idle shells), refuse to overwrite latest.json.
  2. Post-restart regression guard: If server.instance_id changed (Rex Server restarted) and
     live active_program_count < previous active_program_count, refuse to overwrite latest.json
     until recovery catches up (>= previous count) or user passes --force.
  3. Permanent pre-restart archive: The first time a server.instance_id change is detected,
     copy the old latest.json into snapshots/pre-restart/ (retains latest 30 by default;
     pass --keep-pre-restart 0 to disable pruning).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_REX_CANDIDATES = [
    os.environ.get("REX_BIN", ""),
    shutil.which("rex") or "",
    os.path.expanduser(
        "~/Library/Application Support/com.superlogical.rex/"
        "RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
    ),
    "/opt/homebrew/bin/rex",
    "/usr/local/bin/rex",
]

SHELL_NAMES = {"zsh", "-zsh", "bash", "-bash", "fish", "-fish", "sh", "-sh", "login"}
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def find_rex_bin() -> str:
    for candidate in DEFAULT_REX_CANDIDATES:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError(
        "Could not locate `rex` binary. Set REX_BIN or add rex to PATH."
    )


def run_cmd(cmd: list[str], timeout: float = 8.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def rex_json(rex_bin: str, args: list[str], timeout: float = 8.0) -> Any:
    code, out, err = run_cmd([rex_bin, "--autostart=false", *args], timeout=timeout)
    if code != 0:
        raise RuntimeError(
            f"rex {' '.join(args)} failed (code {code}): {err.strip() or out.strip()}"
        )
    return json.loads(out)


def rex_text(rex_bin: str, args: list[str], timeout: float = 8.0) -> str:
    code, out, _ = run_cmd([rex_bin, "--autostart=false", *args], timeout=timeout)
    return out if code == 0 else ""


def parse_pwd_uri(pwd_obj: dict[str, Any] | None, proc_obj: dict[str, Any] | None) -> str:
    if isinstance(pwd_obj, dict):
        raw = pwd_obj.get("pwd") or pwd_obj.get("path") or ""
        if isinstance(raw, str) and raw:
            if raw.startswith("file://"):
                parsed = urllib.parse.urlparse(raw)
                decoded = urllib.parse.unquote(parsed.path)
                if decoded:
                    return decoded
            return raw
    if isinstance(proc_obj, dict):
        fg = proc_obj.get("foreground") or {}
        if isinstance(fg, dict) and fg.get("cwd"):
            return str(fg["cwd"])
        for anc in proc_obj.get("ancestors") or []:
            if isinstance(anc, dict) and anc.get("cwd"):
                return str(anc["cwd"])
    return os.path.expanduser("~")


def ps_command(pid: int) -> str:
    code, out, _ = run_cmd(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="], timeout=3.0)
    return out.strip() if code == 0 else ""


def ps_env_var(pid: int, var_name: str) -> str | None:
    code, out, _ = run_cmd(["/bin/ps", "eww", "-p", str(pid), "-o", "command="], timeout=3.0)
    if code != 0 or not out:
        return None
    m = re.search(rf"(?:^|\s){re.escape(var_name)}=([^\s]+)", out)
    return m.group(1) if m else None


def detect_agy_conversation_id(pid: int, cmdline: str, title: str) -> str | None:
    for text in (cmdline, title):
        m = re.search(r"--conversation(?:=|\s+)(" + UUID_RE.pattern + r")", text)
        if m:
            return m.group(1)
    lsof_bin = shutil.which("lsof") or "/usr/sbin/lsof"
    if os.path.isfile(lsof_bin):
        code, out, _ = run_cmd([lsof_bin, "-p", str(pid)], timeout=4.0)
        if code == 0 and out:
            matches = re.findall(
                r"/\.gemini/antigravity-cli/brain/(" + UUID_RE.pattern + r")(?:/|\s|$)",
                out,
            )
            if matches:
                counts: dict[str, int] = {}
                for u in matches:
                    counts[u] = counts.get(u, 0) + 1
                return max(counts, key=lambda k: counts[k])
    return None


def load_codex_index() -> list[dict[str, Any]]:
    idx_path = Path.home() / ".codex" / "session_index.jsonl"
    if not idx_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        with idx_path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return entries


def detect_codex_session_id(
    cmdline: str,
    title: str,
    cwd: str,
    codex_index: list[dict[str, Any]],
) -> str | None:
    m = re.search(r"\bresume\s+(" + UUID_RE.pattern + r")", cmdline)
    if m:
        return m.group(1)

    thread_name = title.split(" | ", 1)[0].strip() if " | " in title else title.strip()
    candidate_ids: list[str] = []
    if thread_name and codex_index:
        for entry in reversed(codex_index):
            if str(entry.get("thread_name", "")).strip() == thread_name and entry.get("id"):
                candidate_ids.append(str(entry["id"]))

    db_path = Path.home() / ".codex" / "state_5.sqlite"
    if candidate_ids and db_path.is_file():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            cur = conn.cursor()
            placeholders = ",".join("?" for _ in candidate_ids)
            cur.execute(
                f"SELECT id, cwd FROM threads WHERE id IN ({placeholders}) ORDER BY updated_at DESC",
                candidate_ids,
            )
            rows = cur.fetchall()
            conn.close()
            for tid, tcwd in rows:
                if cwd and tcwd and os.path.normpath(tcwd) == os.path.normpath(cwd):
                    return str(tid)
            if rows:
                return str(rows[0][0])
        except Exception:
            pass
    if candidate_ids:
        return candidate_ids[0]
    return None


def find_lazyvim_session_exists(cwd: str) -> bool:
    sessions_dir = Path.home() / ".local" / "state" / "lazyvim" / "sessions"
    if not sessions_dir.is_dir() or not cwd:
        return False
    encoded_prefix = cwd.replace("/", "%")
    for p in sessions_dir.iterdir():
        if p.name.startswith(encoded_prefix) and p.name.endswith(".vim"):
            return True
    return False


def pick_top_user_process(proc_obj: dict[str, Any]) -> dict[str, Any] | None:
    fg = proc_obj.get("foreground")
    if not isinstance(fg, dict) or not fg.get("pid"):
        return None
    fg_name = str(fg.get("name") or "")
    if fg_name in SHELL_NAMES:
        return None

    ancestors = [a for a in (proc_obj.get("ancestors") or []) if isinstance(a, dict)]
    chain = [fg, *ancestors]
    for i, node in enumerate(chain):
        parent = chain[i + 1] if i + 1 < len(chain) else None
        if parent and str(parent.get("name") or "") in SHELL_NAMES:
            return node
    return fg


def normalize_cli_command(cmdline: str) -> str:
    cmdline = cmdline.strip()
    if not cmdline:
        return ""
    try:
        tokens = shlex.split(cmdline)
    except ValueError:
        return cmdline
    if not tokens:
        return cmdline

    if len(tokens) >= 2 and os.path.basename(tokens[0]) in {"node", "nodejs"}:
        script_base = os.path.basename(tokens[1])
        if script_base in {"pnpm", "npm", "yarn", "npx", "tsx", "vite", "codex", "claude"}:
            return shlex.join([script_base, *tokens[2:]])

    if os.path.basename(tokens[0]) == "codex":
        return shlex.join(["codex", *tokens[1:]])

    return cmdline


def build_resume_info(
    proc_obj: dict[str, Any],
    title: str,
    cwd: str,
    tail_lines: list[str],
    codex_index: list[dict[str, Any]],
) -> dict[str, Any]:
    fg = proc_obj.get("foreground") if isinstance(proc_obj, dict) else None
    fg_name = str(fg.get("name") or "") if isinstance(fg, dict) else ""
    fg_pid = int(fg["pid"]) if isinstance(fg, dict) and fg.get("pid") else None

    if not fg_pid or fg_name in SHELL_NAMES:
        return {
            "kind": "shell",
            "safe_auto_resume": False,
            "command": None,
            "details": {},
        }

    top_proc = pick_top_user_process(proc_obj) or fg
    top_pid = int(top_proc["pid"])
    top_name = str(top_proc.get("name") or fg_name)
    fg_cmdline = ps_command(fg_pid)
    top_cmdline = ps_command(top_pid) if top_pid != fg_pid else fg_cmdline

    if fg_name == "agy" or top_name == "agy":
        conv_id = detect_agy_conversation_id(fg_pid, fg_cmdline, title)
        cmd = f"agy --conversation={conv_id}" if conv_id else "agy"
        return {
            "kind": "agy",
            "safe_auto_resume": True,
            "command": cmd,
            "details": {
                "conversation_id": conv_id,
                "raw_cmdline": fg_cmdline,
            },
        }

    if fg_name == "codex" or top_name == "codex":
        sess_id = detect_codex_session_id(fg_cmdline or top_cmdline, title, cwd, codex_index)
        cmd = f"codex resume {sess_id}" if sess_id else "codex resume --last"
        return {
            "kind": "codex",
            "safe_auto_resume": True,
            "command": cmd,
            "details": {
                "codex_session_id": sess_id,
                "thread_title": title.split(" | ", 1)[0].strip() if title else "",
                "raw_cmdline": normalize_cli_command(fg_cmdline or top_cmdline),
            },
        }

    if fg_name in {"nvim", "vim"} or top_name in {"nvim", "vim"}:
        appname = ps_env_var(fg_pid, "NVIM_APPNAME")
        is_lazyvim = appname == "lazyvim" or title.strip().startswith("lazyvim")
        try:
            tokens = shlex.split(fg_cmdline)
            args = tokens[1:] if len(tokens) > 1 else ["."]
        except ValueError:
            args = ["."]
        if is_lazyvim:
            cmd = shlex.join(["lazyvim", *args])
            has_session = find_lazyvim_session_exists(cwd)
            return {
                "kind": "lazyvim",
                "safe_auto_resume": True,
                "command": cmd,
                "details": {
                    "nvim_appname": "lazyvim",
                    "has_persistence_session": has_session,
                    "raw_cmdline": fg_cmdline,
                },
            }
        return {
            "kind": "nvim",
            "safe_auto_resume": True,
            "command": shlex.join([fg_name, *args]),
            "details": {"nvim_appname": appname, "raw_cmdline": fg_cmdline},
        }

    if fg_name == "ssh" or top_name == "ssh":
        norm = normalize_cli_command(top_cmdline or fg_cmdline)
        remote_hint = ""
        for ln in reversed(tail_lines):
            if "Ask Codex" in ln or "Codex" in ln or "GPT-" in ln:
                remote_hint = "codex (remote)"
                break
        return {
            "kind": "ssh",
            "safe_auto_resume": False,
            "command": norm,
            "details": {
                "remote_hint": remote_hint,
                "remote_title": title,
                "raw_cmdline": top_cmdline or fg_cmdline,
            },
        }

    norm = normalize_cli_command(top_cmdline or fg_cmdline)
    return {
        "kind": "command",
        "safe_auto_resume": False,
        "command": norm or top_name,
        "details": {
            "top_process": top_name,
            "foreground_process": fg_name,
            "raw_cmdline": top_cmdline or fg_cmdline,
        },
    }


def extract_block_ids_in_layout_order(node: dict[str, Any] | None) -> list[str]:
    if not isinstance(node, dict):
        return []
    if "block_id" in node:
        return [str(node["block_id"])]
    split = node.get("split")
    if isinstance(split, dict):
        return extract_block_ids_in_layout_order(
            split.get("before")
        ) + extract_block_ids_in_layout_order(split.get("after"))
    return []


def count_active_programs(snapshot: dict[str, Any]) -> int:
    total = 0
    for s in snapshot.get("sessions") or []:
        for b in (s.get("blocks") or {}).values():
            resume = b.get("resume") or {}
            if resume.get("kind") and resume.get("kind") != "shell":
                total += 1
    return total


def collect_snapshot(rex_bin: str, tail_count: int = 0) -> dict[str, Any]:
    whoami = rex_json(rex_bin, ["whoami", "--json"])
    ls_out = rex_json(rex_bin, ["ls", "--json"])
    sessions_raw = ls_out.get("sessions") or []

    if not sessions_raw:
        raise RuntimeError("Rex server returned 0 sessions; refusing to overwrite snapshot.")

    codex_index = load_codex_index()
    now = datetime.now().astimezone()
    sessions_out: list[dict[str, Any]] = []

    for s in sessions_raw:
        sid = s["session_id"]
        slabel = s.get("label", "")
        si = rex_json(rex_bin, ["session", "inspect", sid, "--json"])
        bl = rex_json(rex_bin, ["block", "ls", "-s", sid, "--json"])
        blocks_by_id: dict[str, dict[str, Any]] = {}

        for b in bl.get("blocks") or []:
            bid = b["block_id"]
            try:
                proc = rex_json(rex_bin, ["block", "call", "-s", sid, "-b", bid, "process", "{}"])
            except Exception:
                proc = {}
            try:
                pwd_obj = rex_json(rex_bin, ["block", "call", "-s", sid, "-b", bid, "pwd", "{}"])
            except Exception:
                pwd_obj = {}
            try:
                title_obj = rex_json(rex_bin, ["block", "call", "-s", sid, "-b", bid, "title", "{}"])
            except Exception:
                title_obj = {}
            try:
                pstat = rex_json(
                    rex_bin, ["block", "call", "-s", sid, "-b", bid, "program_status", "{}"]
                )
            except Exception:
                pstat = {}
            try:
                presume = rex_json(
                    rex_bin,
                    ["block", "call", "-s", sid, "-b", bid, "program_resume_records", "{}"],
                )
            except Exception:
                presume = {}
            try:
                ports_obj = rex_json(rex_bin, ["block", "call", "-s", sid, "-b", bid, "ports", "{}"])
            except Exception:
                ports_obj = {}
            try:
                size_obj = rex_json(rex_bin, ["block", "call", "-s", sid, "-b", bid, "size", "{}"])
            except Exception:
                size_obj = {}

            if tail_count > 0:
                cap = rex_text(rex_bin, ["capture", "-s", sid, "-b", bid, "--trim"])
                non_empty = [ln.rstrip() for ln in cap.splitlines() if ln.strip()]
                tail = non_empty[-tail_count:] if non_empty else []
            else:
                tail = []

            title = str(title_obj.get("title") or "") if isinstance(title_obj, dict) else ""
            cwd = parse_pwd_uri(pwd_obj, proc)
            resume = build_resume_info(proc, title, cwd, tail, codex_index)

            blocks_by_id[bid] = {
                "block_id": bid,
                "label": b.get("label", ""),
                "creator_name": b.get("creator_name", "com.superlogical.terminal"),
                "flavor": b.get("flavor", "com.superlogical.terminal.shell"),
                "placement": b.get("placement", "placed"),
                "window_id": b.get("window_id"),
                "cwd": cwd,
                "title": title,
                "size": {
                    "columns": size_obj.get("columns"),
                    "rows": size_obj.get("rows"),
                }
                if isinstance(size_obj, dict)
                else {},
                "ports": [
                    {
                        "port": p.get("port"),
                        "address": p.get("address"),
                        "protocol": p.get("protocol"),
                    }
                    for p in (ports_obj.get("ports") or [])
                    if isinstance(p, dict)
                ],
                "foreground": (proc.get("foreground") or {}).get("name")
                if isinstance(proc, dict)
                else None,
                "program_status": pstat.get("records") or [] if isinstance(pstat, dict) else [],
                "program_resume_records": presume.get("records") or []
                if isinstance(presume, dict)
                else [],
                "resume": resume,
                "tail": tail,
            }

        windows_out: list[dict[str, Any]] = []
        for w in si.get("windows") or []:
            wid = w["window_id"]
            layers_out: list[dict[str, Any]] = []
            for layer in w.get("layers") or []:
                ordered_bids = extract_block_ids_in_layout_order(layer.get("layout"))
                layers_out.append(
                    {
                        "layer_id": layer.get("layer_id"),
                        "kind": layer.get("kind", "tiled"),
                        "bounds": layer.get("bounds"),
                        "layout": layer.get("layout"),
                        "block_ids": ordered_bids,
                    }
                )
            windows_out.append(
                {
                    "window_id": wid,
                    "label": w.get("label", ""),
                    "focused_block_id": w.get("focused_block_id"),
                    "layers": layers_out,
                }
            )

        detached = [
            b for b in blocks_by_id.values() if b.get("placement") != "placed" or not b.get("window_id")
        ]

        sessions_out.append(
            {
                "session_id": sid,
                "label": slabel,
                "active_window_id": si.get("active_window_id"),
                "windows": windows_out,
                "blocks": blocks_by_id,
                "detached_block_ids": [b["block_id"] for b in detached],
            }
        )

    snapshot: dict[str, Any] = {
        "schema_version": 2,
        "captured_at": now.isoformat(),
        "captured_at_utc": now.astimezone(timezone.utc).isoformat(),
        "server": {
            "rex_version": whoami.get("rex_version"),
            "api_revision": whoami.get("api_revision"),
            "instance_id": whoami.get("instance_id"),
            "host_id": whoami.get("host_id"),
            "pid": whoami.get("pid"),
            "started_at": whoami.get("started_at"),
            "endpoint": whoami.get("endpoint"),
        },
        "summary": {
            "session_count": len(sessions_out),
            "window_count": sum(len(s["windows"]) for s in sessions_out),
            "block_count": sum(len(s["blocks"]) for s in sessions_out),
            "active_program_count": 0,
        },
        "sessions": sessions_out,
    }
    snapshot["summary"]["active_program_count"] = count_active_programs(snapshot)
    return snapshot


def compute_structural_signature(snapshot: dict[str, Any]) -> str:
    normalized: list[Any] = []
    for s in snapshot.get("sessions", []):
        s_entry = {"label": s.get("label"), "windows": []}
        blocks = s.get("blocks", {})
        for w in s.get("windows", []):
            w_entry = {"label": w.get("label"), "layers": []}
            for layer in w.get("layers", []):
                panes = []
                for bid in layer.get("block_ids", []):
                    b = blocks.get(bid, {})
                    r = b.get("resume", {})
                    panes.append(
                        {
                            "label": b.get("label"),
                            "cwd": b.get("cwd"),
                            "resume_kind": r.get("kind"),
                            "resume_cmd": r.get("command"),
                        }
                    )
                w_entry["layers"].append(
                    {
                        "kind": layer.get("kind"),
                        "bounds": [round(x, 3) for x in (layer.get("bounds") or [])],
                        "panes": panes,
                    }
                )
            s_entry["windows"].append(w_entry)
        normalized.append(s_entry)
    blob = json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def render_markdown(snapshot: dict[str, Any]) -> str:
    summary = snapshot["summary"]
    server = snapshot["server"]
    inst_short = str(server.get("instance_id") or "")[:8]
    lines = [
        "# Rex-AED Snapshot",
        "",
        f"- **Captured at**: `{snapshot['captured_at']}`",
        f"- **Server**: Rex `{server.get('rex_version')}` (instance `{inst_short}`, PID `{server.get('pid')}`, started `{server.get('started_at')}`)",
        f"- **Totals**: `{summary['session_count']}` sessions · `{summary['window_count']}` tabs · `{summary['block_count']}` panes · **`{summary['active_program_count']}` active programs**",
        "",
    ]

    for s in snapshot["sessions"]:
        lines.append(f"## Session: `{s['label']}` (`{s['session_id']}`)")
        lines.append("")
        blocks = s["blocks"]
        active_wid = s.get("active_window_id")
        for idx, w in enumerate(s["windows"], 1):
            active_tag = " *(Active)*" if w["window_id"] == active_wid else ""
            lines.append(f"### Tab #{idx}: `{w['label']}` (`{w['window_id']}`){active_tag}")
            lines.append("")
            lines.append("| Layer | Pane | CWD | Process | Resume Command | Ports |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for layer in w["layers"]:
                lkind = layer.get("kind", "tiled")
                for bid in layer.get("block_ids", []):
                    b = blocks.get(bid, {})
                    r = b.get("resume", {})
                    focused = " ★" if bid == w.get("focused_block_id") else ""
                    pane_name = f"`{b.get('label') or 'shell'}`{focused}"
                    cwd_short = (b.get("cwd") or "").replace(str(Path.home()), "~")
                    fg = b.get("foreground") or "zsh"
                    rcmd = f"`{r['command']}`" if r.get("command") else "*(idle shell)*"
                    ports = ", ".join(str(p["port"]) for p in (b.get("ports") or []) if p.get("port"))
                    lines.append(
                        f"| {lkind} | {pane_name} | `{cwd_short}` | `{fg}` | {rcmd} | {ports or '-'} |"
                    )
            lines.append("")

    return "\n".join(lines) + "\n"


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def atomic_write_text(path: Path, content: str) -> None:
    ensure_private_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def prune_files(directory: Path, pattern: str, keep: int) -> None:
    if keep <= 0 or not directory.is_dir():
        return
    files = sorted(directory.glob(pattern))
    excess = len(files) - keep
    for old in files[: max(0, excess)]:
        try:
            old.unlink()
        except OSError:
            pass


def prune_history(history_dir: Path, keep: int) -> None:
    prune_files(history_dir, "rex-snapshot-*.json", keep)


def prune_pre_restart(pre_restart_dir: Path, keep: int) -> None:
    prune_files(pre_restart_dir, "rex-pre-restart-*.json", keep)


def archive_pre_restart(
    prev_path: Path,
    prev_snap: dict[str, Any],
    pre_restart_dir: Path,
    keep_pre_restart: int = 30,
) -> Path | None:
    """
    Archive the previous latest.json into pre-restart/ once per old server instance_id.
    Retains the latest `keep_pre_restart` archives (0 disables pruning).
    """
    prev_inst = str((prev_snap.get("server") or {}).get("instance_id") or "unknown")
    short_inst = prev_inst[:8]
    ensure_private_dir(pre_restart_dir)

    # Deduplicate per old server instance_id
    existing = list(pre_restart_dir.glob(f"rex-pre-restart-*-{short_inst}.json"))
    if existing:
        prune_pre_restart(pre_restart_dir, keep_pre_restart)
        return existing[0]

    captured_raw = str(prev_snap.get("captured_at") or "")
    ts = re.sub(r"[^0-9]", "", captured_raw)[:14] or datetime.now().strftime("%Y%m%d%H%M%S")
    ts_fmt = f"{ts[:8]}-{ts[8:14]}" if len(ts) == 14 else ts
    dest = pre_restart_dir / f"rex-pre-restart-{ts_fmt}-{short_inst}.json"
    atomic_write_text(dest, prev_path.read_text(encoding="utf-8"))
    prune_pre_restart(pre_restart_dir, keep_pre_restart)
    return dest


def evaluate_protection(
    prev_snap: dict[str, Any] | None,
    new_snap: dict[str, Any],
    force: bool,
) -> tuple[bool, bool, str]:
    """
    Evaluate the 3-layer protection rules.
    Returns (allow_update_latest, should_archive_pre_restart, reason).
    """
    if not prev_snap:
        return True, False, ""

    prev_active = int(
        (prev_snap.get("summary") or {}).get("active_program_count")
        if (prev_snap.get("summary") or {}).get("active_program_count") is not None
        else count_active_programs(prev_snap)
    )
    new_active = int((new_snap.get("summary") or {}).get("active_program_count") or 0)
    prev_inst = str((prev_snap.get("server") or {}).get("instance_id") or "")
    new_inst = str((new_snap.get("server") or {}).get("instance_id") or "")
    server_restarted = bool(prev_inst and new_inst and prev_inst != new_inst)

    if force:
        return True, server_restarted, "forced"

    # Layer 1: Zero-active guard
    if prev_active > 0 and new_active == 0:
        return (
            False,
            server_restarted,
            f"zero-active guard (live=0 active programs, protected latest={prev_active})",
        )

    # Layer 2: Post-restart regression guard
    if server_restarted and new_active < prev_active:
        return (
            False,
            True,
            f"post-restart guard (server instance changed {prev_inst[:8]}->{new_inst[:8]}, "
            f"live={new_active} < previous={prev_active} active programs)",
        )

    return True, server_restarted, ""


def print_schedule_tip_if_missing() -> None:
    """On macOS, remind humans/agents when the launchd periodic timer is missing."""
    if sys.platform != "darwin":
        return
    plist = Path.home() / "Library" / "LaunchAgents" / "com.local.rex-snapshot.plist"
    if not plist.is_file():
        sched = Path(__file__).resolve().parent / "rex-aed-schedule.sh"
        print(
            f"[rex-aed] tip: periodic launchd timer is not installed; "
            f"run `{sched} install --interval 300`"
        )


def main() -> int:
    os.umask(0o077)
    try:
        default_tail_lines = max(0, int(os.environ.get("REX_AED_TAIL_LINES", "0")))
    except ValueError:
        default_tail_lines = 0

    parser = argparse.ArgumentParser(description="rex-aed: take a protected recovery snapshot of Rex.")
    parser.add_argument(
        "--out-dir",
        default=os.path.expanduser("~/.local/state/rex/snapshots"),
        help="Directory to store snapshots (default: ~/.local/state/rex/snapshots)",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=96,
        help="Maximum number of timestamped history JSON files to keep (default: 96)",
    )
    parser.add_argument(
        "--keep-pre-restart",
        type=int,
        default=30,
        help="Maximum number of pre-restart archives to keep; 0 disables pruning (default: 30)",
    )
    parser.add_argument(
        "--tail-lines",
        type=int,
        default=default_tail_lines,
        help=(
            "Number of non-empty terminal tail lines to capture per pane "
            "(default: 0 for privacy; override via --tail-lines N or REX_AED_TAIL_LINES=N)"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass zero-active & post-restart guards and accept current live state as new latest.json baseline",
    )
    parser.add_argument(
        "--force-history",
        action="store_true",
        help="Always write a timestamped history file even if structure/commands did not change",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress normal status output",
    )
    args = parser.parse_args()

    out_dir = Path(args.out_dir).expanduser()
    if out_dir.parent.name == "rex":
        ensure_private_dir(out_dir.parent)
    ensure_private_dir(out_dir)
    history_dir = out_dir / "history"
    pre_restart_dir = out_dir / "pre-restart"
    latest_json_path = out_dir / "latest.json"
    latest_md_path = out_dir / "latest.md"
    latest_live_path = out_dir / "latest-live.json"
    sig_file = out_dir / ".last_signature"

    try:
        rex_bin = find_rex_bin()
        snapshot = collect_snapshot(rex_bin, tail_count=max(0, args.tail_lines))
    except Exception as exc:
        print(f"[rex-aed] skipped: {exc}", file=sys.stderr)
        return 0  # Avoid launchd error storms when Rex server is stopped

    prev_snap: dict[str, Any] | None = None
    if latest_json_path.is_file():
        try:
            prev_snap = json.loads(latest_json_path.read_text(encoding="utf-8"))
        except Exception:
            prev_snap = None

    allow_update, should_archive, guard_reason = evaluate_protection(prev_snap, snapshot, args.force)

    archived_path: Path | None = None
    if should_archive and prev_snap is not None and latest_json_path.is_file():
        archived_path = archive_pre_restart(
            latest_json_path, prev_snap, pre_restart_dir, keep_pre_restart=args.keep_pre_restart
        )

    json_text = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"

    if not allow_update:
        atomic_write_text(latest_live_path, json_text)
        if not args.quiet:
            arch_note = f" | archived pre-restart -> {archived_path.name}" if archived_path else ""
            print(
                f"[rex-aed] {snapshot['captured_at']} | PROTECTED latest.json ({guard_reason}){arch_note} | "
                f"saved live view to latest-live.json (use --force to accept as new baseline)"
            )
            print_schedule_tip_if_missing()
        return 0

    sig = compute_structural_signature(snapshot)
    prev_sig = sig_file.read_text(encoding="utf-8").strip() if sig_file.is_file() else ""
    md_text = render_markdown(snapshot)

    atomic_write_text(latest_json_path, json_text)
    atomic_write_text(latest_md_path, md_text)
    if latest_live_path.is_file():
        try:
            latest_live_path.unlink()
        except OSError:
            pass

    wrote_history = False
    should_save_history = args.force_history or args.force or (sig != prev_sig)
    if not should_save_history and history_dir.is_dir():
        existing = sorted(history_dir.glob("rex-snapshot-*.json"))
        if not existing:
            should_save_history = True
        else:
            age_sec = datetime.now().timestamp() - existing[-1].stat().st_mtime
            if age_sec >= 3600:
                should_save_history = True

    if should_save_history:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        hist_path = history_dir / f"rex-snapshot-{ts}.json"
        atomic_write_text(hist_path, json_text)
        atomic_write_text(sig_file, sig + "\n")
        prune_history(history_dir, args.keep)
        wrote_history = True

    if not args.quiet:
        s = snapshot["summary"]
        tag = "saved history + latest" if wrote_history else "updated latest (unchanged)"
        if args.force:
            tag += " [forced]"
        arch_note = f" | archived pre-restart -> {archived_path.name}" if archived_path else ""
        print(
            f"[rex-aed] {snapshot['captured_at']} | "
            f"{s['session_count']} sessions, {s['window_count']} tabs, {s['block_count']} panes, "
            f"{s['active_program_count']} active | {tag}{arch_note}"
        )
        print_schedule_tip_if_missing()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
