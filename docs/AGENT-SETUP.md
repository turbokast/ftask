# Set up ftask: steps for an agent

**Are you a person?** This page is written for your AI agent, not for you. Paste this to it and it does the set-up:

> Set up ftask on this computer for me. Your steps are at https://ftask.dev/agent-setup.md. Fetch that file with curl and follow it
> exactly, do not work from a summary of it. Do everything you can yourself.

You will be asked for two things: to choose a passphrase, and to press one button. The steps for people are in the
[README](https://github.com/turbokast/ftask#60-second-quickstart).

**Are you an agent?** The rest is for you. Read all of it before you run anything.

## What you are setting up

ftask is a task board that runs on your human's own computer. When you need something only they can do (pay, sign in, decide, approve a
text), you put a task on the board with the exact steps, and you are told when they have done it. Nothing leaves the computer: no account,
no cloud, no telemetry.

When you finish:

1. the `ftask` command is installed for this user,
2. the board runs at http://localhost:4747 and starts again when they log in,
3. you are connected to it, in every project,
4. your human has signed in and closed a first task, which proves the whole loop.

**Your human does two things, and nothing else:** they choose a passphrase in their own terminal, and they press **Mark done** once.
Everything else is yours.

Each step begins with a check. If the check passes, the step was done before: go to the next one. That makes the page safe to follow
again after a break, and on a computer where ftask is half set up.

