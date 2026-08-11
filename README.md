# Codex Transcript
Bart Massey and Codex 2026

`codex_transcript.py` turns a Codex CLI session into readable Markdown. The
result keeps the rhythm of a terminal session—user prompts, Codex responses,
commands, output, searches, and file edits—while adding a timestamp to every
entry.

It can also print a one-line index of every saved session, making an old UUID
easy to find with `grep`.

## Features

- Exports a session by UUID, filename fragment, or JSONL path
- Includes session metadata and locally formatted dates and times
- Renders messages, commands, command output, patches, and tool activity
- Uses compact, terminal-sized excerpts by default
- Provides `--verbose` when the complete output and code listings are wanted
- Provides `--no-tools` for a conversation-only transcript
- Lists saved sessions in a grep-friendly, tab-separated index
- Supports current and older Codex session formats
- Uses only the Python standard library

## Requirements

- Python 3.10 or newer
- Codex CLI session files, normally stored beneath `~/.codex/sessions`

## Installation

The script has no dependencies. Clone the repository and run it directly:

```bash
git clone <repository-url> codex-transcript
cd codex-transcript
./codex_transcript.py --help
```

To make it available everywhere, install it in a directory on your `PATH`:

```bash
install -Dm755 codex_transcript.py ~/.local/bin/codex-transcript
```

If `~/.local/bin` is not already on your `PATH`, add this to your shell startup
file:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

The examples below use the installed name `codex-transcript`. Substitute
`./codex_transcript.py` when running it from the repository.

## Finding a session

List all known sessions, newest first:

```bash
codex-transcript --list
```

Each session occupies one tab-separated line containing its start time, UUID,
working directory, and first user prompt:

```text
2026-08-10 20:57:54 PDT  019feef8-407d-7242-b19d-8a8ffae49a62  /work/project  Please update this project for the new API.
```

Search by anything memorable about the session:

```bash
codex-transcript --list | grep -i 'printer'
codex-transcript --list | grep '/work/project'
codex-transcript --list | grep '019feef8-407d-7242-b19d-8a8ffae49a62'
```

`--index` and `-l` are aliases for `--list`.

## Exporting a transcript

Pass the UUID shown in the index and write the Markdown to a file:

```bash
codex-transcript 019feef8-407d-7242-b19d-8a8ffae49a62 \
  --output transcript.md
```

Without `--output`, the transcript is written to standard output:

```bash
codex-transcript 019feef8-407d-7242-b19d-8a8ffae49a62 > transcript.md
```

A direct path or any unique fragment of a session filename works too:

```bash
codex-transcript ~/.codex/sessions/2026/08/10/rollout-2026-08-10T20-57-54-019feef8-407d-7242-b19d-8a8ffae49a62.jsonl
codex-transcript 019feef8
```

If a fragment matches more than one file, the script reports the matching
paths instead of guessing.

### Compact and verbose output

Normal output abbreviates long messages, code blocks, commands, command
output, patches, and tool details. It retains the beginning and end with a
visible marker:

```text
line 7
line 8
… 42 lines, 1840 characters omitted; use --verbose …
line 51
line 52
```

Use `--verbose` (or `-v`) to retain everything:

```bash
codex-transcript SESSION_UUID --verbose --output transcript-full.md
```

Use `--no-tools` to keep only user and Codex messages:

```bash
codex-transcript SESSION_UUID --no-tools --output conversation.md
```

### Time zones

Timestamps use the computer's local time zone by default. Select UTC or any
IANA time-zone name explicitly:

```bash
codex-transcript SESSION_UUID --timezone UTC
codex-transcript SESSION_UUID --timezone America/Los_Angeles
codex-transcript --list --timezone Europe/London
```

Transcript entries look like this:

```markdown
**› You** *(2026-08-10 20:58:35 PDT)*

Can you update this project for the new API?

**• Codex** *(2026-08-10 20:58:36 PDT)*

I’ll inspect the project and identify the necessary compatibility changes.
```

## Session location

By default, sessions are discovered in `$CODEX_HOME/sessions` when
`CODEX_HOME` is set, and in `~/.codex/sessions` otherwise. A different archive
can be selected explicitly:

```bash
codex-transcript --list --sessions-dir /path/to/sessions
codex-transcript SESSION_UUID --sessions-dir /path/to/sessions
```

## Command reference

```text
usage: codex_transcript.py [-h] [-o OUTPUT] [-l]
                           [--sessions-dir SESSIONS_DIR]
                           [--timezone ZONE] [--no-tools] [-v]
                           [session]

positional arguments:
  session               session JSONL path, UUID, or unique filename fragment

options:
  -h, --help            show help and exit
  -o, --output OUTPUT   write output here instead of standard output
  -l, --list, --index   list sessions in a tab-separated one-line format
  --sessions-dir DIR    override the Codex session search directory
  --timezone ZONE       use an IANA time zone, UTC, or local
  --no-tools            omit commands, patches, and tool activity
  -v, --verbose         do not truncate long transcript content
```

## Privacy

Session files can contain prompts, command output, source code, filesystem
paths, and other sensitive material. Review a generated transcript before
publishing or sharing it.

## License

This work is made available under the "Apache 2.0 or MIT
License". See the file `LICENSE.txt` in this distribution for
license terms.
