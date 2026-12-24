# one line that must not change when an update fails: process, code, units, rules, stored secrets, lock, and nothing left lying about
. /tmp/lib.sh
sum() { sha256sum | cut -c1-12; }
echo "pid=$(systemctl show -p MainPID --value ftask-vault.service) lock=$(lock) memory=$(ls -d /run/ftask-vault-run 2>/dev/null) code=$(cat /opt/ftask-vault/bin/* /opt/ftask-vault/lib/*/*.py /etc/systemd/system/ftask-vault* | sum) config=$(sum </etc/ftask-vault/config.json) rules=$(sum </etc/ftask-vault/policy.json) secrets=$(find /var/lib/ftask-vault/store -name '*@*.json' | sort | xargs cat | sum) leftovers=$(ls -d /opt/ftask-vault.new /run/ftask-vault-setup /run/systemd/system/ftask-vault-selftest.service /etc/ftask-vault/*.new /var/lib/ftask-vault.before* /etc/*/*.restore /tmp/tmp.* 2>/dev/null | wc -l)"
