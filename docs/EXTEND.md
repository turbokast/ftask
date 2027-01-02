# Change anything

ftask is yours to change. Most of it needs no change to ftask itself: you put your own files beside it, and an update leaves them alone.

You do not have to write any of this yourself. Give your agent this page and say what you want:

> Read https://github.com/turbokast/ftask/blob/main/docs/EXTEND.md. I want a page on my board that shows my open invoices.

| You want | You need | Example that runs |
| --- | --- | --- |
| other colours, another first page, or lists of your own | [Make it yours](REFERENCE.md#make-it-yours): tell your agent | |
| something of yours to look at or fill in on the board | [your own page](#your-own-page) | [own-page](../examples/own-page) |
| something to happen when you answer or finish a task | [a hook](#a-message-in-your-chat-app) | [chat-hook](../examples/chat-hook) |
| agents that take the next job by themselves | [their own queue](#a-queue-for-your-agents) | [own-queue](../examples/own-queue) |
| your own program to put tasks on the board or read answers | [the command](#your-own-programs) | |
| other names, time zone, product lines | [settings](../README.md#settings) and [optional files](REFERENCE.md#optional-files) | |
| an alert on your phone when an agent needs you | *Alerts on my phone* on the board: [how it works](REFERENCE.md#alerts-on-your-phone) | |
| something none of these can do | [ftask's own code](#change-ftask-itself) | |

This page is for the free ftask on your own computer. A hosted board (ftask Cloud) runs no code of yours: there, only
[your own programs](#your-own-programs) apply, through its MCP address.

## Where your files go

Everything goes in ftask's config folder, never in the folder ftask is installed in. In the commands below that folder is `$C`. Run this once in
the terminal you use for them:

```sh
C="${XDG_CONFIG_HOME:-$HOME/.config}/ftask"
if [ "$(uname)" = Darwin ]; then C="$HOME/Library/Application Support/ftask"; fi
FROM=https://raw.githubusercontent.com/turbokast/ftask/main/examples
get() { if [ -e "$2" ]; then echo "kept your own $2"; else curl -fsSL "$FROM/$1" -o "$2"; fi; }
mkdir -p "$C/addons" "$C/hooks"
```

On Windows the folder is `%APPDATA%\ftask`. The files are the same; make the folders and save the files there by hand. We have run the examples on
Linux, not yet on a Mac or on Windows; [tell us](https://github.com/turbokast/ftask/issues) if something is wrong on yours.

**Updating ftask does not touch this folder.** `pipx upgrade ftask` replaces only ftask's own program. Your pages, hooks, settings and tasks
stay as they are, also when you uninstall ftask and install it again. Back the folder up yourself: `ftask backup` copies only the tasks.

**This is your own code, with your own rights.** A page and a hook can do whatever you can do on this computer, and nothing checks them first.
Read what an agent wrote for you before you switch it on, as you would with any program.

## Your own page

A page is one Python file. The board gives it a place in the menu, the board's own look, and your sign-in in front of it. The example,
*My week*, lists what got done in the last seven days and has a box to add what you did away from the board.

```sh
get own-page/my_week.py "$C/addons/my_week.py"
get own-page/plugins.json "$C/plugins.json"
```

Then restart the board: Ctrl+C and `ftask serve` again, or `ftask service install` with the options you used before. **My week** is in the menu.

`plugins.json` lists your pages. If it said "kept", add the entry to the list you have:

```json
[
  {"mount": "week", "label": "My week", "module": "my_week", "path": "addons"}
]
```

`mount` is the address (`/x/week`): small letters, digits and `-`, starting with a letter, and not `ask`. `label` is the word in the menu (up to 24
characters). `module` is the file without `.py`; start it with `my_`, because a name Python uses itself, such as `calendar`, does not work. `path` is the
folder the file is in, counted from `plugins.json`. To make a page of your own, copy the file and change these:

* `board_page(sub, query)` returns a status and a whole HTML page. `sub` is what comes after the mount (`/add`), `query` what comes after the `?`.
* `board_post(sub, form)` gets a sent form. Leave it out if the page has none. A form must carry the hidden `_ftoken` line of the example, and
  its `action` must start with `/x/` and your mount.
* Change things only in `board_post`. A link from anywhere can open a page, so opening one must never change anything.
* Put `html.escape()` around everything you did not write in the file itself.
* A page runs no JavaScript and loads nothing from other sites; the board blocks both. Links, tables, forms and CSS work. Leave the `download`
  attribute off links to the board: such a link would not be signed in, so the board takes it off, and a picture is downloaded without it. Give a
  text box its `type="text"`, or it misses the board's look.

You can change the file while the board runs: the next time you open the page it is the new one. Only a change in `plugins.json` needs a restart. If
a page breaks, the board carries on and says so on that page; the error itself is in the window where `ftask serve` runs, or in the service's log.
If your page is not in
the menu at all, the reason is there too, from when the board started. Pages are hidden in streaming mode. Pictures, uploads and files: see the text at the top of [`ftask/plugins.py`](../ftask/plugins.py).

## A message in your chat app

A hook is a program ftask starts when **you** do something on the board. The example posts a line in Slack, Discord, Mattermost or Google Chat, such
as "Answered: Which day should the site go live? (Website)".

1. Make an incoming webhook in your chat app. It gives you an address that starts with `https://`.
   ([Slack](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks),
   [Discord](https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks))
2. Get the hook and say what it is for:

   ```sh
   get chat-hook/chat.py "$C/addons/chat.py"
   chmod +x "$C/addons/chat.py"
   ln -s "$C/addons/chat.py" "$C/hooks/on-done"
   ln -s "$C/addons/chat.py" "$C/hooks/on-answer"
   ```

3. Put the address in a file only you can read. Paste it, press Enter, then Ctrl+D:

   ```sh
   (umask 077 && cat > "$C/chat-webhook")
   ```

Finish a task to try it. There is nothing to restart.

* **What leaves your computer:** the task's project and title, and what you did (`Done`, `Answered`). Not your answer, your notes or a text you
  approved. If your titles are private too, change the line that starts with `text =`.
* **The names say when a hook runs:** `on-done`, `on-answer` (also an approval), `on-message`, `on-note`, `on-upload`, or `on-any` for all of them and for
  cancelled, opened again and ticked steps. One file each; `ln` refuses to replace one you have.
* **What a hook gets:** the event as JSON on its input, and `FTASK_ID`, `FTASK_KEY`, `FTASK_EVENT`, `FTASK_PROJECT` and `FTASK_TITLE` in its environment. It has
  30 seconds. A title is somebody else's text: never paste it into a shell command.
* **Nothing came?** Look at the last line of `hooks.log`, in the folder of `ftask path`. A board on a database of your own choice (`--db`, `FTASK_DB`) runs no hooks
  unless `FTASK_HOOKS_DIR` names their folder.
* Taking an answer back counts as an answer too.
* **On Windows** save the file in the `hooks` folder itself, once for each name: `on-done.py`, `on-answer.py`.
* What an agent does starts no hook. To be told when an agent needs you, turn on
  [alerts on your phone](REFERENCE.md#alerts-on-your-phone) or [on your computer](REFERENCE.md#alerts-on-your-computer).

Hooks can also hand your answer to an agent that has stopped:
[Push human replies](REFERENCE.md#push-human-replies-to-the-agent-that-owns-the-task).

## A queue for your agents

Work that needs no human can wait on the same board, out of your way. Tasks in the project `Agents` do not show in your To do; agents take
them one at a time with `ftask agent next`. The example takes the next job and starts an agent on it.

```sh
get own-queue/run_next.py "$C/addons/run_next.py"
chmod +x "$C/addons/run_next.py"
ftask add --project Agents --key shop/agents/week --lane chores \
  --title "Sum up this week" --why "Read ftask list --status done. Put a summary of the last 7 days, in five lines, in this task's note."
```

Run it once by hand, from the folder the agent should work in. This is Claude Code; any agent that runs from the command line works:

```
"$C/addons/run_next.py" --lane chores -- claude -p "{prompt}" --allowedTools "Bash(ftask *)"
```

`{prompt}` is filled in for you: it tells the agent which job it has and how to finish it, put it off or ask you something. Every run uses your own
plan or API key.

**Nobody is watching this agent.** `--allowedTools` names what it may do on top of what your Claude Code settings already allow. Even
`ftask` alone is not a small permission: with it an agent can put any file you can read on your board, and store a command that runs as you when you close
a task (`--notify-cmd`). So give a lane only what its jobs need, and think twice before you let it read web pages or mail, where a stranger can write
instructions for it. How to give it less: [Start an agent for an ask](REFERENCE.md#start-an-agent-for-an-ask).

When that works, let a timer do it. With `crontab -e`, every hour from 9 to 17. A timer does not know your folders or where programs are: write them out in
full. `echo "$C"` and `command -v claude` print yours.

```
0 9-17 * * *  cd /home/you/work/shop && /home/you/.config/ftask/addons/run_next.py --lane chores -- /home/you/.local/bin/claude -p "{prompt}" --allowedTools "Bash(ftask *)" >> /home/you/queue.log 2>&1
```

* **Lanes** keep kinds of work apart. Each lane does one job at a time; for two at once, give them two lanes and two lines in the timer.
* **A job for later:** add `--waiting-on "date 2027-01-15"` to `ftask add`. The runner opens it on that day.
* **A job that needs you:** the agent puts its question on your board and stops. The runner gives it the job again once you have closed that task.
* **A job that goes wrong** is tried again the next day. Once it has been put off three times, for whatever reason, the next failure takes it out of the queue
  and puts it on your own list, so it cannot go on costing you runs.
* **A job that comes back:** add `--size recurring`, and say how often in `--why`. The agent then puts it off to its next date instead of finishing it, as often as needed.
* **A job that takes long** is stopped after 60 minutes; `--minutes 120` changes that.
* `ftask agent queue` shows what is waiting; `ftask agent stats` shows which agent did what.

## Your own programs

Everything an agent does goes through the `ftask` command, so a script can do it too. Add a task, wait, and use the answer:

```sh
ftask add --project Shop --key shop/restock --title "Restock the blue mugs?" --step "Order 50?" --choice "Yes (recommended)" --choice "Not now"
ftask wait shop/restock --for done
ftask show shop/restock --json
```

`ftask list`, `show`, `notes`, `events` and `files` all take `--json`. Build on that output, or on [`ftask mcp`](REFERENCE.md#mcp-server), and not on the database or on ftask's
Python code: those two can change in any version. All commands are in the [reference](REFERENCE.md#cli).

## Change ftask itself

ftask is open source (MIT): copy it, change it, keep it. It is plain Python with no other packages, and the whole page is one file, `ftask/ui.html`.

```
git clone https://github.com/turbokast/ftask my-ftask
cd my-ftask
pipx install --force --editable .
python3 -m pytest tests
```

Now `ftask` runs from that folder, and what you change there counts from the next start of the board. The tests need `pytest`, and use boards of their own,
never yours. To take in a new version, commit your changes and run `git pull --rebase`. If you and
the new version changed the same lines, git asks you which to keep. To go back to the ordinary
ftask: `pipx install --force ftask`. Your tasks and add-ons stay through all of this.

Prefer an add-on when one will do, because then an update never gets in its way. And if others would want your change,
[tell us or send it in](https://github.com/turbokast/ftask/issues).

## For the agent that builds it

* Put everything in the config folder, never in the installed package. `ftask path` shows the board's data folder; the config folder is in the
  [table](../README.md#where-things-live).
* Try it on a board of its own first: set `FTASK_DB=/tmp/try/tasks.db`, `FTASK_PLUGINS_FILE` and `FTASK_HOOKS_DIR`, and start `ftask serve --port 4750`. The pages and hooks of the real board are then not used. The human has to sign in to see it: you cannot, and must not try to get around that.
* Do not overwrite a file that is there. Do not change the passphrase, the sign-in files or the database.
* Never print a webhook address or another secret, and never put one in a task.
* Show the human the finished file and say what it can reach before they switch it on.
