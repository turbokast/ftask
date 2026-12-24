# Changelog

## 0.5.2 - 2026-12-24

* **Security: on a computer with several users, another user could take over `localhost`.** The board listened on `127.0.0.1` only, and a
  browser that opens `localhost` may also try `::1`. A program of another user on `::1` with the same port could receive the sign-in
  of an open board page, and with it read your tasks and answer as you. The board now holds both addresses, and does not start when
  another program has one. All earlier versions are affected. If other people use your computer: update, restart the board, then run
  `ftask passphrase`, which ends every sign-in made before.

## 0.5.1 - 2026-12-24

* **Move a chat to the Ask page.** When the chat on a task has outgrown it, one press carries the messages, the files and what you had typed into
  an ask and marks the task done. Agents are told that this was not your Done, and a late reply or file finds its way to the ask.
* **Start an agent for an ask nobody took.** Off until you name the programs ftask may start in `settings.json`; see
  [the reference](docs/REFERENCE.md#start-an-agent-for-an-ask).
* **A link you open while signed out asks for the sign-in, then opens.** It used to say "sign in first, then open this link again".
* **Every page checked at twelve sizes, light, dark and with double-size text.** On a tablet the top bar is one row and the tools are in a
  menu; on a phone held sideways the task gets the height; buttons and filters are at least 44 px high for fingers; keyboard hints stay
  away where there is no keyboard; a very large screen shows everything a size up; the marks under a message are easier to read.

## 0.5.0 - 2026-12-24

* **ftask runs on Windows** without WSL (made for Windows 11 and 10 from version 1903; tested on Windows Server 2025): the board, the command, `ftask mcp`, hooks, files, backups and
  `ftask service install`, which adds it to your start-up apps. What differs is in the reference under *Windows*.
* `ftask snippet --append FILE` adds the agent instructions to a file, the same way in every shell.
* Settings files saved by Notepad or PowerShell (with a mark in front, or in UTF-16) are read on every system.

## 0.4.0 - 2026-12-24

* **Choose who does an ask.** The Ask page can name an agent, a model and an effort, and *Your defaults* sets them once for each kind of
  work. Every agent that reads the ask is told. It is an instruction to the agents, not a lock.
* **See who is on it.** `ftask take` (`ftask_take` over MCP) shows on the board which agent is working and on what, and refuses a second agent on the
  same task until the first has been quiet for 15 minutes.
* **Open on Ask.** The board can open on the Ask page instead of To do (*Your defaults*).
* **Streaming mode no longer shows your agents' names** beside their messages and in a task's history. In 0.3.0 it did.
* **A send that was cut off half-way keeps all its files** when you press Send again, also two with the same name and size.
* `ftask_wait` returns after 25 seconds by default (it was 50), because some clients give up after 30.
* **You stay signed in.** The board asks for the passphrase after 24 hours without use (it was 8). One sign-in covers every tab of
  that browser, also one you open later, and restarting the board or the computer no longer signs you out. The board keeps hashes of
  its sign-ins, never the sign-ins themselves, in a file only you can read beside the database. Updating to this version asks once more.
* **Sign out works for the whole browser.** Every tab with the board, the Ask page or a plugin page clears at once, and it asks first
  when any of them has words you have not sent. A file you opened in a tab of its own stays there until you close it.
* **A form that was open while the board restarted still sends.** The Ask page and plugin pages used to say it was too old. A double
  press sends a plugin's form once, and a later press of the same button asks before it sends again.

## 0.3.0 - 2026-12-23

The board grows from "tasks with steps" into the whole loop between you and your agents.

**Upgrading from 0.2.** Your tasks, notes and files carry over (the database is updated the first time 0.3 opens it; take an
`ftask backup` first if you like). Then run `ftask passphrase` once, because the board now asks you to sign in, and restart `ftask
serve` or the service. If you already have a project called `Agents`, or keys with `/agents/` in them, choose other names for the
agents' queue in `settings.json` (`agent_project`, `agent_key_part`); otherwise those tasks leave your To do list.

* **A new look.** Black and silver (platinum in light mode, following your device), with one new typeface, Mona Sans. The only light is
  yours: an answer you give is ringed in blue and gold.
* **Sign-in to read.** The board shows tasks only after you sign in.
* **Cookie for reading only.** The sign-in cookie holds its own token that only reads accept, so another local server that
  receives it cannot change anything; form posts need a token only the signed-in tab can fetch (`/api/form-token`).
  Plugin pages no longer carry the form token in their HTML: the board's small script fills the `_ftoken` field.
* **The cookie opens links only.** The task list, tasks and events need the signed-in tab's own header, so a server that
  receives the cookie cannot read them (files and `/x/` pages still open with it). The page no longer carries the list itself in
  streaming mode.
* **You approve what you saw.** A decision carries the step as it was on your screen. If an agent changed the text, the
  recipient, the subject or the time meanwhile, nothing is recorded: the new text is shown with a note, what you wrote is kept,
  and the buttons rest for a moment. Questions work the same way, also in streaming mode; an answer is dropped when the agent
  changes the value shown with the question. A decision or answer already saved goes too when the agent changes the step's link.
  If the agent removed the step or put another kind in its place, the new steps are shown and what you wrote stays above them
  until you dismiss it or reload the page, also when you left the task while it was saving. In streaming mode a typed answer
  never moves into another question; an answer you are typing when you switch the mode on is saved first and shown masked, like
  any saved answer. An open task shows an agent's change within seconds, also when you have not clicked anywhere since you
  opened it.
* **Done waits for your words.** Pressing Mark done or Cancel straight from a box first saves what you just wrote or clicked, so the
  agent never hears of a closed task without it. If something could not be saved, a message was typed but not sent, or a file is
  still uploading, the task stays open and says so beside the button. So it does, once, for an edited text you did not approve and
  a file that was not uploaded. An answer you were typing when the agent changed the question goes only when you press Enter or edit it.
* **What you typed stays.** An edited email you have not approved and a message you have not sent are still there after going back to
  the list or a reload (kept in that browser tab only). After an edit, **Approve my changes** is the main button, so your edit is not
  dropped by a habit tap; the original can still be read and approved.
* **Asks reach an agent.** The example hooks now deliver a new ask (to the agent that last worked on that product, else to the next
  session that starts); before, an ask no agent owned was never shown to one. The Ask page says where an ask really is, and leaves out
  the product list when there are no products. The agent instructions tell agents to look for waiting asks (`ftask unhandled`).
* **Sign out** is in the menu; it asks first when you have words that are not sent.
* **Waiting** says in the list what each task waits for.
* **A "Done for you" card stays open while you read it.** It used to give way to the next task as soon as the list was read again. "Undo
  this" can be asked once, and the card says so until the agent answers.
* **Phone fixes.** Large text on a small phone no longer cuts off Next and Cancel; phone numbers show as "Call ..." and open no tab.
* **A date that does not exist** in `--waiting-on "date ..."` is refused, instead of a task that never comes back.
* **A new passphrase signs everyone out.** `ftask passphrase` ends every session on every device, so somebody who knew the old one is out.
* **Sign in once per browser.** A new board tab takes over the sign-in of another open one, and a tab that waits at the sign-in goes
  on when you sign in elsewhere. A change that is still arriving when its session ends is refused.
* **Nothing written at the same moment is lost.** A note you save while an agent writes one keeps both; words you type while an answer is
  saving stay in the box; an answer put back because the question changed is still there after leaving the task or a reload. A tick on
  a step the agent has just replaced is refused and the new step is shown. A link to a task added a moment ago opens it.
* **Damaged databases are said out loud.** `ftask backup` refuses to keep a copy of a damaged database (so `--rotate` never pushes
  the good copies out for it), and commands, the board and the MCP server say the database is damaged instead of printing a traceback. The restore steps in
  docs/REFERENCE.md now also move away the `-wal` file a killed board leaves, which used to undo the restore.
* **Private backups.** `ftask backup DEST` writes a file only you can read, whatever the folder and umask; in a folder others can
  write to, a file swapped in meanwhile gets nothing and the backup says so.
* **Slow clients cannot fill the board.** At most 128 connections at once, 60 seconds for a request that is not signed in, and
  a refused request's big body is not read.
* **Sign-in lock per address.** Wrong passphrases lock the address they came from, twice as long each time (up to an hour),
  so one guesser on another address can no longer lock you out (programs on the same machine still share your address, and 100
  failures from many addresses together pause sign-in for everyone).
* **`--host 0.0.0.0` keeps the Host check:** IP addresses and the machine's own name pass, other names are refused.
* **Phone layout.** The board is laid out for a phone first; reach it privately over Tailscale (`tailscale serve` plus
  `ftask serve --allow-host <name>`, see the README).
* **Service for the phone.** `ftask service install --allow-host <name>` writes the Tailscale name into the background
  service, so a phone can reach it without editing the unit by hand.
* **Sign-in for the human.** `ftask passphrase` sets the passphrase you sign in to the board with (scrypt hash, `0600` file).
  Only a signed-in board records your ticks, answers, notes, uploads and Done; the CLI refuses `--by founder` and `--by human`.
* **One-click questions.** `--choice` (2-20, `--multi` for several) makes a step a multiple-choice question with your own-answer
  box; read the answers with `ftask show`.
* **Approve the exact text.** `--approve` (with `--to`, `--subject`, `--not-before`) shows a text word for word; you approve,
  edit or refuse it. `ftask approved KEY N --text-only`, `ftask ready` and `ftask used` give the agent exactly the text you approved.
* **Messages on a task.** You write to the agent on any open task; it answers with `ftask reply` (unread badge, status unchanged).
  `ftask wait --for message` wakes it.
* **Ask page** (`/x/ask`). Type or dictate a request; it becomes a task under the `ask/` prefix for the product you pick
  (or the `claude` CLI picks, if installed); an idle agent hears of it through your push hook.
* **Confirmed actions.** `ftask handled KEY "what was done"` confirms an agent acted on what you did; `ftask unhandled` lists
  what nobody confirmed.
* **Kinds and lines.** `--kind` (decide, approve, sign-in, pay, call, console, read, post, do, notice); a `notice` is created
  already done ("Done for you: ..."). `do`, `console` and `sign-in` tasks need `--tried` (what the agent tried first). `--line`
  ties a task to a product line from an optional lines file.
* **Your time, measured.** `ftask stats` shows the estimate beside the time you really spent; an optional budget file and
  `ftask budget` compare it with the hours you want to give each kind of work (bucket ids, roles and `points` are yours).
* **The agents' own queue.** `ftask agent queue|next|claim|release|defer|promote|drop|stats`: agents take, claim and put off
  their own dated tasks with a reason; a chore cannot be put off more than three times. `ftask run` (called from your
  session hooks) records agent sessions.
* **MCP server.** `ftask mcp` gives Codex, Cursor and any other MCP client the agent's side of the board as eleven tools (add, wait,
  show, list, news, reply, handled, approved, used, attach, close). Standard library only; MCP 2026-07-28 and the earlier
  versions.
