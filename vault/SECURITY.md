# Security of ftask-vault

What it protects, what it does not, and every way in. Found a hole? Please report it privately through "Report a vulnerability" on the
repository's Security tab, not in a public issue.

## In short

| Who is trying | Own-user store (default) | With the broker (secrets only) |
|---|---|---|
| Someone with your stolen disk or a copy of your backup | Cannot open it: the key is sealed in your chip | The same, and the chip also wants your passphrase |
| An agent that follows its instructions | Never sees a password or key. `ftask-vault code NAME` without `--fill` does print the current 2FA code to it | The same |
| An agent that was tricked, or a bad program running as you | **Can get the values.** It can ask the chip as you can | Cannot read a **stored** value. It can run what your list allows. It can also watch you type (see Known limits) |
| A program that is root, or can become root (`docker` group, open `sudo`) | Can get everything | Can get everything once you have unlocked it |

Site logins always use the own-user store, also when the broker is installed.

This table is for Linux. The broker does not exist on Windows.

## On Windows

| Who is trying | What they get |
|---|---|
| Someone with your stolen disk or a copy of your backup | Cannot open the store without your Windows password. A weak password can be guessed at their own pace, so use a strong one and turn on BitLocker |
| Another ordinary user of the same computer | Cannot read the files or open the key. While the agent browser is open they can control it and read what is typed into it, so close it when it is not in use |
| An agent that follows its instructions | Never sees a password or key, as on Linux |
| An agent that was tricked, or a bad program running as you | **Can get the values.** Windows opens the key for anything that runs as you |
| An administrator, or a program running as one | Cannot open the key directly, but can take over your account's programs or watch you, so count on them getting everything |

* **The key** is 32 random bytes, sealed with the Data Protection API (DPAPI, `CryptProtectData`) for your Windows account, never for the
  whole computer. It is not held in the security chip (TPM): your Windows sign-in protects it. On a company computer, the
  company's domain administrators can hold a recovery key for DPAPI.
* **The files** are in `%LOCALAPPDATA%\ftask\vault`. That folder's access list names you, SYSTEM and the administrators and takes nothing
  from the folder above. The list of the folder, of the key and of each login and secret is read back when a command
  opens it: one that anybody else can use is refused, and so are links and junctions.
* **One-time codes** go over a port on this computer that is open for at most 3 minutes. The port and a fresh random key are in a file only
  you can open, and both ends prove they know the key before anything is said.
* **`exec`** also blanks out the value in UTF-16 and in your computer's own code pages. PowerShell can break a long error message over several
  lines, and a value cut in two like that is not found. A batch file puts `%API_KEY%` into the line before it reads the line, so a value with
  `&` or `|` in it is cut too, and its second half is run as a command: read keys in PowerShell or in a program instead. When `ftask-vault` is stopped from outside, the command it runs is stopped too.
* **If somebody else resets your Windows password** (you changing it yourself is fine), or you copy the files to another computer, expect
  the key not to open. Company accounts with roaming profiles or a recovery key can differ. When signing in again does not help, `ftask-vault new-key` makes a new one, and you type your logins and secrets in again.
* **Not on Windows yet:** the broker, and copying a secret to AWS.

The rest of this page is about Linux, except for how records are encrypted, the board, the browser and the known limits, which are the same.

## How values are stored

* The master key is 32 random bytes. On Linux it is sealed in the TPM. It is not tied to the boot state (PCRs), so a firmware update does not lock you
  out. The cost: someone with your whole computer and a way to run programs as you, or in the `tss` group, can use the chip.
* Each record is encrypted with HMAC-SHA256 in counter mode under a random 24-byte nonce, and then authenticated with HMAC-SHA256 under
  a separate key (encrypt-then-MAC). This is a standard construction made from Python's own library, because the add-on uses no
  third-party code. We wrote it ourselves and nobody outside our company has audited it.
* Names, addresses, usernames, notes and dates are readable in the files. The seal covers them, so a changed address makes the record
  unreadable; it does not send the password to another site.
* On Linux, folders are 0700 and files 0600. Files with looser rights, links and files of another owner are refused.

## How the key is opened (the unseal path)

**Own-user store.** Every command that needs a value or checks a seal (`fill`, `code`, `tabs`, `add`, `create`, `secret`, `exec`) runs `tpm2_load` and `tpm2_unseal`. No passphrase is asked: being you (and
in the `tss` group) is enough. The key stays in that one process, which ends with the command. The board never asks for it.

**Broker.** The key is sealed with a 32-byte authorisation made from your passphrase (scrypt, N = 2^17). The broker starts locked. When you
unlock it on the secure page, it checks the passphrase against a scrypt hash with a different salt, and only then asks the chip. A wrong
passphrase therefore never uses up one of the chip's own tries. After 5 wrong ones in a row nothing is checked for 15 minutes, then
30, then 60. That hash is in the broker's own folder: someone who has your whole computer can use it to guess the passphrase as fast as
they like, without the chip's limit on tries. Choose a long passphrase, such as five random words. The key and the authorisation reach the TPM tools through standard input or a file in a private folder in memory, never on a command line. The key
stays in the broker's memory until it stops. Other programs of yours cannot read that memory, and core dumps are off.

