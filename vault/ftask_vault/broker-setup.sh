#!/bin/bash
# Puts the secrets of ftask-vault behind a separate system account, so that programs running as you (your agents) can use a secret but not read it.
# YOU run this, with sudo. Read it first: it runs as root.
#
#   sudo bash broker-setup.sh --dry-run                print what it would do and the fingerprint of these files; changes nothing
#   sudo bash broker-setup.sh --expect FINGERPRINT     install (or update) from exactly the files with that fingerprint
#   sudo bash broker-setup.sh --uninstall [--purge]    remove it; --purge also deletes the stored secrets
#   options: --port N (the secure page's port, below 1024; default 747, or the one already in use)
#            --new-owner (hand an installed broker, with its secrets, to the user who runs this)
#
# The fingerprint covers every file that gets installed. Compare it with the one on the release page, not with one an agent tells you:
# an agent can change files in your home folder between your reading them and your sudo. This script is the one file you must check yourself.
#
# What it does: 1. checks  2. two system accounts without a login: ftask-vault (owns the store; may use the chip) and ftask-vault-exec (commands
# that get a secret run as this one)  3. the broker's code in /opt/ftask-vault, owned by root  4. configuration and an empty allowlist in
# /etc/ftask-vault  5. asks for a new passphrase and seals a new key in the chip with it  6. a self-test, then the switch; if the new broker does not
# start and answer, what was installed before is put back  7. checks, as your user, that it holds.
# Secrets already stored in your own folder are NOT moved: save them again on the secure page, then remove the old ones (it tells you which).
# There is no recovery: if you lose the passphrase or the chip, you type your secrets in again.
set -Eeuo pipefail
umask 022
export LC_ALL=C
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /

PY=/usr/bin/python3
OPT=/opt/ftask-vault; ETC=/etc/ftask-vault; VAR=/var/lib/ftask-vault; EXEC_VAR=/var/lib/ftask-vault-exec
UNITS=/etc/systemd/system
SVC=ftask-vault; EXE=ftask-vault-exec
BEFORE=/var/lib/ftask-vault.before                   # what was installed before this run, for restore(); only root can enter it
MODULES="__init__ broker brokerclient securepage boardtasks logins osdep policy settings tpmauth vault"
SHARED="__init__ osdep paths redact"                 # broker_lib: copies of three modules of ftask
UNIT_FILES="ftask-vault.service ftask-vault.socket ftask-vault-page.socket"
DRY=0; UNINSTALL=0; PURGE=0; EXPECT=""; PORT=""; NEW_OWNER=0

say() { printf '\n%s\n' "$*"; }
note() { printf '   %s\n' "$*"; }
warn() { printf '   WARNING: %s\n' "$*" >&2; }
die() { printf 'broker-setup: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY" = 1 ]; then printf '   [dry-run] %s\n' "$*"; else "$@"; fi; }
trap 'printf "broker-setup: stopped at line %s\n" "$LINENO" >&2' ERR

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --purge) PURGE=1 ;;
    --expect) [ $# -ge 2 ] || die "--expect needs the fingerprint"; EXPECT="$2"; shift ;;
    --port) [ $# -ge 2 ] || die "--port needs a number"; PORT="$2"; shift ;;
    --new-owner) NEW_OWNER=1 ;;
    *) die "unknown option $1" ;;
  esac
  shift
done
# what is installed now, or was before an --uninstall that kept the secrets
CFG="$ETC/config.json"; PORT_ASKED="$PORT"
old() { [ -z "$OLD_CFG" ] || "$PY" -I -c 'import json, sys; c = json.load(open(sys.argv[1])); print(int(c["page"]["port"] if sys.argv[2] == "port" else c["allowed_uids"][0]))' "$OLD_CFG" "$1" 2>/dev/null || true; }   # nothing when it cannot be read
read_installed() {
  OLD_CFG=""; local f; for f in "$CFG" "$CFG.uninstalled"; do if [ -f "$f" ]; then OLD_CFG="$f"; break; fi; done
  OLD_PORT="$(old port)"; OLD_UID="$(old uid)"; PORT="${PORT_ASKED:-${OLD_PORT:-747}}"
}
read_installed
[[ "$PORT" =~ ^[1-9][0-9]{0,3}$ ]] && [ "$PORT" -lt 1024 ] || die "--port must be below 1024: only root can open such a port, so no program of yours can serve a look-alike page"

