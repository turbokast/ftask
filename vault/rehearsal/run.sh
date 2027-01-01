#!/bin/bash
# run.sh INSTALLED NEW: tries broker-setup.sh and the broker of two commits in throwaway containers with a software chip and no network.
# `update` goes from INSTALLED through two broken updates to NEW; `cut` stops the script dead half-way, as a power cut does;
# `fresh` is a first install that fails, one that works, attacks, and the uninstall.
# They run side by side, in one or two minutes after the first image build. Exit 0 only when every line says ok.
# The second mount form is for rootless docker, which refuses the first.
# Never add --privileged or --device: the container must not see this machine's real chip.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"
if [ $# = 2 ]; then
  docker build -q -t ftask-vault-rehearsal "$HERE" >/dev/null
  O="$(mktemp -d)"; trap 'rm -rf -- "${O:?}"' EXIT; RC=0
  bash "$0" update "$1" "$2" >"$O/update" 2>&1 & U=$!
  bash "$0" fresh "$1" "$2" >"$O/fresh" 2>&1 & F=$!
  bash "$0" cut "$1" "$2" >"$O/cut" 2>&1 & X=$!
  wait $U || RC=1; wait $F || RC=1; wait $X || RC=1
  cat "$O/update" "$O/cut" "$O/fresh"; [ $RC = 0 ] && echo "ALL OK" || echo "NOT OK"; exit $RC
fi
[ $# = 3 ] || { echo "usage: run.sh INSTALLED NEW" >&2; exit 2; }
PART="$1"; C="ftask-vault-rehearsal-$PART-$$"; T="$(mktemp -d)"
trap 'docker rm -f "$C" >/dev/null 2>&1 || true; rm -rf -- "${T:?}"' EXIT
docker run -d --name "$C" --cap-add SYS_ADMIN --cap-add SYS_PTRACE --security-opt seccomp=unconfined --security-opt apparmor=unconfined --cgroupns private \
  --tmpfs /run --tmpfs /run/lock --network none --sysctl net.ipv4.ip_unprivileged_port_start=1024 ftask-vault-rehearsal sh -c 'mount -o remount,rw /sys/fs/cgroup 2>/dev/null || mount -o remount,bind,rw,nosuid,nodev,noexec,relatime /sys/fs/cgroup; exec /sbin/init' >/dev/null
for _ in $(seq 60); do [ "$(docker exec "$C" systemctl is-active swtpm 2>/dev/null)" = active ] && break; sleep 0.5; done
[ -z "$(docker exec "$C" sh -c 'ls /dev | grep -i tpm' || true)" ] || { echo "the container can see a real chip: stopping" >&2; exit 1; }
in_c() { docker exec "$C" "$@"; }
for x in "old:$2" "new:$3"; do
  mkdir "$T/${x%%:*}"; git -C "$REPO" archive "${x#*:}" ftask vault/ftask_vault | tar -x -C "$T/${x%%:*}"; mv "$T/${x%%:*}/vault/ftask_vault" "$T/${x%%:*}/"
done
cp -r "$T/new" "$T/bad-test"; printf '\n\ndef _exec_selftest(broker):\n    raise BrokerError("broken on purpose", "config")\n' >"$T/add"
cp -r "$T/new" "$T/bad-serve"; printf '\n\ndef serve(cfg):\n    raise SystemExit(1)\n' >"$T/add2"
for x in bad-test:add bad-serve:add2; do python3 - "$T/${x%%:*}/ftask_vault/broker.py" "$T/${x#*:}" <<'P'
import sys
p, add = sys.argv[1:]
s = open(p).read()
i = s.index("\n\nif __name__")
open(p, "w").write(s[:i] + open(add).read() + s[i:])
P
done
for d in old new bad-test bad-serve; do docker cp -q "$T/$d" "$C:/home/user/$d"; done
for f in lib.sh setup.exp probe.sh state.sh; do docker cp -q "$HERE/$f" "$C:/tmp/$f"; done
in_c sh -c 'echo "127.0.0.1 $(hostname)" >> /etc/hosts; touch /dev/tpmrm0; chown -R user:user /home/user; chmod 644 /tmp/lib.sh'

setup() { local d="$1"; shift; local fp; fp="$(in_c sudo -iu user bash "/home/user/$d/ftask_vault/broker-setup.sh" --dry-run | sed -n 's/.*fingerprint of the files: //p' || true)"
  in_c expect /tmp/setup.exp bash "/home/user/$d/ftask_vault/broker-setup.sh" --expect "$fp" "$@" >"$T/log" 2>&1 || true; }
state() { in_c bash /tmp/state.sh; }
probe() { in_c bash /tmp/probe.sh "$@" >"$T/probe" 2>&1 || true; }
own_store() { in_c sudo -u user -H env PYTHONPATH=/home/user/new python3 -B -m ftask_vault "$@" 2>&1 | tail -1 || true; }
BAD=0
ok() { if [ "$2" = 1 ]; then echo "ok    $1"; else echo "WRONG $1"; BAD=1; echo "--- setup log"; tail -15 "$T/log" 2>/dev/null; echo "--- probe"; cat "$T/probe" 2>/dev/null || true; echo "---"; fi; }
has() { if grep -qE -- "$2" "$T/$1"; then echo 1; else echo 0; fi; }
all() { local r=1 x; for x in "$@"; do [ "$x" = 1 ] || r=0; done; echo $r; }
same() { [ "$1" = "$2" ] && echo 1 || { echo "$1 / $2" >&2; echo 0; }; }
lasting() { sed -E 's/pid=[0-9]+ //; s/lock=[a-z]+ //; s/memory=[^ ]* //' <<< "$1"; }   # a restored broker is a new process, locked, started by its first caller
kept() { grep -oE '(rules|secrets|leftovers)=[^ ]*' <<< "$1"; }
installed() { ok "$1" "$(all "$(has log '^EXIT 0')" "$(has log 'PASS  the broker answers')" "$( [ "$(has log 'FAIL  ')" = 0 ] && echo 1)")"; }
save() { in_c bash -c '. /tmp/lib.sh; post unlock; post save --data-urlencode name=acme/api-key --data-urlencode value=trial-value-0123456789abcdef; python3 - <<P
import json
d = json.load(open("/home/user/new/ftask_vault/policy.example.json")); json.dump({"version": 1, "secrets": {"acme/api-key": d["secrets"]["acme/api-key"]}}, open("/etc/ftask-vault/policy.json", "w"))
P'; echo; }
usable() { ok "$1: unlocks, and the stored secret works" "$(all "$(has probe '^unlock=200$')" "$(has probe '^state=unlocked$')" "$(has probe '^use=.*(resolve host|curl: \(6\))')")"; }

cut_off() { # the script with an update that does not start, killed while it waits for an answer; no trap runs
  ( setup bad-serve "$@" ) & local s=$!
  for _ in $(seq 100); do in_c pgrep -x timeout >/dev/null && break; sleep 0.5; done
  in_c sh -c 'kill -9 $(pgrep -f "broker-setup[.]sh")' || true; wait $s || true
  in_c sh -c 'rm -rf /tmp/tmp.*'   # a restart empties this folder
  ok "cut off half-way" "$(in_c sh -c '[ -f /var/lib/ftask-vault.before/complete ] && echo 1 || echo 0')"
}

if [ "$PART" = cut ]; then
  echo "## a first install that is cut off"; cut_off; setup bad-test; ok "the next run took the broken broker out" "$(all "$(has log 'putting back what was there')" "$(has log 'self-test failed')" "$(in_c sh -c '[ -e /etc/ftask-vault/config.json ] || [ -e /opt/ftask-vault/lib ] && echo 0 || echo 1')")"
  echo "## install $2"; setup old; installed "installed"; save >/dev/null; probe short; usable "installed version"; S1="$(state)"
  in_c sh -c 'rm -rf /var/lib/ftask-vault-exec/home; ln -s /etc/ftask-vault /var/lib/ftask-vault-exec/home'   # a command could do this in the first test version
  echo "## an update that is cut off, then one that fails"; cut_off --port 748; setup bad-test
  ok "the old broker is back as it was" "$(all "$(has log 'putting back what was there')" "$(same "$(lasting "$S1")" "$(lasting "$(state)")")")"; probe short; ok "and unlocks" "$(has probe '^state=unlocked$')"
  ok "root did not follow the link" "$(same "$(in_c stat -c %U:%a /etc/ftask-vault)" root:755)"
  echo "## cut off when the old code was gone and the new not there, then an update that does not start"; cut_off; in_c rm -rf /opt/ftask-vault/bin /opt/ftask-vault/lib; setup bad-serve
  ok "the old broker is back as it was" "$(all "$(has log 'is back. Unlock')" "$(same "$(lasting "$S1")" "$(lasting "$(state)")")")"
  for at in gone code; do
    echo "## killed at: $at; then killed again while the next run puts it back; then an update that fails"
    case $at in gone) P='systemctl stop ftask-vault.socket .* || true$';; code) P='mv -- "\$NEW\/bin" "\$NEW\/lib" "\$OPT\/"$';; esac
    in_c bash -c 'cd /home/user; rm -rf cut cut2; cp -a new cut; cp -a new cut2; S=ftask_vault/broker-setup.sh; sed -i "/$1/a kill -9 \$\$" cut/$S; [ "$(grep -c "^kill -9" cut/$S)" = 1 ]' - "$P" || ok "the place to cut is there" 0
    # half a copy of lib is there when it dies; the restore runs in a subshell, so both are killed
    in_c bash -c 'S=/home/user/cut2/ftask_vault/broker-setup.sh; sed -i "s/^back() { /&case \"\$2\" in *\/lib) mkdir -p \"\$2.restore\/ftask_vault\"; echo CUT2; kill -9 \$\$ \$BASHPID;; esac; /" $S; [ "$(grep -c CUT2 $S)" = 1 ]' || ok "the second place to cut is there" 0
    setup cut; ok "killed there" "$(all "$(in_c sh -c '[ -f /var/lib/ftask-vault.before/complete ] && echo 1 || echo 0')" "$( [ "$(has log 'the new broker answers')" = 0 ] && echo 1)")"
    setup cut2; ok "and killed again" "$(has log '^CUT2')"; in_c sh -c 'rm -rf /tmp/tmp.*'
    setup bad-test; ok "the old broker is back as it was" "$(all "$(has log 'putting back what was there')" "$(same "$(lasting "$S1")" "$(lasting "$(state)")")")"; probe short; usable "after that"
  done
  echo "## a list edited after a cut-off update, and a saved copy that is damaged"; cut_off; in_c sh -c 'echo "{\"version\": 1, \"secrets\": {}, \"_comment\": \"mine\"}" > /etc/ftask-vault/policy.json'; setup bad-test
  ok "the edited list is kept" "$(all "$(has log 'putting back what was there')" "$(in_c grep -c mine /etc/ftask-vault/policy.json)")"
  in_c sh -c 'mkdir -m 700 /var/lib/ftask-vault.before; echo "1 1" > /var/lib/ftask-vault.before/complete'; S2="$(lasting "$(state)")"; setup new
  ok "a damaged copy is not put back" "$(all "$(has log 'is damaged, so nothing was changed')" "$(same "$S2" "$(lasting "$(state)")")")"; in_c rm -rf /var/lib/ftask-vault.before; save >/dev/null
  echo "## then the good update"; setup new; installed "all checks passed"; probe short; usable "new version"
  in_c sh -c ': > /etc/ftask-vault/config.json'; setup new; ok "a damaged config stops an install with a reason" "$(has log 'cannot be read')"
  in_c bash /home/user/new/ftask_vault/broker-setup.sh --uninstall >"$T/log" 2>&1 || true; ok "and does not stop the uninstall" "$(has log 'kept /var/lib')"
elif [ "$PART" = update ]; then
  echo "## install $2"; setup old; installed "installed"; save >/dev/null; probe short; usable "installed version"; S1="$(state)"
  echo "## an update that fails its self-test"; setup bad-test; ok "refused" "$(all "$(has log 'self-test failed')" "$(has log '^EXIT 1')")"
  ok "nothing changed: same process, code, units, rules, secrets, still unlocked" "$(same "$S1" "$(state)")"
  echo "## an update that passes the self-test but does not start"; setup bad-serve; ok "noticed, and says the old one is back" "$(all "$(has log 'does not answer')" "$(has log 'is back. Unlock.*:747/')" "$(has log '^EXIT 1')")"
  ok "the old broker is back as it was" "$(same "$(lasting "$S1")" "$(lasting "$(state)")")"; probe short; usable "after the restore"
  echo "## the same, with another port"; setup bad-serve --port 748; ok "the message names the old port" "$(has log 'is back. Unlock.*:747/')"
  ok "the old broker is back as it was" "$(same "$(lasting "$S1")" "$(lasting "$(state)")")"; probe short; usable "after the second restore"
  echo "## update to $3"; setup new; installed "all checks passed"; ok "asked for no passphrase" "$( [ "$(has log 'passphrase: ')" = 0 ] && echo 1 || echo 0)"; probe short; usable "new version"
  ok "rules and secrets kept, nothing left behind" "$(same "$(kept "$S1")" "$(kept "$(state)")")"
  echo "## the same update again, on another port"; setup new --port 748; installed "all checks passed"; probe short; usable "on port 748"
else
  own_store encrypt-store >/dev/null; own_store secret new own/key >/dev/null
  echo "## a first install that does not start"; setup bad-serve; ok "noticed and taken out again" "$(all "$(has log 'does not answer')" "$(has log 'taken out again')" "$(has log '^EXIT 1')")"
  ok "no broker, units or config left" "$(in_c sh -c '[ -z "$(ls -d /etc/ftask-vault/config.json /etc/systemd/system/ftask-vault* /run/ftask-vault /opt/ftask-vault/lib /var/lib/ftask-vault.before /opt/ftask-vault.new 2>/dev/null)" ] && echo 1 || echo 0')"
  ok "the owner's own store works as before" "$(same "$(own_store exec own/key -- printenv OWN_KEY)" "[secret own/key]")"
  echo "## first install of $3"; setup new; installed "all checks passed"; save >/dev/null; probe; usable "new version"; sed 's/^/  /' "$T/probe"
  ok "another account is refused" "$(has probe '^another_account=this user may not use')"
  ok "the page answers while another account sends slowly" "$(has probe '^page_with_slow_sender=200$')"
  ok "the page answers in a flood of connections" "$(all "$(has probe '^page_in_a_flood=(200 ){5}$')" "$(has probe '^flood_made=[0-9]{4,}')")"
  ok "the test litter was really there" "$(has probe '^litter=(9|10)$')"
  ok "nothing is left after a command, nor after a restart" "$(all "$(has probe '^left_after_a_command=0$')" "$(has probe '^left_after_a_restart=0$')")"
  ok "20,000 closed folders are gone after a command" "$(all "$(has probe '^many=20000$')" "$(has probe '^many_left=0$')")"
  ok "a deleted policy allows nothing, and the restored one works" "$(all "$(has probe '^policy_deleted=.*no command is allowed')" "$(has probe '^policy_back=.*(resolve host|curl: \(6\))')")"
  ok "what cannot be cleaned up stops new commands, until it can" "$(all "$(has probe '^not_clean=.*could not be removed yet')" "$(has probe '^clean_again=.*(resolve host|curl: \(6\))')")"
  ok "a process is stopped even where /proc hides it from the broker" "$(all "$(has probe '^hidden_from_the_broker=0$')" "$(has probe '^sleeper=1$')" "$(has probe '^sleeper_left=0$')" "$(has probe '^hidden_use=.*(resolve host|curl: \(6\))')")"
  ok "also one that is hidden from its own account" "$(all "$(has probe '^undumpable=1$')" "$(has probe '^undumpable_seen_by_its_account=0$')" "$(has probe '^undumpable_left=0$')")"
  ok "shared memory that stays stops new commands, until it is gone" "$(all "$(has probe '^shm_stays=.*could not be removed yet')" "$(has probe '^shm_gone=.*(resolve host|curl: \(6\))')")"
  ok "shared memory that its account may not read is removed too" "$(all "$(has probe '^unreadable=3$')" "$(has probe '^unreadable_left=0$')" "$(has probe '^unreadable_use=.*(resolve host|curl: \(6\))')")"
  ok "the kernel's keyrings are closed to the service and its commands" "$(has probe '^keyring_add=EPERM$')"
  ok "exec says so when the broker is dead, and the broker comes back" "$(all "$(has probe '^dead_broker=rc[1-9]')" "$( [ "$(has probe '^dead_broker=rc124')" = 0 ] && echo 1)" "$(has probe '^alive_again=200$')")"
  echo "## uninstall, install again, purge"; in_c bash /home/user/new/ftask_vault/broker-setup.sh --uninstall >"$T/log" 2>&1 || true
  ok "the owner's own store is used again" "$(same "$(own_store exec own/key -- printenv OWN_KEY)" "[secret own/key]")"
  setup new; installed "installed again"; probe short; usable "the kept secret"
  in_c bash /home/user/new/ftask_vault/broker-setup.sh --uninstall --purge >"$T/log" 2>&1 || true
  ok "a purge leaves nothing" "$(in_c sh -c '[ -z "$(ls -d /opt/ftask-vault* /etc/ftask-vault /var/lib/ftask-vault* /run/ftask-vault /run/ftask-vault-run /etc/systemd/system/ftask-vault* 2>/dev/null; getent passwd ftask-vault ftask-vault-exec)" ] && echo 1 || echo 0')"
fi
exit "$BAD"
