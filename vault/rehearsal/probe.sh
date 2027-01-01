# what each account sees and can do, as root inside the rehearsal container; one "name=value" a line
. /tmp/lib.sh
inside() { nsenter -t "$(systemctl show -p MainPID --value ftask-vault.service)" -m -i "$@"; }   # the service's own mounts and shared memory
as_exec() { inside setpriv --reuid=ftask-vault-exec --regid=ftask-vault-exec --clear-groups "$@"; }
H=/var/lib/ftask-vault-exec
litter() { as_exec sh -c "for d in /tmp /var/tmp /dev/shm $H/home; do echo x >\$d/left; mkdir -p \$d/shut; chmod u+rwx \$d/shut; echo x >\$d/shut/left; chmod 000 \$d/shut; done; ipcmk -M 64 >/dev/null; echo x >$H/left; chmod 000 $H/home" 2>/dev/null; }
left() { echo $(( $(inside sh -c "ls -d /tmp/* /var/tmp/* /dev/shm/* $H/* $H/home/* 2>/dev/null" | grep -cE '/(left|shut)$') + $(inside ipcs -m | grep -c ftask-vaul) )); }
echo "unlock=$(post unlock)"; echo "state=$(lock)"; echo "use=$(use)"
[ "${1:-}" != short ] || exit 0
echo "another_account=$(sudo -u other curl -s -m 5 $B/ | tr -d '\n' | cut -c1-50)"
sudo -u other python3 - "$PORT" <<'P' &
import socket,sys,time
s=[]
for i in range(40):
    try:
        c=socket.create_connection(("127.0.0.1",int(sys.argv[1])),timeout=3); c.sendall(b"G"); s.append(c)
    except OSError: pass
end=time.time()+6
while time.time()<end:
    for c in s:
        try: c.sendall(b"E")
        except OSError: pass
    time.sleep(1)
P
sleep 2; echo "page_with_slow_sender=$(page 4)"; wait
sudo -u other python3 - "$PORT" <<'P' &
import socket,sys,threading,time
end=time.time()+15
made=[]
def go():
    while time.time()<end:
        try: socket.create_connection(("127.0.0.1",int(sys.argv[1])),timeout=2).close(); made.append(1)
        except OSError: pass