say "1. checks"
[ "$DRY" = 1 ] || [ "$(id -u)" = 0 ] || die "run it with sudo (or add --dry-run)"
if [ "$DRY" = 0 ]; then umask 077; exec 9>>/run/ftask-vault-setup.lock; umask 022; flock -n 9 || die "this script is already running in another window"; fi
if [ "$UNINSTALL" = 1 ]; then
  say "uninstall"
  run systemctl disable --now ftask-vault.socket ftask-vault-page.socket ftask-vault.service || true
  for u in $UNIT_FILES; do run rm -f -- "$UNITS/$u" "$UNITS/$u.restore"; done
  run systemctl daemon-reload
  run rm -f -- "$CFG.restore"
  run rm -rf -- /run/ftask-vault "${OPT:?}/bin" "${OPT:?}/lib" "${OPT:?}/bin.restore" "${OPT:?}/lib.restore" "${OPT:?}.new" "${BEFORE:?}"
  if [ "$PURGE" = 1 ]; then
    run rm -rf -- "${OPT:?}" "${ETC:?}" "${VAR:?}" "${EXEC_VAR:?}"; run userdel "$SVC" || true; run userdel "$EXE" || true
  else
    [ ! -f "$CFG" ] || run mv -f -- "$CFG" "$CFG.uninstalled"   # without config.json ftask-vault uses your own store again
    note "kept $VAR (the secrets, sealed), your allowlist $ETC/policy.json, the pinned scripts and the two accounts; --purge removes them"
  fi
  exit 0
fi

OWNER="${SUDO_USER:-}"
if [ -z "$OWNER" ] || [ "$OWNER" = root ]; then [ "$DRY" = 1 ] && OWNER="$(id -un)" || die "run it from your own account with sudo (SUDO_USER is not set)"; fi
OWNER_UID="$(id -u "$OWNER")"; OWNER_GID="$(id -g "$OWNER")"; OWNER_HOME="$(getent passwd "$OWNER" | cut -d: -f6)"
check_owner() {
  [ -z "$OLD_CFG" ] || [ "$NEW_OWNER" = 1 ] || [ "$OLD_UID" = "$OWNER_UID" ] || die "the broker here belongs to ${OLD_UID:+uid }${OLD_UID:-an unknown user ($OLD_CFG cannot be read)}. Run this as that user; --new-owner gives you the use of its secrets instead"
}
as_owner() { setpriv --reuid="$OWNER_UID" --regid="$OWNER_GID" --init-groups --no-new-privs env HOME="$OWNER_HOME" "$@" 9>&-; }

for t in tpm2_create tpm2_unseal tpm2_load tpm2_createprimary tpm2_getcap setpriv useradd getent sha256sum diff systemctl; do
  command -v "$t" >/dev/null 2>&1 || die "$t is not installed (apt install tpm2-tools util-linux diffutils)"
done
"$PY" -I -c 'import sys, hashlib; assert sys.version_info >= (3, 10) and hasattr(hashlib, "scrypt")' || die "$PY is missing, older than 3.10 or lacks scrypt"
[ -n "${TPM2TOOLS_TCTI:-}" ] || [ -e /dev/tpmrm0 ] || die "no /dev/tpmrm0: this machine has no usable security chip"
getent group tss >/dev/null || die "no tss group (apt install tpm2-tools)"

