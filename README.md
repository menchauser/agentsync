# agentsync

Local index of Claude Code, pi and Kimi desktop sessions in PostgreSQL, with automated summaries
(Claude Haiku by default), a recent-sessions page and archive search at http://127.0.0.1:8780/.

macOS only. Source session files are only ever read, never modified.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.14 for the project)
- PostgreSQL 18
- The `claude` CLI (logged in) or a custom `AGENTSYNC_SUMMARY_CMD` for session summaries. Without
  either, ingest and search still work.

The agents' session folders are read from their default locations under your home directory
(see `src/agentsync/config.py`): `~/.claude/projects`, `~/.pi/agent/sessions`,
`~/.pi/agent/claude-bridge` and `~/Library/Application Support/kimi-desktop`. Missing folders
are fine.

## Install

```bash
brew install postgresql@18
brew services start postgresql@18
createdb agentsync
uv sync
uv run agentsync migrate
```

## Configuration

Settings come from environment variables:

| Variable                      | Default                   | Meaning |
|-------------------------------|---------------------------|---------|
| `AGENTSYNC_DSN`               | `postgresql:///agentsync` | database to use |
| `AGENTSYNC_PROJECTS_DIR`      | unset                     | folder that holds your projects, e.g. `~/p` |
| `AGENTSYNC_SUMMARY_MODEL`     | `haiku`                   | model name passed to `claude --model` (and to a custom summarizer via env) |
| `AGENTSYNC_SUMMARY_CMD`       | unset                     | custom summarizer command replacing `claude` CLI (parsed with `shlex.split`, no shell) |
| `AGENTSYNC_SUMMARY_TIMEOUT_S` | `120`                     | timeout in seconds per summary call |

Sessions are grouped by project: the git root of the session's working directory, shown
relative to your home (`~/p/pet/agentsync`). With `AGENTSYNC_PROJECTS_DIR=~/p` they are
shown relative to that folder instead (`pet/agentsync`). Project names are stored at ingest
time, so after changing it run `uv run agentsync rebuild` to rename existing sessions.

Set the variables both in your shell (for the CLI commands) and in the service's plist
(see below).

Try it in the foreground first:

```bash
uv run agentsync ingest --once
uv run agentsync serve
```

Once the service runs, it summarizes the whole backlog with the configured model (Claude Haiku by
default), a few sessions every few minutes, which uses your model quota for a while after the first
install. Changing `AGENTSYNC_SUMMARY_MODEL` or `AGENTSYNC_SUMMARY_CMD` applies to future summaries
only; existing summaries are kept unless you re-run `agentsync summarize <session-id>`.

### Custom summarizer command

The built-in runner invokes `claude -p --setting-sources ""` so user/project Claude settings never
interfere with summarization. If you want to call a custom endpoint, use settings from
`~/.claude/settings.json` (such as `apiKeyHelper` or `ANTHROPIC_BASE_URL`), or run another model
provider/local LLM, set `AGENTSYNC_SUMMARY_CMD` (for example `$HOME/.local/bin/my-summarizer`).

agentsync executes the command without a shell (`shlex.split`, expanding a leading `~`), with `cwd`
set to an empty scratch directory, the condensed and redacted transcript on **stdin**, and these
environment variables:

- `AGENTSYNC_SYSTEM_PROMPT`: the summary instructions
- `AGENTSYNC_SUMMARY_SCHEMA`: the JSON Schema for the summary fields
- `AGENTSYNC_PROMPT_VERSION`: prompt version (`v1`)
- `AGENTSYNC_SUMMARY_MODEL`: configured model (or `--model` from `agentsync summarize`)

The command writes a single JSON object to **stdout** with `description`, `summary`,
`waiting_on_user`, `next_action`, and optional `model`, `cost_usd`, `input_tokens`, `output_tokens`
(a `claude --output-format json` envelope is also accepted). If `model` is omitted, agentsync
records `AGENTSYNC_SUMMARY_MODEL`. Non-zero exit codes trigger the normal retry backoff.

## Privacy