Tried by us with an agent on Linux. On macOS and Windows the commands are the ones people use there every day, but no agent has been
through this page on them under our eyes: if a step does not behave as written, stop and say so, and
[tell us](https://github.com/turbokast/ftask/issues).

## Rules

These hold for every step.

1. **The passphrase is theirs alone.** Never run `ftask passphrase` yourself, also not through a pseudo-terminal, `script`, `expect`
   or tmux. Never write or change the passphrase file. Never propose a passphrase and never ask them to tell you theirs. ftask counts an
   answer as your human's only because you cannot sign in.
2. **No administrator rights.** No `sudo`, no `pip install --break-system-packages`, no installer that asks for a password. If only
   such a step would help, stop and ask.
3. **The board stays on this computer.** Never `--host 0.0.0.0`, no tunnel, no port forward, no reverse proxy.
4. **Change only what this page names.** No hooks of your own, no `--notify-cmd`, no edits to the database, no changes to your own
   permissions or allow lists. What this page names is: the install in step 1 (with one line in their shell profile if the command is
   not found), the service in step 2, and the connection in step 3.
5. **Do not guess.** When a step fails in a way this page does not cover, stop. Show your human the command and what it printed. A
   **Check** that does not pass is not a failure: it means the step is still to do.

If your human has to allow your commands one by one, let them be asked. They will see a download of uv or pipx, `ftask` commands, and
the line that connects you. Do not look for a way round a prompt.

## 1. Install the command

**Check:** `ftask --version` prints `ftask 0.9.0` or a later version. Then go to step 2. If it prints an older version, do not install it
again: follow *A newer version*, near the end of this page, then go to step 2.

Use the first of these that fits:

| If this works | Run |
| --- | --- |
| `pipx --version` (on a Mac, only pipx from Homebrew) | `pipx install ftask` |
| `uv --version` | `uv tool install --python 3.13 ftask` |
| neither | install uv for this user only (below), then `uv tool install --python 3.13 ftask` |

uv installs into the user's own folder, needs no administrator, and fetches Python 3.13 when the computer does not have it. Name the
version as written: the Python 3.9 that comes with Apple's developer tools cannot keep a passphrase.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh          # Linux, macOS
```

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"     # Windows
```

Then run the check again. If it says the command is not found, ftask is installed but shells do not look in its folder yet. Run
`uv tool update-shell` (or `pipx ensurepath`) yourself: it adds that folder to their shell profile, for every new shell, theirs too.
Then:

* If each of your commands starts a new shell, run the check again.
* If your commands share one shell, that shell is still the old one: `export PATH="$HOME/.local/bin:$PATH"` in it (Linux, macOS), or
  open a new one (Windows).
* If it is still not found, use the full path in every command from here on: `$HOME/.local/bin/ftask` on Linux and macOS; on Windows
  ask `uv tool dir --bin` or `pipx environment --value PIPX_BIN_DIR` for the folder.

Note the full path of the command (`command -v ftask`; on Windows `where.exe ftask`). Step 3 may need it.

## 2. Keep the board running

**Check:** ask the board whether it is there.

```sh
curl -s http://localhost:4747/api/session                # Linux, macOS
```

```powershell
Invoke-RestMethod http://localhost:4747/api/session      # Windows
```

A running board answers `{"signed_in": false, "passphrase_set": false}` (either value may be `true`). Then go to step 3.

If nothing answers (curl prints nothing and ends with code 7), install it as a service of this user. It starts now and again at every
login:

```sh
ftask service install
```

It prints `running: http://127.0.0.1:4747`. Run the check again.

| It says | Do |
| --- | --- |
| `systemctl not found` (a container, or WSL without systemd) | Nothing here can keep it running. Do not try `--manager`. If what it printed also has a line `wrote` and a file, before or after the error, delete that file. Then start the board [without a service](#without-a-service). |
| the check answers with something that is not the JSON above, or `ftask serve` says `is your own board already running there?` | Another program has port 4747. Use the next free one: `ftask service install --port 4748`, and put that number in the check and in every address below. |
| it refuses a Python from the Microsoft Store (Windows) | Stop and tell your human: ftask needs Python from python.org on this computer. Do not install Python yourself. |

### Without a service

Only when the table sent you here. Start the board so that it outlives the command that starts it:

```sh
nohup ftask serve > "$HOME/ftask-serve.log" 2>&1 &
```

Run the check again. The log has a line about `ftask passphrase`: that is for your human, in step 4, not for you. This board runs until
the computer restarts or somebody stops it, and nothing brings it back. Say so in step 4, where the words for it are, and again in your
report.

## 3. Connect yourself

**Check:** one of these is true. Then go to step 4.

* Claude Code: `claude plugin list` shows `ftask@ftask`.
* You already have ftask tools (their names have `ftask` in them).
* The instructions file you read at the start of every session has a heading that begins `Tasks for the human`.

Run the line for the agent you are. Each one connects you in every project of this user.

| You are | Run |
| --- | --- |
| Claude Code | `claude plugin marketplace add turbokast/ftask-plugin` then `claude plugin install ftask@ftask` |
| Codex | `codex mcp add ftask -- ftask mcp` |
| Antigravity | `agy mcp add ftask -- ftask mcp` |
| OpenCode 2 | `opencode mcp add --global ftask -- ftask mcp` (version 1: without `--global`) |
| Copilot CLI | `copilot mcp add ftask -- ftask mcp` |
| Cursor | add `"ftask": {"command": "ftask", "args": ["mcp"]}` under `mcpServers` in `~/.cursor/mcp.json`; keep what is there |
| another agent that runs commands | `ftask snippet --append FILE`, where FILE is the instructions file you read at the start of every session |

Things to know:

* **Claude Code: what the plugin is.** It brings skills (how to use the board) and hooks of its own: they hold back a question you only
  asked in chat, and wake you when your human answers after you stopped. These hooks are the one exception to rule 4. Name them in your
  report. They need `python3` (on Windows: Python from python.org, and Git for Windows to fetch the plugin). The plugin has version
  numbers of its own; they need not match ftask's.
* Claude Code says `2 userConfig options not yet set`, and `claude mcp list` shows a server `plugin:ftask:board` that failed to
  connect. Both are right: they belong to a hosted board, which this is not. Leave the two options empty. With a board on this computer
  you get no ftask tools: you use the `ftask` command.
* If you run as an app that was not started from a shell, it may not find `ftask`. In the line you run, write the full path from step 1
  in place of the second `ftask` (the one before `mcp`).
* `ftask snippet --append` adds nothing when the file has the instructions already.
* **The connection counts from your next start, not now.** For the rest of this page use the `ftask` command in the shell. Run
  `ftask snippet` once and read what it prints: those are the rules of the board, and step 4 follows them.

## 4. Hand over the one thing that is theirs, and prove the loop

**Check:** `ftask show ftask/setup-check`.

| It says | You are here |
| --- | --- |
| `no task with id or key` | Nothing was handed over yet: do all of this step. |
| `[open]` in its first line | You told them before and they have not done it yet. Do not add the task again and do not tell them again: go to "Now wait for them". |
| `[done]` in its first line | Go to step 5. |

Put the first task on the board:

```sh
ftask add --project ftask --title "Check that your board works" --key ftask/setup-check --by setup/agent --kind do --minutes 1 --priority 10 --why "Your agent set up ftask. Pressing Mark done tells it that the board works from end to end." --tried "Only you can sign in to your board and press Done." --step "Press Mark done"
```

Then tell your human in chat. This is the only time chat is the right place: they cannot see the board before they have a passphrase.
Use these words, with your own address if the port is not 4747:

> ftask is installed and your board is running. Two things only you can do:
>
> 1. In a terminal of your own, run `ftask passphrase` and choose a passphrase of 12 characters or more. I must not set it or see it.
> 2. Open http://localhost:4747, sign in with it, and press **Mark done** on "Check that your board works".
>
> I carry on when you have done that.

Two cases change the words:

* If you had to use the full path of `ftask` in step 1, write that path in line 1: their terminal may not find `ftask` either.
* If the board runs without a service, add after line 2: "The board runs until this computer restarts. `ftask serve` in a terminal starts
  it again."

Now wait for them:

```sh
ftask wait ftask/setup-check --for done
```

Run it as a background command if you can (Claude Code: the Bash tool's `run_in_background`), so that you are told when it exits. Give
it a `--timeout` in seconds that is shorter than the longest your commands may run, for example `--timeout 540` under a limit of ten
minutes: a wait that is cut off from outside tells you nothing. It ends with code 124 when the time is up and prints `cursor: N`; run it
again with `--since N` and nothing is missed. Code 0 means they pressed Mark done.

Do not ask again in chat while you wait. If your turn has to end first, let it: the check of this step tells you where you are when you
come back.

## 5. Report and finish

When the wait ends with the task done:

```sh
ftask handled ftask/setup-check "Set-up finished"
```

Then tell your human, briefly:

* that the board is at http://localhost:4747 and comes back by itself after a restart (or, without a service, that it does not, and how
  to start it),
* how you installed it (pipx or uv), and how you connected yourself; with Claude Code, that the plugin brought hooks and what they do,
* that they should start you again once, so that the connection from step 3 takes effect, and then say: "Ask me something on my ftask board",
* how to take it all out again (below).

From now on, anything you need from them goes on the board, not in chat.

## Only when they ask for it

* **The board on their phone.** It needs a private network of theirs, such as Tailscale, and their own account there. Put it on the board as
  a task for them; the lines are in the [README, On your phone](https://github.com/turbokast/ftask#on-your-phone). Rule 3 still holds.
* **Fewer permission prompts**, **waking you when you have stopped**, **other agents on the same board**: the
  [README, Set up your agent](https://github.com/turbokast/ftask#set-up-your-agent). Ask before you change your own permissions.
* **A newer version:** `pipx upgrade ftask` or `uv tool upgrade ftask`, then `ftask service install` again with the options used before.
  On Windows stop the board first: [REFERENCE, Windows](https://github.com/turbokast/ftask/blob/main/docs/REFERENCE.md#windows).

## Taking it out again

```sh
ftask service uninstall
pipx uninstall ftask          # or: uv tool uninstall ftask
```

Remove the connection the way you made it: `claude plugin uninstall ftask@ftask`, your agent's own command to remove an MCP server, the
entry in `~/.cursor/mcp.json`, or the block that begins `## Tasks for the human` in the instructions file. Their tasks and
files stay where `ftask path` pointed until they delete that folder themselves. Do not delete it for them.
