# Changelog

## 0.9.0 - 2027-01-02

* **A download of an ftask Cloud board opens here.** `ftask import ftask-export.zip` adds its tasks, steps, answers, messages, history and files to your board, once you have given your passphrase. What is on your board already is not changed, and the same file twice adds nothing twice. When anything in the file is
  damaged, nothing is added. Project notes stay in the download, and on a board of several people each message starts with its writer's name.
  When an agent's file is missing in the download or not as it was, your decision about a text on that task that was not sent yet is to be made again.
* **A key or token in an agent's reply is refused,** by the same check that a note had already. So is one in `ftask handled`, and in what the tools `ftask_reply`, `ftask_handled` and `ftask_close` say. Nothing is stored, and the agent is told what to do instead.
  It goes by what a key looks like: a short password, or a token inside a link, is not recognised, and a long id, a full commit, a file's hash or a long file name with a digit in it can be refused too. The first 8 characters, or a shorter name, will do.
* **So is one in what a task waits for, and in why it was put off:** `ftask wait --on`, `ftask agent defer --reason`, and `--waiting-on` and `--defer-reason` of `ftask add`. Nothing is changed then.
  And an agent with a long name with digits in it can give evidence or a reason again: that name looked like a key itself. It is cut short in the note now; the history has it whole.
* **A file name with a date in it is no longer taken for a password.** A message, note or answer with a name such as `2026-12-31-weekly-sales-report-summary.md`, or the full path of that file, was refused with *This looks like a password, key or token*.
  A name of plain lower-case words and dates joined by dashes is let through now, and so is its path when the folders are plain lower-case words too (`/Users` on a Mac counts). Anything else, and it is checked as before.
* **On a Mac, ftask says so when its Python cannot keep a passphrase.** `uv tool install ftask` may take the Python 3.9 that comes with Apple's developer tools. That one has no scrypt, so `ftask passphrase` ended in a traceback, and a board started with it
  let nobody in. `ftask passphrase`, `ftask serve` and `ftask service install` now say what to run instead (`uv tool install --force --python 3.13 ftask`), and a board that runs already is left running.
* **The board starts without waiting for a name from the network.** With `--host 0.0.0.0` it asked for the computer's full name first: on the Mac we tried that took 40 seconds, and `ftask service install` gives up after 30. That name is let in as soon as it is known now.
* **Waking an agent in tmux knows a Python program on a Mac,** where the running program is called *Python*, with a capital.
* **A new board says how to connect an agent.** Until the first task has come, *To do* shows *Connect your first agent*: pick yours, copy its line, and see what to say to it. Before, a new board only said *All clear*.
* **Next goes on from a *Done for you* card.** Opening one moved it to the end of the list behind your back, so *Next* and `j` did nothing there, and *Open first* could leave you stuck on it. It keeps its place at the top while it is open.
* **A search says where the task is.** Beside *No matches* a wide window said *All clear. Nothing needs you right now*, also with tasks open. It says *No matches* now, and when the words are in *Waiting*, or in a finished task the board still lists, it says that, with a button to go there.
* **The message after *Mark done* stands over the list, not over the card,** in a window that shows both. There it could cover the note box, or the buttons of a short card.
* *Saved. Nothing is listening yet* under your message goes once the agent has answered.
* `ftask add --json`: `"by"` in the JSON is who did it, as `--by` is. Before, the history named another agent, and a note said that no `--by` was given. `--by` and `FTASK_BY` come before it.
* **One agent sends an approved text.** Two agents can hear of the same approval, and both could send it. An agent now takes the send first, with `ftask sending` or the tool `ftask_sending`, which also give the text: the first one gets it, every other one is refused and told
  who has it, also one under the same name or key. If the first one goes quiet, another may take it after 10 minutes (`--minutes`), and is told to look first whether it went out. That holds too when you change or approve the text again meanwhile, or when an agent puts the steps in another order, and with the claim's code (`--claim`) `ftask used` does not mark your new words as sent when the agent took the old ones.
  The tool `ftask_approved` refuses while an agent is sending; the command `ftask approved` still prints the text. ftask sends nothing itself: an agent that does not ask first is not stopped.
