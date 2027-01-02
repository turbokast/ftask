# ftask

<!-- mcp-name: io.github.turbokast/ftask -->

**A human-in-the-loop task inbox for AI coding agents** (Claude Code, Codex, Cursor, scripts, anything that can run a shell command).

Agents cannot pay, verify an ID, pass a CAPTCHA or click through a cloud console. When they hit one of those walls they
usually write a paragraph in chat and stall. With ftask the agent instead drops a task in your inbox with the *exact* steps:
the text to paste (with a Copy button), the exact link to open, files to download, files it needs back from you. You tick
through it in a browser (laid out for your phone); the moment you press **Done**, the waiting
agent carries on ([one that has stopped can be woken](#if-the-agent-has-stopped-when-you-answer)).

Since 0.3 the board also does the other half of working with agents:

* **One-click questions.** The agent asks a multiple-choice question with its recommendation first; you tap an answer.
* **Approve the exact text.** An email, post or reply is shown word for word; you approve it, edit it in place, or refuse.
  `ftask approved` hands the agent that text and nothing else.
* **Messages both ways.** Write to the agent on any open task; it answers in the task's thread (`ftask reply`).
* **Ask page.** Type or dictate a request on your phone; it becomes a task for your agents. Choose who does it, with which model
  and effort, or set defaults by kind of work once ([who picks it up](#who-picks-up-an-ask)).
* **See who is on it.** An agent says when it starts (`ftask take`): the board shows its name and what it is doing, and no other
  agent starts the same work.
* **Your time, measured.** Each task records the agent's estimate beside the time you really spent (`ftask stats`).
* **Works with the agent you have.** Claude Code, Codex, Antigravity, OpenCode, Copilot CLI, Cursor and others: [how each one connects](#set-up-your-agent).
* **Only you can answer.** Your answers, ticks and Done are recorded only from the board after you sign in with a
  passphrase; an agent cannot answer for you from the CLI.

![Demo: an agent adds a task and waits; on a phone, the person picks a day, approves an email and presses Mark done; the agent carries on with exactly the approved text](https://raw.githubusercontent.com/turbokast/ftask/main/docs/media/demo.gif)

*The agent waits; you answer on your phone; the agent carries on. (Made-up tasks on a throwaway board.)*

<p>
<img src="https://raw.githubusercontent.com/turbokast/ftask/main/docs/media/phone-1-todo.png" width="200" alt="The To do list on a phone: three tasks with their project, estimate and what each one needs">
<img src="https://raw.githubusercontent.com/turbokast/ftask/main/docs/media/phone-2-question.png" width="200" alt="A one-tap question with the recommended answer first">
<img src="https://raw.githubusercontent.com/turbokast/ftask/main/docs/media/phone-3-approve.png" width="200" alt="An email shown word for word with the buttons Approve as written, Approve my changes and Do not send">
<img src="https://raw.githubusercontent.com/turbokast/ftask/main/docs/media/phone-4-steps.png" width="200" alt="A task with steps, a link to open and a value with a Copy button">
</p>

```
agent:  ftask add --project Website --title "Renew the domain" --key website/renew-domain \
          --step "Open the registrar" --link https://registrar.example.com/domains \
          --step "Enter this coupon at checkout" --value "RENEW-2026"
agent:  ftask wait website/renew-domain --for done      # runs in the background; exits when you click Done
you:    http://localhost:4747  ->  copy, click, pay, "Mark done"
agent:  wakes up, reads your note, continues
```

Local first: one SQLite file, Python standard library only (no dependencies; on Windows one, `tzdata`), no account, no cloud, no telemetry.

## 60-second quickstart

```sh
pipx install ftask            # or: uv tool install --python 3.13 ftask
ftask passphrase              # in your own terminal: the passphrase (12+ characters) you sign in to the board with
ftask serve                   # the board, at http://localhost:4747 (leave it running)
```

Open http://localhost:4747 and sign in with your passphrase. Then connect your agent, in a second terminal: [one or two lines for each
agent](#set-up-your-agent).

Try it without an agent:

```sh
ftask add --project Demo --title "Say hello" --key demo/hello --step "Copy this" --value "hello from the human"
ftask wait demo/hello --for done      # blocks here; now click "Mark done" in the browser
```

### Or let your agent set it up

Paste this to your agent. It installs ftask, keeps the board running and connects itself:

> Set up ftask on this computer for me. Your steps are at https://ftask.dev/agent-setup.md. Fetch that file with curl and follow it
> exactly, do not work from a summary of it. Do everything you can yourself.

Two things stay yours: you choose the passphrase in your own terminal, and you press **Mark done** on a first task, which shows the agent
that it all works. The page is written for the agent to follow by itself: [docs/AGENT-SETUP.md](https://github.com/turbokast/ftask/blob/main/docs/AGENT-SETUP.md).
An agent has been through it on Linux; on macOS and Windows not yet.

Requires Python 3.9+ on Linux, macOS or Windows (made for Windows 11 and 10 from version 1903; tested on Windows Server 2025). On macOS 26
with Apple silicon an automated script has tried the install, the passphrase, the background service, and a task answered and marked done in
Chrome.

On a Mac, install it with pipx from Homebrew or with `uv tool install --python 3.13 ftask`. The Python 3.9 that comes with Apple's developer
tools cannot keep a passphrase.

On Windows, use PowerShell or Windows Terminal for `ftask passphrase` (Git Bash's own window hides what you type from it, so ftask
refuses). Use Python from python.org, not the one from the Microsoft Store: the Store's keeps its programs' files where other programs do
not find them. If `ftask` is not found after the install, run `python -m pipx ensurepath` and open a new window. A `\` at the end of a line in
these examples is for sh: in PowerShell write the command on one line. More, also how to update, in
[docs/REFERENCE.md, Windows](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#windows).

## What an agent can do

| Need | Command |
| --- | --- |
| Hand over a job with exact values and links | `ftask add --step "..." --value "..." --link URL` |
| Update the same task instead of duplicating it | re-run `ftask add` with the same `--key` |
| Give you a file (invoice, installer, export) | `ftask attach KEY ./file.pdf` (Download button plus the full path to paste into file pickers) |
| Ask you for a file (screen recording, CSV) | `ftask add ... --step "Record it" --upload --accept "video/*"`, then `ftask files KEY --json` |
| Be told when you are done | `ftask wait KEY --for done` as a background command; `--for any` also reports notes, uploads and ticked steps |
| Read your reply | `ftask notes --since 1d`, `ftask show KEY` |
| Mark itself blocked on a third party | `--waiting-on "App store review"` |
| Ask you a question you answer with one tap | `--step "Which day?" --choice "Sunday (recommended)" --choice "Monday"` |
| Get a text approved word for word, then send only that | `--step "Approve this email" --value "..." --approve --to sam@example.com`, then `ftask sending KEY 1 --text-only`, which also keeps other agents from sending it |
| Answer a message you wrote on a task | `ftask reply KEY "text"` |
| Say it is working on something you asked for, so no other agent starts it | `ftask take KEY --step "what it is doing"` |
| Confirm it acted on what you did | `ftask handled KEY "what it did"`; `ftask unhandled` lists what nobody confirmed |
| Change how your board looks or opens, or save a list on it, after you saw a preview | `ftask yours --why "..." --json '{"look": "dark"}'` |
| Tell you it decided something small for you | `--kind notice --title "Done for you: ..."` (created already done) |

Everything is also available as JSON (`--json`) and every command works from a script or cron job.

## Set up your agent

ftask connects to the agent itself, so it does not matter whether you run it in a plain terminal, tmux or another tool. There are two ways
in: the `ftask` command, for any agent that can run one, and `ftask mcp`, for agents that take MCP servers.

| Agent | Run this once in a terminal | Its own instructions file | Tried by us |
| --- | --- | --- | --- |
| Claude Code | the [plugin](#claude-code) | `~/.claude/CLAUDE.md` | yes |
| Codex | `codex mcp add ftask -- ftask mcp` | `~/.codex/AGENTS.md` | yes |
| Antigravity | `agy mcp add ftask -- ftask mcp` | `~/.gemini/AGENTS.md` | yes |
| OpenCode 2 | `opencode mcp add --global ftask -- ftask mcp` | `~/.config/opencode/AGENTS.md` | yes (version 1: the same line without `--global`, tried only that it connects) |
| Copilot CLI | `copilot mcp add ftask -- ftask mcp` | `~/.copilot/copilot-instructions.md` | yes |
| Cursor (now Grok Build) | [a few lines in a file](#codex-cursor-and-other-mcp-clients) | User Rules: its settings, Customize, Rules | yes |
| Any other that runs commands | `ftask snippet --append AGENTS.md` | the file it reads at the start | |

Then start the agent again, say "Ask me something on my ftask board", and allow the ftask tools when it asks.

### Claude Code

The [ftask plugin](https://github.com/turbokast/ftask-plugin) brings the instructions, holds back a question that was only asked in chat, and
wakes a session that had stopped when you answer. In Claude Code:

```
/plugin marketplace add turbokast/ftask-plugin
/plugin install ftask@ftask
```

Its two options, a board's address and key, stay empty: they are for a hosted board. To let it use the board without asking each time, in
`.claude/settings.json`:

```json
{ "permissions": { "allow": ["Bash(ftask *)", "PowerShell(ftask *)"] } }
```

There is a smaller edition in Claude's plugin directory, named "ftask: tasks for the human". It has the instructions only: it does not hold
back a question asked in chat, and it does not wake a session. To use it instead of the plugin above:

```
claude plugin install ftask-tasks-for-the-human@anthropic-plugin-directory
```

Rather no plugin? Use the snippet below instead. The agent should then start `ftask wait` with the Bash (on Windows also PowerShell)
tool's `run_in_background` option; Claude Code notifies the session when the command exits, which is when you click Done. Or take the
board as tools: `claude mcp add --scope user ftask -- ftask mcp`, with `mcp__ftask` in the allowed list above.

### Any agent that can run a command

`ftask snippet` prints ready-made instructions (also in [`ftask/AGENTS-SNIPPET.md`](https://github.com/turbokast/ftask/blob/main/ftask/AGENTS-SNIPPET.md)). `ftask snippet --append FILE` adds them to the
`AGENTS.md` (most agents) or `CLAUDE.md` (Claude Code) of one project, or to the agent's own instructions file in the table,
which counts in every project. With Codex use `ftask mcp` rather than the snippet: its wake-up follows only tasks made with the tools.

### Codex, Cursor and other MCP clients

`ftask mcp` is an MCP server (standard library, runs on your machine, talks on stdin and stdout). Agents get the board as tools instead of
commands. The table has the command for each agent. For Cursor (`~/.cursor/mcp.json`) and most other clients:

```json
{ "mcpServers": { "ftask": { "command": "ftask", "args": ["mcp"] } } }
```

The rules an agent should follow come with the server. If yours still asks in chat instead of on the board, add a line to its
instructions file: "Use the ftask tools for anything you need from me." An app that does not start from your shell
may not find `ftask`: give it the full path (`which ftask`, or `where.exe ftask` on Windows). The tools cover the agent's side only: no tool can answer,
approve, tick or press Done as you, and none can set a shell command. See
[docs/REFERENCE.md, MCP server](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#mcp-server).

### Look at the MCP server before you install it

[ftask on Glama](https://glama.ai/mcp/servers/turbokast/ftask) is its page in a public directory of MCP servers. The place for its tools and
quality score is there; they stay empty until Glama has inspected the server. To list the tools yourself, on your own computer
(needs a current Node.js, 22 or later, and ftask installed), use the MCP Inspector:

```sh
npx @modelcontextprotocol/inspector --cli ftask mcp --method tools/list
```

Without `--cli ... --method tools/list` it opens a page in your browser where you can try each tool. It works on your real board: a task you
add there is a real one. Glama has an [MCP Inspector](https://glama.ai/mcp/inspector) too, for servers that are on the web; `ftask mcp` runs on your computer only.

### If the agent has stopped when you answer

An agent that is waiting carries on by itself when you answer. One that has stopped, with its window still open and the computer awake:

* **Claude Code** wakes up by itself with the plugin above (on Windows from plugin version 0.7.0; not tried on macOS).
* **Codex** does too, once you add the same plugin to Codex with [these steps](https://github.com/turbokast/ftask-plugin#codex). Tried on
  Linux, not on macOS; it does not work on Windows yet.
* **An agent in tmux**, such as Antigravity, wakes up when you put `{"wake_tmux": ["agy"]}` in [`settings.json`](#settings). ftask then types one line
  into its pane, and waits while it sees a question open there: [how it works](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#wake-an-agent-in-tmux). Tried on Linux, not on macOS.
* **Any other** agent picks up your answer when you tell it to look at the board. If you like to tinker, a
  [push hook](#push-human-replies-to-the-agent-that-owns-the-task) can pass it on.

Closed the window? Then nothing runs. Your answer stays on the board: open the session again and tell the agent to look.

## Who picks up an ask?

An answer to a card is for the agent that put the card up ([if it has stopped](#if-the-agent-has-stopped-when-you-answer)). An ask from the Ask page belongs to nobody yet:

* **Who does it** on the Ask page names an agent, and under *Model, effort and defaults* what it should use. Under **Change your defaults** you
  set this once for each kind of work, for example research to Antigravity and reviews to Codex. An ask left on *Default* carries
  that list, and the agent that reads it judges which kind it is.
* Every agent that looks at the ask is told your choice. It is an instruction, not a lock: an agent meant to leave it alone could still
  take it. A window that is already open cannot change its own model.
* The first agent to run `ftask take` has it. Others are refused until it has been quiet for 15 minutes.
* An agent has to look. It does when it starts (the snippet tells it to), when a [push hook](#push-human-replies-to-the-agent-that-owns-the-task)
  wakes it, or when ftask starts one: that is off until you [name the programs it may start](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#start-an-agent-for-an-ask).

ftask does not know how much of a plan or quota you have left, so it cannot choose an agent by that.

## On your phone

The board is a web page laid out for a phone. The simplest private way to reach it is [Tailscale](https://tailscale.com)
(free for personal use): on the machine that runs the board,

```sh
tailscale serve --bg 4747                          # HTTPS on your tailnet only
ftask serve --allow-host yourmachine.your-tailnet.ts.net
```

then open `https://yourmachine.your-tailnet.ts.net` on your phone (with Tailscale on) and sign in there too (each browser
signs in on its own). If you keep the board running as a service, give the name there instead: `ftask service install --allow-host
yourmachine.your-tailnet.ts.net`. Do not put the board on the public internet.

To be told on your phone when an agent needs you, turn on *Alerts on my phone* on the board ([Notifications](#notifications)). That needs no Tailscale.

## Settings

Nothing about one person, company or product is built in. A few names are settings, in `settings.json` in the config folder
(below) or as `FTASK_<NAME>` environment variables:

| Setting | Default | What it is |
| --- | --- | --- |
| `agent_project` | `Agents` | tasks in this project are the agents' own work queue (`ftask agent ...`), hidden from your To do (so do not use it for your own tasks) |
| `agent_key_part` | `agents` | ... and so are tasks whose key contains `/agents/` |
| `agent_title_prefix` | (none) | ... and, if set, tasks whose title starts with it |
| `agent_marker` | `agent does this` | the words `ftask agent defer` writes into a task's waiting-on |
| `ask_key_prefix` | `ask/` | the key prefix of tasks made on the Ask page |
| `default_line` | (first line) | the product line an Ask falls back to |
| `unattended_actors` | (none) | `--by` prefixes of runs nobody sits at (e.g. `cron/`); never a task's owner for replies |
| `wake_tmux` | (off) | a list of programs, e.g. `["agy"]`: [wake an agent that stopped in tmux](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#wake-an-agent-in-tmux); only in the file, not as a variable |
| `timezone` | this machine's | IANA zone for call windows, quiet hours and the budget week |

Optional files, each found through an environment variable or a pointer file in the config folder: a **lines file**
(your product lines and their roles, used by `--line`), a **budget file** (how many hours a week you want to give each kind
of work, used by `ftask budget` and the "budget" order of To do) and an **Ask products file** (what the Ask page offers).
Formats in [docs/REFERENCE.md, Optional files](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#optional-files).

## Change anything

Your own pages in the board's menu, a message in your chat app when you answer, a queue your agents work through by themselves: you add these
beside ftask, in its config folder, and an update leaves them alone. [docs/EXTEND.md](https://github.com/turbokast/ftask/blob/main/docs/EXTEND.md) has an
example of each that you can copy and run, and says how to change ftask's own code when that is not enough. You can also just give that page to your agent
and say what you want.

## Notifications

* **Agent side**: `ftask wait` (above). Exit code 124 on `--timeout`; it prints a `cursor:` so the next wait misses nothing.
* **You, at the computer**: switch on *Tell me when an agent needs me* on the board (under *More* in a narrow window). Your browser then shows an alert when a task, a question or a
  reply comes in while you work in another window. Keep the board open in a tab. [How it works](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#alerts-on-your-computer).
* **You, away from the computer**: turn on *Alerts on my phone* in the same place. Scan the code the board shows with your phone's camera, press *Turn on alerts* on the page that
  opens, and allow them. There is no app to install: the phone's own browser shows the alerts (an iPhone first puts the page on its Home Screen). Your phone then tells you
  that there is something on your board, never what, also when no browser is open.
  [How it works](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#alerts-on-your-phone).
* **Human side, your own way**: drop executables in `on-done`, `on-note`, `on-upload` or `on-any` in the hooks directory (below) to get a
  desktop notification, a message to a webhook, anything. A ready example for Linux `notify-send` and macOS is in
  [`docs/hooks/on-any.example`](https://github.com/turbokast/ftask/blob/main/docs/hooks/on-any.example). On Windows a hook is a
  file such as `on-any.py`, `on-any.ps1` or `on-any.cmd`.

## Push human replies to the agent that owns the task

`ftask wait` needs the agent to be waiting; to reach an agent that is idle at its prompt, or one that has since closed, ftask
remembers which agent last touched each task (Claude Code session, Codex thread, folder, or any `FTASK_OWNER_<NAME>` you set)
and hands it to your hooks as `FTASK_OWNER`. Two example hooks use it: one sends the reply to the agent with a command you
choose, the other shows queued replies when a Claude Code or Codex session starts or you type
the next prompt, so a restarted session still hears about it. Set-up, with copy-and-paste commands, is in
[docs/REFERENCE.md](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#push-human-replies-to-the-agent-that-owns-the-task); the example
files are in [docs/hooks](https://github.com/turbokast/ftask/tree/main/docs/hooks).

## Keep it running

`ftask serve` is all you need. To start it at login:

```sh
ftask service install --print   # show the systemd user unit (Linux), launchd agent (macOS) or start-up entry (Windows); change nothing
ftask service install           # write it and start it
ftask service status
ftask service uninstall
```

## Where things live

| | Linux | macOS | Windows |
| --- | --- | --- | --- |
| Database, uploaded and attached files, sign-ins (hashes only), hook log | `~/.local/share/ftask/` (`$XDG_DATA_HOME`) | `~/Library/Application Support/ftask/` | `%LOCALAPPDATA%\ftask\` |
| Settings, pointer files, passphrase hash (always in `~/.config/ftask/`) | `~/.config/ftask/` (`$XDG_CONFIG_HOME`) | `~/Library/Application Support/ftask/` | `%APPDATA%\ftask\` |
| Hooks | `~/.config/ftask/hooks/` | `~/Library/Application Support/ftask/hooks/` | `%APPDATA%\ftask\hooks\` |

`FTASK_DB=/path/tasks.db` (or `--db`) points anywhere else; a name that looks like it, such as `FTASK_DATABASE`, is refused
rather than ignored. `ftask path` prints the database path; `ftask backup DEST` takes a
consistent copy.

## Security

The board binds `127.0.0.1` by default, and `::1`, the other address of `localhost`. It shows tasks only after you sign in with
your passphrase (stored as a scrypt hash in a `0600` file), and every change needs that session: the page keeps it in the browser and sends it in a header. A sign-in
lasts until 24 hours pass without use, in every tab and over a restart of the board; **Sign out** in the menu ends it in every tab
(close a file you opened in a tab of its own yourself). There is no sign-in cookie: browsers send `localhost` cookies to every port, so another
program on this machine whose page you visit would receive it. Links (file downloads, the Ask page and plugin pages) are signed in by a service worker, a
small script of the board that your browser keeps for the board's address and port alone. It adds a separate, read-only token to them. An approval or answer counts only for the text that was on your screen: if an agent changed the step meanwhile, the
board refuses the click and shows you the new text, and a decision you already made is withdrawn when its text, link, recipient
or subject changes. Form posts on the Ask page need a token the board hands only to the signed-in browser. Five wrong passphrases lock
the address they came from, longer each time (up to an hour); one guesser on another address cannot lock you out (only a
flood from many addresses pauses sign-in for everyone), and a
program on the same machine (or anything behind `tailscale serve`, which shows one address) shares yours. It refuses foreign `Host` headers (DNS rebinding, also with
`--host 0.0.0.0`), cross-origin or token-less writes, and path traversal in uploads. The CLI refuses `--by founder` and `--by human`, so an agent cannot record
your answers through any documented command. A process running as your user can still edit the database directly: the
passphrase closes the documented routes, it is not a sandbox. Agents create tasks through the CLI or `ftask mcp`; over HTTP the only way to
create one is an ask you type on the Ask page. `--notify-cmd` and hooks run shell commands as your user, so only your own agents should set them. Details in
[docs/REFERENCE.md](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#web-ui).

### Known limits

* Files, the Ask page and plugin pages need a browser with service workers, at `http://localhost`, `http://127.0.0.1` or an `https` address with a valid
  certificate. In some private windows, and at a plain `http://` address of another computer, the board works but those links say that they cannot open.
  Save a file with its *Download* button: the browser's own *Save link as* may save a sign-in page instead.
* An approval covers the step's words, link, recipient, subject and time, and ends when the agent replaces or removes a file on the task, also when
  another version under the same name is put on another step. An agent
  can still add a file after you decided and the approval stays (`ftask show` lists it in the history), because agents also attach things like the sent copy later.
* A file you gave stays with its step when an agent sends the steps again and only a name in *another* step changes (*For Martin* above it becomes *For Marvin*),
  and with several steps that say the same, names written below them are not looked at. Look at the files on a task again when its steps have changed.
* A program running as your own user can read and change the database directly, as said above.
* Streaming mode (*More*, or Alt+Shift+S) hides what looks like a secret, an address or a number, and a name after words such as "Call" or "Reply to",
  then also where that task writes the same name again. The saved note is hidden whole. It cannot know every name (a project called "Jane Fraser" can be read): list the ones that must never show, one per line, in `~/.config/ftask/stream-hide.txt`. A picture or video is not loaded
  until you hold Shift and click it. It is then shown in full, to your viewers too.
* `ftask import` reads the whole download into memory. What it takes is limited, but a file made to be awkward can still use a few GB while it is
  read: on Linux the import ends at 4 GB and says so, on macOS and Windows nothing ends it there. Import only a download you made yourself: its answers and approvals count as yours.
* Keep the database in a folder only you can write to (the default one is). Somebody who can write there can replace the database.
* **While the board is stopped, another user of the same computer can pretend to be it**, by running a program on its port. A board page
  that is open then, or that you open or reload, hands over your sign-in, or the false page asks for your passphrase. With either they can read your
  tasks and files, and tick, answer and approve as you. ftask keeps you signed in over a restart all the same: ending the sign-ins would
  not stop a false page from asking for the passphrase. This only matters on a computer you share with people you do not trust. There, sign
  out in each browser before you stop the board, and leave its address alone until it runs again (also after the computer restarts).
  If you think it happened, run `ftask passphrase` once the board is back: a new passphrase ends every sign-in. While the board runs
  with its default `--host` nobody can do this: it holds both addresses of `localhost`, and does not start if another program has one.

## More

* [docs/AGENT-SETUP.md](https://github.com/turbokast/ftask/blob/main/docs/AGENT-SETUP.md): the set-up as steps for an agent to follow by itself.
* [docs/EXTEND.md](https://github.com/turbokast/ftask/blob/main/docs/EXTEND.md): add your own pages, hooks and agent queue, or change ftask itself.
* [docs/REFERENCE.md](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md): every command, the data model, files, hooks, the JSON API, backup.
* `ftask --help`, `ftask <command> --help`: examples for each command.
* Tests: `python3 -m pytest tests` (about three minutes; uses temporary databases only; pytest is needed for the tests only).

## How it compares

ftask is a *task list for a human*, not an approval gate. If you only want "allow / deny this tool call" on your phone, Claude
Code's own notification hooks, ntfy-based approvers or a phone app will do that with less setup. ftask is for the jobs that take
several steps outside the terminal, with values to paste, texts to approve, questions to answer and files going each way,
where the agent needs to know when you finished. It can alert your phone, with
[no app to install there](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#alerts-on-your-phone): turn on *Alerts on my phone* on the board. ftask Cloud is the same board,
run for you, £8 a person a month: https://ftask.dev/cloud/

## Licence

MIT. Copyright TurboKast Ltd.
