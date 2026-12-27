# Changelog

## 0.8.0 - 2026-12-27

* **Alerts on your phone need no app now.** Turn on *Alerts on my phone*, scan the code with the phone's camera, press *Turn on alerts* on the page that opens and
  allow them. That is all: the phone's own browser shows the alerts from then on, also when it is closed. Tried with Chrome on Android; Firefox, Edge and Samsung Internet should work too.
  On an iPhone or iPad (iOS 16.4 or later) the page first goes on the Home Screen, as Apple asks, and says how; not tried on a real one yet. Up to four phones; each is listed with *Forget*. What
  you are told has not changed: that there is something on your board, never what, with your choice of everything or only what is urgent, and quiet hours.
* The page for the phone is on ftask.dev, because a phone's browser allows alerts only from a page with a secure address. You trust that site with connecting the
  phone and with showing the alert; it never gets anything of your board. The alerts themselves go from your computer straight to the alert service of the phone's
  browser, signed with a key that stays in `alerts.json` on your computer, and they are empty: the phone shows a fixed sentence by itself. The page's code is in
  `examples/phone-page`, for reading and for serving it yourself. See [the reference](docs/REFERENCE.md#alerts-on-your-phone).
* Alerts through the ntfy app go on as they were. *Use the ntfy app instead* turns them on that way, and a board that has them offers *Connect my phone without ntfy*.

## 0.7.0 - 2026-12-27

* **Alerts on your phone, turned on on the board.** *Alerts on my phone* (under *More* in a narrow window): install the free ntfy app, scan the code the
  board shows (on an iPhone, type the name it shows), send a test. Your phone then tells you when a task, a question or a reply comes in, also
  when no browser is open, as long as the computer the board runs on is on and online. It says only that there is something on your board, never
  what. Choose everything or only what is urgent, and quiet hours. Before, this needed a file written by hand and told only of new urgent tasks; such a file works as it did. See
  [the reference](docs/REFERENCE.md#alerts-on-your-phone).
* **A second press of *Mark done* no longer closes the next task.** The next task comes with its button in the same place, so a double tap closed that one too, unseen. A press
  within 0.7 seconds of the change does nothing now, and "Done." has an *Undo* button for 7 seconds.
* *Mark done* asks first when a step wants a file that is not there. Tick the step if no file is needed.
* With no connection, *Mark done* says beside the button that the task is not marked done, and what to do. Before, only "Offline, retrying" showed. Send on the Ask page keeps your
  words on the page instead of leaving it for the browser's error page.
* When you close the sign-in, it stays closed and the page has a *Sign in* button. Before, it came back by itself and the page said it was offline.
* When you answer, or change an answer, on a finished or cancelled task, the page says that the agent may not see it, and to press *Reopen*, then *Mark done* again.
* A wrong passphrase says how to set a new one. At double text size, the tab names, the number on To do and the search box are no longer cut off.
* **A proposed change to your board says what it would change now.** When you changed or reset your board in another tab, an open proposal still listed the
  difference from before, and *Use it* could change more than it said. The list is now brought up to date, and a press on an outdated one changes nothing and says so.
* An agent in tmux is still woken when another agent that goes by the same name has only read your message. Before, that reading stopped the wake-up.

## 0.6.1 - 2026-12-27

* **What you are typing stays when the task changes under you.** When an agent closed, parked or changed the task you had open, the next task took
  its place and the words you had just typed were out of sight. The task now stays open, says what happened, and waits until you go on.
* A message you typed before the task was closed can still be sent from it.
* A finished task shows the answer that is stored. Before, an older answer of yours that was not sent could show in its place.
* In streaming mode, your agents' own tasks and your asks stay out of To do. Before, some were listed there as yours.
* The number on Done counts your tasks only. On a board with more than 300 finished tasks it also counted older ones of your agents.
* **The words you approved are not lost when an approval stops counting.** When you had approved your own version and the task was cancelled, or the agent
  changed the text, a file or the send time, you had to type it again. It is now back in the box, not approved, when the text is still the same. Otherwise it is shown beside the
  new text. The agent cannot send it until you approve it again.
* **Undo brings back the right words.** After Undo, older words could take the place of the ones you approved last, and an edit was gone when you pressed Undo on another device, or
  after a reload. Both versions are now there: the one you approved in the box, the other beside it.
* The same words written for two people are kept apart: when one of the two is sent, your edit for the other stays.
* What you are writing stays in the box when only the send time changes, and *Approve my changes* approves what you see there.
* Your edit goes with its text when the agent moves the step to another place, and a new step shows at once while you are writing. Before, it stayed hidden.
* The board no longer says "Nothing was saved" about an edit that you had approved, also when it was sent while you were elsewhere.
* **A chat you moved to Ask keeps its files when the task gets newer ones.** When an agent put a newer version of a file on the old task, the file disappeared from the ask. The ask
  now keeps the version that was moved, and the task has the new one.
* `ftask wait --for message` ends at once when you move that chat to Ask, and says which ask it is. Before, it waited on when the move closed the task.
* **A full disk cannot damage a file that is being replaced.** When an agent attached a newer version and the board could not record it, the old version was already gone and
  the task showed the new one under the old one's details. The old version now stays until the new one is recorded.
* A task you opened from a link makes way for the next one when you are done with it, as every other task does. Before, the finished task could stay on the screen. A link
  to the task you have open keeps it open.
* An open Ask page is less work for the computer that runs the board, most of all when you have many finished asks.
* An agent that answered your first message without opening the task could still close it over one you sent after that answer. It must now read that one first.
* The same holds when two agents work on one task: an agent that has read an earlier message of yours must read the newest one itself before it can close the
  task. Before, what one had read counted for the other as well. It also holds for what you write in an ask after you moved the chat there.
* While you typed an answer to a question and the agent put another step in its place, the page could stop at "Offline, retrying", or show that step's tick or answer on
  your question. It now goes on, and your question shows only its own answer.
* `ftask wait` no longer misses a message, a close or a move to Ask that comes in the moment it starts.
* `ftask add --json` with a list that stops half-way prints the tasks it saved, and from which one to send the list again. Before, it printed only the
  error, and sending the list again made tasks without a key twice. A task whose files could not all be attached is named, with those files.
* Another program on your computer that serves a page on `localhost` could leave a cookie that made the Ask page and plugin forms refuse what you sent, also after a new sign-in.
  A cookie like that is now passed over. It could never read or change anything.
* The key that lets the Ask page and plugin forms send is no longer in the page at all, only in what is sent.
* When the cookie that hides the Ask page and plugin pages in streaming mode was lost, those pages showed everything. The board now puts it back when you open or reload it.
* `pip install "ftask[vault]"` also installs the add-on for logins and secrets. It is a test release for Linux and Windows and needs Python 3.10 or newer. With pipx, and
  for switching it on, follow [its own page](https://github.com/turbokast/ftask/tree/main/vault#readme).

## 0.6.0 - 2026-12-26

* **The board tells you when an agent needs you.** Switch on *Tell me when an agent needs me*, keep the board open in a tab, and your browser shows
  an alert when a task, a question or a reply comes in while you work in another window. No other program and no other service. See
  [the reference](docs/REFERENCE.md#alerts-on-your-computer).
* The number in the tab's title is right while the tab is in the background. Before, it stood still until you opened the tab.
* **Your agent can do the whole set-up.** Paste one line to it; it installs ftask, keeps the board running and connects itself. You choose the
  passphrase and press one button. The steps are written for the agent: [docs/AGENT-SETUP.md](docs/AGENT-SETUP.md). An agent has been through
  them on Linux; on macOS and Windows not yet.
* `ftask service install` writes nothing when the computer has nothing to keep the board running (a container, or WSL without systemd), and says
  to run `ftask serve` instead. Before, it left a file behind that started nothing.
* **The first task has a guide beside it:** open the task, answer it, press Mark done. It goes away once you have closed a task. *Start* is now
  *Open first*, and is not shown while a task is open, where it did nothing.
* **A link to a task your agent has just added opens that task.** When the board was saving something at that moment, or drew itself again, it
  sometimes opened another task instead.
* **A link never opens another task instead.** A link to a task that is not on the board says so and shows the list; before, it opened the first task
  there was. A link to an old finished task, which the list no longer holds, opens that task.
* **A note or an answer that could not be saved is not lost.** When the line was down and you left the task, the words were gone. They are kept in the
  tab now, a note from the first letter, and it is saved by itself when you open the task again.
* A file that is on the board is no longer called "Not uploaded" when the list could not be read just after it.
* The first reply on a finished task that you have open is shown. Before, it said "New reply", did not show it, and counted it as read.
* *Mark done* works as soon as a file is uploaded. For a moment after "Uploaded" it was refused, and the reason went away at once.
* *Mark done* on a task with an unanswered question says so on the card. Before, nothing happened if the browser's question was refused or blocked.
* On the Ask page, files picked in two goes are all sent. Before, the second pick replaced the first.
* **Make it yours.** Tell your agent how you want your board: "make it dark green", "give me a list with everything under 5 minutes", "open on
  Waiting". It proposes, you see a preview on the board, and nothing changes until you press Use it. *Make it yours* in the menu has Undo and
  Back to the original. A colour that would make text hard to read is refused, and the text you approve and the sign-in always keep the
  original look. For agents: `ftask_customise`, or `ftask yours`. See [the reference](docs/REFERENCE.md#make-it-yours).
* **A guide to changing anything, with three examples that run:** a page of your own on the board, a message in your chat app when you answer, and a
  queue your agents work through by themselves. See [docs/EXTEND.md](docs/EXTEND.md). In `plugins.json`, `path` may now start with `~` or be counted
  from the folder of that file.
* **An approval ends when the agent swaps a file.** When an agent replaces or removes a file on a task after you approved a text there, the
  approval is withdrawn and the board asks you to look and decide again. Before, it stayed good for the new file.
* **The Ask page is shorter.** The link to your defaults is with the other settings, and Send is beside Add files on a phone.
* **Sign out asks before it drops a note or an answer.** Words typed in a note or in "Your own answer" and not saved, here or in another tab, were
  dropped without a question. A note that the click on Sign out itself saves is now saved first.
* **Nothing added to a note at the same moment is lost.** In streaming mode, words added to a note could replace a line an agent wrote just
  then, and be stored twice when the board restarted at the wrong moment. Two agents adding to one note could lose a line too.
* **An agent that ftask started is never doubled, and its end holds nothing up.** On Linux and macOS, when the part of ftask that looks after a
  started agent was killed outright, your next message started a second agent beside the first. It now waits until the first has ended. And a
  message that an agent had not answered when it stopped, or not even read, now starts another; before, it could stay unanswered without a word.
* **A message you add while an agent is working is not lost.** An agent could answer your first message and close the ask without having read the
  second. ftask now refuses to close it, and tells the agent to read what you wrote. That holds for any task on which the agent had opened an earlier message
  with `ftask show` or confirmed it, and `ftask handled` alone no longer counts as reading the new one. `ftask show` now takes `--by`.
* **With a keyboard you stay where you are.** After an answer, an approval, Undo or a sent message, the focus went back to the top of
  the page. In Safari the shortcuts did nothing until you clicked somewhere after signing in.
* **Mark done can be pressed at once on a phone.** While a task slid into view the button was off the screen for a third of a second, and a quick tap did nothing.
* **Streaming mode stands a restart.** The first click after the board restarted was refused with "the agent changed this step".
* **A file for a closed task is not dropped in silence.** `ftask add` and `ftask_add` say it was left out, and which command adds it.
* **A note you correct in streaming mode stays one note.** When the board did not answer in time and you changed or added to the words before
  the next try, the note was split over two lines or held both versions.
* **A file that was not uploaded stays on the card** until you attach it again or dismiss it, also when the agent changes the task meanwhile.
  Mark done names the file. After you cancel an upload, it works at once.
* **Mark done says why.** When your answer cannot be sent because the agent changed the question at that moment, it says so, and a reason you
  have dealt with goes away.
* **A reply that arrives while you read keeps its New badge** until it has been on your screen.
* **`ftask service install` says "running" only when the board runs.** It looks first whether something has the port on either address of
  `localhost`, says so and leaves the board you had running. If the new board does not come up, it fails and names the log; on Linux and macOS the board you
  had starts again.
* **Restoring a backup moves the old `files` folder aside** instead of copying the backup's files into it. The commands are in the reference.
* On a full disk, an old sign-in from before a new passphrase no longer costs you the live ones at the next restart.
* A step can link to a page of the board itself (`--link /x/ask`), whatever address you open the board on.
* In streaming mode a phone link says that its number is hidden.
* **A script cannot replace your passphrase by accident.** `ftask passphrase` always asked for the current one, but a script that called ftask's
  own code for it was not asked. Now nothing in ftask replaces your passphrase without the current one, and the old file stays beside the
  new one as `founder-auth.json.previous`.
* A tick has to say which step it is about, as an answer already did (a very old open page has to be reloaded). An agent's name that
  holds nothing you can see is recorded as `cli`.
* **An agent that stopped in tmux wakes up when you answer.** Off until you name the programs to wake in `settings.json`, for example
  `{"wake_tmux": ["agy"]}`. ftask then types one line of its own into the agent's pane, never your words. It waits while it sees a question open
  there, leaves a half-typed draft alone, and types nothing when the agent has quit. A few rare cases remain:
  [the reference](docs/REFERENCE.md#wake-an-agent-in-tmux) names them.
* The push example no longer suggests a bare `tmux send-keys ... Enter`: that approves an open question. If you use it, change to the setting above.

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