t=[threading.Thread(target=go) for _ in range(16)]
[x.start() for x in t]; [x.join() for x in t]
print(f"flood_made={len(made)}")
P
sleep 9; R=""; for _ in 1 2 3 4 5; do R="$R$(page 2) "; done; echo "page_in_a_flood=$R"; wait
# the second use waits until the broker has cleaned up after the first
litter; echo "litter=$(left)"; use >/dev/null; use >/dev/null; echo "left_after_a_command=$(left)"
as_exec sh -c "cd $H/home; for i in \$(seq 20000); do echo many\$i; done | xargs mkdir -m 000"; echo "many=$(inside sh -c "ls $H/home | wc -l")"; S=$(date +%s%N); use >/dev/null; use >/dev/null; echo "many_ms=$(( ($(date +%s%N) - S) / 1000000 ))"; echo "many_left=$(inside sh -c "ls $H/home | wc -l")"
litter; systemctl restart ftask-vault.service; post unlock >/dev/null; echo "left_after_a_restart=$(left)"
P=/etc/ftask-vault/policy.json; cp -p $P /root/p; rm $P; echo "policy_deleted=$(use)"; cp -p /root/p $P; echo "policy_back=$(use)"
# a folder the clean-up cannot remove (root owns what is in it): no command may start until it is gone, and then they do again
K=$H/home; as_exec mkdir -p $K/stuck; inside sh -c "mkdir $K/stuck/root; touch $K/stuck/root/x"; use >/dev/null; echo "not_clean=$(use)"; inside rm -rf $K/stuck/root; echo "clean_again=$(use)"
# shared memory that stays although the clean-up ran (here ipcrm does nothing): the account does not count as clean
as_exec ipcmk -M 64 >/dev/null; inside mount --bind /bin/true /usr/bin/ipcrm; use >/dev/null; echo "shm_stays=$(use)"; inside umount /usr/bin/ipcrm; echo "shm_gone=$(use)"
# shared memory, a semaphore and a queue that the account itself may not read: the clean-up removes them all the same
as_exec sh -c 'ipcmk -M 64 -p 0; ipcmk -S 1 -p 0; ipcmk -Q -p 0' >/dev/null; echo "unreadable=$(inside ipcs | grep -c ftask-vaul)"; use >/dev/null; echo "unreadable_use=$(use)"; echo "unreadable_left=$(inside ipcs | grep -c ftask-vaul)"
# a /proc that hides processes (hidepid): one that a command left is stopped all the same; and the service cannot use the kernel's keyrings
D=/run/systemd/system/ftask-vault.service.d; mkdir -p $D
cat >/usr/local/bin/keyring.py <<'P'
import ctypes, errno, platform
c = ctypes.CDLL(None, use_errno=True)
r = c.syscall({"x86_64": 248, "aarch64": 217}[platform.machine()], b"user", b"left", b"x", 1, -4)   # add_key, the account's own keyring
print("keyring_add=" + (errno.errorcode[ctypes.get_errno()] if r < 0 else "stored"), flush=True)
P
printf '[Service]\nProtectProc=invisible\nExecStartPre=/usr/bin/python3 /usr/local/bin/keyring.py\n' >$D/probe.conf
systemctl daemon-reload; systemctl restart ftask-vault.service; post unlock >/dev/null; journalctl -u ftask-vault.service --no-pager -o cat | grep '^keyring_add=' | tail -1
as_exec setsid sleep 600 >/dev/null 2>&1 & sleep 1
echo "hidden_from_the_broker=$(inside setpriv --reuid=ftask-vault --regid=ftask-vault --clear-groups sh -c 'find /proc -maxdepth 1 -user ftask-vault-exec 2>/dev/null | wc -l')"; echo "sleeper=$(pgrep -cu ftask-vault-exec -x sleep)"
as_exec setsid python3 -c 'import ctypes, time; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); time.sleep(600)' >/dev/null 2>&1 & sleep 1   # undumpable: hidden even from its own account
echo "undumpable=$(pgrep -cu ftask-vault-exec -x python3)"; echo "undumpable_seen_by_its_account=$(as_exec sh -c 'cat /proc/[0-9]*/comm 2>/dev/null' | grep -c python3)"
use >/dev/null; echo "hidden_use=$(use)"; echo "sleeper_left=$(pgrep -cu ftask-vault-exec -x sleep)"; echo "undumpable_left=$(pgrep -cu ftask-vault-exec -x python3)"
rm -r $D; systemctl daemon-reload; systemctl restart ftask-vault.service; post unlock >/dev/null
# a broker that cannot start: exec must say so, not wait (systemd keeps the socket open)
L=/opt/ftask-vault/lib/ftask_vault/broker.py; cp -p $L /root/b; echo 'raise SystemExit(1)' > $L; systemctl stop ftask-vault.service 2>/dev/null
S=$(date +%s); own timeout 40 env PYTHONPATH=/opt/ftask-vault/lib python3 -B -c 'import sys; from ftask_vault.brokerclient import _main; sys.exit(_main(sys.argv[1:]))' exec acme/api-key -- /usr/bin/curl https://api.example.com/v1/reports/1 >/tmp/dead 2>&1; RC=$?
echo "dead_broker=rc$RC $(tail -1 /tmp/dead | cut -c1-80)"; echo "dead_broker_seconds=$(( $(date +%s) - S ))"
cp -p /root/b $L; systemctl stop ftask-vault.service 2>/dev/null; systemctl reset-failed; systemctl restart ftask-vault.socket ftask-vault-page.socket; echo "alive_again=$(post unlock)"
