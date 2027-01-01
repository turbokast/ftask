# ftask-vault (test release)

An optional add-on for ftask, the task board for you and your agents. Your agents can sign in to sites and use API keys without
reading the passwords or the keys.

* **Site logins.** You save a login once, in your own terminal. An agent runs `ftask-vault fill shop`, and the password is typed into
  the sign-in page of that one site. It is not printed.
* **Secrets.** An agent runs `ftask-vault exec acme/api-key -- some-command`. The command gets the key in its environment, and the
  key is blanked out of what the command prints.
* **One-time codes.** When a site sends you a code, a task appears on your board. You type the code there and the waiting agent uses it.
* **Your own computer and your own accounts.** The encryption key is sealed by your computer: on Linux in its security chip (TPM), on
  Windows by Windows itself, for your account. There is no server of ours and nothing is sent to us. Copying a key to AWS is optional and goes to your own AWS account.

**This is a test release, for Linux and Windows. Mac is next.** Nobody outside our company has audited it. Read
[SECURITY.md](https://github.com/turbokast/ftask/blob/main/vault/SECURITY.md) before you store something that matters, above all this: without the broker (below, Linux only), an agent that runs as
your user and really wants a value can get it. Do not use it for banks, your main email account, or anything that moves money.

## What you need

**On Windows**

* Windows 10 or 11, Python 3.10 or newer from [python.org](https://www.python.org/downloads/), and ftask 0.5 or newer (we test on Windows Server
  2025 with Python 3.12). Do not use the Python from the
  Microsoft Store: it keeps its files in a folder of its own, and removing that Python deletes your logins
* for `fill`: Chrome or Edge started with a debugging port and its own profile folder, in PowerShell:
  `& "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:LOCALAPPDATA\agent-browser"`
  For Edge, start the line with `& "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"`

**On Linux**

* Linux with a TPM 2.0 chip (`ls /dev/tpmrm0` shows it), Python 3.10 or newer, and ftask 0.3 or newer
* `sudo apt install tpm2-tools`, then `sudo usermod -aG tss $USER`, then log out and in again
* for `fill`: Chrome or Chromium started with a debugging port and its own profile folder, for example
  `google-chrome --remote-debugging-port=9222 --user-data-dir="$HOME/agent-browser"`

Any program on the computer can control a browser started like that, so do not use it for your own browsing.

## Install

If you do not have [pipx](https://pipx.pypa.io) yet: on Windows run `py -m pip install --user pipx`, then `py -m pipx ensurepath`, and open a new
window. On Linux it is in your package manager.

```sh
pipx install ftask
pipx inject --include-apps --pip-args=--pre ftask ftask-vault
ftask passphrase            # only if you have never used ftask: choose the passphrase for your board
ftask-vault board on        # adds the Logins page to your board
ftask serve                 # the board, at http://localhost:4747. Leave it running; if it ran already, restart it
```

To update later, run `pipx upgrade --include-injected --pip-args=--pre ftask` and restart the board. If you use the broker, run its set-up again too.

## Site logins

```sh
ftask-vault add shop              # you, in your own terminal: address, username, password, 2FA key if you have one
ftask-vault list                  # names, addresses and usernames; never a password
ftask-vault fill shop             # an agent, with the site's sign-in page open in the agent browser
ftask-vault code shop --fill      # an agent: types the current 2FA code, or asks you for the one the site sent
```

The first `add` makes the key. If your computer cannot seal it, nothing is saved.

On Windows, run `add` and `secret set` in a PowerShell or Command Prompt window, not in Git Bash. If Ctrl+V does not paste the
password, paste it with a right click.

## Secrets

```sh
ftask-vault secret set acme/api-key --note "reports API, read only"    # you: asks for the value without showing it
ftask-vault secret new acme/session-key                                # an agent: makes a random value nobody sees
ftask-vault exec acme/api-key=API_KEY -- ./report.sh                   # an agent: the script reads $API_KEY
```

On Windows the last one is, for example, `ftask-vault exec acme/api-key=API_KEY -- powershell -ExecutionPolicy Bypass -File report.ps1`, and the script reads
`$env:API_KEY`.

## The broker: secrets your agents cannot read (Linux only)

By default your agents run as you, so the chip opens the key for them as it does for you. The broker closes that gap for secrets (not
for site logins). It moves them to a separate system account. A command only runs with a secret if you put that command on a list that
only root can change. You unlock the store once after each restart, with a passphrase typed on a page that only the broker can
serve. It protects what is stored; a bad program running as you could still watch you type, so never open that page in the agent browser.

```sh
ftask-vault broker-setup          # prints where the script is and how to run it; read the script first, it runs as root
```

Afterwards, say in `/etc/ftask-vault/policy.json` what may run (`policy.example.json` beside it shows how), and save your secrets on
`http://127.0.0.1:747/`. To update, run the script again: it keeps your passphrase, secrets and list, and if the new version does not start, the earlier one is put back. `broker-setup.sh --uninstall` removes it, and `--uninstall --purge` also deletes the stored secrets.

If you are in the `docker` group, a program running as you can become root, and the broker does not protect you. The setup script warns
about this.

## Copying a secret to your own AWS account (Linux only)

For apps that read their keys from AWS Parameter Store. This is off until `vault.json` in ftask's config folder (usually
`~/.config/ftask`) has your values:

```json
{"aws": {"profile": "my-secrets-writer", "region": "eu-west-1", "prefix": "/my-company/"}}
```

```sh
ftask-vault secret to-aws acme/api-key /my-company/shop/api-key
```

Use an AWS profile that can only write; [SECURITY.md](https://github.com/turbokast/ftask/blob/main/vault/SECURITY.md) has the policy. This does not work together with the broker.

## If something breaks

There is no recovery copy, on purpose. If the chip is cleared, you move to another computer, or
somebody else resets your Windows password, type your logins and secrets in again:
`ftask-vault new-key` makes a new key and lists the logins that need it. If you lose the broker's passphrase, start again with
`--uninstall --purge`. A firmware update does not lock you out.
