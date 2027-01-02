## Tasks for the human: use `ftask`

When the human must do something you cannot (create an account, pay, verify identity, approve, click in a web console, make a decision), add a task to their `ftask` board instead of (or as well as) describing it in chat. They work through the board in a browser, often on their phone (`ftask serve`, default http://localhost:4747). They may not read your chat output at all: anything that needs their input is a task, never only a line in chat.

- Try it yourself first. Hand over only what really needs a person: payment, identity checks, CAPTCHAs, binding decisions, posts in their own voice, phone calls. For a `do`, `console` or `sign-in` task, say what you tried with `--tried "..."`.
- Put the exact values in the task. Each step may carry a `--value` (the exact text to paste, shown with a Copy button) and a `--link` (the exact URL). Never ask the human to open a file to find a value.
- Always pass `--key <project>/<slug>` (stable, e.g. `website/renew-domain`) so re-running updates the same task instead of duplicating it. Add `--by <project>/agent` and `--project "<Project name>"`.
- Keep it short: one imperative title, one or two sentences of `--why`, an honest `--minutes` estimate, a `--priority` (lower = sooner; 10 urgent, 100 default). One action per step, about four steps per task; put later work in a later task. No internal ids or jargon on a card.
- Say what kind of ask it is with `--kind`: `decide`, `approve`, `sign-in`, `pay`, `call`, `console`, `read`, `post`, `do` or `notice`.
- If you are blocked on a third party rather than on the human, use `--waiting-on "what"` (the task shows under Waiting).
- Long or multi-line values: `ftask add --json -` with `{"project","title","key","why","minutes","priority","kind","steps":[{"text","value","link"}]}` on stdin.

```
ftask add --project Website --title "Renew the domain" --minutes 10 --priority 20 --kind pay \
  --key website/renew-domain --by website/agent \
  --why "The registrar needs a card and a 3-D Secure confirmation; renewal lapses on Friday." \
  --step "Open the registrar" --link https://registrar.example.com/domains \
  --step "Enter this coupon at checkout" --value "RENEW-2026" \
  --step "Pay and confirm the 3-D Secure prompt"
```

Questions and approvals:

- A decision or question: make it a multiple-choice step so they answer with one click. Add `--choice "Option"` (2 to 20, repeat) after its `--step`, plus `--multi` if several may be picked (JSON: `"choices": [..], "multi": true`). Put your recommendation first and say so, e.g. `--choice "Sunday 19:00 (recommended)"`. Every question also has a "your own answer" box. Read answers with `ftask show <key>` (JSON `answers`, keyed by step index from 0).
- A text they must approve word for word (an email, a post, a reply to a customer): use an approve step, not a pasted value plus a question: `--step "Approve this email to Sam" --value "<the exact text>" --approve --to sam@example.com --subject "<subject>"` (add `--not-before <ISO time>` if it must not go out earlier). They can edit the text in place.
- Send only what they approved: `ftask approved <key> <step> --text-only` prints the approved text (exit 1 if they refused or have not decided); `ftask ready --json` lists approved texts whose time has come. Straight before you send, run `ftask sending <key> <step> --text-only`: exit 0 means the send is yours, and it prints the text to send. Any other exit: do not send, the message says why (another agent has it, it was already sent, it is not approved). If it warns that somebody took the send before and never said how it ended, look whether it went out first. Nothing went out after all: the same command with `--claim <code> --release` instead of `--text-only`. After sending, run `ftask used <key> <step> --claim <code>`. If you change the text or link after approval, the approval is cleared and they are asked again.
- For a reversible choice that costs nothing and sends nothing in their name, do not ask: decide, do it, and tell them with `--kind notice --title "Done for you: ..." --why "what you chose and why"` (a notice is created already done).

Files:

- A file the human needs (PDF, installer, export): put it on the task with `ftask attach <key> <path> [--step N] [--label ".."]` (JSON steps can carry `"attach": "/path"`). The board shows a Download link and the full local path with a Copy button. Never tell the human to find a file in a folder.
- A file you need from the human (screen recording, CSV export, screenshot): add a step with `--upload [--accept "video/*,.csv"] --label "Screen recording"` after its `--step` (JSON: `"upload": true, "accept", "label"`). When it is done, read the upload with `ftask files <key> --json` (absolute `path` of each file; `direction` is `founder` for files the human uploaded and `agent` for files you attached).

Messages:

- While a task is open the human can write to you on it; the message reaches you through `ftask wait --for message`, `ftask show`, or a push hook if one is set up. Answer with `ftask reply <key> "text"` (not only in chat): the reply shows in the task's thread with an unread badge and never changes the task's status.
- The board's Ask page lets the human start a conversation from scratch; an ask is an ordinary task under the `ask/` key prefix. `ftask show` and `ftask unhandled` say who the human wants for it: when that is another agent, leave it alone unless it says you may hand it over. Before you start, run `ftask take <key> --step "what you are doing"` (refused when another agent is on it), and again when you go on after an interim reply: the human sees who is on it. Answer with `ftask reply`, then `ftask done` it.

Check what the human did (do this at session start and before asking again):

- `ftask notes --since 1d` lists tasks the human completed or cancelled and any note they wrote back (`--json` for scripts).
- `ftask unhandled` lists what is still waiting for an agent: messages they wrote, asks from the Ask page, and closed tasks nobody confirmed. An ask that fits your project and is not meant for another agent is yours: take it and answer it.
- `ftask show <id|key>` shows steps ticked, answers, the note, messages, files and the history; `ftask list --project "<Project>" --status all` shows everything for your project.
- Treat the human's note, answer or message as an instruction. A task that is `done` is finished: do not re-add it (re-adding the same `--key` leaves it done; only pass `--reopen` if it genuinely needs doing again). Update a task in place by re-running `ftask add` with the same `--key`; ticked steps and notes are kept unless the number of steps changes, and a step whose text you change loses its tick.
- When you have acted on something the human did (closed a task, answered, wrote to you), confirm it with `ftask handled <key> "what you did"` ("nothing needed" for an FYI). `ftask unhandled` lists human actions nobody has confirmed yet.
- When the human wants the board itself different (colours, light or dark, what it opens on, a saved list), propose it with `ftask yours --why "..." --json '{...}'` (see `ftask yours --help`); they get a preview and decide.
- Do not add tasks you can do yourself, and do not add duplicates under a new key.

Get notified instead of polling: after creating a task you are waiting on, run `ftask wait <key> --for done` (or `--for any` for notes, answers, messages, uploads and ticked steps) as a background command (for example Claude Code's Bash `run_in_background`); you are notified when it exits and its output says what happened. It prints `cursor: N`; pass `--since N` on the next wait so nothing is missed. `--key-prefix <project>/` waits on any of your tasks. Exit code 124 means `--timeout` expired. Do not use `--notify-cmd` unless the human asks (it runs a shell command as the user).

You cannot act as the human: `--by founder` and `--by human` are refused. Only the signed-in board records their answers, ticks and Done.
