#!/bin/sh
# lifesgoodwithoutspying - remove runtime changes

DIR="$(dirname "$(realpath "$0")")"
. "$DIR/nospy-lib.sh"

LOG="/var/lib/webosbrew/lifesgoodwithoutspying.log"
mkdir -p /var/lib/webosbrew 2>/dev/null || true
exec >>"$LOG" 2>&1
echo "==== remove $(date) ===="

# A delayed worker must not modify the sink after protection is disabled.
pending_hosts_cancel
rm -f "$NTP_TOKEN"
rm -f "$DNS_RETRY_TOKEN"

DNS_FILTER_INIT="$DIR/nospy-dns-filter.sh"
DNS_FILTER_STATE="/var/lib/webosbrew/lifesgoodwithoutspying-dns-filter.state"
DNS_FILTER_PID="/var/lib/webosbrew/lifesgoodwithoutspying-dns-filter.pid"
dns_remove_ok=1
if [ -f "$DNS_FILTER_STATE" ] || [ -f "$DNS_FILTER_PID" ]; then
    if [ -x "$DNS_FILTER_INIT" ]; then
        "$DNS_FILTER_INIT" disable || dns_remove_ok=0
    else
        echo "[-] DNS filter rollback script is missing; state retained"
        dns_remove_ok=0
    fi
fi

hosts_remove_ok=1
if hosts_unmount_owned; then
    echo "[+] no LGWS /etc/hosts sink remains mounted"
else
    hosts_remove_ok=0
    echo "[-] /etc/hosts sink removal could not be confirmed; resolve the mount conflict before uninstalling"
fi
# Give app jails that copied our sink LG's table back.
jails="$(jail_hosts_sync)"
[ "$jails" -gt 0 ] 2>/dev/null && echo "[+] /etc/hosts copied into $jails app jail(s)"
# SDP is reachable again, so AirPlay can check its key as usual.
mfi_flag_release

# apply stubs executables and stops services; disabling protection should
# unmount the stubs (including the untracked upnpd one) and turn the services
# back on, or they stay down until the next reboot.
services_restore

if [ "$dns_remove_ok" -ne 1 ]; then
    echo "[-] one or more DNS handoff rollback operations failed"
fi
[ "$dns_remove_ok" -eq 1 ] && [ "$hosts_remove_ok" -eq 1 ] || exit 1

echo "==== done ===="
