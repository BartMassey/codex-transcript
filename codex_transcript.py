#!/usr/bin/env python3
"""Export a Codex JSONL session as a terminal-like Markdown transcript.

This file intentionally uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass
class Entry:
    timestamp: datetime | None
    kind: str
    item: dict[str, Any]


def parse_time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        # Codex uses both seconds and milliseconds in item events.
        if value > 10_000_000_000:
            value /= 1000
        return datetime.fromtimestamp(value, timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def read_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{number}: invalid JSON: {exc.msg}") from exc
            if isinstance(value, dict):
                records.append(value)
    return records


def default_sessions_dir() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"


def resolve_session(spec: str, sessions_dir: Path) -> Path:
    candidate = Path(spec).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    if not sessions_dir.is_dir():
        raise FileNotFoundError(f"Codex sessions directory not found: {sessions_dir}")
    matches = [p for p in sessions_dir.rglob("*.jsonl") if spec in p.name]
    if not matches:
        raise FileNotFoundError(f"no Codex session matching {spec!r} under {sessions_dir}")
    if len(matches) > 1:
        listing = "\n  ".join(str(p) for p in sorted(matches))
        raise ValueError(f"session specifier {spec!r} is ambiguous:\n  {listing}")
    return matches[0]


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    chunks: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        text = part.get("text")
        if isinstance(text, str):
            chunks.append(text)
        elif part.get("type") in {"input_image", "image"}:
            chunks.append("[Image]")
    return "\n\n".join(chunks)


def collect_entries(records: Iterable[dict[str, Any]]) -> list[Entry]:
    records = list(records)
    completed: list[Entry] = []
    seen: set[str] = set()
    for record in records:
        payload = record.get("payload") or {}
        if record.get("type") != "event_msg" or payload.get("type") != "item_completed":
            continue
        item = payload.get("item") or {}
        kind = item.get("type", "")
        if kind not in {"UserMessage", "AgentMessage", "CommandExecution", "FileChange", "Extension"}:
            continue
        item_id = str(item.get("id", ""))
        if item_id and item_id in seen:
            continue
        seen.add(item_id)
        stamp = parse_time(payload.get("started_at_ms")) or parse_time(record.get("timestamp"))
        completed.append(Entry(stamp, kind, item))
    if completed:
        return completed

    # Compatibility fallback for session files predating semantic item events.
    fallback: list[Entry] = []
    for record in records:
        if record.get("type") != "response_item":
            continue
        item = record.get("payload") or {}
        stamp = parse_time(record.get("timestamp"))
        item_type = item.get("type")
        if item_type == "message" and item.get("role") in {"user", "assistant"}:
            role = "UserMessage" if item["role"] == "user" else "AgentMessage"
            fallback.append(Entry(stamp, role, item))
        elif item_type in {"function_call", "custom_tool_call", "web_search_call"}:
            fallback.append(Entry(stamp, "ToolCall", item))
    return fallback


def fence(text: str, language: str = "text") -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    # Four backticks also safely contain ordinary Markdown triple fences in output.
    marks = "`" * max(4, longest + 1)
    return f"{marks}{language}\n{text.rstrip()}\n{marks}"


def command_text(command: Any) -> str:
    if isinstance(command, list):
        if len(command) >= 3 and command[-2] in {"-c", "-lc"}:
            return str(command[-1])
        return shlex.join(str(part) for part in command)
    return str(command or "")


def file_uri(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    parsed = urlparse(value)
    return unquote(parsed.path) if parsed.scheme == "file" else value


def format_stamp(stamp: datetime | None, tz: ZoneInfo) -> str:
    if stamp is None:
        return "Unknown time"
    return stamp.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z")


def render_entry(entry: Entry, tz: ZoneInfo, include_tools: bool) -> str | None:
    item = entry.item
    when = format_stamp(entry.timestamp, tz)
    if entry.kind in {"UserMessage", "AgentMessage"}:
        text = content_text(item.get("content"))
        if not text:
            return None
        if entry.kind == "UserMessage":
            heading = "› You"
        else:
            phase = item.get("phase")
            heading = "• Codex" + (" (working)" if phase == "commentary" else "")
        return f"### {heading}\n\n*{when}*\n\n{text.rstrip()}"
    if not include_tools:
        return None
    if entry.kind == "CommandExecution":
        command = command_text(item.get("command"))
        cwd = file_uri(item.get("cwd"))
        status = item.get("status", "completed")
        code = item.get("exit_code")
        suffix = f" — {status}" + (f", exit {code}" if code is not None else "")
        output = item.get("formatted_output") or item.get("aggregated_output")
        if not output:
            output = "".join(str(item.get(k, "")) for k in ("stdout", "stderr"))
        body = f"`{command.replace('`', 'ˋ')}`"
        if cwd:
            body += f"\n\nWorking directory: `{cwd}`"
        if output:
            body += "\n\n" + fence(str(output), "console")
        return f"### • Ran{suffix}\n\n*{when}*\n\n{body}"
    if entry.kind == "FileChange":
        changes = item.get("changes") or {}
        lines = []
        for path, change in changes.items():
            action = change.get("type", "changed") if isinstance(change, dict) else "changed"
            lines.append(f"- {action}: `{path}`")
        body = "\n".join(lines) or str(item.get("stdout") or "Files changed")
        diffs = [v.get("unified_diff", "") for v in changes.values() if isinstance(v, dict)]
        patch = "\n".join(d for d in diffs if d)
        if patch:
            body += f"\n\n<details><summary>Patch</summary>\n\n{fence(patch, 'diff')}\n\n</details>"
        return f"### • Edited files\n\n*{when}*\n\n{body}"
    if entry.kind == "Extension":
        kind = str(item.get("kind", "tool"))
        query = item.get("query") or (item.get("action") or {}).get("query")
        body = str(query or item.get("action") or kind)
        return f"### • {kind}\n\n*{when}*\n\n{body}"
    if entry.kind == "ToolCall":
        name = item.get("name") or item.get("type") or "tool"
        raw = item.get("arguments") or item.get("input") or item.get("action") or ""
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            raw = json.dumps(parsed, indent=2, ensure_ascii=False)
        except (json.JSONDecodeError, TypeError):
            pass
        return f"### • Called {name}\n\n*{when}*\n\n{fence(str(raw), 'json')}"
    return None


def render(records: list[dict[str, Any]], source: Path, tz: ZoneInfo, include_tools: bool) -> str:
    meta = next((r.get("payload", {}) for r in records if r.get("type") == "session_meta"), {})
    session_id = meta.get("session_id") or meta.get("id") or source.stem
    started = parse_time(meta.get("timestamp")) or (parse_time(records[0].get("timestamp")) if records else None)
    lines = [
        "# Codex session",
        "",
        f"- **Session:** `{session_id}`",
        f"- **Started:** {format_stamp(started, tz)}",
    ]
    if meta.get("cwd"):
        lines.append(f"- **Working directory:** `{meta['cwd']}`")
    if meta.get("cli_version"):
        lines.append(f"- **Codex CLI:** `{meta['cli_version']}`")
    for entry in collect_entries(records):
        block = render_entry(entry, tz, include_tools)
        if block:
            lines.extend(["", "---", "", block])
    lines.append("")
    return "\n".join(lines)


def timezone_arg(value: str) -> ZoneInfo:
    if value.lower() == "local":
        local = datetime.now().astimezone().tzinfo
        if isinstance(local, ZoneInfo):
            return local
        # /etc/localtime usually resolves to the canonical IANA zone on Unix.
        try:
            marker = Path("/etc/localtime").resolve().as_posix().split("/zoneinfo/", 1)[1]
            return ZoneInfo(marker)
        except (IndexError, OSError, ZoneInfoNotFoundError):
            return ZoneInfo("UTC")
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise argparse.ArgumentTypeError(f"unknown time zone: {value}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", help="session JSONL path, UUID, or unique filename fragment")
    parser.add_argument("-o", "--output", type=Path, help="write Markdown here (default: stdout)")
    parser.add_argument("--sessions-dir", type=Path, default=default_sessions_dir(),
                        help="session search root (default: $CODEX_HOME/sessions or ~/.codex/sessions)")
    parser.add_argument("--timezone", type=timezone_arg, default=timezone_arg("local"), metavar="ZONE",
                        help="IANA time zone such as America/Los_Angeles, UTC, or local (default: local)")
    parser.add_argument("--no-tools", action="store_true", help="omit commands, patches, and tool activity")
    args = parser.parse_args(argv)
    try:
        source = resolve_session(args.session, args.sessions_dir.expanduser())
        markdown = render(read_records(source), source, args.timezone, not args.no_tools)
        if args.output:
            args.output.write_text(markdown, encoding="utf-8")
        else:
            sys.stdout.write(markdown)
        return 0
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