# ---- a private copy of the files first: what is checked is what is installed
SRC="$(mktemp -d)"; chmod 0700 "$SRC"
ADMIN_RUN=/run/ftask-vault-setup   # in memory: the chip's authorisation is handed over in a file here, for a moment
NEW="$OPT.new"; SELFTEST=/run/systemd/system/ftask-vault-selftest.service
ARMED=0; HAD_BROKER=0; HAD_POLICY=0; MADE_BEFORE=0; RESTORED=1; RECOVERING=0; NO_RULES='{"version": 1, "secrets": {}}'
back() { rm -rf -- "${2:?}.restore"; cp -a -- "$1" "$2.restore" && mv -fT -- "$2.restore" "$2" && diff -rq -- "$1" "$2" >/dev/null || { RESTORED=0; rm -rf -- "${2:?}.restore"; }; }   # a whole copy first (never into half a one of an earlier try), then the swap, then a look whether it is the same
drop_before() { sync; rm -f -- "${BEFORE:?}/complete"; sync; rm -rf -- "${BEFORE:?}"; }   # what replaced it is on the disk first; then the mark goes: a copy that is half deleted must never be put back
saved_is_whole() { local f; [ "$HAD_BROKER" = 0 ] || for f in bin/ftask-vault-broker lib/ftask_vault/broker.py lib/ftask/paths.py config.json $UNIT_FILES; do [ -s "$BEFORE/$f" ] || return 1; done; }
restore() { # any end of the script between the self-test and an answering new broker comes through here
  trap '' INT TERM HUP; trap - ERR; set +e
  ARMED=0
  local f
  systemctl stop ftask-vault.socket ftask-vault-page.socket ftask-vault.service 2>/dev/null
  if [ "$HAD_BROKER" = 1 ]; then
    # your list is never overwritten: this script does not change one, and you may have edited it since
    if [ "$HAD_POLICY" = 1 ]; then [ -e "$ETC/policy.json" ] || back "$BEFORE/policy.json" "$ETC/policy.json"
    elif [ "$(cat -- "$ETC/policy.json" 2>/dev/null)" = "$NO_RULES" ]; then rm -f -- "$ETC/policy.json"; fi
    for f in bin lib; do rm -rf -- "${OPT:?}/$f"; back "$BEFORE/$f" "$OPT/$f"; done
    for f in $UNIT_FILES; do back "$BEFORE/$f" "$UNITS/$f"; done
    back "$BEFORE/config.json" "$CFG"
    systemctl daemon-reload; systemctl restart ftask-vault.socket ftask-vault-page.socket || RESTORED=0
    if [ "$RESTORED" = 0 ]; then printf '\nPutting the earlier broker back did not fully work. Its files are kept in %s (only root can read it).\n' "$BEFORE" >&2
    elif [ "$RECOVERING" = 0 ]; then printf '\nThe update did not work, so the broker that was here before is back. Unlock it on the secure page: http://127.0.0.1:%s/\n' "$OLD_PORT" >&2; fi
  else   # a first install: without config.json ftask-vault uses your own store, as before
    systemctl disable ftask-vault.socket ftask-vault-page.socket 2>/dev/null
    for f in $UNIT_FILES; do rm -f -- "$UNITS/$f"; done
    rm -rf -- "${OPT:?}/bin" "${OPT:?}/lib" /run/ftask-vault; rm -f -- "$CFG"; systemctl daemon-reload
    [ "$RECOVERING" = 1 ] || printf '\nThe broker did not start, so it was taken out again; ftask-vault works as it did before. Your passphrase is kept for the next try.\n' >&2
  fi
}
cleanup() {
  [ "$ARMED" = 0 ] || restore
  rm -rf -- "${SRC:?}"
  [ "$DRY" = 0 ] || return 0
  [ "$MADE_BEFORE" = 0 ] || [ "$RESTORED" = 0 ] || drop_before
  rm -rf -- "${ADMIN_RUN:?}" "${NEW:?}"; rm -f -- "$CFG.new" "$SELFTEST"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
mkdir "$SRC/ftask_vault" "$SRC/ftask" "$SRC/systemd"
for m in $MODULES; do cp -- "$HERE/$m.py" "$SRC/ftask_vault/$m.py"; done
for m in $SHARED; do cp -- "$HERE/broker_lib/$m.py" "$SRC/ftask/$m.py"; done
for u in $UNIT_FILES; do cp -- "$HERE/systemd/$u" "$SRC/systemd/$u"; done
cp -- "$HERE/policy.example.json" "$SRC/policy.example.json"
GOT="$(cd "$SRC" && find . -type f | sort | xargs sha256sum | sha256sum | cut -d' ' -f1)"
note "fingerprint of the files: $GOT"
if [ "$DRY" = 0 ]; then
  [ -n "$EXPECT" ] || die "give --expect with the fingerprint from the release page"
  [ "$EXPECT" = "$GOT" ] || die "these files do not have the fingerprint you gave: nothing was changed"
fi
if [ "$DRY" = 0 ] && [ -e "$BEFORE" ]; then
  if grep -qxE '[01] [01]' "$BEFORE/complete" 2>/dev/null; then   # an earlier run was cut off (a power cut) while it changed things: first put back what was there
    warn "an earlier run was cut off half-way: putting back what was there before it"
    read -r HAD_BROKER HAD_POLICY < "$BEFORE/complete"; RECOVERING=1
    saved_is_whole || die "the saved copy in $BEFORE is damaged, so nothing was changed. If the broker works, delete that folder and run this again"
    ( restore; [ "$RESTORED" = 1 ] ) || die "what was there before could not be put back"
    HAD_BROKER=0; HAD_POLICY=0; RECOVERING=0; sync
    read_installed
  fi
  drop_before   # put back just now, or cut off while it was being copied, when nothing had been changed yet
fi
check_owner
note "your user: $OWNER (uid $OWNER_UID)"

say "2. the two system accounts"
getent passwd "$SVC" >/dev/null || run useradd --system --user-group --home-dir "$VAR" --no-create-home --shell /usr/sbin/nologin --comment "ftask secrets broker" "$SVC"
run usermod -aG tss "$SVC"
getent passwd "$EXE" >/dev/null || run useradd --system --user-group --home-dir "$EXEC_VAR" --no-create-home --shell /usr/sbin/nologin --comment "commands that get an ftask secret" "$EXE"
if [ "$DRY" = 0 ]; then
  for a in "$SVC" "$EXE"; do [ "$(id -u "$a")" != 0 ] && [ "$(id -u "$a")" != "$OWNER_UID" ] || die "the account $a has the wrong uid"; done
fi

say "3. the broker's code, owned by root, beside what is installed now (nothing is replaced before the tests pass)"
[ "$DRY" = 1 ] || rm -rf -- "${NEW:?}"
run install -d -m 0755 -o root -g root "$OPT" "$OPT/pinned" "$NEW" "$NEW/bin" "$NEW/lib" "$NEW/lib/ftask_vault" "$NEW/lib/ftask"
for m in $MODULES; do run install -m 0644 -o root -g root "$SRC/ftask_vault/$m.py" "$NEW/lib/ftask_vault/$m.py"; done
for m in $SHARED; do run install -m 0644 -o root -g root "$SRC/ftask/$m.py" "$NEW/lib/ftask/$m.py"; done
if [ "$DRY" = 0 ]; then
  printf '%s\n' 'import os, sys' 'sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))' \
    'from ftask_vault.broker import main' 'sys.exit(main())' > "$NEW/bin/ftask-vault-broker"
  chown root:root "$NEW/bin/ftask-vault-broker"; chmod 0644 "$NEW/bin/ftask-vault-broker"
fi

say "4. configuration in $ETC (root-owned)"
run install -d -m 0755 -o root -g root "$ETC"
if [ "$DRY" = 0 ]; then
  # written under another name until the store is ready: ftask-vault uses the broker as soon as config.json exists
  printf '{"allowed_uids": [%s], "trusted_uids": [0], "exec_user": "%s", "page": {"host": "127.0.0.1", "port": %s}}\n' "$OWNER_UID" "$EXE" "$PORT" > "$CFG.new"
  chown root:root "$CFG.new"; chmod 0644 "$CFG.new"
fi
run install -d -m 0700 -o "$SVC" -g "$SVC" "$VAR" "$VAR/store"
[ "$DRY" = 1 ] || { rm -rf -- "${ADMIN_RUN:?}"; install -d -m 0700 -o "$SVC" -g "$SVC" "$ADMIN_RUN"; }
# only its home is the commands' own: the broker empties that between commands, and nothing can be left beside it
run install -d -m 0755 -o root -g root "$EXEC_VAR"
run find "$EXEC_VAR" -xdev -mindepth 1 -maxdepth 1 ! -name home -exec rm -rf -- {} +
if [ "$DRY" = 0 ] && { [ -L "$EXEC_VAR/home" ] || [ ! -d "$EXEC_VAR/home" ]; }; then rm -rf -- "${EXEC_VAR:?}/home"; fi   # never follow a link a command left there
run install -d -m 0700 -o "$EXE" -g "$EXE" "$EXEC_VAR/home"

say "5. the chip, your passphrase and a new key"
admin() { setpriv --reuid="$SVC" --regid="$SVC" --init-groups --no-new-privs env -i PATH="$PATH" HOME="$VAR" RUNTIME_DIRECTORY="$ADMIN_RUN" ${TPM2TOOLS_TCTI:+TPM2TOOLS_TCTI="$TPM2TOOLS_TCTI"} \
            "$PY" -I -B "$NEW/bin/ftask-vault-broker" --config "$CFG.new" "$@" 9>&-; }
if [ "$DRY" = 1 ]; then note "[dry-run] would test the chip as $SVC, ask for a new passphrase twice and seal a new key with it"; else
  if admin status | grep -q '"passphrase_set": true, "sealed_key": true'; then note "already set up: the passphrase and the key stay as they are"; else
    admin tpm-selftest
    note "Choose a NEW passphrase of 12 characters or more. Not your board passphrase: programs running as you can read that one's check."
    IFS= read -r -s -p "   Secrets passphrase: " PASS; echo
    IFS= read -r -s -p "   Again: " PASS2; echo
    [ "$PASS" = "$PASS2" ] || die "the two did not match; run it again"
    admin init --pass-fd 3 3< <(printf '%s' "$PASS")
    unset PASS PASS2
  fi
fi

say "6. a self-test in the broker's own sandbox, then the switch"
if [ "$DRY" = 1 ]; then note "[dry-run] would run the self-test, keep a copy of an installed broker, stop it, move $NEW into $OPT, write $UNIT_FILES, start it and wait for its answer"; else
  # do commands run as the other account, without rights? Its own runtime folder: systemd deletes that one when the test ends
  sed -e 's/^Type=simple/Type=oneshot/' -e "s#$OPT/bin/ftask-vault-broker serve\$#$NEW/bin/ftask-vault-broker exec-selftest#" -e "s#^Environment=FTASK_VAULT_CONFIG=.*#Environment=FTASK_VAULT_CONFIG=$CFG.new#" \
      -e 's/^RuntimeDirectory=.*/RuntimeDirectory=ftask-vault-selftest-run/' -e '/^Requires=/d' -e '/^After=/d' -e '/^Restart/d' -e '/^\[Install\]/,$d' "$SRC/systemd/ftask-vault.service" > "$SELFTEST"
  systemctl daemon-reload
  if ! systemctl start --wait ftask-vault-selftest.service; then
    journalctl -u ftask-vault-selftest.service -n 20 --no-pager >&2 || true
    die "the self-test failed, so nothing was switched: a broker that was installed before is unchanged and still running"
  fi
  rm -f -- "$SELFTEST"
  install -d -m 0700 -o root -g root "$BEFORE"; MADE_BEFORE=1
  if [ -f "$CFG" ] && [ -d "$OPT/bin" ] && [ -d "$OPT/lib" ]; then
    cp -a -- "$OPT/bin" "$OPT/lib" "$CFG" "$BEFORE/"
    for u in $UNIT_FILES; do cp -a -- "$UNITS/$u" "$BEFORE/$u"; done
    if [ -f "$ETC/policy.json" ]; then cp -a -- "$ETC/policy.json" "$BEFORE/"; HAD_POLICY=1; fi
    HAD_BROKER=1
  fi
  sync; echo "$HAD_BROKER $HAD_POLICY" > "$BEFORE/complete.new"; sync; mv -- "$BEFORE/complete.new" "$BEFORE/complete"; sync   # from here on a cut-off run is put back by the next one
  ARMED=1
  install -m 0644 -o root -g root "$SRC/policy.example.json" "$ETC/policy.example.json"
  [ -e "$ETC/policy.json" ] || { printf '%s\n' "$NO_RULES" > "$ETC/policy.json"; chown root:root "$ETC/policy.json"; chmod 0644 "$ETC/policy.json"; }
  systemctl stop ftask-vault.socket ftask-vault-page.socket ftask-vault.service 2>/dev/null || true
  rm -rf -- "${OPT:?}/bin" "${OPT:?}/lib"; mv -- "$NEW/bin" "$NEW/lib" "$OPT/"
  for u in $UNIT_FILES; do sed "s/@PORT@/$PORT/g" "$SRC/systemd/$u" > "$UNITS/$u"; chown root:root "$UNITS/$u"; chmod 0644 "$UNITS/$u"; done
  mv -f "$CFG.new" "$CFG"
fi
run systemctl daemon-reload
run systemctl enable ftask-vault.socket ftask-vault-page.socket
run systemctl restart ftask-vault.socket ftask-vault-page.socket
if [ "$DRY" = 0 ]; then
  as_owner timeout 40 env PYTHONPATH="$OPT/lib" "$PY" -B - "$PORT" <<'PYEOF' || die "the new broker does not answer (journalctl -u ftask-vault.service)"
import sys, urllib.request
from ftask_vault import brokerclient
brokerclient.call("ping", timeout=15)
assert urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{sys.argv[1]}/", timeout=15).status == 200
PYEOF
  note "the new broker answers on its socket and on the secure page"
  sync
  ARMED=0
  drop_before
  rm -f -- "$CFG.uninstalled"
fi

say "7. does it hold? Checked as $OWNER"
FAILS=0
check() { local d="$1"; shift; if [ "$DRY" = 1 ]; then note "[dry-run] $d"; elif "$@" >/dev/null 2>&1; then note "PASS  $d"; else note "FAIL  $d"; FAILS=$((FAILS + 1)); fi; }
cannot() { [ -e "$2" ] && ! as_owner test "$1" "$2"; }   # the file must exist (seen as root), or "cannot read" would mean nothing
agent() { as_owner timeout 30 env PYTHONPATH="$OPT/lib" "$PY" -B -c 'import sys; from ftask_vault.brokerclient import _main; sys.exit(_main(sys.argv[1:]))' "$@"; }
refuses_shell() { local out; out="$(agent exec x/y -- sh -c true 2>&1)" && return 1; grep -q "no command is allowed" <<< "$out"; }
low_ports_are_roots() { [ "$(cat /proc/sys/net/ipv4/ip_unprivileged_port_start 2>/dev/null || echo 1024)" -gt "$PORT" ]; }
no_docker() { [[ " $(id -nG "$OWNER") " != *" docker "* ]]; }
check "the broker answers you" agent secret list
check "a command that is not on the allowlist is refused" refuses_shell
check "you cannot open the store" cannot -x "$VAR/store"
check "you cannot read the passphrase check" cannot -r "$VAR/human.pass"
check "you cannot read the audit log" cannot -r "$VAR/audit.jsonl"
check "you cannot change the broker's code" cannot -w "$OPT/lib/ftask_vault/vault.py"
check "you cannot change the allowlist" cannot -w "$ETC/policy.json"
check "only root can open port $PORT, so nothing of yours can serve a look-alike page" low_ports_are_roots
check "you are not in the docker group" no_docker
[ "$DRY" = 1 ] || low_ports_are_roots || warn "this computer lets every program open low ports (net.ipv4.ip_unprivileged_port_start). Set it back to 1024 before you type your passphrase on the page."
[ "$DRY" = 1 ] || no_docker || warn "a program running as a member of the docker group can become root and read everything. Leave the group (sudo gpasswd -d $OWNER docker, then log in again) or treat the store as readable by your agents."
OLD=""; [ "$DRY" = 1 ] || OLD="$(as_owner sh -c 'ls "${XDG_CONFIG_HOME:-$HOME/.config}/ftask/vault/values" 2>/dev/null' | sed -n 's/\.json$//p' | tr '@' '/' || true)"
if [ -n "$OLD" ]; then
  warn "these secrets are still in your own folder, where programs running as you can use them: $(tr '\n' ' ' <<< "$OLD")"
  note "Save each again on the secure page, then remove the old ones: FTASK_VAULT_SOCKET=off ftask-vault secret rm NAME"
fi
say "Next"
note "1. Open http://127.0.0.1:$PORT/ on this computer and unlock the store (once after every restart)."
note "2. Say what may run with each secret in $ETC/policy.json (as root); $ETC/policy.example.json shows how."
[ "$DRY" = 1 ] || [ "$FAILS" = 0 ] || die "$FAILS check(s) failed: do not rely on it until they pass"