* New demo and phone screenshots, made from the real board by `docs/media/make_demo.py`.
* **Your words stay yours.** An agent can no longer replace a note you wrote, and `ftask notes` says who wrote each note. Cancelling a
  task withdraws the approvals on it for good, also if it is reopened, and you are asked again if an agent brings its earliest time forward.
  Re-adding a task you already closed changes nothing on it unless the agent reopens it (it used to rewrite the closed task).
* **Phone alerts (optional).** `alerts.json` sends one fixed sentence to your phone through ntfy when an urgent task arrives.
* `GET /api/config` now needs a sign-in, and a bad `after` on `GET /api/events` is a plain 400.
* **Settings, nothing built in.** The names ftask uses for the agents' own tasks (project, key part, optional title prefix,
  the words `ftask agent defer` writes), the Ask key prefix and default line, unattended actors and the board's `timezone`
  (default this machine's) come from `settings.json` in the config folder or `FTASK_*` variables, with neutral defaults.
* The owner context is generic: the Claude Code and Codex ids, the folder, and any `FTASK_OWNER_<NAME>` you set.
* The push example is now `docs/hooks/on-any.push.example`: it delivers through a command you choose (`FTASK_PUSH_CMD`).
* `ftask snippet` (the agent instructions) rewritten for all of the above.

## 0.2.0 - 2026-10-26

* **Push human replies to the agent that owns the task.** ftask now records, per task, the agent context of the last
  agent-side event (terminal pane, Claude Code session, Codex thread, folder) in a new `owners` table (database migration v3,
  applied automatically) and passes it to hooks and `--notify-cmd` commands as `FTASK_OWNER` (JSON). Nothing is recorded
  when none of those environment variables is set; human events never change the owner.
* New example hooks in `docs/hooks/`: a push example (sends the reply into the owner's terminal pane, or queues it in an inbox
  file; replaced in 0.3.0) and `inbox-hook.example` (a Claude Code / Codex `SessionStart` and `UserPromptSubmit` hook that shows
  queued replies). Configuration snippets in the README and `docs/REFERENCE.md`.
* README: demo GIF.

## 0.1.0 - 2026-10-23

* Initial public release.