* **A hook that runs too long is ended with everything it started.** When its time was up and the hook itself stopped, a program it had started that takes no notice of the first signal ran on for ever (Linux and macOS).
* **A folder called `founder-tasks` is left alone.** Builds from before the first release kept their board there, and ftask still opened it when it had no board of its own. No released version ever made that folder. The board is in the
  `ftask` folder only.
* **The open task says *Due today* on the right day.** It went by the date in UTC, the list by yours, so for part of the day, further west or east, the two did not agree. Both go by the day where you are now, also on a board that stays open past midnight (a task with words you have not sent yet follows once they are sent).
* **A double-click on *Mark done* does nothing to the next task.** The next task comes by itself, with its buttons where your finger still is. A second press within 0.7 seconds could approve a text or pick an answer there.
  Now it does nothing, whatever button of the new card it lands on, also after *Cancel*, *Reopen*, *Move to To do* and *Go to the next task*. A task you go to yourself takes your press at once.
* **A file stays with its step.** When an agent put a step in above, took one out or changed their order, the files that were there already stayed at the old number, so yours showed at another step and `ftask files` named that one.
  They go along with their step now, the agent's own files too. The agent's own also when it put one wrong letter in a long word of the step right (not in a word with a capital: that can be a name). A step that differs only in small words (*the*, *please*) keeps its file and does not ask for it again, but your file never goes to a step that asks for something else. When its step has gone, or cannot be told for sure, it is under *Files* on the task, and `ftask show` says where it went.
* **Your file never goes to a step with another name in it.** One letter's difference in a long word counted as a typing slip, so a file you gave for Martin's invoice could move to a step for Marvin's. Now it is under *Files*, and the card asks.
  The same when a word is added or left out (*signed*, *not signed*), when only the value, the link, the options or the sort of file changes (invoice INV-2041, then INV-2042), and when several steps say the same and the names above them change. A tick on such a step goes too. A file still on its way to a step whose value, link, options or sort of file changed is refused.
* **A file that comes back to a step shows at once.** When an agent put its file on a new step after the old one had gone, a board that was open went on showing it under *Files*. `ftask attach` says where it is now, and `ftask show` has it in the history.
* **A file goes to the step you chose it for.** When an agent put a step in above while your file was on its way, the file landed on the step that now had the old number. It goes to the step you pressed now, wherever that is.
  When that step has gone or says something else, the file is refused, and the card says so: attach it again where it belongs.
  When several steps say the same (*For Martin*, a file, *For Marvin*, a file), only the steps around them say which is which. So there the file is refused when any step of the task changes before it has arrived.
* **Buttons that moved wait.** Whatever an agent changes above them while you have the task open (a longer step, one more, no file asked for any more), the approve buttons and the options of a question wait 1.5 seconds when they stand
  somewhere else than before. What moves nothing costs no wait.
* **Streaming mode hides the whole saved note.** The card said *Saved note (hidden on stream)*, but below it stood the note itself, with only what looks private masked. No word of it is on the page now, nor sent
  to it, until you switch streaming mode off. What you type on air is still added to the note.
* **A hidden character in a text to approve is refused.** An agent could put a character in it that turns the reading order round or takes no room (U+202A to U+202E, U+2066 to U+2069, U+200B, U+2060, U+FEFF), so
  that you read something else than what is stored. That is refused now, in the recipient and the subject also the direction marks (U+200E, U+200F, U+061C), and the agent is told which character and where. Joined emoji and Persian stay,
  your own words are never refused for it, and tasks stored earlier still open.
