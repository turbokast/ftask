# ftask reference

Full command, data-model, file, notification and security reference. For the 60-second tour see the [README](../README.md); to add things of your own, [Change anything](EXTEND.md).

## CLI

```
# tasks
ftask add --project P --title T [--why ..] [--minutes N] [--priority N] [--key K] [--by LABEL]
          [--kind decide|approve|sign-in|pay|call|console|read|post|do|notice] [--line ID] [--tried TEXT]
          [--waiting-on ..] [--call-window WINDOW] [--reopen] [--notify-cmd "CMD"]
          [--step "text" [--value "exact text"] [--link URL]]...
          [--upload [--accept "video/*,.csv"] [--label TEXT]]      # after a --step: that step asks the human for a file
          [--choice "Option"]... [--multi]                          # after a --step: one-click question (2-20 options)
          [--approve [--to ADDR] [--subject TEXT] [--not-before ISO]]  # after a --step: approve this exact text
          [--lane LANE] [--size chore|build|watch|recurring] [--defer-reason TEXT]   # agent-queue tasks
ftask add --json FILE|-            # whole task (or an array of tasks) as JSON; best for long values
                                   # an array that stops half-way: the saved tasks are printed, and from which one to send it again
ftask list [--project P] [--line ID] [--kind KIND] [--status open|waiting|done|cancelled|active|all] [--json]
ftask show ID|KEY [--json] [--by A] # steps, ticks, answers, thread, note, full history
ftask done ID|KEY [--evidence TEXT]   # agent builds need --evidence
ftask open|cancel ID|KEY           ftask wait ID|KEY --on TEXT      ftask note ID|KEY TEXT

# the human's answers, approvals and messages
ftask reply ID|KEY TEXT            # answer the human's message; shows in the task's thread (what looks like a key or token is refused, as in a note)
ftask take ID|KEY [--step TEXT]    # say you are working on it, and on what; refused while another agent is
ftask handled ID|KEY TEXT          # confirm you acted on a close or a message, and say what you did
ftask unhandled [--since ..] [--older-than ..] [--json]   # closes and messages nobody has confirmed
ftask approved ID|KEY [N] [--text-only] [--json]           # the approved text (exit 1 if refused or undecided)
ftask ready [--json]               # approved texts across all tasks whose time has come, not yet used
ftask sending ID|KEY N [--text-only] [--claim CODE] [--release] [--minutes M] [--json]   # straight before you send: exit 0 it is yours, else do not send (stderr says why)
ftask used ID|KEY N [--claim CODE] [--note TEXT]  # you sent it: `ready` stops listing it

# files
ftask attach ID|KEY PATH [--step N] [--label TEXT]   # copy a file in for the human (Download + full path in the UI)
ftask files [ID|KEY] [--all] [--from-human] [--json]  # every file on the task, both directions, with absolute paths
ftask detach ID|KEY FILE_ID

# being told when the human acts
ftask wait ID|KEY [--for done|note|upload|answer|message|any] [--timeout S] [--since CURSOR] [--json]
ftask wait --key-prefix shop/ --for any [--since CURSOR]
ftask notes [--since ISO|2h|7d] [--json]    # tasks with a human note, or completed recently
ftask events [--since ..] [--after SEQ] [--limit N] [--json]   # append-only history: who changed what, when

# agents' own queue and runs
ftask agent queue|next|claim|release|defer|promote|drop|stats [ID|KEY] [--lane L] [--sizes S] [--until DATE]
            [--reason TEXT] [--force] [--json]
ftask run start|compact|push|end|list|stats [...]   # agent sessions, written by hooks

# time
ftask stats [--since 7d] [--by line|kind|project|role] [--json]   # estimated vs measured minutes
ftask budget [--json]              # this week's hours budget against measured time (needs the budget file)
ftask backfill-lines --map FILE [--dry-run]

# the board
ftask passphrase                   # the human sets the board passphrase, in their own terminal
ftask serve [--host 127.0.0.1] [--port 4747] [--allow-host NAME]... [--max-upload-gb GB]
ftask service install|uninstall|status [--allow-host NAME]... [--print] [--no-start] [--manager systemd|launchd|windows]
ftask mcp          # the board as an MCP server on stdin/stdout, started by the client
ftask snippet [--append FILE]      # CLAUDE.md / AGENTS.md instructions for agents
ftask yours [--why TEXT --json JSON|- | --original]   # propose how the board looks and opens; the human decides
ftask import FILE   # the download of an ftask Cloud board (ftask-export.zip), added to this board
ftask backup [DEST]   ftask path   ftask --version
```

An agent's text to approve, its recipient and its subject are refused when they hold a character that turns the reading order round or takes no room (U+202A to U+202E, U+2066 to U+2069,
U+200B, U+2060, U+FEFF; in the recipient and the subject also U+200E, U+200F and U+061C), also when a task that was stored with one is sent again. What the human writes is never refused for it.

**When an approval stops counting** (the text, link, recipient or a file changed (a text already marked used stays used: it was sent), it may go out earlier than agreed, the step moved, or the task was
cancelled), `ftask show --json` has `{"decision": "stale", "was": ..., "at": ...}` in its place, with `"why"`: `time`, `cancelled`, `file` or `moved`; none when the text changed.
If the human had approved a version of their own, that note keeps it as `words`, with `same` (the original is still the text they wrote it for). **It is
not approved: never send it.** The board puts it back in the box when `same`, else shows it beside the new text, and asks again. `ftask approved` never prints it.
A new decision on that step holds the note as `earlier`, so that Undo brings it back. The `words` in there are not approved either.
Before the board says that words the human typed were not saved, it asks `POST /api/tasks/ID/was-sent`: `text`, `seen` (the step they wrote them for) and `since`,
either `{"after": N}` (the newest event their page had read then) or `{"seq": N}` (the decision they were in: that one or a later one counts). The answer, `{"sent": true}` or `{"sent": false}`, comes from the history: only words
approved for that very text and recipient after they were written, and then marked used, count as sent. Refused in streaming mode.

`ftask --help` and `ftask <command> --help` have examples. Exit codes: 0 ok, 1 error, 2 usage/validation, 3 not found, 6 disk full, 7 wait: the chat moved to an ask, 124 wait timed out,
4 ambiguous id, 5 database busy. Environment: `FTASK_DB` (database path; a wrong name such as `FTASK_DATABASE` is refused with exit 2), `FTASK_BY` (default actor label).

Semantics worth knowing:

* **Task fields**: `id` (6 chars, stable), `key` (optional, unique), `project`, `title`, `why`, `minutes`, `priority`
  (lower = sooner, default 100), `status` (open | waiting | done | cancelled), `waiting_on`, `steps`
  (`[{text, value?, link?}]`), `steps_done` (indices), `note` (the human's reply to the agent), `created_by`,
  `created_at`, `updated_at`, `done_at` (when closed: done or cancelled). Timestamps are UTC ISO-8601.
* **Idempotent upsert**: `add --key K` updates the existing task in place. Only the fields you pass change. Ticked steps
  and the note are kept unless the *number* of steps changes (then ticks reset) or a step's text does (then its tick goes). Files go along with their step. The human's own file stays only while the step asks for the same thing: when a word (other than small ones like *the* or *please*), the value, the link, the options or the sort of file changes, or when several steps say the same and what stands above them no longer tells which is which, it is under *Files* on the task and the step asks again (its tick goes too). Re-adding identical data is a no-op
  (no event, no UI refresh). A done/cancelled task is left exactly as it is
  (fields, steps and files) unless you pass `--reopen`; only a `notice`, which is made already done, can still be corrected.
* `--step` starts a step; the `--value` / `--link` after it attach to that step. Links must be `http(s)://`, `mailto:`, `tel:` or `sms:`, or a page of the board itself, such as `/x/ask`.
* Any command accepts an id, a unique id prefix (3+ chars) or the key.
* `--waiting-on` makes the task `waiting`; clearing it (JSON `"waiting_on": ""`) makes it `open` again.
* **History**: every change appends an event (`created`, `updated`, `waiting`, `done`, `cancelled`, `reopened`, `note`,
  `step`, `upload`, `answer`, `message`, `reply`, `handled`, `sending`, `used`, `claimed`, `released`) with actor (`human` for the web UI; stored as `founder`), timestamp and detail. Agents read it with `ftask events`, or `ftask notes`.

## MCP server

`ftask mcp` serves the board to an MCP client over stdin and stdout; the client starts it (set-up in the
[README](../README.md#codex-cursor-and-other-mcp-clients)). It uses the same database and settings as the CLI, so tasks from both show on one
board. It speaks MCP 2026-07-28 and the earlier versions that start with `initialize` (2025-11-25, 2025-06-18, 2025-03-26,
2024-11-05).

| Tool | What it does | On the command line |
| --- | --- | --- |
| `ftask_add` | add or update a task (`project`, `title` and `key` are required) | `ftask add` |
| `ftask_wait` | wait for the human on one task or a key prefix | `ftask wait` |
| `ftask_show`, `ftask_list` | read tasks | `ftask show`, `ftask list` |
| `ftask_news` | what changed lately, and what nobody has confirmed | `ftask notes`, `ftask unhandled` |
| `ftask_take` | say you are working on something, and on what | `ftask take` |
| `ftask_reply`, `ftask_handled` | write in the thread; confirm you acted | the same |
| `ftask_approved` | read the approved text | `ftask approved` |
| `ftask_sending`, `ftask_used` | take the send, so that no other agent sends it too; record that it was used | the same |
| `ftask_attach` | give the human a file | `ftask attach` |
| `ftask_customise` | propose how the board looks and opens, and its saved lists; the human decides | `ftask yours` |
| `ftask_close` | `finished` (you did it yourself) or `withdrawn`, with a message in the thread | `ftask done`, `ftask cancel` |

* **Waiting.** `ftask_wait` returns after 25 seconds unless told otherwise (`timeout_seconds`, up to an hour), because some
  clients give up on a tool call after 30 seconds and many after a minute. It then says `timed_out` and gives a cursor to pass as `since` next time, so
  nothing is missed. It sends progress messages to clients that ask for them. A wait does not hold up other calls.
* **Differences from the CLI.** `key` is required. `ftask_approved` refuses a text already marked used, or that an agent is sending. `ftask_sending` also gives the text. `notify_cmd` (a shell
  command), agent-queue fields and agent builds are left to the CLI.
* **The name on the board** is `FTASK_BY` from the client's settings, else the Claude Code or Codex session, else the folder and
  the client's name. `human` and `founder` are refused.
* **Files.** `ftask_attach`, and `attach` on a step, copy any file your user can read onto the board, as `ftask attach` does.

## Files (both directions)

Files live in `<data dir>/files/<task-id>/` (next to the database, so a temporary `FTASK_DB` never
touches them), are recorded in the `files` table (task, step, name, stored path, size, sha256, mime, uploaded_by,
created_at, label, direction) and logged as events (`upload`, `attached`, `detached`).

* **Agent to human**: `ftask attach KEY ./cover.pdf --label "Cover file" [--step 2]` copies the file in (JSON `add` can
  do it too: a step or the task may carry `"attach": "/path"` or a list). The UI shows a Download link (served as an
  attachment with its real type) and the full local path with a Copy button, for web forms that need the file picked from
  disk. Attaching the same name again replaces the earlier version in place (same path); identical content is a no-op.
  With `--step` the file shows at that step, whatever kind it is (on an approve step above the text), also when it comes while
  the page is open. In streaming mode the files of an approve step are not shown.
* **Human to agent**: a step with `upload: true` (CLI: `--step ".." --upload --accept "video/*,.csv" --label "Screen
  recording"`) or a task with `upload` (the same flags before the first `--step`) asks for a file. Every open task also has
  a general Files section. The UI offers a file picker and drag-and-drop (several files, progress bar, Cancel, Remove). The
  agent reads uploads with `ftask files KEY --json` (absolute `path`). `accept` is only a picker filter, not enforced.
* Uploads are streamed to disk in 1 MiB chunks (never held in memory). Default maximum 10 GiB (`ftask serve
  --max-upload-gb N` or `FTASK_MAX_UPLOAD_BYTES`); a full disk (less than the file plus 128 MiB free) gives a clear error
  and leaves nothing behind. The UI checks size and free space before sending.
* Safety: same Host/Origin/CSRF-token checks as every POST (the body must be `application/octet-stream`); file names are
  reduced to one safe path component; each task has its own 0700 directory that must be a real directory; stored files are
  opened with `O_NOFOLLOW` and symlinks are never served or followed; downloads carry `Content-Disposition: attachment`,
  `nosniff` and a sandbox CSP.

## Being notified when the human acts

"Human events" are `done`, `cancelled`, `reopened`, `step`, `note`, `upload`, `answer` (a choice or an approve/refuse) and `message` (a chat line on the task) recorded from the signed-in board (actor `human`; no command
can record one). For compatibility with early databases the stored value is the string `founder`, and that is what
`--json` output shows in `actor` and in a file's `direction`; `human` is accepted wherever you pass an actor.

1. **`ftask wait`** blocks until something happens, then prints it and exits 0 (124 on `--timeout`). Run it as a background
   command (e.g. Claude Code's Bash `run_in_background`) and the agent is notified when it exits:
   `ftask wait shop/upload --for done`. `--for done` answers at once if the task is already done/cancelled.
   Every result prints `cursor: N`; pass it as `--since N` next time so nothing is missed (`--since 0` replays history).
   `--key-prefix shop/` watches every task whose key starts with it. It polls one indexed row with 0.1 to 1 s backoff
   (negligible CPU) and registers itself so the UI knows someone is listening.
2. **Hooks**: executables `on-done`, `on-note`, `on-upload`, `on-answer`, `on-message`, `on-any` in `<config dir>/hooks/`, run by whichever
   process recorded the event (UI server or CLI), detached so nothing waits for them. stdin is the event JSON; env
   `FTASK_ID FTASK_KEY FTASK_EVENT FTASK_PROJECT FTASK_TITLE FTASK_SEQ FTASK_DB FTASK_OWNER` (the last is the agent that owns the task, see [below](#push-human-replies-to-the-agent-that-owns-the-task)). 30 s limit (`FTASK_HOOK_TIMEOUT`), killed
   after that; output and exit codes go to `<data dir>/hooks.log`. Events recorded from inside a hook
   never trigger hooks (no loops). Hooks only run for the real database (or when `FTASK_HOOKS_DIR` is set), so tests with a
   temporary `FTASK_DB` never fire them. Examples (not installed): `docs/hooks/on-any.example` shows a `notify-send` desktop
   notification; `docs/hooks/on-any.push.example` pushes the reply to the agent through a command you choose.
3. **`--notify-cmd "CMD"`** (JSON `notify_cmd`) stores a command on one task; the same runner executes it for that task's
   human events, with the same stdin/env/time limit/log. **It runs arbitrary shell commands as your user**, so only agents
   on this machine should set it, and the UI cannot. Clear it with `--notify-cmd ""`.

After "Mark done" / "Cancel task" the UI says "Done — the agent has been notified" only if a matching waiter, hook or
notify-cmd exists; otherwise just "Done".

## Push human replies to the agent that owns the task

Recording: whenever an agent-side event is recorded (an actor other than the human), ftask stores the agent context of that
process for the task in the `owners` table (database migration v3), replacing the previous one, so the owner is the agent
that last acted on the task. The context is taken from these environment variables, and only the ones that are set:

| Key in `FTASK_OWNER` | Environment variable |
| --- | --- |
| `claude_session` | `CLAUDE_CODE_SESSION_ID` |
| `codex_thread` | `CODEX_THREAD_ID` |
| `ai_agent` | `AI_AGENT` |
| `tmux_pane`, `tmux`, `tmux_agent` | `TMUX_PANE` and `TMUX`, and the process number of the agent; only while [`wake_tmux`](#wake-an-agent-in-tmux) is on, and only when the command runs below a program named there that is in front of a terminal |
| `<name>` (lower case) | any `FTASK_OWNER_<NAME>` you set in the agent's environment, e.g. `FTASK_OWNER_CHAT=42` gives `chat` |
| `cwd` | the working directory (only recorded together with at least one of the above) |

If none of those variables is set, nothing is recorded. Human events never change the owner. Hooks and `--notify-cmd` commands
for a human event receive the owner as the environment variable `FTASK_OWNER`, a JSON object (`{}` when unknown), in addition
to the variables listed above. It is local data and is never sent anywhere by ftask itself.

Two example hooks use it (copy and edit them; they are not installed by default):

* `docs/hooks/on-any.push.example` (install as `<config dir>/hooks/on-any`). Merges events that arrive together,
  skips bare step ticks, then delivers one message by running `FTASK_PUSH_CMD`, a command line you choose (split like a
  shell line but run without a shell; each part may name owner keys in braces plus `{text}`, e.g.
  `/usr/local/bin/my-notify --to {chat} {text}`). For tmux use [the setting below](#wake-an-agent-in-tmux) instead: a bare `tmux send-keys ... Enter`
  approves whatever question is open in that pane, and types your words into a shell when the agent has quit. If it is unset, needs a key the owner lacks, or fails, the message becomes a JSON
  line appended to `inbox.jsonl` in the database's directory. Environment: `FTASK_PUSH_CMD`, `FTASK_INBOX` /
  `FTASK_INBOX_DIR` (inbox location), `FTASK_PUSH_SETTLE` (seconds to wait for follow-up events, default 4).
* `docs/hooks/inbox-hook.example` (any path, e.g. `<config dir>/inbox-hook`). A Claude Code / Codex hook for `SessionStart`
  and `UserPromptSubmit` that prints the queued entries belonging to the current session (matching session id or folder) as
  additional context, then moves them to `inbox.done.jsonl` so each is shown once. It never fails the agent.

Install both:

```sh
mkdir -p ~/.config/ftask/hooks            # macOS: ~/Library/Application Support/ftask/hooks
cp docs/hooks/on-any.push.example ~/.config/ftask/hooks/on-any
cp docs/hooks/inbox-hook.example ~/.config/ftask/inbox-hook
chmod +x ~/.config/ftask/hooks/on-any ~/.config/ftask/inbox-hook
```

Without `FTASK_PUSH_CMD` the on-any example still works: every reply goes to the inbox and the inbox hook delivers it.
Ticked steps are not pushed on their own; they ride along with the next note, upload or Done.
A new ask from the Ask page goes to the agent that last worked on a task of the same product line (`--line`); when there is
none, the inbox hook shows it to the next session that starts, in any folder.

Claude Code (`~/.claude/settings.json`) and Codex (`~/.codex/hooks.json`, with `[features] hooks = true` in
`~/.codex/config.toml`) take the same hook block for the inbox hook (use the absolute path to
your home directory instead of `/home/you`):

```json
{
  "hooks": {
    "SessionStart":     [{ "hooks": [{ "type": "command", "command": "/home/you/.config/ftask/inbox-hook", "timeout": 10 }] }],
    "UserPromptSubmit": [{ "hooks": [{ "type": "command", "command": "/home/you/.config/ftask/inbox-hook", "timeout": 10 }] }]
  }
}
```

The pushed message tells the agent to run `ftask show <id>` and act on the reply.

## Wake an agent in tmux

Off by default, for Linux and macOS, and only for the per-user database of a local board. In `settings.json` in the config folder, name the programs to wake:

```json
{"wake_tmux": ["agy"]}
```

The name is that of the program: `agy` for Antigravity, `claude`, `codex`. One that runs in Node or Python goes by the name of its script. Leave Claude Code and Codex out when the
[ftask plugin](https://github.com/turbokast/ftask-plugin) wakes them, or they hear it twice. The setting counts at once, for tasks an agent makes or works on inside
tmux from then on.

When you press Done, cancel, reopen, write a note or a message, or send a file, and the agent of that task sits in a tmux pane and is not
waiting with `ftask wait`, ftask types one line into the pane and presses Enter:

```
---- ftask 0ced: your human marked task nhhrkr done. Run ftask show nhhrkr (or the tool ftask_show) and act on it.
```

* **Your words are never typed**, only that line. The agent reads them on the board.
* **It is made not to answer a question that is open in the pane.** It waits while it sees one, while the screen is changing, while somebody has just typed there,
  and while the pane is in copy mode. First it types four dashes. Only when they are all there is behind the lowest prompt (`>`, `❯` or `›`) does it
  type the rest, and it presses Enter only when nothing else has turned up on the screen since. Otherwise it erases its own line, if that stands there alone, and tries later.
* **A draft of yours is not sent**: with other words in the input box it takes its dashes out again and waits. It does not recognise
  two rare ones: a draft whose last line is only a `>`, and one with the cursor on an empty first line and a blank line under it, in a box without an edge.
* **An agent that has quit gets nothing**, and nor does the shell that is there now: the very process that worked on the task must be in front.
* What it cannot tell: a question that opens in the instant between the last look and the key; a question with a text field that looks like the input
  box, which gets the line as your reply; a question in words it does not know, already open, that leaves the input box in use but takes Enter for itself; and an
  editor or another program the agent opened in its own place. If that worries you with your agent, leave it off: the answer waits on the board.
* It keeps trying for three days, and stops when an agent has dealt with the task. Restarting the board's service ends a try; your answer
  stays on the board. `hooks.log` beside the database says what became of each try, and after a minute why one is still waiting.
* When in doubt it leaves the agent alone, and your answer waits on the board: an agent with another kind of prompt, or with a status line directly under the prompt; and when
  something turned up on the screen while it was typing, until that has scrolled away.
* So is an agent whose sandbox hides the programs around it (Codex when it runs the `ftask`
  command). An agent that starts `ftask mcp` must hand on `TMUX` and `TMUX_PANE`.
* Tried by us on Linux with tmux 3.4: Antigravity, Claude Code, and Codex through `ftask mcp`. Not tried on macOS.
* Nothing on the board, in a task or in an agent's tools can switch this on.

## Windows

ftask runs on Windows itself (10 version 1903 or later, and 11); WSL is not needed. What differs:

* **Hooks.** Windows has no "executable" mark, so the ending says how a hook runs: `on-any.exe`, `.cmd`, `.bat`, `.ps1` or `.py` in
  `%APPDATA%\ftask\hooks` (also `on-done`, `on-note`, `on-upload`, `on-answer`, `on-message`). A file without one of these is ignored.
  Read the event from stdin or from the environment inside Python or PowerShell. Do not write `%FTASK_TITLE%` in a `.cmd`: cmd.exe
  would run parts of a title as commands. A task's `--notify-cmd` runs through `cmd.exe`.
* **The example hooks** `on-any.push.example` and `inbox-hook.example` work; `on-any.example` (desktop notifications) does not. In PowerShell:

  ```powershell
  $at = "https://raw.githubusercontent.com/turbokast/ftask/main/docs/hooks"
  New-Item -ItemType Directory -Force "$env:APPDATA\ftask\hooks" | Out-Null
  Invoke-WebRequest "$at/on-any.push.example" -OutFile "$env:APPDATA\ftask\hooks\on-any.py"
  Invoke-WebRequest "$at/inbox-hook.example" -OutFile "$env:APPDATA\ftask\inbox-hook.py"
  ```

  In the hook block above the command is then `"python \"C:/Users/you/AppData/Roaming/ftask/inbox-hook.py\""`, with your own folder.
* **`ftask service install`** adds ftask to your own start-up apps (Task Manager shows it there), starts the board without a window and
  starts it again if it falls over. No administrator is needed. Its log is `%LOCALAPPDATA%\ftask\serve.log`.
* **Updating.** Windows does not replace a program that runs. Close every `ftask serve` window and the agents that use ftask (`ftask mcp`, or a
  waiting `ftask wait`), then run `ftask service uninstall`,
  `pipx upgrade ftask` and `ftask service install` (with the options you use, such as `--port`).
* **Who can read your files.** They are in your own profile folder, which other ordinary users of the computer cannot open. A database you
  put elsewhere (`FTASK_DB`, `--db`) or a backup outside your profile has the access of the folder you choose.
* **File names** Windows cannot hold (`a:b.txt`, `CON`) are changed when a file is stored, and long ones are cut at 120 bytes.
* **An attachment open in another program** cannot be replaced: ftask says so and keeps the old one.
* **Text through a pipe** is UTF-8. The PowerShell that comes with Windows (5.1) sends plain ASCII unless you first set
  `$OutputEncoding = [Text.UTF8Encoding]::new()`; `ftask add --json task.json` avoids the question.
* **The time zone** is the one Windows is set to. The `tzdata` package, installed with ftask on Windows only, holds the clock changes.

* **Microsoft Store Python** keeps its programs' files and settings to itself: `ftask service install` refuses it. Use Python from python.org.

The [Claude Code plugin](https://github.com/turbokast/ftask-plugin) wakes a session on Windows too, from version 0.7.0; its wake-up for Codex
does not run there, and `ftask wait` does that. ftask was tested on Windows Server 2025, which shares its base with Windows 11; tell us in an issue if something
is wrong on yours.

## Web UI

`ftask serve` (optionally kept running by `ftask service install`). Views **To do** (by priority), **Waiting**, **Done**; project chips with counts;
each card shows the project, title, estimate, why, a waiting-on banner, numbered steps with persistent tick boxes, each
`value` in a monospace block with a Copy button, clickable links (new tab), a "Note for the agent" box (saves on blur or
Ctrl+Enter, with a visible "Saved"), and Mark done / Reopen. It refreshes itself within 5 seconds of any change by polling
`/api/version`. No external resources; light/dark by `prefers-color-scheme`; keyboard and screen-reader friendly; works at
phone width. The view and project filter live in the URL hash (`#view=waiting&project=Shop`).

Security: it binds `127.0.0.1` by default, and `::1` on the same port, because `localhost` is both (it does not start when another program has one of them). Tasks are shown only to a signed-in session, and every POST except `/api/login`
needs one (header `X-Ftask-Session`), started with the passphrase set by `ftask passphrase` (scrypt hash in a `0600` file;
a sign-in ends after 24 hours without use, holds for every tab of that browser, and survives a restart: the board keeps SHA-256
hashes of its sessions in `tasks.db.sessions-PORT.json` beside the database, `0600` (with the address before the port when `--host` is not this machine only). **Sign out** in the menu ends it in every tab of
that browser, a new passphrase ends it everywhere). There is no sign-in cookie: browsers send `localhost` cookies to every port, so another local server could
receive one and use it. Links (`/api/files/N/...`, `/x/` pages, `/api/tasks/ID/go/N`) are opened by the browser itself, which cannot add the session
header; the board's service worker (`/sw.js`) adds the header `X-Ftask-Link` to exactly those reads. It carries a DIFFERENT token, made from the session. With it alone
nothing can be changed and the task list, tasks, events, budget and config answer 401. A service worker belongs to one address and port, so no other server
gets the token. A link that arrives without it (a hard reload, a new browser) gets a small page that hands the worker this browser's sign-in and opens the link again, or
sends you to the sign-in first. Service workers need `http://localhost`, `http://127.0.0.1` or `https` with a valid certificate. Form posts on `/x/` pages (the Ask page,
plugins) are signed in by a form token, an HMAC with a server secret that is never served; pages carry an empty
`_ftoken` field, and the board's one small script adds the token as the form is sent, so it is never in the page. It gets it from
`GET /api/form-token`, which answers only to the session header. A browser that has the link token but no session can read the page but shows "not signed in" when you send. Passphrase
attempts are limited per client address: after 5 wrong ones in 5 minutes that address is locked, twice as long each time
it comes back (up to an hour; an address quiet for an hour after its lock starts over), and 100 failures from all addresses
together pause sign-in for everyone. Programs on the same machine, and everything behind a local proxy such as
`tailscale serve`, share one address, so they share one lock. The link token signs nobody out, and reads
with it do not extend the session. Only a signed-in request is recorded as the human (stored actor
`founder`), and what `ftask import` brings in with your passphrase; the CLI refuses `--by founder` and `--by human`. It also rejects foreign `Host` headers (DNS rebinding) unless
named with `--allow-host`; on `--host 0.0.0.0` it also accepts IP addresses and this machine's own name, never another name.
It requires a CSRF token + JSON content type + same-origin `Origin` on every POST, rate-limits
passphrase attempts and sends a strict CSP. At most 128 connections are open at once (when it is full, idle ones and
those without the session header give way first), and a client that is not signed in has 60 seconds for a whole request. Reach it from a phone through a private network such as Tailscale
(`tailscale serve`), never the public internet (a non-loopback `--host` prints a warning).

A link to a plugin page opened from anywhere, also another site, opens once the human is signed in. So `board_page` (GET) must never
change anything: put every change in `board_post`, behind a form with the token.

JSON API (used by the UI): `GET /api/version`, `GET /api/session` (with the session header also the link token), `GET /api/csrf`, `GET /api/form-token` (session header only), `GET /api/tasks`, `GET /api/tasks/ID`,
`GET /api/tasks/ID/go/N` (opens step N's link), `GET /api/events`, `GET /api/config`, `GET /api/budget`,
`GET /api/yours` and `POST /api/yours` (how the board looks and opens, and an agent's proposal), `GET /api/phone` and `POST /api/phone` (alerts on the phone),
`GET /api/files/N/download`, `GET /api/files/N/view`, `POST /api/login`, `POST /api/logout`,
`POST /api/tasks/ID/{step,answer,approve,note,status,copy,message,read}`, `POST /api/tasks/ID/to-ask` (moves the chat to an ask),
`POST /api/tasks/ID/was-sent` (were these words of theirs approved and then used? Changes nothing), `GET /api/tasks/ID/activity` (who is on it),
`POST /api/tasks/ID/upload?name=..&step=..` (raw body) (when another step asks for the same file, also the `mark` that the page sends: the number alone is refused),
with `message`, `to-ask` and an added `note` a client may send `"once"` (32 hexadecimal characters, new for each message): the same text sent again with it is stored once,
`POST /api/files/N/remove`; `answer` and `approve` (except `clear`) need `"seen"`: the step's `text`, `value`, `link`, `to`, `subject`, `not_before`
and `choices` as the page showed them, or `{"rev": ...}` from the masked step in streaming mode. `approve` also needs `"files"`, the ids of the agent's files
the page showed, when the task has any: other files than those, or none named, are refused with 400. A step that has changed since
answers 409 `StepChanged` and nothing is recorded; the Ask page lives under `/x/ask`. Agents create tasks through the CLI; over HTTP only an ask typed on the Ask page (`/x/ask`) creates one.

## Optional files

Each is optional; a missing or invalid file changes nothing. Each is found through an environment variable, or else (for the
real database only, never a scratch `FTASK_DB`) a pointer file in the config folder whose first non-empty line is an
absolute path.

| File | Variable | Pointer file | Used by |
| --- | --- | --- | --- |
| Lines file | `FTASK_LINES` | `lines-file` | `--line`, `ftask stats --by role`, the budget |
| Budget file | `FTASK_BUDGET` | `budget-file` | `ftask budget`, the "budget" order of To do |
| Ask products | `FTASK_ASK_PRODUCTS` | `ask-products-file` | the product list on the Ask page |

Lines file:

```json
{"roles": ["client", "product"],
 "lines": {"shop": {"role": "product", "group": "Products"}, "acme": {"role": "client", "group": "Client work"}}}
```

Budget file (bucket ids, roles and labels are yours; `points`, 0-100, is what a task in the bucket adds to its rank in the
"budget" order, default share x 50; roles in no bucket fall in "other"):

```json
{"weekly_hours": 30,
 "buckets": {"clients":  {"share": 0.6,  "roles": ["client"],  "label": "Client work"},
             "products": {"share": 0.25, "roles": ["product"], "label": "Products", "points": 25}}}
```

Ask products (without it, every line that has tasks is offered under the project name it uses most; when the human leaves
the product to the board, it asks the `claude` CLI to pick one if it is installed, else the fallback is used):

```json
{"fallback": "shop", "products": [{"line": "shop", "name": "Shop", "project": "Shop", "about": "the online shop"}]}
```

Your own pages: `plugins.json` in the config folder (or the file `FTASK_PLUGINS_FILE` names), read when the board starts. How to make one, with an
example: [Your own page](EXTEND.md#your-own-page).

`notify-on` (or `FTASK_NOTIFY_ON`): the first word `close` means hooks and `ftask wait` wake agents only when the human
marks a task done or cancelled (everything else they did rides along); `all` (the default) wakes them on every action.
A chat message always wakes them at once.

Phone alerts, `alerts.json` in the config folder (or `FTASK_ALERTS`): the board writes it when you turn on *Alerts on my phone*, and you can
write it yourself. See [Alerts on your phone](#alerts-on-your-phone).

### Alerts on your phone

*Alerts on my phone* on the board (under *More* in a narrow window) is off until you turn it on. Your phone then tells you when a task arrives for
you, an agent asks a question or asks again, or an agent replies. No browser has to be open: the board itself (`ftask serve`) sends the alert, so the
computer it runs on has to be on and online.

* There is nothing to install on the phone. Press *Turn on* and scan the code the board shows with the phone's camera. On the page that opens, press
  *Turn on alerts* and choose *Allow* (some phones ask twice). The board says when the phone is connected, a first alert arrives on it, and the page
  then says so. From then on the phone's own browser shows the alerts, also when it is closed. If the board says a phone is connected
  and no alert arrives on it, press *Forget* and connect it again.
* On Android: Chrome (tried, on Android 15). Firefox, Edge and Samsung Internet should work too. On an iPhone or iPad: iOS 16.4 or later (not tried on a
  real one yet), and the page first goes on the Home Screen (*Share*, then
  *Add to Home Screen*); you turn the alerts on in the page opened from there. Apple allows alerts from a web page only that way, and the page says how.
  A tablet or another computer connects the same way.
* Up to four phones. Each is listed in the box with *Forget*; *Connect another phone* shows a new code. A phone on which you turned the alerts off (on that
  page, or in its browser's settings), or whose browser was reset or gave the page a new alert address, is taken off the list when the next alert finds
  it gone, and the box says so (in its first ten minutes a phone stays listed, because an alert service may not know a new address at once). Connect it again with a new code; on an iPhone that is a new page on the Home Screen, and the old one can go.
* How an alert sounds and whether it pops up is for the phone to say: its settings for notifications from the browser, or from the site.
* What is sent is nothing but a signed, empty message to the alert service of the phone's browser (Google's, Apple's, Mozilla's or Microsoft's). The phone
  itself then shows one fixed sentence: "There is something for you on your board." Never a title, a project or any detail, and a test alert looks the
  same. Only two others exist: the first alert says that alerts work there, and should the phone's browser change its alert address, the phone says once
  that it has to be connected again. The service learns when your board had news, and nothing about it. A tap on the alert opens the page you turned them on with, not your board.
* The page for the phone is on ftask.dev, the site of ftask. It is needed because a phone's browser allows alerts only from a page with a secure
  address, which a board on your own computer does not have. You trust that site with two things. It connects the phone: the phone's browser gives the
  page an address at its alert service, the page holds it until your board has fetched it, and your board fetches it with a secret only it has and has
  it deleted there; unfetched, it is deleted within about half an hour. And it shows the alert: the fixed sentence is put on the screen by the page's
  own small program in the phone's browser, which comes from that site.
* The site never gets anything of your board: no task, no name, no text. It sees the network addresses of the phone and of your computer, as any site
  you open does. After the phone is connected, your board sends straight to the alert service, and that takes a message for your phone only when it is
  signed with your board's key, which never leaves your computer. The page's code is in [`examples/phone-page`](../examples/phone-page), and you
  can serve it yourself (`phone_page`, below).
* The code is good for half an hour. Keep it to yourself: a phone that opens it is connected to your alerts (it then shows in the list, where you can
  forget it). It is never shown in streaming mode. *Cancel* takes it back,
  and so does turning the alerts off, on this board or on another one that uses the same files.
* The key and the phones' alert addresses are kept in `alerts.json`. The file the board writes is for your account alone; on Windows it has the rights
  of its folder, which is in your own profile unless `FTASK_ALERTS` names another place.
* *Everything that needs me*, or *Only what is urgent*: tasks of priority 10 or more urgent, and replies on them.
* A task you have opened or answered before the alert went is not told, and neither is a reply you have read. At most one alert in two minutes;
  what comes meanwhile is told in one more.
* Quiet from 22:00 to 07:00 unless you untick it: what still waits for you at seven is told then. The hours are in the board's time zone.
* When an alert cannot be sent (the computer is offline, the service is busy), the board tries again, every ten minutes at the slowest, and
  *Alerts on my phone* says so. With several phones, only those that did not get it are tried again. Should the computer hang for good on finding the
  service, four times over, it tries no more until those end or the board is started again.
* The agents' own tasks do not alert, unless one asks you something (a question, a text to approve, a file). "Done for you" cards do not
  either, but an agent's reply on one does. What you do yourself never does, on the board or on its Ask page.
* Two boards running on the same database tell you once. If one stops in the middle of telling you, the other does it a minute later. An alert
  the service took more than ten seconds over is cut off and sent again later, so it can reach you twice; none is left out.
* Only the board on your real database offers it. A board started with `--db` or `FTASK_DB` does when `FTASK_ALERTS` names its file.
* A hosted board has its own alerts instead: *Alerts on this device* on its account page.

`alerts.json` as the board writes it for this:

```json
{"via": "push", "what": "all", "on": true, "quiet": "22:00-07:00", "max_priority": 10, "min_gap_s": 120,
 "push": {"key": "...", "phones": [{"id": "1a2b3c4d", "endpoint": "https://fcm.googleapis.com/...", "kind": "android", "at": 1766800000}]}}
```

`what` is `all` or `urgent`; `quiet` takes other hours, or `""` for none; `max_priority` and `min_gap_s` are shown with their defaults and can be left out. Leave `push` to the
board: `key` signs the alerts, so keep the file to yourself, and a phone is connected only with the code. The board also writes `turn` and `since` (which
turning-on this is, and the newest event on the board then, from which it counts): leave them as they are. `"phone_page": "https://alerts.example.org"`
names another place for the phone's page, for whoever serves it themselves ([`examples/phone-page`](../examples/phone-page) has the files and the
steps); it must be an address with https and without a path.

#### Through the ntfy app

Before the board could do the above, alerts went through [ntfy](https://ntfy.sh), a free app for Android and iPhone, and its public server ntfy.sh.
That still works, and suits whoever has an ntfy server of their own. *Use the ntfy app instead* turns it on; a board that has it offers *Connect my phone
without ntfy*, and goes on telling the app until a phone is connected.

* Install the app, then scan the code the board shows (Android), or press + in the app and type the name the board shows (iPhone). *Send a test alert*
  checks it.
* What is sent is one fixed sentence: "There is something for you on your board.", or "Something urgent is waiting for you on your board." when
  you chose only what is urgent. A test alert says that it is one. Never a title, a project or any detail. The server learns when your board had
  news, and nothing about it.
* The name your phone follows is made by the board, long and random. Whoever has it sees when you get an alert and can send you false ones, so keep
  it to yourself; *Use a new code* makes another. It is never shown in streaming mode. It is kept in `alerts.json`. A file you wrote yourself keeps
  the rights you gave it until the board writes it: see that nobody else can read it.
* What to tell, the quiet hours and the tries after a failure are as above.

`alerts.json` by hand, for ntfy. You can write or change the file yourself; the board reads it again within seconds:

```json
{"ntfy_topic": "a-long-random-name-of-yours", "what": "all", "on": true, "server": "https://ntfy.sh", "max_priority": 10,
 "quiet": "22:00-07:00", "board_url": "https://yourmachine.your-tailnet.ts.net/", "min_gap_s": 120}
```

Only `ntfy_topic` is required (12 to 64 characters). `what` is `all` or `urgent`. The other values shown are the defaults, except `board_url` (empty): the
address a tap on the alert opens. It goes to the server with every alert of news (not with a test alert), as you wrote it, so leave it out when the
address itself is private; without it a tap opens ntfy. `server` is for an ntfy server of your own, its address without a path
(`https://ntfy.example.org`); the board then tells the phone that address. `quiet` takes other hours, or `""` for none. The board
also writes `turn` and `since` when alerts are turned on there (which turning-on this is, and the newest event on the board then, from which it
counts): leave them as they are, and turn alerts off and on with the switch on the board. If you change `on` in such a file by hand, what
came while it was off is told when it is on again. A file of your own needs neither, and counts from when the board first reads it.

A file without `what`, as ftask had it before the board could turn alerts on, works as it did: one alert when an agent adds an urgent task, "An urgent
task needs you on the board.", sent by the program that adds the task, also while the board is not running. In the quiet hours the ntfy server holds
it until they end, and a tap opens that task at `board_url` (the address and the task's short id go to the server for that). Turning such alerts off
and on again on the board leaves the file the old way. A choice under *What to tell me* writes `what`, and the board takes over. A name ntfy would
not take (more than 64 characters, or others than letters, digits, `-` and `_`) shows as off on the board: turning alerts on there makes a new name.

### Alerts on your computer

*Tell me when an agent needs me* on the board is off until you switch it on, in each browser you want it in. The browser then shows an alert when
a task arrives for you, an agent asks a question or asks again, or an agent replies, and you are not looking at the board. A press on it opens the task.

* A tab with the board has to be open; it may be behind other windows. The Ask page alone does not count. Browsers slow such a tab down after a
  few minutes, so an alert can then take about a minute. A tab the browser has put to sleep
  tells you nothing, and what came while no tab was open is not told afterwards: it is on the board.
* What comes within 30 seconds of an alert is told in one more alert. Two tabs with the board tell you once.
* The alert is made by the page in your browser: ftask sends nothing to any other server for it. It shows the task's title, which your
  computer may keep in its list of notifications, also after you sign out. In streaming mode none comes up.
* A tab you cannot see does not lengthen your sign-in. When the sign-in has run out and there is news, one alert says so.
* With alerts on, a reply on the open task stays new until you work in the board's window.
* What you do yourself does not alert, also when you do it on another device.
* The agents' own tasks and "Done for you" cards do not alert. Browsers on phones cannot show these alerts: use *Alerts on my phone*, above.
* It needs `http://localhost:4747` or an `https` address (`tailscale serve` gives one).
* A hosted board has its own alerts instead, which also reach your phone: *Alerts on this device* on its account page.

Measured time (`ftask stats`, `ftask budget`): the human's own events on the board are sorted by time and the gaps between
them added up, each gap counted as at most five minutes. It is an estimate of attention, not a stopwatch.

## Make it yours

The human says to their agent what they want; the agent proposes it with `ftask yours --why "..." --json '{...}'` (or `ftask_customise`). A card comes up
on the board, written by the board itself, with a preview. Only the signed-in human can press Use it, and that applies exactly what they
saw. Each part given replaces that part; `ftask yours` alone prints how the board is set.

```json
{"look": "dark",
 "colours": {"light": {"background": "#ffe9f1", "accent": "#a8174f"}, "dark": {"background": "#0a1f14", "accent": "#7fd1a0"}},
 "open_on": "Quick ones",
 "lists": [{"name": "Quick ones", "max_minutes": 5},
           {"name": "Shop decisions", "show": "todo", "projects": ["Shop"], "kinds": ["decide", "approve"], "words": "price"}]}
```

* `look`: `device` (follows the device, the original), `light` or `dark`.
* `colours`: a background and an accent for each look; the greys, tints and button texts are worked out from them, and
  the warning, link and focus colours stay. When text or buttons would be hard to see the change is refused, and the message names the nearest
  colour that works.
* `open_on`: `todo`, `waiting`, `done`, `ask` or the name of a list. It comes before the choice in Your defaults on the Ask page; choosing another page
  there takes its place.
* `lists`: at most 6, all of them each time. A task is in a list when everything the list names fits it. `show` is `todo` (the default),
  `waiting` or `done`. A name the board uses itself, or that reads like an approval, is refused.
* **What it cannot touch**: the step where the human approves a text, the sign-in, the preview's own bar and the Make it yours window keep the
  original colours. It is settings only: no CSS, HTML or script is accepted. The card is the board's own: `ftask add` with
  its key is refused.
* *Make it yours* in the board's menu undoes up to 10 changes, one at a time, or goes back to the original (which can be undone too).
* In streaming mode the lists and what a proposal would change are hidden, and it cannot be decided; the colours stay.

## Who does an ask

* **The choice** (agent, model, effort) is kept with the ask. `ftask show`, `ftask unhandled`, `ftask_show` and `ftask_news` tell every agent
  that reads it. Only the signed-in human can set it. Names, models and efforts are checked for shape, not against what is installed.
* **Defaults** (`/x/ask/defaults`): your agents, up to 10 kinds of work with an agent, model and effort each, whether an agent may hand an ask to the
  one you wanted, and whether the board opens on To do or Ask (see also [Make it yours](#make-it-yours)).
* **`ftask take ID [--step TEXT]`** shows on the board as "NAME is working on it: TEXT". The line goes when that agent answers, and comes back
  when it runs `ftask take` again. The task stays its own until it confirms (`ftask handled`), the task is closed, or 15 minutes pass without a sign of
  life from it: then the board says so and another agent may take it. What another agent does on the task changes none of this.
* **Which agent is which.** By its session where it has one: Claude Code, Codex, and each connection to `ftask mcp`. Two sessions are two agents, also under one
  name. In a shell without a session, `ftask take` needs a name (`--by` or `FTASK_BY`), and the same name is the same agent. On a hosted board the
  name is that of the agent key. ftask does not read what
  your agents do: the line is what they say themselves.
* **Moving a chat.** "Move chat to Ask and mark done" on a task carries its messages, its files and what you had typed into a new ask. A late
  `ftask reply` or `ftask attach` (not for a step) to the old task lands in the ask. The board closes the task; that is not your Done, and `ftask wait` says so (exit code 7).
  Open the task again and it has a chat of its own again: the ask keeps what it had, and the next move makes another ask.

### Start an agent for an ask

Off by default, and only for the per-user database of a local board. When you name programs in `settings.json` in the config folder, ftask starts one for
an ask that no agent has read, taken or answered 20 seconds after you sent it:

```json
{"start_agents": {
    "Claude Code": {"folder": "~/work/website", "command": ["claude", "-p", "{prompt}", ["--model", "{model}"], ["--effort", "{effort}"],
                    "--allowedTools", "Bash(ftask *)"]},
    "Codex": {"folder": "~/work/website", "command": ["codex", "exec", "--sandbox", "workspace-write", "--add-dir", "/home/me/.local/share/ftask",
              ["-m", "{model}"], ["-c", "model_reasoning_effort={effort}"], "{prompt}"]},
    "Antigravity (AGY)": {"folder": "~/work/website", "command": ["agy", "--no-server", "--mode", "accept-edits",
              "--settings", "{\"permissions\":{\"allow\":[\"command(ftask)\"]}}", ["--model", "{model}"], ["--effort", "{effort}"], "-p", "{prompt}"]}},
 "start_default": "Codex"}
```

* The names are the ones on the Ask page. `start_default` is started for an ask that names no agent; without it those wait.
* A list inside `command` is left out when that choice was left open. Values are passed as arguments, never through a shell, and your words are not
  among them: the agent reads the ask on the board.
* **The agent gets the permissions you write here, and nobody is there to say no.** None of the examples is a sandbox: `ftask` itself can put any
  file you can read on your board and store a command to run when you close a task (`--notify-cmd`), and the Codex and AGY examples can also change files in
  that folder. For less, name a script of your own that passes on only the `ftask` commands you allow, or start the agent as another user or in a container (hand on `FTASK_DB`, `FTASK_BY` and `FTASK_SESSION`: by those the board knows it). It uses your own plan or API key.
* Codex refuses a folder that is not a git repository unless you add `"--skip-git-repo-check"`, and `--add-dir` must be the folder of your board's
  database ([where things live](../README.md#where-things-live)).
* AGY stops at the first command you have not allowed, also in the middle of its work, and the ask then says that it ended without an answer. The example allows
  only `ftask`, which is enough for questions. For more, add what it needs, such as `"command(python3)"`, to `allow`.
* One message starts one agent, once. If it ends without an answer the ask says so, and your next message can start another.
* On Windows an agent installed as a `.cmd` file cannot be given a double quote or any of `& | < > ^ % !`: ftask then says so on the ask and starts nothing.
* `minutes` (60) is how long one may run; two run at once (when the part of ftask that looks after one is killed outright, that one is not counted until you write on its ask again). Its output is in `agents/` beside the database.
* Nothing on the board, in a task or in an agent's tools can switch this on or change the command.

## From ftask Cloud to your own computer

On the Cloud board's account page, open *Your data* and press *Download it all*. Then, on your own computer:

```
ftask import ~/Downloads/ftask-export.zip
```

It asks for your passphrase, in a terminal: the download holds your answers and approvals, so an agent cannot bring one in for you. (No passphrase yet? Run `ftask passphrase` first.) It can run while the board is open. Tasks, steps, answers, approvals, messages, history and files are added to your board, with their ids, keys and times; what is there already stays as it is. The same file twice
adds nothing twice, so a later download brings only the tasks that are new (not what changed since in a task that came before). It is all or nothing: a damaged file adds nothing.
Neither does one that is too big: `tasks.json` and `project-notes.json` may each be 268 MB unpacked, with 20 million brackets and commas (a board of 8,000 tasks with 80,000 events has less than half of that),
and chats so long that the board would need many seconds to show them are refused too (one chat of 4,000 messages comes in). A very big one takes minutes. Stop it with Ctrl+C and nothing is added, or, in the last moment, all of it.
Exit 3: done, but a file was not in the download, or is not as it was when it was stored; the names are printed. When it was an agent's file on a task where you had approved or refused a text that is not sent yet, that decision ends, as when an agent changes a file on a board: the step waits for you again,
and the task's title is printed. A task that is done or cancelled stays so: reopen it before you decide again.

What does not come along: project notes (they are in `project-notes.json` in the download), who is on the board, sign-ins and the agents' keys. A task whose key another task has here comes in without its key, and that is said. On a
board of several people, what each of them answered stands in the task's note, and each message starts with its writer's name.

## Backup

Everything is in one SQLite file: `<data dir>/tasks.db` (WAL mode, so `-wal`/`-shm` files sit beside it
while running). Take a consistent copy with `ftask backup ~/backups/tasks.db` (uses SQLite's online backup; the copy is readable by you only; it is put together beside the database first, so that disk needs room for one more copy), or copy the
file while the service is stopped. **Back up the `files/` directory too** (`cp -a`); `ftask backup` covers only the database. A backup of a
damaged database is refused, so the good ones before it stay. Schema changes are applied automatically (`PRAGMA user_version`
migrations in `ftask/store.py`), so an older copy opens in a newer version.

Restore with the board stopped, in the data folder (the folder of `ftask path`). `COPY` is the backup; with `ftask backup --rotate` it is
the newest `tasks-<time>.db` in that folder. What was there is moved aside, not deleted, and nothing moves when its backup is missing.
Leave out the last line (on Windows, the three lines about `files`, not the `}`) when `files` itself is still whole or you have no copy of it:

```sh
COPY=~/backups/tasks.db
OLD=before-restore-$(date +%Y%m%d-%H%M%S)
cp "$COPY" restored.db && mkdir "$OLD" && find . -maxdepth 1 -name 'tasks.db*' -exec mv {} "$OLD"/ \; &&
  mv restored.db tasks.db
[ -d "$OLD" ] && cp -a ~/backups/files "$OLD.files" && { [ ! -e files ] || mv files "$OLD"/; } && mv "$OLD.files" files
```

`tasks.db*` takes the `-wal` file along: one left by a board that was killed would undo the restore. Delete the `before-restore-...` folder
once the board looks right. Reload every page of the board that was still open: it may go on showing the newer list.

On Windows, in PowerShell:

```powershell
& {
  $ErrorActionPreference = "Stop"      # the first thing that goes wrong ends it
  $copy = "$HOME\backups\tasks.db"
  $old = "before-restore-$(Get-Date -Format yyyyMMdd-HHmmss)"
  Copy-Item $copy restored.db
  New-Item -ItemType Directory $old | Out-Null
  Get-ChildItem tasks.db* | Move-Item -Destination $old
  Move-Item restored.db tasks.db
  Copy-Item "$HOME\backups\files" "$old.files" -Recurse      # from here on: the uploaded files
  if (Test-Path files) { Move-Item files $old }
  Move-Item "$old.files" files
}
```

## Tests

```
python3 -m pytest tests
```

(pytest loads `tests/conftest.py`, which sets the test settings; plain `unittest` does not.)

Covers the store, the CLI (subprocess), idempotent upsert, concurrent writers (many processes), and the HTTP API
including CSRF/Origin/Host rejection, uploads (a 160 MB streamed file; set `FTASK_BIG_TEST=1` for 2 GiB), traversal and
symlink attempts, attach/detach, `ftask wait` for every event type, hooks and notify commands. Tests use temporary databases; `FTASK_DB` points anything at another file.

## For agents

`ftask snippet --append AGENTS.md` (or `CLAUDE.md`) appends the instructions that teach an agent to use ftask. The source is `ftask/AGENTS-SNIPPET.md`.