The setup script tests the chip with one deliberately wrong try. If the chip says that fewer than two are left, the test stops instead.

## Every way in

**The board (`/x/vault`).** ftask checks the sign-in, the origin and the form token first.

| Route | What it does | What it can give away |
|---|---|---|
| `GET /x/vault` | Lists logins, secrets and waiting code requests | Names, sites, usernames, notes, dates, uses. Never a value |
| `POST /x/vault/code` | Hands a one-time code to the waiting agent | Nothing. The code is not stored or logged, and one request takes one code |

**The secure page (`http://127.0.0.1:747/`, broker only).** It listens on this computer only, on a port only root can open (the setup checks that your system keeps it so). The kernel is asked
whose connection it is, and other users of the computer are refused before their request is read. The Host header is checked on every request. A change also needs the
right Origin, a form token and your passphrase.

| Route | What it does | Passphrase |
|---|---|---|
| `GET /` | Lists secrets, what each may run, and alarms | No |
| `POST /unlock` | Opens the store | Yes |
| `POST /save` | Saves or replaces a secret (replacing one you typed also needs its name) | Yes |
| `POST /delete` | Deletes a secret | Yes |
| `POST /restore` | Undoes the last replacement | Yes |

**The broker's socket (`/run/ftask-vault/broker.sock`).** The kernel says who is calling, and only the user who installed it is answered.

| Operation | What it does |
|---|---|
| `ping`, `status`, `list`, `show`, `alarms` | Names, notes, dates and rules. Never a value |
| `new`, `roll`, `rm` | Make, renew or remove a secret an agent made. A secret you typed is refused |
| `exec` | Runs a command from your list with the secret. The output is scrubbed and cut at 4 MB |

No operation returns a value or writes one you typed.

**One-time code sockets (Linux, `$XDG_RUNTIME_DIR/ftask-vault-codes/`).** The agent's process opens one while it waits, for at most 3 minutes. Both
ends check that the other runs as the same user.

**The browser.** `fill` types only into a tab whose address is on the stored site (or a host name you added), over https, and only
into a password box. Frames must be on exactly one of those hosts, inside pages of the same site. It reads the page in a separate
script world, so the page's own scripts cannot fake the checks.

## What `exec` allows with the broker

* Only programs on your list, by full path, with the sub-commands and flags you name. The program and every folder above it must belong
  to root. Scripts are always refused, and so is a fixed list of shells, interpreters and general tools such as `cat`. That list cannot name
  every risky program.
* Commands run as a second account that has no rights, cannot read the store and starts with an empty home folder. When none is running, whatever they left is stopped, and their files
  in the home and the temporary folders and their shared memory are deleted. The same happens when the broker starts. If something
  is found that cannot be removed, or the look itself fails, no command starts. Commands that run at the same time (at most four, unless you change
  that) are not kept apart, and the clean-up waits until the last of them has ended. Where `/proc` is mounted with `hidepid=2`, a program that also
  hides itself from its own account is stopped too. The kernel's keyrings are closed to them.
* An allowed program can still misuse a value: do not allow one that can print its environment in another form or send it to an address
  the agent chooses. **The list is the protection. Keep it short.**
* A Python script can be allowed as a "pinned" copy: root owns the copy, and its fingerprint is checked before every run.

## Known limits

* **What you type can be watched.** Your browser and terminal run as you, so a bad program running as you can read a value or passphrase
  while you type it, or put itself in front of your `sudo`. The broker protects what is already stored. Never open the secure page in the
  agent browser: every program can read that one through its debugging port.
* **Scrubbing is a guard rail.** Output is searched for the value and its common encodings. A program that reverses it, splits it or
  writes it to a file gets past that.
* **Commands share one account.** Up to 4 commands run at once, and one allowed program could read another's environment. The
  account is emptied only when none is left.
* **The agent browser is open.** Any program on the computer can control a browser with a debugging port, and can read a password box
  after `fill` has typed into it.
* **Nuisance.** A program running as you can type wrong passphrases on the secure page and keep you out for up to an hour at a time.
  You get an alarm. Values stay safe.
* **A mistake in the list** keeps the last good rules in use until the broker restarts (deleting the file allows nothing, at once); this shows the mistake:
  `sudo python3 -I /opt/ftask-vault/bin/ftask-vault-broker policy-check`.
* **The setup script runs as root.** The fingerprint covers what it installs, not the script itself. Compare the script with the one in
  the repository, and take the fingerprint from the release page, not from an agent.
* **The wire to the chip** is not encrypted. Someone who opens the computer and listens to the chip can read the key when it is opened.
* **No recovery** of a lost passphrase or chip.

## AWS: a profile that can only write

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "ssm:PutParameter", "Resource": "arn:aws:ssm:REGION:ACCOUNT_ID:parameter/my-company/*"},
    {"Effect": "Deny", "Action": ["ssm:GetParameter*", "kms:Decrypt"], "Resource": "*"}
  ]
}
```

Values are saved as SecureString with your account's default `aws/ssm` key. AWS lets every user and role in the account decrypt with that
key, so anyone there who may read the parameter can read the value. Give read access only to the apps that need it. The value reaches
the `aws` command in a private file in memory, never on a command line.
