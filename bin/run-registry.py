#!/usr/bin/env python3
"""Concurrency-safe registry for active and recent codex-worker runs."""

from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

DEFAULT_REGISTRY_PATH = os.path.expanduser(
    "~/.gemini/antigravity/plugin_data/codex-worker/runs.json"
)
MAX_RUNS = 80


def _load_unlocked(path: str) -> list[dict[str, Any]]:
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _save_atomic(path: str, runs: list[dict[str, Any]]) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(runs, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def extract_thread_id(events_file: str) -> str:
    if not events_file or not os.path.isfile(events_file):
        return ""
    try:
        with open(events_file, "r", encoding="utf-8", errors="replace") as f:
            for idx, line in enumerate(f):
                if idx > 40:
                    break
                s = line.strip()
                if not s.startswith("{") or "thread.started" not in s:
                    continue
                try:
                    ev = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if isinstance(ev, dict) and ev.get("type") == "thread.started":
                    tid = str(ev.get("thread_id") or "").strip()
                    if tid:
                        return tid
    except OSError:
        pass
    return ""


def update_registry(path: str, run_id: str, patch: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lock_path = path + ".lock"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        if fcntl is not None:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            runs = _load_unlocked(path)
            found = False
            for idx, item in enumerate(runs):
                if item.get("run_id") == run_id:
                    merged = dict(item)
                    merged.update({k: v for k, v in patch.items() if v is not None})
                    runs[idx] = merged
                    found = True
                    break
            if not found:
                rec = {"run_id": run_id}
                rec.update(patch)
                runs.insert(0, rec)
            runs.sort(key=lambda r: float(r.get("started_at") or 0), reverse=True)
            _save_atomic(path, runs[:MAX_RUNS])
        finally:
            if fcntl is not None:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["start", "finish"])
    p.add_argument("--registry", default=DEFAULT_REGISTRY_PATH)
    p.add_argument("--run-id", required=True)
    p.add_argument("--task-name", default="")
    p.add_argument("--work-dir", default="")
    p.add_argument("--spec-file", default="")
    p.add_argument("--summary-file", default="")
    p.add_argument("--events-file", default="")
    p.add_argument("--model", default="")
    p.add_argument("--effort", default="")
    p.add_argument("--tier", default="")
    p.add_argument("--sandbox", default="")
    p.add_argument("--conversation-id", default="")
    p.add_argument("--resume-last", action="store_true")
    p.add_argument("--resumed-from", default="")
    p.add_argument("--thread-id", default="")
    p.add_argument("--pid", type=int, default=0)
    p.add_argument("--exit-code", type=int, default=0)
    args = p.parse_args()

    now = time.time()
    if args.action == "start":
        resumed_from = (args.resumed_from or "").strip()
        update_registry(
            args.registry,
            args.run_id,
            {
                "task_name": args.task_name,
                "work_dir": args.work_dir,
                "spec_file": args.spec_file,
                "summary_file": args.summary_file,
                "events_file": args.events_file,
                "model": args.model,
                "effort": args.effort,
                "tier": args.tier,
                "sandbox": args.sandbox,
                "conversation_id": args.conversation_id,
                "resume_last": bool(args.resume_last or resumed_from),
                "resumed_from": resumed_from,
                "thread_id": (args.thread_id or resumed_from or "").strip(),
                "pid": args.pid,
                "status": "running",
                "started_at": now,
                "ended_at": None,
                "exit_code": None,
            },
        )
    else:
        status = "completed" if args.exit_code == 0 else "failed"
        tid = (args.thread_id or "").strip() or extract_thread_id(args.events_file)
        patch: dict[str, Any] = {
            "status": status,
            "ended_at": now,
            "exit_code": args.exit_code,
        }
        if tid:
            patch["thread_id"] = tid
        update_registry(args.registry, args.run_id, patch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