The index, the database and the web UI stay on your machine; the UI listens on `127.0.0.1` only.
Summaries are the one exception: to summarize a session, agentsync sends a condensed copy of its
transcript to Anthropic through the `claude` CLI (under your Claude account) or to whatever
endpoint your `AGENTSYNC_SUMMARY_CMD` calls. Before sending, common secret shapes are redacted
(private keys, Anthropic/OpenAI/GitHub/AWS/Slack tokens, bearer tokens, `password=`/`token=`-style
assignments), but that is pattern matching, not a guarantee: other sensitive text in your sessions
is sent as is. If you don't want transcripts to leave the machine, either leave the summarizer
unconfigured (ingest and search still work) or point `AGENTSYNC_SUMMARY_CMD` at a local model.

## Run as a background service

`launchd/agentsync.plist.template` is a launchd agent that runs `agentsync serve` at login and
restarts it if it exits. launchd expands neither `~` nor environment variables, so the template
has placeholders that you fill with absolute paths:

| Placeholder     | Value                                                          |
|-----------------|----------------------------------------------------------------|
| `@UV@`          | path to the `uv` binary                                        |
| `@PROJECT_DIR@` | this checkout                                                  |
| `@HOME@`        | your home directory (for the log file)                         |
| `@PATH@`        | a `PATH` containing `claude` (or tools your summarizer needs); your shell's `PATH` is easiest |

From the project directory, in a shell where `uv` (and `claude`, if using the built-in runner) are on `PATH`:

```bash
sed -e "s|@UV@|$(command -v uv)|g" \
    -e "s|@PROJECT_DIR@|$PWD|g" \
    -e "s|@HOME@|$HOME|g" \
    -e "s|@PATH@|$PATH|g" \
    launchd/agentsync.plist.template > ~/Library/LaunchAgents/io.github.menchauser.agentsync.plist
plutil -lint ~/Library/LaunchAgents/io.github.menchauser.agentsync.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.menchauser.agentsync.plist
```

To set any `AGENTSYNC_*` variable (`AGENTSYNC_DSN`, `AGENTSYNC_PROJECTS_DIR`,
`AGENTSYNC_SUMMARY_MODEL`, `AGENTSYNC_SUMMARY_CMD`, `AGENTSYNC_SUMMARY_TIMEOUT_S`) for the service,
add it under `EnvironmentVariables` in the installed plist with absolute paths (launchd does not
expand `~`), for example:

```bash
PLIST=~/Library/LaunchAgents/io.github.menchauser.agentsync.plist
plutil -insert EnvironmentVariables.AGENTSYNC_PROJECTS_DIR -string "$HOME/p" "$PLIST"
plutil -insert EnvironmentVariables.AGENTSYNC_SUMMARY_MODEL -string "claude-haiku-5-5" "$PLIST"
plutil -insert EnvironmentVariables.AGENTSYNC_SUMMARY_CMD -string "$HOME/.local/bin/my-summarizer" "$PLIST"
```

then `bootout` and `bootstrap` the agent so launchd rereads the file.

Logs go to `~/Library/Logs/agentsync.log`; the `/stats` page shows ingest and summary health.

Restart after pulling changes (and running `uv run agentsync migrate` if there are new
migrations):

```bash
launchctl kickstart -k gui/$(id -u)/io.github.menchauser.agentsync
```

If you move the checkout or change `PATH`, render the template again, then `bootout` and
`bootstrap` the agent.

Uninstall:

```bash
launchctl bootout gui/$(id -u)/io.github.menchauser.agentsync
rm ~/Library/LaunchAgents/io.github.menchauser.agentsync.plist
dropdb agentsync   # optional: deletes the index
```

## Commands

- `uv run agentsync migrate`: apply pending database migrations
- `uv run agentsync serve`: web UI plus the background ingest and summary loop
- `uv run agentsync ingest [--once]`: run the background ingest/summary loop without the web UI, or a single ingest pass with `--once`
- `uv run agentsync rebuild`: re-derive normalized tables from the raw archive
- `uv run agentsync summarize <session-id> [--model <name>]`: summarize one session now

## Tests

```bash
createdb agentsync_test
uv run pytest
```

The test fixture drops and recreates the schema of `AGENTSYNC_TEST_DSN`
(default `postgresql:///agentsync_test`); never point it at a database with real data.

## Third-party code

`src/agentsync/web/static/htmx.min.js` is [htmx](https://htmx.org/) 2.0.4, vendored unmodified
under the Zero-Clause BSD license. To upgrade, replace the file with a newer `htmx.min.js`.
