# Changelog

## 0.1.0a3 - 2027-01-01 (test release, Linux and Windows)

* The task for a one-time code has a link to the Logins page (with ftask 0.6.0 or newer), the code box has the focus when the page opens, and a
  code that comes too late says what to do next.
* Broker, Linux: when `broker-setup.sh` is cut off (a power cut) while it puts an earlier broker back, the next run now puts that broker back whole.
  Before, it could leave a broker that does not start.
* Broker, Linux: when no other command is running, the broker now makes sure that nothing of the earlier ones is still running, and a check for
  leftover files that did not run counts as "not clean". The check covers shared memory, a `/proc` that hides processes from other accounts and a
  temporary folder that is a link. A program that hides itself even from its own account is stopped as well, and shared memory that the account
  may not read is removed. When it is not clean, no command starts until a clean-up has worked. Commands can no longer use the kernel's
  keyrings.
* When an agent is slow to take a one-time code, the page waits longer, and says so when it is not certain that the code arrived.

## 0.1.0a2 - 2026-12-24 (test release, Linux and Windows)

* Windows 10 and 11. The key is sealed by Windows for your account (DPAPI), and the store's folder is open to you only.
* `exec` on Windows finds programs the way a shell does (`.exe`, `.cmd`), but never in the current folder, and stops the command when
  `ftask-vault` itself is stopped.
* The broker and the copy to AWS are for Linux only.
* Fixed, Linux too: a secret of several lines saved with Windows line ends was not blanked out when a program read it as text and printed it.

## 0.1.0a1 - 2026-12-24 (test release, Linux only)

* Site logins, sealed with a key in your computer's security chip, typed into the right site only.
* Secrets that commands can use and that are blanked out of their output.
* One-time codes typed on the board for a waiting agent.
* An optional broker that keeps secrets under a separate system account, with a list of allowed commands.
* An optional copy to Parameter Store in your own AWS account.