* **A tick goes when the step says something else.** When an agent rewords a step you had ticked, the tick goes, also when only the name of the file it asks for changes. A new link or value keeps it, except on a step that asks for a file.
* *Not before* on an approve step, and the time of a decision, show the year when it is not this one.
* The address that opens a step's link takes the whole id only. With the short ids of the command line, somebody with just the link cookie could find links by trying letters.
* **A file on an approve step is shown.** A file that an agent put on the very step you approve (`ftask attach --step N`) did not show anywhere on the card, although your approval counted it as seen.
  It now shows at that step, above the text. A file that comes to any step while you have the task open shows at once too, or under *Files* when its step is not on your screen yet, and the options of a
  question, and the approve buttons, wait 1.5 seconds when a file moves them, also one that you upload yourself on a step above. A picture or video keeps its place on the card from the start, so that one that loads late moves no button. A question that also asks for a file now has its own place to put it.
* **A box you are in already keeps the keyboard.** A card that has just opened puts the keyboard on its title a moment later. Whoever was in a box or on an option by then was taken out of it, and what they typed, or their
  Enter, went nowhere, and the card jumped to its top.
* **Enter held down on an option answers once.** With the keyboard, an option has the focus again after each save, so a held Enter switched the answer on and off and could leave it empty. In the box for your own answer it sent the same answer many times. A click elsewhere while
  an answer is being saved no longer brings the focus back to the option, and when an agent makes a pick-any question a pick-one question, the focus goes to the title and not to an option.
* The page that connects a phone (`examples/phone-page`, ftask.dev): a network that has used up its 30 tries in an hour is now refused before the
  rest of the database work, not after it, and the addresses of one IPv6 network (a /64) count together. If you serve the page yourself, deploy it again. Boards need nothing.
* **The alert on your phone also comes when a changed file ends your approval.** When an agent replaces or removes a file on a task after you approved a text there, the
  text is to be approved again. The board said so, but the phone was not told. `ftask show` now says it in the history too.
* **A changed file is always said before you approve.** When an agent changed the files on a task you had open, the line that says so could disappear when the card was drawn again, when the step
  moved, or after Undo. It now stays until you decide or reload the page, also when the agent adds, takes away or rewords steps, and the buttons wait 1.5 seconds, as they do after a changed text.
  Files you decided on on another device are not called changed. After Undo with the keyboard a long text no longer scrolls back to its top. With the keyboard on a button when the text changes, the focus goes to the line that says so. Another version of a file, put on
  another step under the same name, now ends your approval too. On a closed task it is refused, as replacing the file there already was: give a signed or sent copy a name of its own.
* **A session that ends no longer frees the tasks of another one with the same name.** When two agents went by one name and one of them ran `ftask run end`, the claims of the other
  were released too, and a third agent could start on work still being done. Now only its own claims are released, and those under its name that have no session id or whose session
  has ended.
* **A message is not sent twice when the board's answer to it is lost.** On a bad line the board could have stored your message while the page said "Not sent", and a second Send stored it again. The page now says
  that it does not know, a second Send stores the message only once, and the box empties by itself when the message turns up above. Moving the chat to Ask takes it along once too. A new message with the same words is still a new message.
  A message, or a move to Ask, that has had no answer for 45 seconds can be sent again too, also when the board restarted meanwhile.
  This holds for several messages in a row whose answers were lost, and for what you type after one: only the new words stay in the box, the cursor stays where it was, and a word that your phone's
  keyboard is still busy with is not doubled. A note that gets no answer no longer holds the card. "Yesterday" and "Pay 10.50" stay whole after a lost "Yes" or "Pay 10".
* **A note is stored once, as you last left it, also on a bad line.** A note whose answer was lost is tried again by itself after a moment, also when you have gone on to another task, and the line says *Saved* once the board has it.
  Words you took back after a lost answer do not stay in the note or come back later, in streaming mode too, and several wordings in a row leave only the last. The question "You typed this, and the note was changed" is
  gone: the board now knows which saves it has had. "Pay 10." and "Pay 10 0", half typed after a lost "Pay 10", stay whole.
  Taking back words that never reached the board does not remove the same words written on another device, and many long wordings in a row on a bad line no longer make the note too large to save.
  A line you take out and then put back while no answer comes stays in, unless another device was the last to take it out.
  Once you have emptied a note, what you write in it is yours, also when an agent once wrote the same.
