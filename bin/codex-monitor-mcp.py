#!/usr/bin/env python3
"""
Zero-dependency Python 3 MCP stdio server for the Codex Worker Antigravity Plugin.

Exposes:
- Resource `ui://codex-monitor/app.html` (`text/html;profile=mcp-app`)
- Model + App tool `open_codex_monitor` (with `aux_pane` and `global` entrypoints)
- App-only tools `codex_monitor_list_runs`, `codex_monitor_get_run`, `codex_monitor_get_diff`
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import pathlib
from typing import Any

APP_URI = "ui://codex-monitor/app.html"
APP_MIME = "text/html;profile=mcp-app"
DEFAULT_REGISTRY = os.path.expanduser(
    "~/.gemini/antigravity/plugin_data/codex-worker/runs.json"
)
BRAIN_DIR = os.path.expanduser("~/.gemini/antigravity/brain")
CODEX_CONFIG = os.path.expanduser("~/.codex/config.toml")
UUID_RE = re.compile(
    r"/brain/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/"
)

SHELL_WRAPPER_RE = re.compile(
    r"^(?:/(?:usr/)?bin/(?:zsh|bash|sh)|zsh|bash|sh)\s+-[a-zA-Z]*c\s+(.*)$",
    re.DOTALL,
)
PROJECT_HEADER_RE = re.compile(r'^\[projects\."([^"]+)"\]\s*$')


def log_err(msg: str) -> None:
    sys.stderr.write(f"[codex-monitor-mcp] {msg}\n")
    sys.stderr.flush()


def pid_is_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def to_file_uri(path: str) -> str:
    try:
        return pathlib.Path(os.path.abspath(path)).as_uri()
    except ValueError:
        return ""


def rel_path(path: str, work_dir: str) -> str:
    if not path:
        return ""
    if work_dir:
        try:
            aw = os.path.abspath(work_dir)
            ap = os.path.abspath(path)
            if ap == aw:
                return "."
            if ap.startswith(aw + os.sep):
                return os.path.relpath(ap, aw)
        except OSError:
            pass
    return path


def unwrap_shell_command(cmd: str) -> str:
    s = (cmd or "").strip()
    m = SHELL_WRAPPER_RE.match(s)
    if not m:
        return s
    inner = m.group(1).strip()
    try:
        parts = shlex.split(inner)
        if len(parts) == 1:
            return parts[0]
    except ValueError:
        pass
    if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ("'", '"'):
        return inner[1:-1]
    return inner


def summarize_command(cmd: str, max_len: int = 120) -> tuple[str, int]:
    inner = unwrap_shell_command(cmd).strip()
    if not inner:
        return "(empty command)", 0
    lines = inner.splitlines()
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    first = non_empty[0] if non_empty else lines[0].strip()
    if len(first) > max_len:
        first = first[: max_len - 1] + "…"
    return first, len(lines)


def read_text_capped(path: str, max_bytes: int = 40_000) -> tuple[str, bool]:
    if not path or not os.path.isfile(path):
        return "", False
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            raw = f.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        return text, size > max_bytes
    except OSError:
        return "", False


def infer_conversation_id_from_path(path: str) -> str:
    if not path:
        return ""
    m = UUID_RE.search(path.replace("\\", "/"))
    return m.group(1) if m else ""


def infer_jsonl_status(events_file: str, mtime: float) -> str:
    """Detect running / completed / failed / stopped from JSONL tail + mtime."""
    if not events_file or not os.path.isfile(events_file):
        return "running"
    try:
        size = os.path.getsize(events_file)
        with open(events_file, "rb") as f:
            if size > 4096:
                f.seek(size - 4096)
            tail = f.read().decode("utf-8", errors="replace")
        if '"type":"turn.completed"' in tail or '"type": "turn.completed"' in tail:
            return "completed"
        if '"type":"turn.failed"' in tail or '"type": "turn.failed"' in tail:
            return "failed"
    except OSError:
        pass
    if time.time() - mtime < 180:
        return "running"
    return "stopped"


def scan_brain_scratch_tasks() -> list[dict[str, Any]]:
    """Discover remote/SSH Codex runs streamed to ~/.gemini/antigravity/brain/<conv>/scratch/*-events.jsonl."""
    if not os.path.isdir(BRAIN_DIR):
        return []
    out: list[dict[str, Any]] = []
    try:
        conv_entries = list(os.scandir(BRAIN_DIR))
    except OSError:
        return []

    for conv_ent in conv_entries:
        if not conv_ent.is_dir():
            continue
        scratch_dir = os.path.join(conv_ent.path, "scratch")
        if not os.path.isdir(scratch_dir):
            continue
        try:
            files = list(os.scandir(scratch_dir))
        except OSError:
            continue

        file_names = {f.name: f.path for f in files if f.is_file()}
        for f in files:
            if not f.is_file() or not f.name.endswith("-events.jsonl"):
                continue
            stem = f.name[: -len("-events.jsonl")]
            try:
                st = f.stat()
                mtime = st.st_mtime
                btime = getattr(st, "st_birthtime", st.st_ctime)
            except OSError:
                mtime = time.time()
                btime = mtime

            # Match sibling summary/spec (exact stem or prefix like 006a-*-summary.md)
            summary_path = file_names.get(f"{stem}-summary.md", "")
            task_name = stem
            if not summary_path:
                prefix = f"{stem}-"
                for fn, fp in file_names.items():
                    if fn.startswith(prefix) and fn.endswith("-summary.md"):
                        summary_path = fp
                        task_name = fn[: -len("-summary.md")]
                        break
            spec_path = file_names.get(f"{stem}-spec.md", "") or file_names.get(f"{task_name}-spec.md", "")
            if not spec_path:
                prefix = f"{stem}-"
                for fn, fp in file_names.items():
                    if fn.startswith(prefix) and fn.endswith("-spec.md"):
                        spec_path = fp
                        if task_name == stem:
                            task_name = fn[: -len("-spec.md")]
                        break
            status = infer_jsonl_status(f.path, mtime)
            out.append(
                {
                    "run_id": f"scratch:{conv_ent.name}::{stem}",
                    "task_name": task_name,
                    "work_dir": scratch_dir,
                    "spec_file": spec_path,
                    "summary_file": summary_path,
                    "events_file": f.path,
                    "model": "",
                    "effort": "",
                    "tier": "",
                    "sandbox": "remote",
                    "conversation_id": conv_ent.name,
                    "resume_last": "-rework-" in task_name,
                    "pid": 0,
                    "status": status,
                    "started_at": btime,
                    "ended_at": None if status == "running" else mtime,
                    "exit_code": 0 if status == "completed" else (1 if status == "failed" else None),
                    "source": "brain_scratch",
                }
            )
    return out


def discover_codex_project_dirs() -> list[str]:
    dirs: list[str] = []
    if not os.path.isfile(CODEX_CONFIG):
        return dirs
    try:
        with open(CODEX_CONFIG, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = PROJECT_HEADER_RE.match(line.strip())
                if m:
                    p = m.group(1)
                    if os.path.isdir(p) and p not in dirs:
                        dirs.append(p)
    except OSError:
        pass
    return dirs


def scan_workspace_tasks(work_dir: str) -> list[dict[str, Any]]:
    """Discover task artifacts under `<work_dir>/.codex-tasks` (including legacy runs)."""
    tasks_dir = os.path.join(work_dir, ".codex-tasks")
    if not os.path.isdir(tasks_dir):
        return []

    grouped: dict[str, dict[str, Any]] = {}
    try:
        entries = list(os.scandir(tasks_dir))
    except OSError:
        return []

    for ent in entries:
        if not ent.is_file():
            continue
        name = ent.name
        stem = None
        role = None
        if name.endswith("-events.jsonl"):
            stem = name[: -len("-events.jsonl")]
            role = "events_file"
        elif name.endswith("-summary.md"):
            stem = name[: -len("-summary.md")]
            role = "summary_file"
        elif name.endswith("-spec.md"):
            stem = name[: -len("-spec.md")]
            role = "spec_file"
        elif name.endswith(".md") and "-rework-" in name:
            stem = name[: -len(".md")]
            role = "spec_file"
        else:
            continue

        try:
            st = ent.stat()
            mtime = st.st_mtime
        except OSError:
            mtime = 0.0

        rec = grouped.setdefault(
            stem,
            {
                "run_id": f"fs:{work_dir}::{stem}",
                "task_name": stem,
                "work_dir": os.path.abspath(work_dir),
                "spec_file": "",
                "summary_file": "",
                "events_file": "",
                "model": "",
                "effort": "",
                "tier": "",
                "sandbox": "",
                "resume_last": "-rework-" in stem,
                "pid": 0,
                "status": "completed",
                "started_at": mtime,
                "ended_at": mtime,
                "exit_code": 0,
                "source": "workspace",
            },
        )
        rec[role] = ent.path
        if mtime > float(rec.get("ended_at") or 0):
            rec["ended_at"] = mtime
        if mtime < float(rec.get("started_at") or mtime):
            rec["started_at"] = mtime

    out: list[dict[str, Any]] = []
    for rec in grouped.values():
        if rec["events_file"] or rec["summary_file"] or rec["spec_file"]:
            if not rec["summary_file"] and not rec["events_file"]:
                rec["status"] = "spec_only"
            out.append(rec)
    return out


class MonitorStore:
    def __init__(self, data_dir: str, app_html_path: str) -> None:
        self.data_dir = data_dir
        self.app_html_path = app_html_path
        self.registry_paths: list[str] = [DEFAULT_REGISTRY]
        if data_dir:
            alt = os.path.join(os.path.abspath(data_dir), "runs.json")
            if os.path.abspath(alt) != os.path.abspath(DEFAULT_REGISTRY):
                self.registry_paths.append(alt)

    def read_app_html(self) -> str:
        with open(self.app_html_path, "r", encoding="utf-8") as f:
            return f.read()

    def load_runs(self, filter_work_dir: str = "") -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str]] = set()
        known_dirs: set[str] = set()

        for rp in self.registry_paths:
            if not os.path.isfile(rp):
                continue
            try:
                with open(rp, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, list):
                    continue
                for r in raw:
                    if not isinstance(r, dict):
                        continue
                    item = dict(r)
                    wd = os.path.abspath(item.get("work_dir") or "") if item.get("work_dir") else ""
                    if wd:
                        item["work_dir"] = wd
                        known_dirs.add(wd)
                    # Verify live status against PID (or JSONL tail for remote/ad-hoc runs with pid == 0)
                    if item.get("status") == "running":
                        pid_val = item.get("pid")
                        if isinstance(pid_val, int) and pid_val > 1:
                            if not pid_is_alive(pid_val):
                                summary_exists = bool(
                                    item.get("summary_file") and os.path.isfile(item["summary_file"])
                                )
                                item["status"] = "completed" if summary_exists else "stopped"
                                if not item.get("ended_at"):
                                    ef = item.get("events_file") or item.get("summary_file") or ""
                                    if ef and os.path.exists(ef):
                                        item["ended_at"] = os.path.getmtime(ef)
                                    else:
                                        item["ended_at"] = item.get("started_at")
                        else:
                            ef = item.get("events_file") or ""
                            if ef and os.path.isfile(ef):
                                mtime = os.path.getmtime(ef)
                                item["status"] = infer_jsonl_status(ef, mtime)
                                if item["status"] != "running" and not item.get("ended_at"):
                                    item["ended_at"] = mtime
                    item["source"] = "registry"
                    runs.append(item)
                    seen_keys.add(
                        (
                            wd,
                            item.get("events_file") or "",
                            item.get("summary_file") or "",
                        )
                    )
            except (OSError, json.JSONDecodeError):
                continue

        # Also scan requested work_dir + known workspaces + ~/.codex/config.toml projects
        scan_dirs: list[str] = []
        if filter_work_dir and os.path.isdir(filter_work_dir):
            scan_dirs.append(os.path.abspath(filter_work_dir))
        for d in known_dirs:
            if d not in scan_dirs and os.path.isdir(d):
                scan_dirs.append(d)
        for d in discover_codex_project_dirs():
            if d not in scan_dirs:
                scan_dirs.append(d)

        for d in scan_dirs:
            for fs_run in scan_workspace_tasks(d):
                key = (
                    fs_run["work_dir"],
                    fs_run.get("events_file") or "",
                    fs_run.get("summary_file") or "",
                )
                # Skip if already represented by a registry entry for same events/summary file
                if any(
                    (
                        r.get("work_dir") == fs_run["work_dir"]
                        and (
                            (fs_run["events_file"] and r.get("events_file") == fs_run["events_file"])
                            or (
                                fs_run["summary_file"]
                                and r.get("summary_file") == fs_run["summary_file"]
                            )
                            or (
                                fs_run["spec_file"]
                                and r.get("spec_file") == fs_run["spec_file"]
                                and not fs_run["events_file"]
                            )
                        )
                    )
                    for r in runs
                ):
                    continue
                if key not in seen_keys:
                    seen_keys.add(key)
                    runs.append(fs_run)

        # Also scan ~/.gemini/antigravity/brain/<conv>/scratch/*-events.jsonl (for remote/SSH Codex runs)
        for sc_run in scan_brain_scratch_tasks():
            ev_abs = os.path.abspath(sc_run["events_file"])
            existing = next(
                (r for r in runs if r.get("events_file") and os.path.abspath(r["events_file"]) == ev_abs),
                None,
            )
            if existing is not None:
                # Keep registry's rich task_name/model, but refresh live status from JSONL tail
                if existing.get("source") == "registry" and existing.get("pid", 0) <= 1:
                    existing["status"] = sc_run["status"]
                    if sc_run["ended_at"]:
                        existing["ended_at"] = sc_run["ended_at"]
                    if not existing.get("summary_file") and sc_run.get("summary_file"):
                        existing["summary_file"] = sc_run["summary_file"]
                continue
            runs.append(sc_run)

        if filter_work_dir:
            norm = os.path.abspath(filter_work_dir)
            filtered = [r for r in runs if r.get("work_dir") == norm]
            if filtered:
                runs = filtered

        # Running first, then newest started_at/ended_at
        runs.sort(
            key=lambda r: (
                1 if r.get("status") == "running" else 0,
                float(r.get("started_at") or r.get("ended_at") or 0),
            ),
            reverse=True,
        )

        # Attach lightweight display metadata
        enriched: list[dict[str, Any]] = []
        for r in runs[:60]:
            wd = r.get("work_dir") or ""
            ev_file = r.get("events_file") or ""
            has_events = bool(ev_file and os.path.isfile(ev_file))
            ev_size = os.path.getsize(ev_file) if has_events else 0
            started = float(r.get("started_at") or 0)
            ended = float(r.get("ended_at") or 0)
            now = time.time()
            elapsed = (
                max(0.0, now - started)
                if r.get("status") == "running" and started
                else (max(0.0, ended - started) if started and ended >= started else 0.0)
            )
            enriched.append(
                {
                    "run_id": r.get("run_id") or "",
                    "task_name": r.get("task_name") or "untitled",
                    "work_dir": wd,
                    "repo_name": os.path.basename(wd.rstrip("/")) if wd else "",
                    "status": r.get("status") or "unknown",
                    "model": r.get("model") or "",
                    "effort": r.get("effort") or "",
                    "tier": r.get("tier") or "",
                    "sandbox": r.get("sandbox") or "",
                    "conversation_id": r.get("conversation_id") or "",
                    "resume_last": bool(r.get("resume_last")),
                    "resumed_from": r.get("resumed_from") or "",
                    "thread_id": r.get("thread_id") or "",
                    "started_at": started,
                    "ended_at": ended,
                    "elapsed_sec": round(elapsed, 1),
                    "exit_code": r.get("exit_code"),
                    "has_events": has_events,
                    "events_bytes": ev_size,
                    "events_file": ev_file,
                    "spec_file": r.get("spec_file") or "",
                    "summary_file": r.get("summary_file") or "",
                    "source": r.get("source") or "registry",
                }
            )
        return enriched

    def parse_events(self, events_file: str, work_dir: str) -> dict[str, Any]:
        timeline: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        touched_files: dict[str, dict[str, Any]] = {}
        todo_items: list[dict[str, Any]] = []
        thread_id = ""
        usage: dict[str, int] = {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_output_tokens": 0,
        }
        cmd_seq = 0
        cmd_failed = 0
        turn_failed: str | None = None
        warnings: list[str] = []
        raw_event_count = 0

        if not events_file or not os.path.isfile(events_file):
            return {
                "thread_id": "",
                "timeline": [],
                "touched_files": [],
                "todo_items": [],
                "usage": usage,
                "command_count": 0,
                "command_failed": 0,
                "turn_failed": None,
                "raw_event_count": 0,
            }

        try:
            with open(events_file, "r", encoding="utf-8", errors="replace") as f:
                raw_lines = f.readlines()
        except OSError:
            raw_lines = []

        # Budget per-item output size to stay safely under 1 MiB MCP payload limit
        max_output_chars = 16_000
        total_output_budget = 260_000
        used_output_chars = 0

        for idx, raw_line in enumerate(raw_lines):
            s = raw_line.strip()
            if not s:
                continue
            raw_event_count += 1
            if not s.startswith("{"):
                warnings.append(s[:500])
                timeline.append(
                    {
                        "id": f"warn_{idx}",
                        "kind": "warning",
                        "status": "completed",
                        "text": s[:800],
                    }
                )
                continue
            try:
                ev = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue

            ev_type = ev.get("type", "")
            if ev_type == "thread.started":
                thread_id = str(ev.get("thread_id") or "")
                continue

            if ev_type == "turn.completed":
                u = ev.get("usage") or {}
                for k in usage:
                    if isinstance(u.get(k), int):
                        usage[k] += u[k]
                continue

            if ev_type == "turn.failed":
                err = ev.get("error")
                msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                turn_failed = msg
                timeline.append(
                    {
                        "id": f"turn_failed_{idx}",
                        "kind": "error",
                        "status": "failed",
                        "text": msg[:1200],
                    }
                )
                continue

            if ev_type == "error":
                msg = str(ev.get("message") or ev)
                timeline.append(
                    {
                        "id": f"err_{idx}",
                        "kind": "error",
                        "status": "failed",
                        "text": msg[:1200],
                    }
                )
                continue

            if ev_type not in ("item.started", "item.updated", "item.completed"):
                continue

            item = ev.get("item") or {}
            itype = item.get("type", "")
            iid = str(item.get("id") or f"item_{idx}")

            if itype == "agent_message":
                if ev_type == "item.completed":
                    text = str(item.get("text") or "").strip()
                    if text:
                        timeline.append(
                            {
                                "id": iid,
                                "kind": "message",
                                "status": "completed",
                                "text": text[:16_000],
                            }
                        )
                continue

            if itype == "reasoning":
                if ev_type == "item.completed":
                    text = str(item.get("text") or "").strip()
                    if text:
                        timeline.append(
                            {
                                "id": iid,
                                "kind": "reasoning",
                                "status": "completed",
                                "text": text[:8_000],
                            }
                        )
                continue

            if itype == "todo_list":
                items = item.get("items") or []
                todo_items = [
                    {"text": str(t.get("text") or ""), "completed": bool(t.get("completed"))}
                    for t in items
                    if isinstance(t, dict)
                ]
                continue

            if itype == "command_execution":
                raw_cmd = str(item.get("command") or "")
                unwrapped = unwrap_shell_command(raw_cmd)
                short_cmd, cmd_lines = summarize_command(raw_cmd)
                if iid not in by_id:
                    cmd_seq += 1
                    entry = {
                        "id": iid,
                        "seq": cmd_seq,
                        "kind": "command",
                        "status": "running",
                        "summary": short_cmd,
                        "cmd_lines": cmd_lines,
                        "full_command": unwrapped[:16_000],
                        "output": "",
                        "output_lines": 0,
                        "output_truncated": False,
                        "exit_code": None,
                    }
                    by_id[iid] = entry
                    timeline.append(entry)
                else:
                    entry = by_id[iid]

                if ev_type == "item.completed":
                    exit_code = item.get("exit_code")
                    entry["exit_code"] = exit_code
                    if exit_code is None or exit_code == 0:
                        entry["status"] = "completed"
                    else:
                        entry["status"] = "failed"
                        cmd_failed += 1
                    raw_out = str(item.get("aggregated_output") or "")
                    entry["output_lines"] = len(raw_out.splitlines()) if raw_out else 0
                    allow = min(max_output_chars, max(0, total_output_budget - used_output_chars))
                    if len(raw_out) > allow:
                        # Keep tail for errors, head+tail for normal output
                        if entry["status"] == "failed" and allow > 200:
                            entry["output"] = "… (earlier output truncated)\n" + raw_out[-(allow - 40) :]
                        elif allow > 400:
                            half = allow // 2 - 30
                            entry["output"] = (
                                raw_out[:half]
                                + "\n… (middle output truncated; see full events.jsonl) …\n"
                                + raw_out[-half:]
                            )
                        else:
                            entry["output"] = raw_out[:allow]
                        entry["output_truncated"] = True
                    else:
                        entry["output"] = raw_out
                    used_output_chars += len(entry["output"])
                continue

            if itype == "file_change":
                if ev_type == "item.completed":
                    changes = item.get("changes") or []
                    st = str(item.get("status") or "completed")
                    file_entries = []
                    for ch in changes:
                        if not isinstance(ch, dict):
                            continue
                        abs_p = str(ch.get("path") or "")
                        rp = rel_path(abs_p, work_dir)
                        kind = str(ch.get("kind") or "update").lower()
                        fe = {
                            "path": abs_p,
                            "rel_path": rp,
                            "uri": to_file_uri(abs_p) if abs_p else "",
                            "kind": kind,
                        }
                        file_entries.append(fe)
                        if rp:
                            touched_files[rp] = fe
                    timeline.append(
                        {
                            "id": iid,
                            "kind": "file_change",
                            "status": "failed" if st == "failed" else "completed",
                            "files": file_entries,
                        }
                    )
                continue

            if itype == "mcp_tool_call":
                server = str(item.get("server") or "")
                tool = str(item.get("tool") or "")
                label = f"{server}.{tool}".strip(".")
                if iid not in by_id:
                    entry = {
                        "id": iid,
                        "kind": "mcp",
                        "status": "running",
                        "label": label,
                        "error": None,
                    }
                    by_id[iid] = entry
                    timeline.append(entry)
                if ev_type == "item.completed":
                    err = item.get("error")
                    by_id[iid]["status"] = "failed" if err else "completed"
                    by_id[iid]["error"] = str(err)[:600] if err else None
                continue

            if itype == "web_search":
                if iid not in by_id:
                    entry = {
                        "id": iid,
                        "kind": "web_search",
                        "status": "completed" if ev_type == "item.completed" else "running",
                        "query": str(item.get("query") or ""),
                    }
                    by_id[iid] = entry
                    timeline.append(entry)
                elif ev_type == "item.completed":
                    by_id[iid]["status"] = "completed"
                continue

            if itype == "error":
                timeline.append(
                    {
                        "id": iid,
                        "kind": "error",
                        "status": "failed",
                        "text": str(item.get("message") or item)[:1200],
                    }
                )

        # Keep last 250 timeline items if unusually huge
        if len(timeline) > 250:
            timeline = [
                {
                    "id": "truncated_head",
                    "kind": "warning",
                    "status": "completed",
                    "text": f"Showing latest 250 of {len(timeline)} timeline items (full stream saved in events.jsonl).",
                }
            ] + timeline[-250:]

        return {
            "thread_id": thread_id,
            "timeline": timeline,
            "touched_files": list(touched_files.values()),
            "todo_items": todo_items,
            "usage": usage,
            "command_count": cmd_seq,
            "command_failed": cmd_failed,
            "turn_failed": turn_failed,
            "raw_event_count": raw_event_count,
        }

    def get_git_status(self, work_dir: str) -> dict[str, Any]:
        if not work_dir or not os.path.isdir(work_dir):
            return {"is_git": False, "branch": "", "files": []}
        try:
            chk = subprocess.run(
                ["git", "-C", work_dir, "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if chk.returncode != 0:
                return {"is_git": False, "branch": "", "files": []}
            branch = chk.stdout.strip()

            st = subprocess.run(
                ["git", "-C", work_dir, "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            numstat_map: dict[str, tuple[int | None, int | None]] = {}
            ns = subprocess.run(
                ["git", "-C", work_dir, "diff", "--numstat"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if ns.returncode == 0:
                for ln in ns.stdout.splitlines():
                    parts = ln.split("\t")
                    if len(parts) >= 3:
                        a = int(parts[0]) if parts[0].isdigit() else None
                        d = int(parts[1]) if parts[1].isdigit() else None
                        numstat_map[parts[2]] = (a, d)

            # Also staged numstat
            ns_cached = subprocess.run(
                ["git", "-C", work_dir, "diff", "--cached", "--numstat"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if ns_cached.returncode == 0:
                for ln in ns_cached.stdout.splitlines():
                    parts = ln.split("\t")
                    if len(parts) >= 3:
                        a = int(parts[0]) if parts[0].isdigit() else None
                        d = int(parts[1]) if parts[1].isdigit() else None
                        prev_a, prev_d = numstat_map.get(parts[2], (0, 0))
                        if a is not None and prev_a is not None:
                            a += prev_a
                        if d is not None and prev_d is not None:
                            d += prev_d
                        numstat_map[parts[2]] = (a, d)

            files: list[dict[str, Any]] = []
            for ln in st.stdout.splitlines():
                if len(ln) < 4:
                    continue
                code = ln[:2]
                path_part = ln[3:].strip()
                if " -> " in path_part:
                    path_part = path_part.split(" -> ", 1)[1]
                # Unquote git quoted path if needed
                if path_part.startswith('"') and path_part.endswith('"'):
                    path_part = path_part[1:-1]
                abs_p = os.path.join(work_dir, path_part)
                added, deleted = numstat_map.get(path_part, (None, None))
                if code == "??" and os.path.isfile(abs_p):
                    try:
                        with open(abs_p, "rb") as f:
                            added = f.read(200_000).count(b"\n")
                        deleted = 0
                    except OSError:
                        pass
                files.append(
                    {
                        "code": code.strip() or "M",
                        "rel_path": path_part,
                        "abs_path": abs_p,
                        "uri": to_file_uri(abs_p),
                        "added": added,
                        "deleted": deleted,
                    }
                )
            return {"is_git": True, "branch": branch, "files": files[:120]}
        except (OSError, subprocess.SubprocessError):
            return {"is_git": False, "branch": "", "files": []}

    def get_diff(self, work_dir: str, target_rel: str = "") -> dict[str, Any]:
        if not work_dir or not os.path.isdir(work_dir):
            return {"diff": "", "truncated": False, "is_untracked": False}
        max_chars = 180_000
        try:
            if target_rel:
                abs_p = os.path.abspath(os.path.join(work_dir, target_rel))
                abs_w = os.path.abspath(work_dir)
                if not (abs_p == abs_w or abs_p.startswith(abs_w + os.sep)):
                    return {"diff": "Invalid path outside work_dir.", "truncated": False, "is_untracked": False}

                proc = subprocess.run(
                    ["git", "-C", work_dir, "diff", "HEAD", "--", target_rel],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                diff_text = proc.stdout if proc.returncode == 0 else ""
                if not diff_text:
                    # Try unstaged diff (in case repo has no HEAD commit yet)
                    proc2 = subprocess.run(
                        ["git", "-C", work_dir, "diff", "--", target_rel],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    diff_text = proc2.stdout if proc2.returncode == 0 else ""
                if not diff_text and os.path.isfile(abs_p):
                    # Untracked new file: render synthetic unified diff
                    content, trunc = read_text_capped(abs_p, max_bytes=120_000)
                    lines = content.splitlines()
                    header = f"--- /dev/null\n+++ b/{target_rel}\n@@ -0,0 +1,{len(lines)} @@\n"
                    body = "\n".join("+" + ln for ln in lines)
                    return {"diff": header + body, "truncated": trunc, "is_untracked": True}
                truncated = len(diff_text) > max_chars
                return {
                    "diff": diff_text[:max_chars],
                    "truncated": truncated,
                    "is_untracked": False,
                }
            else:
                proc = subprocess.run(
                    ["git", "-C", work_dir, "diff", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                diff_text = proc.stdout if proc.returncode == 0 else ""
                if not diff_text:
                    proc2 = subprocess.run(
                        ["git", "-C", work_dir, "diff"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    diff_text = proc2.stdout if proc2.returncode == 0 else ""
                truncated = len(diff_text) > max_chars
                return {
                    "diff": diff_text[:max_chars],
                    "truncated": truncated,
                    "is_untracked": False,
                }
        except (OSError, subprocess.SubprocessError) as e:
            return {"diff": f"git diff failed: {e}", "truncated": False, "is_untracked": False}

    def _match_run(
        self,
        runs: list[dict[str, Any]],
        run_id: str = "",
        events_file: str = "",
        task_name: str = "",
        work_dir: str = "",
        conversation_id: str = "",
    ) -> dict[str, Any] | None:
        if run_id and not run_id.startswith("pending:"):
            for r in runs:
                if r["run_id"] == run_id:
                    return r

        if events_file:
            abs_ev = os.path.abspath(events_file)
            for r in runs:
                if r.get("events_file") and os.path.abspath(r["events_file"]) == abs_ev:
                    return r

        norm_wd = os.path.abspath(work_dir) if work_dir else ""
        if task_name:
            if norm_wd:
                for r in runs:
                    if r.get("task_name") == task_name and r.get("work_dir") == norm_wd:
                        return r
            for r in runs:
                if r.get("task_name") == task_name:
                    return r

        if conversation_id:
            for r in runs:
                if r.get("conversation_id") == conversation_id:
                    return r

        return None

    def build_conversation_summaries(self, all_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_conv: dict[str, dict[str, Any]] = {}
        for r in all_runs:
            cid = str(r.get("conversation_id") or "")
            if not cid:
                continue
            entry = by_conv.get(cid)
            if entry is None:
                entry = {
                    "conversation_id": cid,
                    "short_id": cid[:8],
                    "latest_task_name": r.get("task_name") or "untitled",
                    "latest_status": r.get("status") or "completed",
                    "repo_name": r.get("repo_name") or "",
                    "running_count": 0,
                    "total_count": 0,
                    "latest_ts": float(r.get("started_at") or r.get("ended_at") or 0),
                }
                by_conv[cid] = entry
            entry["total_count"] += 1
            if r.get("status") == "running":
                entry["running_count"] += 1
        return list(by_conv.values())[:12]

    def register_adhoc_run(
        self,
        events_file: str,
        task_name: str,
        work_dir: str,
        conversation_id: str,
    ) -> None:
        if not events_file:
            return
        abs_ev = os.path.abspath(events_file)
        helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run-registry.py")
        if not os.path.isfile(helper):
            return
        derived_task = task_name or os.path.basename(abs_ev).replace("-events.jsonl", "")
        run_id = f"adhoc:{abs_ev}"
        norm_wd = os.path.abspath(work_dir) if work_dir else os.path.dirname(abs_ev)
        try:
            subprocess.run(
                [
                    sys.executable,
                    helper,
                    "start",
                    "--registry",
                    self.registry_paths[0],
                    "--run-id",
                    run_id,
                    "--task-name",
                    derived_task,
                    "--work-dir",
                    norm_wd,
                    "--events-file",
                    abs_ev,
                    "--sandbox",
                    "remote",
                    "--conversation-id",
                    conversation_id,
                    "--pid",
                    "0",
                ],
                capture_output=True,
                timeout=3,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def get_run_detail(
        self,
        run_id: str = "",
        work_dir: str = "",
        events_file: str = "",
        task_name: str = "",
        conversation_id: str = "",
        strict_binding: bool = False,
        conversation_only: bool = False,
        include_docs: bool = True,
    ) -> dict[str, Any]:
        all_runs = self.load_runs()
        all_runs_count = len(all_runs)
        conversations = self.build_conversation_summaries(all_runs)

        if conversation_only:
            if conversation_id:
                scoped_runs = [r for r in all_runs if r.get("conversation_id") == conversation_id]
            elif events_file or task_name or run_id:
                matched_one = self._match_run(
                    all_runs,
                    run_id=run_id,
                    events_file=events_file,
                    task_name=task_name,
                    work_dir=work_dir,
                )
                if matched_one and matched_one.get("conversation_id"):
                    cid = matched_one["conversation_id"]
                    scoped_runs = [r for r in all_runs if r.get("conversation_id") == cid]
                elif matched_one:
                    scoped_runs = [matched_one]
                else:
                    scoped_runs = []
            else:
                scoped_runs = []
            runs = scoped_runs
        else:
            runs = all_runs

        selected = self._match_run(
            runs,
            run_id=run_id,
            events_file=events_file,
            task_name=task_name,
            work_dir=work_dir,
            conversation_id=conversation_id,
        )
        # If user explicitly pinned a run outside current conversation, still allow finding it in all_runs
        if selected is None and run_id and not run_id.startswith("pending:") and not conversation_only:
            selected = self._match_run(all_runs, run_id=run_id)

        if selected is None and (events_file or task_name):
            abs_ev = os.path.abspath(events_file) if events_file else ""
            derived_task = task_name or (
                os.path.basename(abs_ev).replace("-events.jsonl", "") if abs_ev else "starting"
            )
            norm_wd = os.path.abspath(work_dir) if work_dir else ""
            if not norm_wd and abs_ev and ".codex-tasks" in abs_ev:
                norm_wd = os.path.dirname(os.path.dirname(abs_ev))
            spec_guess = (
                os.path.join(norm_wd, ".codex-tasks", f"{derived_task}-spec.md") if norm_wd else ""
            )
            if spec_guess and not os.path.isfile(spec_guess):
                alt_spec = os.path.join(norm_wd, ".codex-tasks", f"{derived_task}.md")
                spec_guess = alt_spec if os.path.isfile(alt_spec) else ""
            summary_guess = (
                os.path.join(norm_wd, ".codex-tasks", f"{derived_task}-summary.md") if norm_wd else ""
            )
            ev_exists = bool(abs_ev and os.path.isfile(abs_ev))
            selected = {
                "run_id": f"pending:{abs_ev or derived_task}",
                "task_name": derived_task,
                "work_dir": norm_wd,
                "repo_name": os.path.basename(norm_wd.rstrip("/")) if norm_wd else "",
                "status": "running" if (strict_binding or not ev_exists) else "completed",
                "pending": not ev_exists,
                "events_file": abs_ev,
                "has_events": ev_exists,
                "events_bytes": os.path.getsize(abs_ev) if ev_exists else 0,
                "spec_file": spec_guess,
                "summary_file": summary_guess if os.path.isfile(summary_guess) else "",
                "conversation_id": conversation_id,
                "model": "",
                "effort": "",
                "tier": "",
                "sandbox": "",
                "resume_last": "-rework-" in derived_task,
                "elapsed_sec": 0.0,
            }

        if selected is None and work_dir and not conversation_only:
            norm_wd = os.path.abspath(work_dir)
            wd_runs = [r for r in runs if r.get("work_dir") == norm_wd]
            if wd_runs:
                selected = wd_runs[0]

        if selected is None and not strict_binding and runs:
            selected = runs[0]

        if selected is not None and not any(r.get("run_id") == selected.get("run_id") for r in runs):
            runs = [selected] + list(runs)

        if selected is None:
            return {
                "run": None,
                "runs": runs,
                "all_runs_count": all_runs_count,
                "conversations": conversations,
                "parsed": None,
                "git": {"is_git": False, "branch": "", "files": []},
                "spec_text": "",
                "summary_text": "",
            }

        parsed = self.parse_events(selected.get("events_file") or "", selected.get("work_dir") or "")
        git_info = self.get_git_status(selected.get("work_dir") or "")
        spec_text, spec_trunc = (
            read_text_capped(selected.get("spec_file") or "", 48_000) if include_docs else ("", False)
        )
        summary_text, summary_trunc = (
            read_text_capped(selected.get("summary_file") or "", 48_000)
            if include_docs
            else ("", False)
        )
        if include_docs and not summary_text and parsed.get("timeline"):
            # Fall back to the final agent_message from events.jsonl if summary file is missing
            for it in reversed(parsed["timeline"]):
                if it.get("kind") == "message" and it.get("text"):
                    summary_text = str(it["text"])
                    break

        return {
            "run": selected,
            "runs": runs,
            "all_runs_count": all_runs_count,
            "conversations": conversations,
            "parsed": parsed,
            "git": git_info,
            "spec_text": spec_text,
            "spec_truncated": spec_trunc,
            "summary_text": summary_text,
            "summary_truncated": summary_trunc,
            "server_time": time.time(),
        }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "open_codex_monitor",
        "title": "Codex Monitor",
        "description": (
            "Open the native Codex Monitor panel in Antigravity to inspect live and recent "
            "codex-worker progress timelines, collapsible commands, file edits, and git diffs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Optional workspace absolute path to focus on.",
                },
                "events_file": {
                    "type": "string",
                    "description": "Path to the specific task's -events.jsonl file (strongly recommended so the side pane binds to this exact run).",
                },
                "task_name": {
                    "type": "string",
                    "description": "Optional task id/name (e.g., 004-update-configs) to bind this conversation's monitor to.",
                },
                "run_id": {
                    "type": "string",
                    "description": "Optional specific run ID to open.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Optional Antigravity conversation ID to scope runs to.",
                },
            },
            "additionalProperties": False,
        },
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "global", "title": "Codex Monitor"},
                ]
            },
        },
    },
    {
        "name": "codex_monitor_list_runs",
        "title": "List Codex Worker Runs",
        "description": "App-only: list running and recent codex-worker runs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "codex_monitor_get_run",
        "title": "Get Codex Worker Run Detail",
        "description": "App-only: read live timeline, metadata, and git status for a run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "work_dir": {"type": "string"},
                "events_file": {"type": "string"},
                "task_name": {"type": "string"},
                "conversation_id": {"type": "string"},
                "strict_binding": {"type": "boolean"},
                "conversation_only": {"type": "boolean"},
                "include_docs": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "codex_monitor_get_diff",
        "title": "Get Workspace Git Diff",
        "description": "App-only: fetch unified git diff for the workspace or a single file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {"type": "string"},
                "rel_path": {"type": "string"},
            },
            "required": ["work_dir"],
            "additionalProperties": False,
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
]


def extract_meta_conversation_id(meta: Any) -> str:
    if not isinstance(meta, dict):
        return ""
    for k in ("conversationId", "conversation_id", "com.google.antigravity/conversationId"):
        v = meta.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def handle_tool_call(
    store: MonitorStore,
    name: str,
    args: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    args = args or {}
    meta_conv = extract_meta_conversation_id(meta)

    if name == "open_codex_monitor":
        work_dir = str(args.get("work_dir") or "")
        run_id = str(args.get("run_id") or "")
        events_file = str(args.get("events_file") or "")
        task_name = str(args.get("task_name") or "")
        conversation_id = str(
            args.get("conversation_id")
            or meta_conv
            or infer_conversation_id_from_path(events_file)
            or infer_conversation_id_from_path(work_dir)
            or ""
        )

        all_runs = store.load_runs()
        selected = store._match_run(
            all_runs,
            run_id=run_id,
            events_file=events_file,
            task_name=task_name,
            work_dir=work_dir,
            conversation_id=conversation_id,
        )
        # If an ad-hoc / SSH run passed an events_file not yet in registry, register it so it persists with its task_name!
        if events_file and (selected is None or selected.get("source") != "registry"):
            store.register_adhoc_run(
                events_file=events_file,
                task_name=task_name or (selected.get("task_name", "") if selected else ""),
                work_dir=work_dir,
                conversation_id=conversation_id,
            )
            all_runs = store.load_runs()
            selected = store._match_run(
                all_runs,
                run_id=run_id,
                events_file=events_file,
                task_name=task_name,
                work_dir=work_dir,
                conversation_id=conversation_id,
            )
        has_explicit_target = bool(run_id or events_file or task_name or conversation_id)
        resolved_conv = conversation_id or (selected.get("conversation_id", "") if selected else "")
        if has_explicit_target:
            if resolved_conv:
                runs = [r for r in all_runs if r.get("conversation_id") == resolved_conv]
            elif selected:
                runs = [selected]
            else:
                runs = []
            bound_run_id = selected["run_id"] if selected else run_id
            bound_conv_id = resolved_conv
        else:
            # Empty `{}` launch (e.g., side pane "+" or global sidebar): do NOT fake-bind a conversation!
            runs = []
            bound_run_id = ""
            bound_conv_id = ""
            selected = None

        if selected:
            summary_msg = (
                f"Opened Codex Monitor: `{selected['task_name']}` "
                f"({selected['status']}, {selected['repo_name'] or selected['work_dir']}). "
                f"Scoped to {len(runs)} run(s) in this conversation."
            )
        elif task_name or events_file:
            label = task_name or os.path.basename(events_file).replace("-events.jsonl", "")
            summary_msg = f"Opened Codex Monitor bound to `{label}` (waiting for task startup)."
        else:
            summary_msg = f"Opened Codex Monitor ({len(all_runs)} total historical run(s))."

        return {
            "content": [{"type": "text", "text": summary_msg}],
            "structuredContent": {
                "boundWorkDir": work_dir if has_explicit_target else "",
                "boundRunId": bound_run_id,
                "boundEventsFile": events_file if has_explicit_target else "",
                "boundTaskName": task_name if has_explicit_target else "",
                "boundConversationId": bound_conv_id,
                "explicitTarget": has_explicit_target,
                "runs": runs,
                "allRunsCount": len(all_runs),
                "conversations": store.build_conversation_summaries(all_runs),
            },
            "isError": False,
        }

    if name == "codex_monitor_list_runs":
        runs = store.load_runs(filter_work_dir=str(args.get("work_dir") or ""))
        return {
            "content": [{"type": "text", "text": f"{len(runs)} runs"}],
            "structuredContent": {"runs": runs, "server_time": time.time()},
            "isError": False,
        }

    if name == "codex_monitor_get_run":
        detail = store.get_run_detail(
            run_id=str(args.get("run_id") or ""),
            work_dir=str(args.get("work_dir") or ""),
            events_file=str(args.get("events_file") or ""),
            task_name=str(args.get("task_name") or ""),
            conversation_id=str(args.get("conversation_id") or meta_conv or ""),
            strict_binding=bool(args.get("strict_binding", False)),
            conversation_only=bool(args.get("conversation_only", False)),
            include_docs=bool(args.get("include_docs", True)),
        )
        return {
            "content": [{"type": "text", "text": "ok"}],
            "structuredContent": detail,
            "isError": False,
        }

    if name == "codex_monitor_get_diff":
        wd = str(args.get("work_dir") or "")
        rp = str(args.get("rel_path") or "")
        diff_res = store.get_diff(wd, rp)
        return {
            "content": [{"type": "text", "text": "ok"}],
            "structuredContent": diff_res,
            "isError": False,
        }

    return {
        "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
        "isError": True,
    }


def send_json(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def run_server(store: MonitorStore) -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            log_err(f"invalid json: {e}")
            continue

        if not isinstance(req, dict):
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        # Notifications have no id and expect no reply
        if req_id is None:
            continue

        try:
            if method == "initialize":
                proto = str(params.get("protocolVersion") or "2025-03-26")
                send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": proto,
                            "capabilities": {
                                "tools": {},
                                "resources": {},
                            },
                            "serverInfo": {
                                "name": "codex-monitor",
                                "version": "1.1.0",
                            },
                        },
                    }
                )
            elif method == "ping":
                send_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "tools/list":
                send_json({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                name = str(params.get("name") or "")
                arguments = params.get("arguments") or {}
                meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else None
                result = handle_tool_call(store, name, arguments, meta=meta)
                send_json({"jsonrpc": "2.0", "id": req_id, "result": result})
            elif method == "resources/list":
                send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "resources": [
                                {
                                    "uri": APP_URI,
                                    "name": "Codex Monitor",
                                    "description": "Live structured viewer for Codex Worker timelines, commands, and git diffs.",
                                    "mimeType": APP_MIME,
                                    "_meta": {"ui": {"prefersBorder": False}},
                                }
                            ]
                        },
                    }
                )
            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                if uri != APP_URI:
                    send_json(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32002, "message": f"Resource not found: {uri}"},
                        }
                    )
                else:
                    html = store.read_app_html()
                    send_json(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "contents": [
                                    {
                                        "uri": APP_URI,
                                        "mimeType": APP_MIME,
                                        "text": html,
                                        "_meta": {"ui": {"prefersBorder": False}},
                                    }
                                ]
                            },
                        }
                    )
            else:
                send_json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }
                )
        except Exception as e:  # noqa: BLE001
            log_err(f"handler error for {method}: {e}")
            send_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": str(e)},
                }
            )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Codex Monitor MCP stdio server")
    parser.add_argument("--data-dir", default="")
    parser.add_argument(
        "--app-html",
        default=os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "ui", "app.html"
        ),
    )
    args = parser.parse_args()
    store = MonitorStore(
        data_dir=args.data_dir,
        app_html_path=os.path.abspath(args.app_html),
    )
    return run_server(store)


if __name__ == "__main__":
    raise SystemExit(main())
