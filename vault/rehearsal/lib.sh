# used by state.sh and probe.sh, as root inside the rehearsal container
own() { sudo -u user -H "$@"; }
PORT="$(python3 -c 'import json; print(json.load(open("/etc/ftask-vault/config.json"))["page"]["port"])' 2>/dev/null || echo 747)"
B="http://127.0.0.1:$PORT"
client() { own timeout 25 env PYTHONPATH=/opt/ftask-vault/lib python3 -B -c 'import sys; from ftask_vault.brokerclient import _main; sys.exit(_main(sys.argv[1:]))' "$@"; }
tok() { own curl -s -m 10 "$B/" | grep -o 'name="csrf" value="[^"]*"' | head -1 | sed 's/.*value="//;s/"//'; }
post() { local a="$1"; shift; own curl -s -m 20 -o /dev/null -w '%{http_code}' -H "Origin: $B" --data-urlencode "csrf=$(tok)" --data-urlencode "passphrase=trial passphrase 12345" "$@" "$B/$a"; }
lock() { own timeout 25 env PYTHONPATH=/opt/ftask-vault/lib python3 -B -c 'from ftask_vault.brokerclient import call; print("locked" if call("status")["locked"] else "unlocked")' 2>&1 | tail -1; }
use() { client exec acme/api-key -- /usr/bin/curl https://api.example.com/v1/reports/1 2>&1 | grep . | tail -1 | cut -c1-90; }
page() { own curl -s -m "$1" -o /dev/null -w '%{http_code}' "$B/"; }
