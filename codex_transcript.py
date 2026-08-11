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
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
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


def one_line(value: str) -> str:
    """Collapse arbitrary message text into one grep-friendly field."""
    return " ".join(value.split())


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

    # Compatibility path for sessions predating semantic item_completed events.
    legacy: list[Entry] = []
    for record in records:
        if record.get("type") != "event_msg":
            continue
        payload = record.get("payload") or {}
        event_type = payload.get("type")
        if event_type not in {"user_message", "agent_message"}:
            continue
        message = payload.get("message")
        if not isinstance(message, str) or not message:
            continue
        kind = "UserMessage" if event_type == "user_message" else "AgentMessage"
        item = {"content": [{"type": "text", "text": message}]}
        legacy.append(Entry(parse_time(record.get("timestamp")), kind, item))
    if legacy:
        return legacy

    # Last-resort compatibility for response-only session files.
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


def truncate(text: str, verbose: bool, max_lines: int = 12, max_chars: int = 2_000) -> str:
    """Keep a useful head and tail, like Codex's compact terminal output."""
    if verbose:
        return text
    lines = text.splitlines()
    if len(lines) <= max_lines and len(text) <= max_chars:
        return text
    if len(lines) <= max_lines:
        marker = f"… {len(text) - max_chars} characters omitted; use --verbose …"
        half = (max_chars - len(marker) - 2) // 2
        return f"{text[:half]}\n{marker}\n{text[-half:]}"

    head_count = max_lines * 3 // 4
    tail_count = max_lines - head_count
    head = lines[:head_count]
    tail = lines[-tail_count:] if tail_count else []
    omitted_lines = max(0, len(lines) - len(head) - len(tail))
    omitted_chars = max(0, len(text) - sum(len(line) + 1 for line in head + tail))
    marker = f"… {omitted_lines} lines, {omitted_chars} characters omitted; use --verbose …"
    result = "\n".join(head + [marker] + tail)
    if len(result) > max_chars:
        half = (max_chars - len(marker) - 2) // 2
        result = f"{result[:half]}\n{marker}\n{result[-half:]}"
    return result


def truncate_markdown(text: str, verbose: bool) -> str:
    """Shorten fenced code listings while leaving ordinary prose readable."""
    if verbose:
        return text

    pattern = re.compile(r"(?ms)^(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)\n(?P<body>.*?)\n(?P=fence)[ \t]*$")

    def shorten(match: re.Match[str]) -> str:
        body = truncate(match.group("body"), False)
        return f"{match.group('fence')}{match.group('info')}\n{body}\n{match.group('fence')}"

    return pattern.sub(shorten, text)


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


def entry_heading(label: str, when: str) -> str:
    return f"**{label}** *({when})*"


def render_entry(entry: Entry, tz: ZoneInfo, include_tools: bool, verbose: bool) -> str | None:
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
        text = truncate_markdown(text.rstrip(), verbose)
        text = truncate(text, verbose, max_lines=24, max_chars=4_000)
        return f"{entry_heading(heading, when)}\n\n{text}"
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
        command = truncate(command, verbose, max_lines=6, max_chars=1_000)
        body = fence(command, "bash") if "\n" in command else f"`{command.replace('`', 'ˋ')}`"
        if cwd:
            body += f"\n\nWorking directory: `{cwd}`"
        if output:
            body += "\n\n" + fence(truncate(str(output), verbose), "console")
        return f"{entry_heading(f'• Ran{suffix}', when)}\n\n{body}"
    if entry.kind == "FileChange":
        changes = item.get("changes") or {}
        lines = []
        for path, change in changes.items():
            action = change.get("type", "changed") if isinstance(change, dict) else "changed"
            lines.append(f"- {action}: `{path}`")
        body = truncate("\n".join(lines) or str(item.get("stdout") or "Files changed"), verbose)
        diffs = [v.get("unified_diff", "") for v in changes.values() if isinstance(v, dict)]
        patch = "\n".join(d for d in diffs if d)
        if patch:
            body += f"\n\n<details><summary>Patch</summary>\n\n{fence(truncate(patch, verbose), 'diff')}\n\n</details>"
        return f"{entry_heading('• Edited files', when)}\n\n{body}"
    if entry.kind == "Extension":
        kind = str(item.get("kind", "tool"))
        query = item.get("query") or (item.get("action") or {}).get("query")
        body = str(query or item.get("action") or kind)
        return f"{entry_heading(f'• {kind}', when)}\n\n{truncate(body, verbose)}"
    if entry.kind == "ToolCall":
        name = item.get("name") or item.get("type") or "tool"
        raw = item.get("arguments") or item.get("input") or item.get("action") or ""
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            raw = json.dumps(parsed, indent=2, ensure_ascii=False)
        except (json.JSONDecodeError, TypeError):
            pass
        return f"{entry_heading(f'• Called {name}', when)}\n\n{fence(truncate(str(raw), verbose), 'json')}"
    return None