* While a message is being sent, a card that is drawn again says "Sending…" and does not offer Send again. When the message fails, that card says so.
* When an agent added a post above the ones you were editing and your approval was refused for it, your words went to a notice instead of the box of their own post if you also had a half-written note or message.
  They now go with their post, unless you are typing in one of those boxes at that moment; then they are shown beside the text, as before. The keyboard focus no longer jumps from one notice to the Dismiss button of another.
* When two steps have the same words and the agent swapped them, a tick no longer shows on the wrong one while you are typing on that task.
* An agent that first reads a chat after you moved it to Ask is now noted as having read it, so it cannot close the ask over your next message. A message it had not read when the chat moved now keeps the ask open until it is read.
* In streaming mode, a name that is hidden in one place on a task is hidden wherever the task writes it the same way. Names such as McDonald and O'Brien are hidden whole. Before, "Jane Fraser" could still be read in the title
  while it was hidden in the steps. "Call Jane Fraser" as a title is now enough to hide the name, whatever the project is called.
* When you go on air with a project chosen, its name no longer stays in the heading and the address.
* In streaming mode, names with accents are hidden whole, a person's name known only from the project is hidden in the title too, and the page shows no project name while the list loads. A task with very many
  names no longer holds the board up.
* In streaming mode, a picture or video is not loaded until you hold Shift and click it. Before, a strongly blurred copy was on the screen.
* **Another program on your computer can no longer open your files and asks with your sign-in.** A cookie kept the board's links signed in, and browsers send a
  `localhost` cookie to every port. A page of another program on your computer, opened in the same browser, could use it to read files, the Ask page and plugin pages. It could never read
  the task list or change anything. That cookie is gone: a service worker, which your browser keeps for the board's address and port alone, signs these links in now, and a copied old cookie opens nothing.
* You stay signed in over this update. Reload a board tab that was open during it, or its *Download* buttons do nothing.
* Files, the Ask page and plugin pages need a browser with service workers, at `localhost` or an `https` address. Where they cannot open, the page says why.
* If you made a page of your own: a link with the `download` attribute now opens in a new tab. Pictures are still downloaded; a page or a picture with `inline=1` is shown.
  In a built HTML file (`board_file`) take the attribute off yourself: such a link no longer works there.
* To save a file, press *Download*. The browser's own *Save link as* may save a sign-in page instead.
* A message or form that arrives only in part, because the connection dropped, is refused. Before, the part that arrived could be saved.
* **Streaming mode no longer stays on by mistake.** When the browser could not read whether the mode was on, the board hid everything, as it should, but the mode could then stay on after a
  reload. Now it is on only until a page can read the setting again, and the Ask page and your own pages are hidden meanwhile too. Before, they were not.
* **Streaming mode that you switch on stays on, also when the browser cannot save it.** After off and on again it could go off by itself within seconds.
  Switching another board on the same computer off no longer takes the board's own tab off air either. The Ask page and your own pages may show everything after that until you reload the board.
* On the Ask page, a file opens in a tab of its own, so a missing file does not replace the page.
* **A wrong name for `FTASK_DB` is refused.** With `FTASK_DATABASE`, `FTASK_DB_PATH` or the like set, ftask used your usual board without a word, so a test meant for
  another database landed there. It stops now, writes nothing and names the right setting.
* In a wide window, only the list and the open task scroll. Hidden labels in a long task had made the whole page longer than the window.
* **Python 3.9 and 3.10: a time with a part of a second of any length is read,** such as `2026-12-08T09:00:00.5Z`. It was refused.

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
