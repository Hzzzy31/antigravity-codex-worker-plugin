#!/usr/bin/env python3
"""
Stream formatter for `codex exec --json`.

Reads JSONL events from stdin, tees every raw line to an optional events log
file, and prints a concise, timestamped, human-readable progress timeline to
stdout for Antigravity's Background Task Output panel.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shlex
import sys
import time
from typing import Any


SHELL_WRAPPER_RE = re.compile(
    r"^(?:/(?:usr/)?bin/(?:zsh|bash|sh)|zsh|bash|sh)\s+-[a-zA-Z]*c\s+(.*)$",
    re.DOTALL,
)


def now_ts() -> str:
    return _dt.datetime.now().strftime("%H:%M:%S")


def fmt_duration(seconds: float) -> str:
    if seconds < 1.0:
        return f"{int(seconds * 1000)}ms"
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    mins, rem = divmod(int(seconds), 60)
    return f"{mins}m{rem:02d}s"


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def rel_path(path: str, work_dir: str) -> str:
    if not path:
        return path
    if work_dir:
        try:
            abs_work = os.path.abspath(work_dir)
            abs_path = os.path.abspath(path)
            if abs_path == abs_work:
                return "."
            if abs_path.startswith(abs_work + os.sep):
                return os.path.relpath(abs_path, abs_work)
        except OSError:
            pass
    return path


def unwrap_shell_command(cmd: str) -> str:
    """Strip outer `/bin/zsh -lc '...'` wrapper when present."""
    s = cmd.strip()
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


def summarize_command(cmd: str, max_len: int = 110) -> str:
    """Collapse multi-line or overly long commands into a single readable line."""
    inner = unwrap_shell_command(cmd).strip()
    if not inner:
        return "(empty command)"
    lines = [ln.rstrip() for ln in inner.splitlines()]
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    first = non_empty[0] if non_empty else lines[0]
    if len(first) > max_len:
        first = first[: max_len - 1] + "…"
    if len(lines) > 1:
        return f"{first}  [multiline: {len(lines)} lines]"
    return first


def truncate_line(line: str, max_len: int = 160) -> str:
    line = line.rstrip("\r\n")
    if len(line) > max_len:
        return line[: max_len - 1] + "…"
    return line


def format_output_preview(
    output: str,
    exit_code: int | None,
    ok_max_lines: int = 4,
    err_max_lines: int = 18,
) -> list[str]:
    """Return concise preview lines for command output."""
    if not output:
        return []
    lines = [ln for ln in output.splitlines() if ln.strip() != ""]
    if not lines:
        return []

    is_error = exit_code is not None and exit_code != 0
    if is_error:
        if len(lines) <= err_max_lines:
            return [f"  │ {truncate_line(ln)}" for ln in lines]
        omitted = len(lines) - err_max_lines
        out = [f"  │ … ({omitted} earlier lines omitted)"]
        out.extend(f"  │ {truncate_line(ln)}" for ln in lines[-err_max_lines:])
        return out

    if len(lines) <= ok_max_lines:
        return [f"  │ {truncate_line(ln)}" for ln in lines]

    # For long successful outputs, keep first 1 line and last 2 lines (test summaries usually live at the tail)
    omitted = len(lines) - 3
    return [
        f"  │ {truncate_line(lines[0])}",
        f"  │ … ({omitted} lines omitted)",
        f"  │ {truncate_line(lines[-2])}",
        f"  │ {truncate_line(lines[-1])}",
    ]


def format_multiline_text(
    text: str,
    icon: str,
    max_lines: int = 10,
    max_line_len: int = 160,
    tail_note: str = "",
) -> list[str]:
    cleaned = text.strip()
    if not cleaned:
        return []
    raw_lines = [ln.rstrip() for ln in cleaned.splitlines()]
    # Collapse consecutive blank lines
    lines: list[str] = []
    for ln in raw_lines:
        if ln == "" and (not lines or lines[-1] == ""):
            continue
        lines.append(ln)

    ts = now_ts()
    out: list[str] = []
    shown = lines[:max_lines]
    for idx, ln in enumerate(shown):
        prefix = f"[{ts}] {icon} " if idx == 0 else "            "
        out.append(f"{prefix}{truncate_line(ln, max_line_len)}")
    if len(lines) > max_lines:
        extra = len(lines) - max_lines
        suffix = f" ({tail_note})" if tail_note else ""
        out.append(f"            … (+{extra} more lines{suffix})")
    return out


class CodexStreamFormatter:
    def __init__(
        self,
        work_dir: str,
        events_file: str | None,
        summary_file: str | None,
        model: str,
        effort: str,
        tier: str,
        sandbox: str,
        resume_last: bool,
    ) -> None:
        self.work_dir = work_dir
        self.events_file = events_file
        self.summary_file = summary_file
        self.model = model
        self.effort = effort
        self.tier = tier
        self.sandbox = sandbox
        self.resume_last = resume_last

        self.start_wall = time.monotonic()
        self.cmd_counter = 0
        self.cmd_failed = 0
        self.cmd_meta: dict[str, tuple[int, float, str]] = {}
        self.touched_files: dict[str, str] = {}
        self.last_todo_snapshot: list[tuple[bool, str]] | None = None
        self.thread_id: str | None = None
        self.usage: dict[str, int] = {}
        self.turn_failed_msg: str | None = None

    def emit(self, *lines: str) -> None:
        for ln in lines:
            sys.stdout.write(ln + "\n")
        sys.stdout.flush()

    def handle_event(self, ev: dict[str, Any]) -> None:
        ev_type = ev.get("type", "")

        if ev_type == "thread.started":
            self.thread_id = ev.get("thread_id", "")
            short_id = self.thread_id[:8] if self.thread_id else "?"
            mode = "resume" if self.resume_last else "new"
            self.emit(
                f"[{now_ts()}] ▶ Session started ({mode} · id={short_id} · "
                f"{self.model} · effort={self.effort} · tier={self.tier} · sandbox={self.sandbox})"
            )
            return

        if ev_type == "turn.started":
            return

        if ev_type == "item.started":
            self._handle_item_started(ev.get("item") or {})
            return

        if ev_type == "item.updated":
            self._handle_item_updated(ev.get("item") or {})
            return

        if ev_type == "item.completed":
            self._handle_item_completed(ev.get("item") or {})
            return

        if ev_type == "turn.completed":
            usage = ev.get("usage") or {}
            for k in (
                "input_tokens",
                "cached_input_tokens",
                "output_tokens",
                "reasoning_output_tokens",
            ):
                if isinstance(usage.get(k), int):
                    self.usage[k] = self.usage.get(k, 0) + usage[k]
            return

        if ev_type == "turn.failed":
            err = ev.get("error")
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            self.turn_failed_msg = msg
            self.emit(f"[{now_ts()}] ❌ Turn failed: {truncate_line(msg, 240)}")
            return

        if ev_type == "error":
            msg = ev.get("message") or str(ev)
            self.emit(f"[{now_ts()}] ❌ Error: {truncate_line(str(msg), 240)}")
            return

    def _handle_item_started(self, item: dict[str, Any]) -> None:
        itype = item.get("type", "")
        item_id = item.get("id", "")

        if itype == "command_execution":
            self.cmd_counter += 1
            seq = self.cmd_counter
            short_cmd = summarize_command(item.get("command", ""))
            self.cmd_meta[item_id] = (seq, time.monotonic(), short_cmd)
            self.emit(f"[{now_ts()}] 🔧 #{seq} $ {short_cmd}")
            return

        if itype == "mcp_tool_call":
            server = item.get("server", "")
            tool = item.get("tool", "")
            self.cmd_meta[item_id] = (0, time.monotonic(), f"{server}.{tool}".strip("."))
            self.emit(f"[{now_ts()}] 🔌 MCP {server}.{tool} …")
            return

        if itype == "web_search":
            query = item.get("query", "")
            self.emit(f"[{now_ts()}] 🌐 Web search: {truncate_line(query, 120)}")
            return

        if itype == "todo_list":
            self._render_todo_list(item.get("items") or [])
            return

    def _handle_item_updated(self, item: dict[str, Any]) -> None:
        if item.get("type") == "todo_list":
            self._render_todo_list(item.get("items") or [])

    def _handle_item_completed(self, item: dict[str, Any]) -> None:
        itype = item.get("type", "")
        item_id = item.get("id", "")

        if itype == "agent_message":
            text = item.get("text", "")
            lines = format_multiline_text(
                text,
                icon="💬",
                max_lines=12,
                tail_note="see summary file for full text",
            )
            if lines:
                self.emit(*lines)
            return

        if itype == "reasoning":
            text = item.get("text", "")
            lines = format_multiline_text(text, icon="💭", max_lines=5)
            if lines:
                self.emit(*lines)
            return

        if itype == "command_execution":
            meta = self.cmd_meta.pop(item_id, None)
            if meta is None:
                self.cmd_counter += 1
                seq = self.cmd_counter
                dt = 0.0
                short_cmd = summarize_command(item.get("command", ""))
                self.emit(f"[{now_ts()}] 🔧 #{seq} $ {short_cmd}")
            else:
                seq, t0, _ = meta
                dt = time.monotonic() - t0

            exit_code = item.get("exit_code")
            output = item.get("aggregated_output") or ""
            out_lines_count = len([ln for ln in output.splitlines() if ln.strip()])

            if exit_code is None or exit_code == 0:
                status = f"✓ #{seq} ({fmt_duration(dt)}"
                if out_lines_count:
                    status += f" · {out_lines_count} lines"
                status += ")"
            else:
                self.cmd_failed += 1
                status = f"✗ #{seq} (exit {exit_code} · {fmt_duration(dt)})"

            preview = format_output_preview(output, exit_code)
            self.emit(f"            {status}", *preview)
            return

        if itype == "file_change":
            changes = item.get("changes") or []
            status = item.get("status", "completed")
            if status == "failed":
                self.emit(f"[{now_ts()}] ❌ Patch failed")
                return
            ts = now_ts()
            out: list[str] = []
            for ch in changes:
                kind = str(ch.get("kind", "update")).upper()
                rp = rel_path(str(ch.get("path", "")), self.work_dir)
                self.touched_files[rp] = kind
                badge = {"ADD": "ADD   ", "UPDATE": "EDIT  ", "DELETE": "DELETE"}.get(
                    kind, f"{kind:<6}"
                )
                out.append(f"[{ts}] ✏️  {badge} {rp}")
            if out:
                self.emit(*out)
            return

        if itype == "todo_list":
            self._render_todo_list(item.get("items") or [])
            return

        if itype == "mcp_tool_call":
            meta = self.cmd_meta.pop(item_id, None)
            dt = time.monotonic() - meta[1] if meta else 0.0
            name = meta[2] if meta else item.get("tool", "mcp")
            err = item.get("error")
            if err:
                self.emit(
                    f"            ✗ MCP {name} ({fmt_duration(dt)}): {truncate_line(str(err), 160)}"
                )
            else:
                self.emit(f"            ✓ MCP {name} ({fmt_duration(dt)})")
            return

        if itype == "error":
            msg = item.get("message") or str(item)
            self.emit(f"[{now_ts()}] ⚠️  {truncate_line(str(msg), 240)}")
            return

    def _render_todo_list(self, items: list[dict[str, Any]]) -> None:
        snapshot = [(bool(it.get("completed")), str(it.get("text", ""))) for it in items]
        if not snapshot or snapshot == self.last_todo_snapshot:
            return
        self.last_todo_snapshot = snapshot
        done_cnt = sum(1 for done, _ in snapshot if done)
        lines = [f"[{now_ts()}] 📋 Plan ({done_cnt}/{len(snapshot)}):"]
        for done, text in snapshot:
            mark = "x" if done else " "
            lines.append(f"            [{mark}] {truncate_line(text, 120)}")
        self.emit(*lines)

    def handle_non_json(self, raw: str) -> None:
        s = raw.strip()
        if not s:
            return
        # Surface stderr warnings / errors clearly without swallowing them
        self.emit(f"[{now_ts()}] ⚠️  {truncate_line(s, 240)}")

    def emit_footer(self) -> None:
        elapsed = fmt_duration(time.monotonic() - self.start_wall)
        icon = "❌" if self.turn_failed_msg else "✅"
        label = "Failed" if self.turn_failed_msg else "Done"
        parts = [
            f"{icon} {label} in {elapsed}",
            f"Commands: {self.cmd_counter}" + (f" ({self.cmd_failed} failed)" if self.cmd_failed else ""),
            f"Files touched: {len(self.touched_files)}",
        ]
        lines = [
            "============================================================",
            " | ".join(parts),
        ]

        inp = self.usage.get("input_tokens", 0)
        cached = self.usage.get("cached_input_tokens", 0)
        out_tok = self.usage.get("output_tokens", 0)
        reason_tok = self.usage.get("reasoning_output_tokens", 0)
        if inp or out_tok:
            if inp > 0 and cached > 0:
                new_in = max(0, inp - cached)
                cache_pct = f" ({int(cached * 100 / inp)}% cached, {fmt_tokens(new_in)} new)"
            else:
                cache_pct = ""
            tok_line = f"Tokens : {fmt_tokens(inp)} in{cache_pct} · {fmt_tokens(out_tok)} out"
            if reason_tok:
                tok_line += f" (reasoning {fmt_tokens(reason_tok)})"
            lines.append(tok_line)

        if self.thread_id:
            lines.append(f"Thread : {self.thread_id}")

        if self.touched_files:
            lines.append("Files  :")
            for path, kind in self.touched_files.items():
                lines.append(f"  • {kind:<6} {path}")

        if self.events_file:
            lines.append(f"RawLog : {self.events_file}")
        if self.summary_file:
            lines.append(f"Summary: {self.summary_file}")
        lines.append("============================================================")
        self.emit(*lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Format codex exec --json stream")
    parser.add_argument("--work-dir", default="")
    parser.add_argument("--events-file", default="")
    parser.add_argument("--summary-file", default="")
    parser.add_argument("--model", default="(default)")
    parser.add_argument("--effort", default="(default)")
    parser.add_argument("--tier", default="(default)")
    parser.add_argument("--sandbox", default="workspace-write")
    parser.add_argument("--resume-last", action="store_true")
    parser.add_argument("--resume-session", default="")
    args = parser.parse_args()

    raw_fh = None
    if args.events_file:
        os.makedirs(os.path.dirname(os.path.abspath(args.events_file)), exist_ok=True)
        raw_fh = open(args.events_file, "w", encoding="utf-8")

    formatter = CodexStreamFormatter(
        work_dir=args.work_dir,
        events_file=args.events_file or None,
        summary_file=args.summary_file or None,
        model=args.model,
        effort=args.effort,
        tier=args.tier,
        sandbox=args.sandbox,
        resume_last=bool(args.resume_last or args.resume_session),
    )

    try:
        for raw_line in sys.stdin:
            if raw_fh is not None:
                raw_fh.write(raw_line)
                raw_fh.flush()
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.startswith("{"):
                try:
                    ev = json.loads(stripped)
                    if isinstance(ev, dict) and "type" in ev:
                        formatter.handle_event(ev)
                        continue
                except json.JSONDecodeError:
                    pass
            formatter.handle_non_json(raw_line)
    finally:
        if raw_fh is not None:
            raw_fh.close()
        formatter.emit_footer()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