def render(records: list[dict[str, Any]], source: Path, tz: ZoneInfo,
           include_tools: bool, verbose: bool = False) -> str:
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
        block = render_entry(entry, tz, include_tools, verbose)
        if block:
            lines.extend(["", block])
    lines.append("")
    return "\n".join(lines)


def session_index_line(path: Path, tz: ZoneInfo) -> tuple[datetime, str]:
    """Return a sortable timestamp and a tab-separated summary of one session."""
    records = read_records(path)
    meta = next((r.get("payload", {}) for r in records if r.get("type") == "session_meta"), {})
    session_id = str(meta.get("session_id") or meta.get("id") or path.stem)
    started = parse_time(meta.get("timestamp")) or (parse_time(records[0].get("timestamp")) if records else None)
    prompt = ""
    for entry in collect_entries(records):
        if entry.kind == "UserMessage":
            prompt = content_text(entry.item.get("content"))
            if prompt:
                break
    fields = [
        format_stamp(started, tz),
        session_id,
        one_line(str(meta.get("cwd", ""))),
        one_line(prompt),
    ]
    # Missing dates sort last, while the rendered value remains explicit.
    sort_time = started or datetime.min.replace(tzinfo=timezone.utc)
    return sort_time, "\t".join(fields)


def render_index(sessions_dir: Path, tz: ZoneInfo) -> str:
    if not sessions_dir.is_dir():
        raise FileNotFoundError(f"Codex sessions directory not found: {sessions_dir}")
    summaries = [session_index_line(path, tz) for path in sessions_dir.rglob("*.jsonl")]
    summaries.sort(key=lambda row: row[0], reverse=True)
    return "".join(line + "\n" for _, line in summaries)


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
    parser.add_argument("session", nargs="?", help="session JSONL path, UUID, or unique filename fragment")
    parser.add_argument("-o", "--output", type=Path, help="write Markdown here (default: stdout)")
    parser.add_argument("-l", "--list", "--index", action="store_true", dest="list_sessions",
                        help="list sessions as date, UUID, directory, and first prompt (tab-separated)")
    parser.add_argument("--sessions-dir", type=Path, default=default_sessions_dir(),
                        help="session search root (default: $CODEX_HOME/sessions or ~/.codex/sessions)")
    parser.add_argument("--timezone", type=timezone_arg, default=timezone_arg("local"), metavar="ZONE",
                        help="IANA time zone such as America/Los_Angeles, UTC, or local (default: local)")
    parser.add_argument("--no-tools", action="store_true", help="omit commands, patches, and tool activity")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="do not truncate long messages, command output, patches, or tool details")
    args = parser.parse_args(argv)
    try:
        sessions_dir = args.sessions_dir.expanduser()
        if args.list_sessions:
            if args.session:
                parser.error("session cannot be used with --list")
            output = render_index(sessions_dir, args.timezone)
        else:
            if not args.session:
                parser.error("session is required unless --list is used")
            source = resolve_session(args.session, sessions_dir)
            output = render(read_records(source), source, args.timezone, not args.no_tools, args.verbose)
        if args.output:
            args.output.write_text(output, encoding="utf-8")
        else:
            sys.stdout.write(output)
        return 0
    except (OSError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
