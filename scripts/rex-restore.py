#!/usr/bin/env python3
"""
rex-restore.py (Rex-AED) — Restore Rex sessions, tabs, split/floating layouts, cwds,
and running programs from a snapshot created by rex-snapshot.py.

Supports two recovery scenarios:
  1. Full rebuild (default): Recreate missing sessions, tabs, splits, floating layers,
     labels, cwds, focus state, and optionally resume programs (--resume-mode safe|all).
  2. In-place resume (--into-existing): When Rex Server restarted and kept your tabs/panes
     as idle zsh shells, match existing sessions/tabs/panes and resume programs ONLY in
     panes that are currently idle.

Also supports `--list` to inspect all available snapshots (`latest.json`, `pre-restart/`, `history/`).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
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


@dataclass
class RestoreStats:
    resumed: int = 0
    skipped_safe: int = 0
    skipped_busy: int = 0
    skipped_unmatched: int = 0
    failed: list[str] = field(default_factory=list)


def find_rex_bin() -> str:
    for candidate in DEFAULT_REX_CANDIDATES:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError("Could not locate `rex` binary. Set REX_BIN or add rex to PATH.")


def run_cmd(cmd: list[str], input_text: str | None = None, timeout: float = 15.0) -> str:
    proc = subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout


def rex_json(rex_bin: str, args: list[str], stdin_obj: Any = None) -> Any:
    stdin_text = json.dumps(stdin_obj, ensure_ascii=False) if stdin_obj is not None else None
    out = run_cmd([rex_bin, *args], input_text=stdin_text)
    return json.loads(out) if out.strip() else {}


def rex_api_call(
    rex_bin: str, method: str, payload: dict[str, Any], session_id: str | None = None
) -> Any:
    cmd = [rex_bin, "api", "call"]
    if session_id:
        cmd.extend(["-s", session_id])
    cmd.extend([method, "-"])
    out = run_cmd(cmd, input_text=json.dumps(payload, ensure_ascii=False))
    return json.loads(out) if out.strip() else {}


def summarize_snapshot_file(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return f"{path} | [unreadable: {exc}]"
    s = data.get("summary") or {}
    srv = data.get("server") or {}
    inst = str(srv.get("instance_id") or "")[:8] or "-"
    active = s.get("active_program_count")
    if active is None:
        active = sum(
            1
            for sess in (data.get("sessions") or [])
            for blk in (sess.get("blocks") or {}).values()
            if (blk.get("resume") or {}).get("kind") not in (None, "", "shell")
        )
    return (
        f"{path.name:<44} | {str(data.get('captured_at', ''))[:19]:<19} | "
        f"inst={inst} | {s.get('session_count', '?')}S/{s.get('window_count', '?')}T/"
        f"{s.get('block_count', '?')}P | active={active}"
    )


def list_snapshots(base_dir: Path, limit: int = 15) -> int:
    print(f"Snapshot root: {base_dir}\n")
    found_any = False

    for special, desc in [
        (base_dir / "latest.json", "Protected latest (default restore source)"),
        (base_dir / "latest-live.json", "Unprotected live view (guard active)"),
    ]:
        if special.is_file():
            found_any = True
            print(f"[{desc}]")
            print("  " + summarize_snapshot_file(special))
            print()

    pre_dir = base_dir / "pre-restart"
    if pre_dir.is_dir():
        pre_files = sorted(pre_dir.glob("*.json"), reverse=True)
        if pre_files:
            found_any = True
            print(f"[Pre-restart permanent archives: {pre_dir}]")
            for p in pre_files:
                print("  " + summarize_snapshot_file(p))
            print()

    hist_dir = base_dir / "history"
    if hist_dir.is_dir():
        hist_files = sorted(hist_dir.glob("*.json"), reverse=True)[:limit]
        if hist_files:
            found_any = True
            print(f"[Recent history (latest {len(hist_files)}): {hist_dir}]")
            for p in hist_files:
                print("  " + summarize_snapshot_file(p))
            print()

    if not found_any:
        print("No snapshots found yet. Run rex-snapshot.py first.")
    if sys.platform == "darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / "com.local.rex-snapshot.plist"
        if not plist.is_file():
            sched = Path(__file__).resolve().parent / "rex-aed-schedule.sh"
            print(
                f"[Tip] Periodic macOS launchd timer is not installed. "
                f"Run `{sched} install --interval 300`"
            )
    return 0


def convert_layout_node(
    node: dict[str, Any],
    blocks_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    if "block_id" in node:
        old_bid = str(node["block_id"])
        blk = blocks_by_id.get(old_bid, {})
        cwd = blk.get("cwd") or os.path.expanduser("~")
        if not os.path.isdir(cwd):
            cwd = os.path.expanduser("~")
        block_spec: dict[str, Any] = {
            "flavor": blk.get("flavor") or "com.superlogical.terminal.shell",
            "options": {"cwd": cwd},
        }
        label = blk.get("label") or ""
        if label:
            block_spec["label"] = label
        return {"block": block_spec}, [old_bid]

    split = node.get("split")
    if isinstance(split, dict):
        before_layout, before_ids = convert_layout_node(split["before"], blocks_by_id)
        after_layout, after_ids = convert_layout_node(split["after"], blocks_by_id)
        split_spec: dict[str, Any] = {
            "direction": split["direction"],
            "before": before_layout,
            "after": after_layout,
        }
        if isinstance(split.get("ratio"), (int, float)):
            split_spec["ratio"] = float(split["ratio"])
        return {"split": split_spec}, before_ids + after_ids

    raise ValueError(f"Unexpected layout node shape: {node}")


def should_resume_block(resume: dict[str, Any], mode: str) -> bool:
    if mode == "none":
        return False
    cmd = resume.get("command")
    if not cmd:
        return False
    if mode == "all":
        return True
    if mode == "safe":
        return bool(resume.get("safe_auto_resume"))
    return False


def send_resume_to_block(
    rex_bin: str,
    session_id: str,
    block_id: str,
    block_meta: dict[str, Any],
    resume_mode: str,
    dry_run: bool,
    stats: RestoreStats | None = None,
) -> None:
    resume = block_meta.get("resume") or {}
    cmd = resume.get("command")
    kind = str(resume.get("kind") or "")
    label = block_meta.get("label") or "shell"

    if not should_resume_block(resume, resume_mode):
        if resume_mode == "safe" and cmd:
            prefix = "[DRY-RUN] " if dry_run else ""
            print(
                f"    {prefix}[skip (safe)] pane `{label}` ({block_id}, {kind or 'command'}): "
                f"`{cmd}` (use --resume-mode all to resume)"
            )
            if stats is not None:
                stats.skipped_safe += 1
        return
    cmd = str(cmd)

    if dry_run:
        extra = (
            " (+ persistence.load & Snacks.explorer.reveal)"
            if (kind == "lazyvim" and resume.get("details", {}).get("has_persistence_session"))
            else ""
        )
        print(f"    [DRY-RUN] resume pane `{label}` ({block_id}): `{cmd}`{extra}")
        if stats is not None:
            stats.resumed += 1
        return

    print(f"    -> resuming pane `{label}` ({block_id}): `{cmd}`")
    try:
        run_cmd([rex_bin, "send", "-s", session_id, "-b", block_id, cmd])
        run_cmd([rex_bin, "send-key", "-s", session_id, "-b", block_id, "enter"])
    except Exception as exc:
        msg = f"pane `{label}` ({block_id}) failed to run `{cmd}`: {exc}"
        print(f"    [error] {msg}", file=sys.stderr)
        if stats is not None:
            stats.failed.append(msg)
        return

    if stats is not None:
        stats.resumed += 1

    if kind == "lazyvim" and resume.get("details", {}).get("has_persistence_session"):
        try:
            time.sleep(2.0)
            run_cmd([rex_bin, "send-key", "-s", session_id, "-b", block_id, "escape"])
            time.sleep(0.2)
            run_cmd(
                [
                    rex_bin,
                    "send",
                    "-s",
                    session_id,
                    "-b",
                    block_id,
                    ':lua require("persistence").load()',
                ]
            )
            run_cmd([rex_bin, "send-key", "-s", session_id, "-b", block_id, "enter"])
            time.sleep(1.0)
            run_cmd(
                [rex_bin, "send", "-s", session_id, "-b", block_id, ":lua Snacks.explorer.reveal()"]
            )
            run_cmd([rex_bin, "send-key", "-s", session_id, "-b", block_id, "enter"])
            time.sleep(0.7)
            run_cmd([rex_bin, "send-key", "-s", session_id, "-b", block_id, "ctrl+w", "l"])
            time.sleep(0.3)
            cleanup_lua = (
                ":lua for _,b in ipairs(vim.api.nvim_list_bufs()) do "
                "if vim.api.nvim_buf_is_valid(b) and vim.fn.isdirectory(vim.api.nvim_buf_get_name(b))==1 "
                "then vim.api.nvim_buf_delete(b,{force=true}) end end"
            )
            run_cmd([rex_bin, "send", "-s", session_id, "-b", block_id, cleanup_lua])
            run_cmd([rex_bin, "send-key", "-s", session_id, "-b", block_id, "enter"])
        except Exception as exc:
            msg = f"pane `{label}` ({block_id}) lazyvim session restore hook failed: {exc}"
            print(f"    [error] {msg}", file=sys.stderr)
            if stats is not None:
                stats.failed.append(msg)


def get_live_block_cwd(
    rex_bin: str,
    session_id: str,
    block_id: str,
    cache: dict[str, str],
) -> str:
    if block_id in cache:
        return cache[block_id]
    cwd = ""
    try:
        pwd_obj = rex_json(rex_bin, ["block", "call", "-s", session_id, "-b", block_id, "pwd", "{}"])
        raw = pwd_obj.get("pwd") or pwd_obj.get("path") or "" if isinstance(pwd_obj, dict) else ""
        if isinstance(raw, str) and raw:
            if raw.startswith("file://"):
                cwd = urllib.parse.unquote(urllib.parse.urlparse(raw).path)
            else:
                cwd = raw
    except Exception:
        cwd = ""
    if cwd:
        cwd = os.path.normpath(cwd)
    cache[block_id] = cwd
    return cwd


def is_pane_idle_shell(rex_bin: str, session_id: str, block_id: str) -> bool:
    try:
        proc = rex_json(rex_bin, ["block", "call", "-s", session_id, "-b", block_id, "process", "{}"])
    except Exception:
        return False
    fg = proc.get("foreground") if isinstance(proc, dict) else None
    fg_name = str(fg.get("name") or "") if isinstance(fg, dict) else ""
    return (not fg_name) or (fg_name in SHELL_NAMES)


def restore_into_existing_session(
    rex_bin: str,
    snap_session: dict[str, Any],
    live_session_id: str,
    tab_filters: set[str],
    resume_mode: str,
    dry_run: bool,
    stats: RestoreStats | None = None,
) -> None:
    try:
        live_inspect = rex_json(rex_bin, ["session", "inspect", live_session_id, "--json"])
    except Exception as exc:
        msg = f"session `{snap_session.get('label')}` ({live_session_id}) inspect failed: {exc}"
        print(f"  [error] {msg}", file=sys.stderr)
        if stats is not None:
            stats.failed.append(msg)
        return

    live_windows = live_inspect.get("windows") or []
    snap_blocks = snap_session.get("blocks") or {}
    used_live_wids: set[str] = set()
    live_cwd_cache: dict[str, str] = {}

    for w_idx, sw in enumerate(snap_session.get("windows") or []):
        wlabel = sw.get("label") or ""
        if tab_filters and wlabel not in tab_filters:
            continue

        lw = next(
            (
                x
                for x in live_windows
                if x.get("window_id") == sw.get("window_id")
                and x.get("window_id") not in used_live_wids
            ),
            None,
        )
        tab_match_mode = "id"
        if not lw and wlabel:
            lw = next(
                (
                    x
                    for x in live_windows
                    if x.get("label") == wlabel and x.get("window_id") not in used_live_wids
                ),
                None,
            )
            tab_match_mode = "label"
        if (
            not lw
            and w_idx < len(live_windows)
            and live_windows[w_idx].get("window_id") not in used_live_wids
        ):
            lw = live_windows[w_idx]
            tab_match_mode = "position"
        if not lw:
            print(f"  [skip] tab `{wlabel}` not found in live session `{snap_session.get('label')}`")
            if stats is not None:
                stats.skipped_unmatched += 1
            continue

        if lw.get("window_id"):
            used_live_wids.add(str(lw["window_id"]))
        warn_tag = " [warn: matched by tab position]" if tab_match_mode == "position" else ""
        print(f"  Tab `{wlabel}` -> live `{lw.get('label')}` ({lw.get('window_id')}){warn_tag}")

        # Keep live blocks annotated with their layer kind & within-layer index
        live_entries: list[tuple[str, int, dict[str, Any]]] = []
        for layer in lw.get("layers") or []:
            lkind = str(layer.get("kind") or "tiled")
            for idx_in_layer, b in enumerate(layer.get("blocks") or []):
                live_entries.append((lkind, idx_in_layer, b))

        snap_entries: list[tuple[str, int, str]] = []
        for layer in sw.get("layers") or []:
            lkind = str(layer.get("kind") or "tiled")
            for idx_in_layer, bid in enumerate(layer.get("block_ids") or []):
                snap_entries.append((lkind, idx_in_layer, str(bid)))

        used_live_ids: set[str] = set()

        for snap_lkind, idx_in_layer, old_bid in snap_entries:
            bmeta = snap_blocks.get(old_bid, {})
            resume = bmeta.get("resume") or {}
            cmd = resume.get("command")
            if not should_resume_block(resume, resume_mode):
                if resume_mode == "safe" and cmd:
                    prefix = "[DRY-RUN] " if dry_run else ""
                    kind = str(resume.get("kind") or "command")
                    print(
                        f"    {prefix}[skip (safe)] pane `{bmeta.get('label') or 'shell'}` ({kind}): "
                        f"`{cmd}` (use --resume-mode all to resume)"
                    )
                    if stats is not None:
                        stats.skipped_safe += 1
                continue

            # 1. Exact block_id match (highest precision)
            lb = next(
                (
                    b
                    for _, _, b in live_entries
                    if b.get("block_id") == old_bid and b.get("block_id") not in used_live_ids
                ),
                None,
            )
            match_reason = "id"

            # 2. Non-generic custom pane label (prefer same layer kind first)
            pane_label = bmeta.get("label") or ""
            if not lb and pane_label and pane_label != "shell":
                lb = next(
                    (
                        b
                        for lk, _, b in live_entries
                        if lk == snap_lkind
                        and b.get("label") == pane_label
                        and b.get("block_id") not in used_live_ids
                    ),
                    None,
                ) or next(
                    (
                        b
                        for _, _, b in live_entries
                        if b.get("label") == pane_label
                        and b.get("block_id") not in used_live_ids
                    ),
                    None,
                )
                match_reason = "label"

            # 3. Same layer kind + matching live cwd (avoids blind index mismatch when all labels are `shell`)
            snap_cwd = os.path.normpath(bmeta["cwd"]) if bmeta.get("cwd") else ""
            if not lb and snap_cwd:
                same_layer_unused = [
                    b
                    for lk, _, b in live_entries
                    if lk == snap_lkind and b.get("block_id") not in used_live_ids
                ]
                for cand in same_layer_unused:
                    cid = str(cand["block_id"])
                    if get_live_block_cwd(rex_bin, live_session_id, cid, live_cwd_cache) == snap_cwd:
                        lb = cand
                        match_reason = "cwd"
                        break

            # 4. Positional fallback within the same layer kind
            if not lb:
                same_layer_at_idx = [
                    b
                    for lk, li, b in live_entries
                    if lk == snap_lkind
                    and li == idx_in_layer
                    and b.get("block_id") not in used_live_ids
                ]
                if same_layer_at_idx:
                    lb = same_layer_at_idx[0]
                    match_reason = "position"

            if not lb:
                print(
                    f"    [skip] pane `{pane_label or 'shell'}` ({snap_lkind}) not matched in live tab"
                )
                if stats is not None:
                    stats.skipped_unmatched += 1
                continue

            live_bid = str(lb["block_id"])
            used_live_ids.add(live_bid)

            if match_reason == "position":
                print(
                    f"    [warn] pane `{pane_label or 'shell'}` ({live_bid}) matched by position fallback "
                    f"(block_id/label/cwd did not match)"
                )

            if not is_pane_idle_shell(rex_bin, live_session_id, live_bid):
                print(
                    f"    [busy] pane `{pane_label or 'shell'}` ({live_bid}) already running a program; skipping"
                )
                if stats is not None:
                    stats.skipped_busy += 1
                continue

            send_resume_to_block(
                rex_bin, live_session_id, live_bid, bmeta, resume_mode, dry_run, stats=stats
            )


def rebuild_session(
    rex_bin: str,
    snap_session: dict[str, Any],
    tab_filters: set[str],
    resume_mode: str,
    dry_run: bool,
    stats: RestoreStats | None = None,
) -> None:
    slabel = snap_session.get("label") or ""
    snap_blocks = snap_session.get("blocks") or {}
    snap_windows = [
        w
        for w in (snap_session.get("windows") or [])
        if (not tab_filters or (w.get("label") or "") in tab_filters)
    ]
    if not snap_windows:
        return

    # Bundle each included window's metadata + layout + floating layers together so indices never drift
    window_plans: list[dict[str, Any]] = []

    for w in snap_windows:
        layers = w.get("layers") or []
        tiled = next((l for l in layers if l.get("kind") == "tiled" and l.get("layout")), None)
        primary_layer = tiled or next((l for l in layers if l.get("layout")), None)
        if not primary_layer:
            print(f"  [skip] tab `{w.get('label')}` in session `{slabel}` has no valid layout")
            if stats is not None:
                stats.skipped_unmatched += 1
            continue

        try:
            primary_layout, primary_old_bids = convert_layout_node(
                primary_layer["layout"], snap_blocks
            )
        except Exception as exc:
            msg = f"tab `{w.get('label')}` in session `{slabel}` invalid layout: {exc}"
            print(f"  [error] {msg}", file=sys.stderr)
            if stats is not None:
                stats.failed.append(msg)
            continue

        win_spec: dict[str, Any] = {"layout": primary_layout}
        wlabel = w.get("label") or ""
        if wlabel and not wlabel.startswith("Window "):
            win_spec["window_label"] = wlabel

        floats: list[tuple[list[float], dict[str, Any], list[str]]] = []
        for l in layers:
            # Never duplicate primary_layer if a pure-floating tab fell back to it
            if l is primary_layer:
                continue
            if l.get("kind") == "floating" and l.get("layout") and l.get("bounds"):
                try:
                    fl_layout, fl_bids = convert_layout_node(l["layout"], snap_blocks)
                    floats.append((l["bounds"], fl_layout, fl_bids))
                except Exception as exc:
                    msg = f"floating layer in tab `{wlabel}` invalid layout: {exc}"
                    print(f"  [error] {msg}", file=sys.stderr)
                    if stats is not None:
                        stats.failed.append(msg)

        window_plans.append(
            {
                "sw": w,
                "win_spec": win_spec,
                "primary_old_bids": primary_old_bids,
                "floats": floats,
            }
        )

    if not window_plans:
        return

    initial_windows = [p["win_spec"] for p in window_plans]
    print(f"Session `{slabel}`: {len(window_plans)} tab(s)")
    if dry_run:
        for plan in window_plans:
            w = plan["sw"]
            old_bids = plan["primary_old_bids"]
            floats = plan["floats"]
            print(
                f"  [DRY-RUN] create tab `{w.get('label')}` | tiled panes: {len(old_bids)}, floating layers: {len(floats)}"
            )
            for old_bid in old_bids:
                bmeta = snap_blocks.get(old_bid, {})
                print(f"    pane `{bmeta.get('label')}` cwd=`{bmeta.get('cwd')}`")
                send_resume_to_block(
                    rex_bin, "<new-session>", "<new-block>", bmeta, resume_mode, True, stats=stats
                )
            for bounds, _, fl_bids in floats:
                print(f"    floating layer bounds={bounds} panes={len(fl_bids)}")
                for old_bid in fl_bids:
                    bmeta = snap_blocks.get(old_bid, {})
                    print(f"      pane `{bmeta.get('label')}` cwd=`{bmeta.get('cwd')}`")
                    send_resume_to_block(
                        rex_bin,
                        "<new-session>",
                        "<new-block>",
                        bmeta,
                        resume_mode,
                        True,
                        stats=stats,
                    )
        return

    create_payload: dict[str, Any] = {"initial_windows": initial_windows}
    if slabel:
        create_payload["label"] = slabel

    try:
        created = rex_api_call(rex_bin, "session.create", create_payload)
    except Exception as exc:
        msg = f"failed to create session `{slabel}`: {exc}"
        print(f"  [error] {msg}", file=sys.stderr)
        if stats is not None:
            stats.failed.append(msg)
        return

    new_sid = created["session_id"]
    created_windows = created.get("initial_windows") or []
    print(f"  Created session `{slabel}` -> {new_sid}")

    old_to_new_wid: dict[str, str] = {}
    old_to_new_bid: dict[str, str] = {}

    for plan, cw in zip(window_plans, created_windows):
        sw = plan["sw"]
        primary_old_bids = plan["primary_old_bids"]
        floats = plan["floats"]
        new_wid = cw["window_id"]
        old_to_new_wid[sw["window_id"]] = new_wid
        new_bids = cw.get("block_ids") or []
        for old_bid, new_bid in zip(primary_old_bids, new_bids):
            old_to_new_bid[old_bid] = new_bid

        for bounds, fl_layout, fl_old_bids in floats:
            try:
                fl_res = rex_api_call(
                    rex_bin,
                    "session.new_layer",
                    {
                        "session_id": new_sid,
                        "window_id": new_wid,
                        "bounds": bounds,
                        "layout": fl_layout,
                        "focus": False,
                    },
                    session_id=new_sid,
                )
            except Exception as exc:
                msg = f"failed to create floating layer in tab `{sw.get('label')}`: {exc}"
                print(f"    [error] {msg}", file=sys.stderr)
                if stats is not None:
                    stats.failed.append(msg)
                continue
            fl_new_bids = fl_res.get("block_ids") or []
            for old_bid, new_bid in zip(fl_old_bids, fl_new_bids):
                old_to_new_bid[old_bid] = new_bid

    for plan in window_plans:
        sw = plan["sw"]
        f_old = sw.get("focused_block_id")
        if f_old and f_old in old_to_new_bid:
            try:
                rex_api_call(
                    rex_bin,
                    "session.focus_block",
                    {"session_id": new_sid, "block_id": old_to_new_bid[f_old]},
                    session_id=new_sid,
                )
            except Exception:
                pass

    active_old = snap_session.get("active_window_id")
    if active_old and active_old in old_to_new_wid:
        try:
            rex_api_call(
                rex_bin,
                "session.focus_window",
                {"session_id": new_sid, "window_id": old_to_new_wid[active_old]},
                session_id=new_sid,
            )
        except Exception:
            pass

    if resume_mode != "none":
        time.sleep(1.5)
        for old_bid, new_bid in old_to_new_bid.items():
            bmeta = snap_blocks.get(old_bid, {})
            send_resume_to_block(
                rex_bin, new_sid, new_bid, bmeta, resume_mode, False, stats=stats
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="rex-aed: restore Rex state from a rex-snapshot.py JSON file."
    )
    parser.add_argument(
        "--snapshot-dir",
        default=os.path.expanduser("~/.local/state/rex/snapshots"),
        help="Base snapshot directory (default: ~/.local/state/rex/snapshots)",
    )
    parser.add_argument(
        "--snapshot",
        default=None,
        help="Path to snapshot JSON file (default: <snapshot-dir>/latest.json)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available snapshots (latest, pre-restart archives, recent history) and exit",
    )
    parser.add_argument(
        "--session",
        action="append",
        default=[],
        help="Only restore session(s) matching this label (repeatable)",
    )
    parser.add_argument(
        "--tab",
        action="append",
        default=[],
        help="Only restore tab(s) matching this label (repeatable)",
    )
    parser.add_argument(
        "--resume-mode",
        choices=["none", "safe", "all"],
        default="none",
        help="none: layout & cwds only; safe: + agy/codex/lazyvim; all: + ssh/dev servers (default: none)",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--into-existing",
        action="store_true",
        help="Resume commands into already-existing matching sessions/tabs (only idle panes)",
    )
    mode_group.add_argument(
        "--force-create",
        action="store_true",
        help="Create sessions even if a session with the same label already exists",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be restored without making changes",
    )
    args = parser.parse_args()

    base_dir = Path(args.snapshot_dir).expanduser()
    if args.list:
        return list_snapshots(base_dir)

    snap_path = Path(args.snapshot).expanduser() if args.snapshot else (base_dir / "latest.json")
    if not snap_path.is_file():
        print(f"Snapshot file not found: {snap_path}", file=sys.stderr)
        return 1

    try:
        snapshot = json.loads(snap_path.read_text(encoding="utf-8"))
        rex_bin = find_rex_bin()
        live_sessions = (rex_json(rex_bin, ["ls", "--json"]) or {}).get("sessions") or []
    except Exception as exc:
        print(f"[error] Failed to initialize restore: {exc}", file=sys.stderr)
        return 1

    session_filters = set(args.session)
    tab_filters = set(args.tab)
    live_by_label = {s.get("label"): s.get("session_id") for s in live_sessions if s.get("label")}
    stats = RestoreStats()

    print(
        f"Loaded snapshot from {snap_path} (captured {snapshot.get('captured_at')}) | "
        f"resume_mode={args.resume_mode} | into_existing={args.into_existing} | dry_run={args.dry_run}"
    )

    for snap_session in snapshot.get("sessions") or []:
        slabel = snap_session.get("label") or ""
        if session_filters and slabel not in session_filters:
            continue

        existing_sid = live_by_label.get(slabel)
        if args.into_existing:
            if not existing_sid:
                print(
                    f"[skip] session `{slabel}` does not exist on live server "
                    f"(omit --into-existing to create it)"
                )
                stats.skipped_unmatched += 1
                continue
            print(f"Session `{slabel}` -> existing {existing_sid}")
            restore_into_existing_session(
                rex_bin,
                snap_session,
                existing_sid,
                tab_filters,
                args.resume_mode,
                args.dry_run,
                stats=stats,
            )
        else:
            if existing_sid and not args.force_create:
                print(
                    f"[skip] session `{slabel}` already exists ({existing_sid}). "
                    f"Use --into-existing to resume into idle panes or --force-create to duplicate."
                )
                continue
            rebuild_session(
                rex_bin,
                snap_session,
                tab_filters,
                args.resume_mode,
                args.dry_run,
                stats=stats,
            )

    summary_tag = "[DRY-RUN Summary]" if args.dry_run else "[Summary]"
    print(
        f"\n{summary_tag} resumed={stats.resumed}, skipped_safe={stats.skipped_safe}, "
        f"skipped_busy={stats.skipped_busy}, unmatched={stats.skipped_unmatched}, "
        f"failed={len(stats.failed)}"
    )
    if stats.failed:
        print("Failures:", file=sys.stderr)
        for err in stats.failed:
            print(f"  - {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
