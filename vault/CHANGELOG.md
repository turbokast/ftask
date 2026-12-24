# Changelog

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
