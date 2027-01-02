#!/bin/sh
# Isolated disposable Venus container only. Run with ci/monitoring.sh.
set -eu
for mount in /data /service /tmp; do
    grep -q " $mount tmpfs " /proc/mounts || exit 2
done
test "$(id -u)" = 65534
export PATH="/tmp:$PATH"
root=/data/dbus-huaweisun2000-pvinverter
for target in "$root" /data/staged; do
    mkdir "$target"
    cp -R service src install.sh uninstall.sh restart.sh configure.sh "$target/"
    cat > "$target/service/run" <<'RUN'
#!/bin/sh
exec python3 -IB -c '
import os, signal, time
from pathlib import Path
flag = Path("/tmp/running")
def finish(*args):
    time.sleep(2)
    flag.unlink()
    raise SystemExit(0)
signal.signal(signal.SIGTERM, finish)
if flag.exists():
    Path("/tmp/overlap").touch()
flag.write_text(str(os.getpid()))
while True:
    signal.pause()
'
RUN
    printf '#!/bin/sh\nexec cat >/dev/null\n' > "$target/service/log/run"
done

cat >/tmp/dbus <<'DBUS'
#!/bin/sh
test "$4" = GetValue && test -s /tmp/running || exit 1
case "$3" in
    /Serial)
        if test -f /data/dbus-huaweisun2000-pvinverter/src/dbus_huaweisun2000_pvinverter/bad.py; then
            echo "'LAB-2'"
        else
            echo "'LAB-1'"
        fi ;;
    /Connected) echo 1 ;;
    /UpdateIndex) echo count >> /tmp/reads; wc -l < /tmp/reads ;;
    *) exit 1 ;;
esac
DBUS
chmod +x /tmp/dbus
svscan /service >/tmp/scan.log 2>&1 &
cd "$root"
sh install.sh
sleep 1
before=$(cat /tmp/running)
sh restart.sh
sleep 1
test "$before" != "$(cat /tmp/running)"
echo sentinel > /data/staged/src/dbus_huaweisun2000_pvinverter/lab.py
python3 -IB /data/staged/service/manage.py update "$root"
test -f src/dbus_huaweisun2000_pvinverter/lab.py
test ! -e .driver-update
test "$(wc -l < /tmp/reads)" -ge 2
# An online service with another serial must trigger rollback and fresh reads.
touch /data/staged/src/dbus_huaweisun2000_pvinverter/bad.py
if python3 -IB /data/staged/service/manage.py update "$root" 2>/tmp/rejected; then
    echo "An unexpected inverter passed verification" >&2
    exit 1
fi
grep -q "Unexpected inverter" /tmp/rejected
test ! -e src/dbus_huaweisun2000_pvinverter/bad.py
test -e src/dbus_huaweisun2000_pvinverter/lab.py
test -s /tmp/running
test ! -e .driver-update
test "$(wc -l < /tmp/reads)" -ge 5
sh uninstall.sh
test ! -e /tmp/overlap
test ! -e /tmp/running
test ! -L /service/dbus-huaweisun2000-pvinverter
echo 'Verified real svscan with 2 s shutdown, restart, guarded update, rollback and removal'
python3 -IB /workspace/tests/integration/check_stalled_worker.py
