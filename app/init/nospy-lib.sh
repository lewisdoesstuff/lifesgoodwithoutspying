#!/bin/sh
# lifesgoodwithoutspying shared helpers

CONF="/var/lib/webosbrew/lifesgoodwithoutspying.conf"
CONF_APPLIED="/var/lib/webosbrew/lifesgoodwithoutspying.conf-applied"
DOMAIN_ALLOW="/var/lib/webosbrew/lifesgoodwithoutspying.domain-allow"
DOMAIN_ALLOW_APPLIED="/var/lib/webosbrew/lifesgoodwithoutspying.domain-allow-applied"
HOSTS_GEN="/var/lib/webosbrew/lifesgoodwithoutspying.hosts"
HOSTS_TARGET="/etc/hosts"
HOSTS_PENDING="/var/lib/webosbrew/lifesgoodwithoutspying.hosts-pending"
DNS_BLOCKLIST="/var/lib/webosbrew/lifesgoodwithoutspying.dns"
CLOCK_SYNC_DELAY=60
# Token of the current NTP clock worker; removing it stops the worker.
NTP_TOKEN="/tmp/lifesgoodwithoutspying.ntp"
# Token of the worker that starts the DNS filter once the network is up.
DNS_RETRY_TOKEN="/tmp/lifesgoodwithoutspying.dns-retry"

# Defaults
conf_default() {
    case "$1" in
        domains.acr)        echo on ;;
        domains.smartad)    echo on ;;
        domains.quickset)   echo off ;;
        domains.dashboard)  echo on ;;
        domains.lgrecommends) echo off ;;
        domains.wiselg)     echo off ;;
        domains.telemetry)  echo on ;;
        domains.sdp)        echo on ;;
        clock.ntp)          echo off ;;
        domains.lgchannels) echo off ;;
        domains.updates)    echo off ;;
        domains.thinq)      echo off ;;
        domains.galleryplus) echo off ;;
        dns.filter)         echo off ;;
        dns.disable_ipv6)   echo off ;;
        voice.stop)         echo on ;;
        ads.stop)           echo on ;;
        lan.block)          echo off ;;
        purge.boot)         echo on ;;
        *)                  echo off ;;
    esac
}

# Print the value of a config key, or its default.
conf_get() {
    key="$1"
    if [ -f "$CONF" ]; then
        v="$(grep "^$key=" "$CONF" 2>/dev/null | tail -n 1 | cut -d= -f2-)"
        if [ -n "$v" ]; then
            echo "$v"
            return 0
        fi
    fi
    conf_default "$key"
}

# Cut a log back to its last 200 lines once it passes 64 KiB. The file is
# replaced, so call this before opening the log for writing: output from an
# already-open descriptor would land in the discarded copy.
log_trim() {
    [ -f "$1" ] || return 0
    size="$(wc -c < "$1" 2>/dev/null | tr -d '[:space:]')"
    if [ -n "$size" ] && [ "$size" -gt 65536 ]; then
        tail -n 200 "$1" > "$1.tmp" 2>/dev/null && mv "$1.tmp" "$1"
    fi
}

# Exit 0 if the key is "on".
is_on() {
    [ "$(conf_get "$1")" = "on" ]
}

# Exit 0 if the key was "on" in the last apply (default when unset). Status
# reads what the TV runs with from here, not from the saved settings, so a
# change that waits for Apply does not show as if applied.
applied_on() {
    a_val="$(awk -v k="$1" 'index($0, k "=") == 1 { v = substr($0, length(k) + 2) }
        END { print v }' "$CONF_APPLIED" 2>/dev/null)"
    [ "${a_val:-$(conf_default "$1")}" = "on" ]
}

# Print every key with the value it has in the given settings file (default
# when unset), so two files can be compared by what they mean.
# The file is read once, as status calls this on every poll and a lookup per
# key costs several processes. As in conf_get, the last line for a key wins and
# an empty value means the default.
conf_effective() {
    for key in $(conf_keys); do
        printf '%s=' "$key"
        conf_default "$key"
    done | awk -v file="$1" '
        BEGIN {
            while ((getline line < file) > 0) {
                i = index(line, "=")
                if (i > 1) value[substr(line, 1, i - 1)] = substr(line, i + 1)
            }
        }
        {
            key = substr($0, 1, index($0, "=") - 1)
            if (value[key] != "") print key "=" value[key]
            else print
        }'
}

# Persist a key=value pair.
conf_set() {
    key="$1"
    val="$2"
    mkdir -p "$(dirname "$CONF")"
    if [ -f "$CONF" ]; then
        grep -v "^$key=" "$CONF" > "$CONF.tmp" 2>/dev/null || : > "$CONF.tmp"
    else
        : > "$CONF.tmp"
    fi
    echo "$key=$val" >> "$CONF.tmp"
    mv "$CONF.tmp" "$CONF"
}

# Newline-separated list of every toggleable key.
conf_keys() {
    printf '%s\n' \
        domains.acr domains.smartad domains.quickset domains.dashboard domains.lgrecommends \
        domains.telemetry domains.sdp clock.ntp domains.lgchannels domains.updates \
        domains.thinq domains.wiselg domains.galleryplus dns.filter dns.disable_ipv6 voice.stop ads.stop lan.block purge.boot
    exception_keys
}

# Newline-separated list of domain category keys.
domain_keys() {
    printf '%s\n' \
        domains.smartad domains.quickset domains.acr domains.dashboard domains.lgrecommends \
        domains.telemetry domains.sdp domains.lgchannels domains.updates \
        domains.thinq domains.wiselg domains.galleryplus
}

# Map a blocklist category key to its blocklist file name.
cat_file_for_key() {
    case "$1" in
        domains.smartad)    echo "10-smartad.txt" ;;
        domains.quickset)   echo "15-quickset.txt" ;;
        domains.acr)        echo "20-acr.txt" ;;
        domains.dashboard)  echo "30-dashboard.txt" ;;
        domains.lgrecommends) echo "32-lgrecommends.txt" ;;
        domains.wiselg)     echo "35-wiselg.txt" ;;
        domains.telemetry)  echo "40-telemetry.txt" ;;
        domains.sdp)        echo "45-sdp.txt" ;;
        domains.thinq)      echo "50-thinq.txt" ;;
        domains.galleryplus) echo "60-galleryplus.txt" ;;
        domains.lgchannels) echo "80-lgchannels.txt" ;;
        domains.updates)    echo "90-updates.txt" ;;
        *)                  echo "" ;;
    esac
}

# Per-hostname allow exceptions: sparse exact-name preferences in a sidecar
# next to CONF. Absence or an empty file means no exceptions. Apply snapshots
# the saved file so hosts, DNS and delayed SDP workers use one fixed policy.
domain_name_valid() {
    dn_name="${1:-}"
    [ -n "$dn_name" ] && [ "${#dn_name}" -le 253 ] || return 1
    case "$dn_name" in
        *[!a-z0-9.-]*|.*|*.|*..*) return 1 ;;
    esac
    dn_rest="$dn_name"
    while [ -n "$dn_rest" ]; do
        case "$dn_rest" in
            *.*) dn_label="${dn_rest%%.*}"; dn_rest="${dn_rest#*.}" ;;
            *) dn_label="$dn_rest"; dn_rest="" ;;
        esac
        [ -n "$dn_label" ] && [ "${#dn_label}" -le 63 ] || return 1
        case "$dn_label" in
            -*|*-) return 1 ;;
            *[!a-z0-9-]*) return 1 ;;
        esac
    done
    return 0
}

domain_in_lists() {
    [ -n "${1:-}" ] && [ -d "${BLOCKDIR:-}" ] || return 1
    grep -qxF -e "$1" "$BLOCKDIR"/*.txt 2>/dev/null
}

domain_allow_validate_file() {
    dv_file="${1:-}"
    [ -n "$dv_file" ] || return 1
    [ -e "$dv_file" ] || [ -L "$dv_file" ] || return 0
    [ -f "$dv_file" ] && [ -r "$dv_file" ] || return 1
    while IFS= read -r dv_line || [ -n "$dv_line" ]; do
        domain_name_valid "$dv_line" || return 1
    done < "$dv_file"
    return 0
}

domain_allow_filter() {
    df_file="${1:-}"
    if [ -n "$df_file" ] && [ -f "$df_file" ]; then
        awk -v allow="$df_file" '
            BEGIN {
                while ((getline line < allow) > 0)
                    if (line != "") drop[line] = 1
            }
            !($0 in drop) { print }
        '
    else
        cat
    fi
}

domain_allow_snapshot() {
    domain_allow_validate_file "$DOMAIN_ALLOW" || return 1
    das_dir="$(dirname "$DOMAIN_ALLOW_APPLIED")"
    mkdir -p "$das_dir" 2>/dev/null || return 1
    das_tmp="$DOMAIN_ALLOW_APPLIED.tmp.$$"
    if [ -f "$DOMAIN_ALLOW" ]; then
        LC_ALL=C sort -u "$DOMAIN_ALLOW" > "$das_tmp" || {
            rm -f "$das_tmp"
            return 1
        }
    else
        : > "$das_tmp" || return 1
    fi
    if ! chmod 600 "$das_tmp" || ! mv "$das_tmp" "$DOMAIN_ALLOW_APPLIED"; then
        rm -f "$das_tmp"
        return 1
    fi
    return 0
}

domain_allow_set() {
    if [ "$#" -ne 2 ]; then
        echo "usage: domain_allow_set <hostname> allow|inherit" >&2
        return 2
    fi
    ds_host="$1"
    ds_state="$2"
    case "$ds_state" in
        allow|inherit) ;;
        *) echo "value must be allow or inherit" >&2; return 2 ;;
    esac
    if ! domain_name_valid "$ds_host"; then
        echo "invalid hostname: $ds_host" >&2
        return 2
    fi
    if [ "$ds_state" = allow ] && ! domain_in_lists "$ds_host"; then
        echo "unknown hostname: $ds_host" >&2
        return 2
    fi
    if ! domain_allow_validate_file "$DOMAIN_ALLOW"; then
        echo "hostname exception settings are unavailable" >&2
        return 1
    fi
    das_dir="$(dirname "$DOMAIN_ALLOW")"
    mkdir -p "$das_dir" 2>/dev/null || {
        echo "could not write hostname exceptions" >&2
        return 1
    }
    das_tmp="$DOMAIN_ALLOW.tmp.$$"
    {
        if [ -f "$DOMAIN_ALLOW" ]; then
            if [ "$ds_state" = inherit ]; then
                awk -v host="$ds_host" '$0 != host' "$DOMAIN_ALLOW"
            else
                cat "$DOMAIN_ALLOW"
            fi
        fi
        if [ "$ds_state" = allow ]; then printf '%s\n' "$ds_host"; fi
    } | LC_ALL=C sort -u > "$das_tmp" 2>/dev/null || {
        rm -f "$das_tmp"
        echo "could not write hostname exceptions" >&2
        return 1
    }
    if ! chmod 600 "$das_tmp" || ! mv "$das_tmp" "$DOMAIN_ALLOW"; then
        rm -f "$das_tmp"
        echo "could not write hostname exceptions" >&2
        return 1
    fi
    return 0
}

domain_allow_list() {
    dl_category="${1:-}"
    if [ "$#" -ne 1 ] || [ -z "$dl_category" ]; then
        echo "unknown category: $dl_category" >&2
        return 2
    fi
    dl_file="$(cat_file_for_key "$dl_category")"
    if [ -z "$dl_file" ]; then
        echo "unknown category: $dl_category" >&2
        return 2
    fi
    if [ ! -f "$BLOCKDIR/$dl_file" ]; then
        echo "category list missing: $dl_file" >&2
        return 1
    fi
    if [ ! -r "$BLOCKDIR/$dl_file" ]; then
        echo "category list unreadable: $dl_file" >&2
        return 1
    fi
    if ! domain_allow_validate_file "$DOMAIN_ALLOW" ||
        ! domain_allow_validate_file "$DOMAIN_ALLOW_APPLIED"; then
        echo "hostname exception settings are unavailable" >&2
        return 1
    fi
    dl_sel="/tmp/lifesgoodwithoutspying.domain-list.$$"
    if ! grep -v '^[[:space:]]*#' "$BLOCKDIR/$dl_file" |
        grep -v '^[[:space:]]*$' | LC_ALL=C sort -u > "$dl_sel"; then
        rm -f "$dl_sel"
        echo "category list unreadable: $dl_file" >&2
        return 1
    fi
    if [ ! -s "$dl_sel" ]; then
        rm -f "$dl_sel"
        return 0
    fi
    dl_allow="$DOMAIN_ALLOW"
    [ -f "$dl_allow" ] || dl_allow=""
    dl_applied="$DOMAIN_ALLOW_APPLIED"
    [ -f "$dl_applied" ] || dl_applied=""
    {
        for dl_key in $(domain_keys); do
            dl_other="$(cat_file_for_key "$dl_key")"
            [ -n "$dl_other" ] && [ -f "$BLOCKDIR/$dl_other" ] || continue
            if [ "$dl_other" = "$dl_file" ]; then
                awk -v key="$dl_key" '{ print $0 "\t" key }' "$dl_sel"
            else
                awk -v key="$dl_key" '
                    NR == FNR { selected[$0] = 1; next }
                    /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
                    ($0 in selected) { print $0 "\t" key }
                ' "$dl_sel" "$BLOCKDIR/$dl_other"
            fi
        done
    } | awk -v sel="$dl_sel" -v allow="$dl_allow" -v applied="$dl_applied" '
        BEGIN {
            if (allow != "") while ((getline line < allow) > 0)
                if (line != "") saved[line] = 1
            if (applied != "") while ((getline line < applied) > 0)
                if (line != "") applied_set[line] = 1
            while ((getline host < sel) > 0)
                if (host != "") selected[host] = 1
            if (allow != "") close(allow)
            if (applied != "") close(applied)
            close(sel)
        }
        {
            i = index($0, "\t")
            if (i <= 0) next
            host = substr($0, 1, i - 1)
            key = substr($0, i + 1)
            if (members[host] == "") members[host] = key
            else if (index("," members[host] ",", "," key ",") == 0)
                members[host] = members[host] "," key
        }
        END {
            for (host in selected) {
                s = (host in saved) ? "allow" : "inherit"
                a = (host in applied_set) ? "allow" : "inherit"
                printf "%s\t%s\t%s\t%s\n", host, s, a, members[host]
            }
        }
    ' | LC_ALL=C sort
    dl_rc=$?
    rm -f "$dl_sel"
    return "$dl_rc"
}

domain_allow_state() {
    if ! domain_allow_validate_file "$DOMAIN_ALLOW" ||
        ! domain_allow_validate_file "$DOMAIN_ALLOW_APPLIED"; then
        echo unavailable
        return 0
    fi
    das_saved=""
    das_applied=""
    [ -f "$DOMAIN_ALLOW" ] &&
        das_saved="$(LC_ALL=C sort -u "$DOMAIN_ALLOW" 2>/dev/null)"
    [ -f "$DOMAIN_ALLOW_APPLIED" ] &&
        das_applied="$(LC_ALL=C sort -u "$DOMAIN_ALLOW_APPLIED" 2>/dev/null)"
    if [ "$das_saved" = "$das_applied" ]; then
        echo none
    else
        echo pending
    fi
}

# Header in the generated file; identifies our content, not mount ownership.
NOSPY_MARKER="# lifesgoodwithoutspying - blocked LG ad/ACR/telemetry endpoints"

# A pending SDP grace-period update is identified by a token so an older
# delayed worker cannot modify a newer hosts file after a re-apply or disable.
#
# pending_read loads the worker's pid and token into pending_pid and
# pending_token; it fails when there is no pending update.
pending_read() {
    [ -f "$HOSTS_PENDING" ] || return 1
    read -r pending_pid pending_token < "$HOSTS_PENDING"
}

pending_hosts_current() {
    pending_read || return 1
    [ -n "$pending_pid" ] && [ "$pending_token" = "$1" ] || return 1
    kill -0 "$pending_pid" 2>/dev/null
}

pending_hosts_clear() {
    pending_read || return 0
    [ "$pending_token" = "$1" ] && rm -f "$HOSTS_PENDING"
    return 0
}

pending_hosts_cancel() {
    rm -f "$HOSTS_PENDING"
}

hosts_pending() {
    pending_read || return 1
    [ -n "$pending_pid" ] && [ -n "$pending_token" ] || return 1
    kill -0 "$pending_pid" 2>/dev/null
}

# Print the lines another tool wrote into our sink $1 after we mounted it, so a
# rebuild can keep them (#78). A boot hook that runs after ours, such as LG App
# Update Blocker's, appends to /etc/hosts, which is then our sink; rebuilding
# from the file underneath would drop its lines until the next boot.
#
# The sink is the file underneath, then our blocks, each opening with
# NOSPY_MARKER. Everything before the first marker came from underneath and is
# copied again anyway. Inside one of our blocks a "0.0.0.0 <host>" or
# ":: <host>" line for a host in any list under directory $2 is ours; the first
# other line ends the block, and it and everything up to our next marker belong
# to someone else. A host that is in our lists but appended by another tool
# straight after our block, with nothing between, cannot be told from ours and
# is not kept.
hosts_foreign_lines() {
    grep -hv '^[[:space:]]*#' "$2"/*.txt 2>/dev/null | awk -v marker="$NOSPY_MARKER" -v sink="$1" '
        { sub(/[[:space:]]+$/, ""); if ($0 != "") ours[$0] = 1 }
        END {
            # 0: before our first marker, 1: in one of our blocks, 2: foreign.
            state = 0
            while ((getline line < sink) > 0) {
                if (index(line, marker) == 1) { state = 1; continue }
                if (state == 0) continue
                if (state == 1) {
                    if (line == "") continue
                    if (split(line, f, /[[:space:]]+/) == 2 && (f[1] == "0.0.0.0" || f[1] == "::") && (f[2] in ours)) continue
                    state = 2
                }
                print line
            }
        }'
}

# LG's jailer copies /etc/hosts into an app's jail when it sets the jail up
# ("copy /etc/hosts" in /etc/jail_native_*.conf), and the app, chrooted there,
# reads that copy until its jail is next set up. A jail set up at boot before
# our sink is mounted, or during the SDP grace period, keeps the older table for
# as long as the app runs (#68). jail_hosts_sync makes each existing copy what
# the jailer would copy now: the live /etc/hosts, ours or LG's. It prints how
# many copies it replaced.
#
# A jail's etc belongs to the app's uid, so nothing in it is followed or read:
# we cd into it and check that we landed where we meant to, make a temporary
# file there, and rename it over the copy, which replaces a symlink rather than
# writing through it. Anything but a regular file is left alone. Glasshouse
# keeps these copies the same way and with the same content, so the two agree.
JAIL_ROOT="/var/palm/jail"
JAIL_HOSTS_SRC="/etc/hosts"

jail_hosts_sync() {
    (
        j_n=0
        j_root="$(cd -P "$JAIL_ROOT" 2>/dev/null && pwd -P)" || { echo 0; exit 0; }
        [ -f "$JAIL_HOSTS_SRC" ] || { echo 0; exit 0; }
        for j_etc in "$j_root"/*/etc; do
            cd -P "$j_etc" 2>/dev/null || continue
            [ "$(pwd -P)" = "$j_etc" ] || continue
            [ -f hosts ] && [ ! -L hosts ] || continue
            j_tmp="$(mktemp .hosts.XXXXXX 2>/dev/null)" || continue
            if cat "$JAIL_HOSTS_SRC" > "$j_tmp" && chmod 644 "$j_tmp" && mv -f "$j_tmp" hosts; then
                j_n=$((j_n + 1))
            else
                rm -f "$j_tmp"
            fi
        done
        echo "$j_n"
    )
}

# AirPlay and the SDP block (#66). The first AirPlay session after each
# power-on has airplay ask com.webos.service.mfi to download the TV's MFi key
# through SDP (sdp_airplay), and touches /tmp/mfi_key_requested so it asks once
# a power cycle; at power-on mfi removes the file. With SDP blocked the download
# fails, airplay waits 10 s for it, longer than the sender waits, and pairing
# fails with "Unable to Connect". The key itself is already on the TV.
#
# While SDP is blocked we hold the flag as a directory with our own entry in it:
# airplay's and mfi's plain rm can't remove a directory, so the key check is
# skipped, as it would be after a successful first check. Releasing it removes
# only our entry, and the directory only if nothing else is in it.
MFI_FLAG="/tmp/mfi_key_requested"

mfi_flag_hold() {
    [ -L "$MFI_FLAG" ] && return 1
    # A plain file is airplay's own flag for this power cycle.
    [ -f "$MFI_FLAG" ] && rm -f "$MFI_FLAG"
    mkdir -p "$MFI_FLAG" 2>/dev/null && [ ! -L "$MFI_FLAG" ] || return 1
    touch "$MFI_FLAG/lifesgoodwithoutspying"
}

mfi_flag_release() {
    [ -d "$MFI_FLAG" ] && [ ! -L "$MFI_FLAG" ] || return 0
    [ -e "$MFI_FLAG/lifesgoodwithoutspying" ] || return 0
    rm -f "$MFI_FLAG/lifesgoodwithoutspying"
    rmdir "$MFI_FLAG" 2>/dev/null
    return 0
}

# Report a grace period only while our sink is visible.
hosts_state() {
    case "$(hosts_mount_layout)" in
        ours) if hosts_pending; then echo waiting; else echo ours; fi ;;
        base|covered) echo external ;;
        open) echo open ;;
        unknown) echo unknown ;;
    esac
}

# Seconds left in the SDP grace period. Measured from the worker's start in
# /proc, which keeps counting while the grace period sets the wall clock.
# Clock ticks are taken as 100 a second, as on every webOS kernel.
hosts_wait_seconds() {
    hosts_pending || { echo 0; return 0; }
    awk -v delay="$CLOCK_SYNC_DELAY" -v stat="/proc/$pending_pid/stat" '
        BEGIN {
            if ((getline up < "/proc/uptime") <= 0 || (getline st < stat) <= 0) { print 0; exit }
            # The fields after "pid (comm) " start at field 3, so starttime
            # (field 22) is the 20th.
            sub(/^.*\) /, "", st)
            split(st, f, " ")
            left = delay - (up - f[20] / 100)
            if (left < 0) left = 0
            if (left > delay) left = delay
            printf "%d\n", left + 0.999
        }'
}

# BusyBox's timeout takes the duration as a bare SECS argument in 1.35 (webOS 9)
# but only as "-t SECS" in 1.29 (webOS 5/6), and each rejects the other's form
# outright. The wrong form exits 127 without ever running the command, so ask
# this build which one it accepts instead of assuming. Probed once per run: a
# valid result inherited from the parent script is kept.
case "${TIMEOUT_STYLE:-}" in
    bare|flag|none) ;;
    *) TIMEOUT_STYLE="" ;;
esac

# Run a command under a shell watchdog: SIGTERM after SECS seconds, then
# SIGKILL GRACE seconds later (straight to SIGKILL when GRACE is 0). Returns
# the command's status. The watchdog's stdio is detached so a caller reading
# this through a command substitution is not held open until it fires, and
# cancelling it also stops its sleep, which would otherwise linger until it
# would have fired.
run_capped() {
    c_secs="$1"
    c_grace="$2"
    shift 2
    # A background command gets /dev/null as stdin; hand it the caller's.
    { "$@" <&3 3<&- & } 3<&0
    c_pid=$!
    (
        trap 'kill "$c_sleep" 2>/dev/null; exit 0' TERM
        c_sleep=
        sleep "$c_secs" &
        c_sleep=$!
        wait "$c_sleep"
        if [ "$c_grace" -gt 0 ]; then
            kill -TERM "$c_pid" 2>/dev/null || exit 0
            sleep "$c_grace" &
            c_sleep=$!
            wait "$c_sleep"
        fi
        kill -KILL "$c_pid" 2>/dev/null
    ) </dev/null >/dev/null 2>&1 &
    c_dog=$!
    wait "$c_pid"
    c_rc=$?
    kill "$c_dog" 2>/dev/null
    wait "$c_dog" 2>/dev/null
    return "$c_rc"
}

# Run one probe for at most 2 seconds. Under the Homebrew Channel's exec on
# webOS 4.4 (BusyBox 1.24), timeout never starts its command and only returns
# once its own limit kills it, so an unguarded probe costs 11 seconds.
probe_quick() {
    run_capped 2 0 "$@" </dev/null >/dev/null 2>&1
}

detect_timeout_style() {
    [ -n "$TIMEOUT_STYLE" ] && return 0
    if ! command -v timeout >/dev/null 2>&1; then
        TIMEOUT_STYLE=none
    elif probe_quick timeout 1 true; then
        TIMEOUT_STYLE=bare
    elif probe_quick timeout -t 1 true; then
        TIMEOUT_STYLE=flag
    else
        TIMEOUT_STYLE=none
    fi
    # Child scripts of the same run (apply, the DNS handoff) skip the probe.
    export TIMEOUT_STYLE
    return 0
}

# Run a command for at most SECS seconds. Builds without a usable timeout
# applet (seen on webOS 4.x) get a shell watchdog instead, as an unbounded
# luna-send there blocks the whole apply, and with it the app's UI.
bounded_for() {
    b_secs="$1"
    shift
    detect_timeout_style
    case "$TIMEOUT_STYLE" in
        # SIGKILL: util-linux script (webOS 4.x) blocks SIGTERM, and once its
        # child has exited it can wait forever, so a TERM never stops it.
        bare) timeout -s KILL "$b_secs" "$@"; return $? ;;
        flag) timeout -t "$b_secs" -s KILL "$@"; return $? ;;
    esac
    run_capped "$b_secs" 1 "$@"
}

# Run a command with a timeout to avoid a hang blocking boot or the UI.
bounded() {
    bounded_for 10 "$@"
}

# Start or stop one service unit. webOS 5 and newer run systemd; webOS 4.x and
# older run Upstart, whose jobs carry the same names without ".service". A unit
# missing on a given build fails harmlessly. Upstart's stop waits for the job,
# so it is bounded.
unit_ctl() {
    u_action="$1"
    u_unit="$2"
    if command -v systemctl >/dev/null 2>&1; then
        # --no-block: these units take the full 90s stop/start timeout
        # otherwise, which would stall the whole apply.
        systemctl --no-block "$u_action" "$u_unit" >/dev/null 2>&1
    elif command -v initctl >/dev/null 2>&1; then
        bounded initctl "$u_action" "${u_unit%.service}" >/dev/null 2>&1
    else
        return 1
    fi
}

has_unit_manager() {
    command -v systemctl >/dev/null 2>&1 || command -v initctl >/dev/null 2>&1
}

# Whether the kernel can do the NAT the DNS filter's divert needs: prints yes,
# no or unknown. Some builds ship the iptables binary without the ip_tables
# module (seen on an LG B5, webOS 25: "can't initialize iptables table `nat':
# Table does not exist"), so the handoff can only fail and roll back. Pointing
# ConnMan's nameserver at the helper instead was tried and dropped (013c575),
# so there is no fallback for these TVs. Only a missing binary or that error
# means no. Any other failure, such as the xtables lock being held or the probe
# timing out during boot, is unknown, which callers must not treat as no.
# iptables is run by its full path, like ls-control in services_rescan: the
# boot hook's PATH isn't exported, so timeout couldn't find it (rc=127) and
# every boot probe would be unknown.
dns_filter_nat_probe() {
    n_ipt="$(command -v iptables 2>/dev/null)" || { echo no; return 0; }
    n_err="$(bounded "$n_ipt" -t nat -n -L OUTPUT 2>&1 >/dev/null)" && { echo yes; return 0; }
    case "$n_err" in
        *"can't initialize iptables table"*|*"Table does not exist"*) echo no ;;
        *) echo unknown ;;
    esac
}

# The last definite probe result, written by apply, so status needn't run
# iptables on every poll.
DNS_NAT_CACHE="/var/lib/webosbrew/lifesgoodwithoutspying.nat"

# Probe, and cache a definite answer.
dns_filter_nat_check() {
    n_res="$(dns_filter_nat_probe)"
    case "$n_res" in
        yes|no) echo "$n_res" > "$DNS_NAT_CACHE" 2>/dev/null ;;
    esac
    echo "$n_res"
}

# The cached answer, probing only if there is none yet.
dns_filter_nat() {
    n_res="$(cat "$DNS_NAT_CACHE" 2>/dev/null)"
    case "$n_res" in
        yes|no) echo "$n_res" ;;
        *) dns_filter_nat_check ;;
    esac
}

# Process targets.
#
# LG starts most of these from the Luna hub (ls-hubd), so killing a process only
# gets it respawned. Instead we bind-mount an inert stub over the executable:
# the next exec exits immediately, with no polling loop needed. Matching is by
# exact /proc/<pid>/exe path, so jailed copies count too. Paths that do not
# exist on a given build are skipped at apply time.

# The executables each service toggle stops, by name. The names are also what
# status reports, one proc.<group>.<name> line each.
VOICE_NAMES="voiceinput_network voiceinput_preprocessor voiceinput_hidraw voiceinput_sound voiceconductor voiceclick nlpmanager performer"
ADS_NAMES="admanager livepick acr2 nudge rdxd uploadd sportsalarm adoverlay-service"
THINQ_NAMES="trigger_thinq trigger_alexa iot-proxy iot-client mqtt-client lg.thinqai.adapter amazon-alexa-adapter amazon-alexa-vsk iconnectivity"
SERVICE_GROUPS="voice ads thinq lan"

# Exceptions: an app the user installed can keep a process of a service group
# that is off, or answer for a service in place of our stand-in. It registers
# with a file in EXCEPT_DIR named after its app id, one exception a line:
#   keep <process>     <process> keeps running while its group is off
#   claim <service>    our stand-in for <service> steps aside for the app
# Only processes in KEEPABLE can be kept and services in ANSWERED_SERVICES
# claimed, and only while that app is installed. Each exception is a setting of
# its own, exception.<app id>:<keep|claim>:<name>, off until the user turns it
# on, and it counts once applied. A claim is checked while the stand-in runs, so
# going by the applied settings keeps it in step with the rest. The app removes
# its file when it no longer needs them, and runs apply after either change.
EXCEPT_DIR="/var/lib/webosbrew/lifesgoodwithoutspying.exceptions.d"
# Only homebrew apps can register; a file named after one of LG's apps counts
# for nothing.
EXCEPT_APP_DIR="/media/developer/apps/usr/palm/applications"
# voiceinput passes audio to local callers. Some TVs use a separate
# voiceinput_hidraw process to capture Magic Remote audio into a local socket.
# Each process needs its own exception.
KEEPABLE="voiceinput voiceinput_hidraw"

# "<app id> <keep|claim> <name>" for each exception an installed app registered.
# After exception_load, the list read then.
exception_entries() {
    if [ -n "${EXCEPT_LOADED:-}" ]; then
        [ -z "$EXCEPT_ENTRIES" ] || printf '%s\n' "$EXCEPT_ENTRIES"
        return 0
    fi
    exception_scan
}

# Read the registrations once, for a run that asks for them many times (status,
# apply). Registrations only count from an apply, so one run can't miss one.
# Call it from the main shell, after the run's applied settings are in place.
exception_load() {
    EXCEPT_ENTRIES="$(exception_scan)"
    EXCEPT_LOADED=1
    if applied_on voice.stop && [ -n "$(keepers voiceinput)" ]; then
        EXCEPT_MIC_KEPT=yes
    else
        EXCEPT_MIC_KEPT=no
    fi
}

exception_scan() {
    [ -d "$EXCEPT_DIR" ] || return 0
    for e_file in "$EXCEPT_DIR"/*; do
        [ -f "$e_file" ] || continue
        e_id="${e_file##*/}"
        case "$e_id" in
            ''|.*|*[!A-Za-z0-9._-]*) continue ;;
        esac
        [ -f "$EXCEPT_APP_DIR/$e_id/appinfo.json" ] || continue
        while read -r e_kind e_name e_rest || [ -n "$e_kind" ]; do
            [ -n "$e_name" ] && [ -z "$e_rest" ] || continue
            case "$e_kind" in
                keep) e_ok="$KEEPABLE" ;;
                claim) e_ok="$ANSWERED_SERVICES" ;;
                *) continue ;;
            esac
            case " $e_ok " in
                *" $e_name "*) echo "$e_id $e_kind $e_name" ;;
            esac
        done < "$e_file"
    done | awk '!seen[$0]++'
}

# The setting of exception $1 $2 $3 (app id, kind, name).
exception_key() {
    echo "exception.$1:$2:$3"
}

# The settings of every registered exception, one a line.
exception_keys() {
    exception_entries | while read -r ek_id ek_kind ek_name; do
        exception_key "$ek_id" "$ek_kind" "$ek_name"
    done
}

# Exit 0 if the last apply had exception $1 $2 $3 on.
exception_on() {
    applied_on "$(exception_key "$1" "$2" "$3")"
}

# Exit 0 if exception $1 $2 $3 is registered and on.
exception_allowed() {
    exception_entries | grep -qxF "$1 $2 $3" && exception_on "$1" "$2" "$3"
}

# The installed apps keeping process $1, one id a line.
keepers() {
    exception_entries | while read -r k_id k_kind k_name; do
        if [ "$k_kind $k_name" = "keep $1" ] && exception_on "$k_id" keep "$1"; then
            echo "$k_id"
        fi
    done
}

# The title of installed app $1, or its id.
app_title() {
    t_title="$(sed -n 's/^[[:space:]]*"title"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$EXCEPT_APP_DIR/$1/appinfo.json" 2>/dev/null | head -n 1)"
    echo "${t_title:-$1}"
}

# The titles of the apps keeping process $1, comma-separated.
keeper_titles() {
    keepers "$1" | while read -r kt_id; do app_title "$kt_id"; done | awk 'NR > 1 { printf ", " } { printf "%s", $0 } END { print "" }'
}

voice_hidraw_kept() {
    applied_on voice.stop && [ -n "$(keepers voiceinput_hidraw)" ]
}

# Exit 0 if voiceinput stays up for an app that registered for it, while the
# rest of the voice group is stopped. Only matters while Voice is on, as last
# applied.
voice_mic_kept() {
    case "${EXCEPT_MIC_KEPT:-}" in
        yes) return 0 ;;
        no) return 1 ;;
    esac
    applied_on voice.stop && [ -n "$(keepers voiceinput)" ]
}

# "<name> <path>" for every executable one group targets. Each name gets the
# canonical directories plus any per-app jail copy, because a process may run
# from the jail path rather than the host one. A jail gets a fresh /usr when the
# jailer sets it up, without any stub bound over the host path, so stubbing a
# jail path only holds for a jail that is already set up; services the hub
# starts through the jailer are handled by jailed_service_files. Unmatched jail
# globs stay literal and are skipped by stub_mount's -f test. Launchers and
# copies outside those directories follow.
group_targets() {
    case "$1" in
        voice)
            names="$VOICE_NAMES"
            voice_mic_kept || names="voiceinput $names"
            ;;
        ads) names="$ADS_NAMES" ;;
        thinq) names="$THINQ_NAMES" ;;
        # apply_lan stubs only the host binary, with its own script.
        lan) printf '%s\n' "upnpd /usr/sbin/upnpd"; return 0 ;;
        *) return 1 ;;
    esac
    for name in $names; do
        if [ "$name" = voiceinput_hidraw ] && voice_hidraw_kept; then
            continue
        fi
        for path in "/usr/sbin/$name" "/usr/bin/$name" \
                    /var/palm/jail/*/usr/sbin/"$name" /var/palm/jail/*/usr/bin/"$name"; do
            printf '%s %s\n' "$name" "$path"
        done
    done
    case "$1" in
        voice) printf '%s\n' "app.voice /usr/bin/com.webos.app.voice" ;;
        # app launchers that fork the daemons above
        ads) printf '%s\n' "app.livepick /usr/bin/com.webos.app.livepick" \
                           "app.livepick-full /usr/bin/com.webos.app.livepick-full" ;;
        # iot-client also runs from its service directory
        thinq) printf '%s\n' "iot-client /usr/palm/services/com.webos.service.iotclient/iot-client" ;;
    esac
}

# Ad / ACR / telemetry executables.
ads_execs() {
    group_targets ads | awk '{ print $2 }'
}

# Units the ad / telemetry daemons run under.
ads_units() {
    printf '%s\n' livepick.service nudge.service rdxd.service uploadd.service
}

# Voice / wake-word / NLP executables, plus the voice app launcher.
voice_execs() {
    group_targets voice | awk '{ print $2 }'
}

voice_units() {
    voice_mic_kept || echo voiceinput.service
    echo voiceconductor.service
}

# Apps to ask the application manager to close. They run inside WebAppMgr, so
# exact-path matching cannot see them.
voice_apps() {
    printf '%s\n' com.webos.app.voice
}

# ThinQ / Alexa / IoT executables (acted on only when domains.thinq is on).
thinq_execs() {
    group_targets thinq | awk '{ print $2 }'
}

thinq_units() {
    printf '%s\n' iot-client.service
}

# Inert stub bind-mounted over each blocked executable.
STUB_FILE="/var/lib/webosbrew/lifesgoodwithoutspying.stub"

# Records "<category> <path>" for every executable we currently have stubbed.
STUB_STATE="/var/lib/webosbrew/lifesgoodwithoutspying.stubbed"

# Write the stub body once.
stub_write() {
    mkdir -p /var/lib/webosbrew 2>/dev/null || true
    if [ -x "$STUB_FILE" ] && grep -qxF 'exit 0' "$STUB_FILE" 2>/dev/null; then
        return 0
    fi
    printf '#!/bin/sh\nexit 0\n' > "$STUB_FILE"
    chmod 755 "$STUB_FILE"
}

MOUNTINFO="/proc/self/mountinfo"

# Classify the visible hosts layer without relying on its contents. A foreign
# base is safe to leave in place; a covering mount can also hide HOSTS_GEN
# through propagation (#73), so equal file identity alone is not proof.
hosts_mount_layout() {
    hosts_layout="$(awk -v target="$HOSTS_TARGET" -v source="$HOSTS_GEN" -v suffix="/${HOSTS_GEN##*/}" '
        $5 == "/" || $5 == target || $5 == source {
            # The root mount may report parent mount ID 0 on older webOS (#95).
            if (NF < 10 || $(NF - 3) != "-" || $1 !~ /^[1-9][0-9]*$/ ||
                ($5 == "/" ? $2 !~ /^[0-9]+$/ : $2 !~ /^[1-9][0-9]*$/) ||
                $3 !~ /^[0-9]+:[0-9]+$/ || $4 !~ /^\// || seen[$1]++) {
                invalid = 1
                next
            }
            if ($5 == "/") have_root = 1
            if ($5 == source) source_covered = 1
            if ($5 == target) {
                parents[$1] = $2
                is_parent[$2] = 1
                if (length($4) >= length(suffix) &&
                    substr($4, length($4) - length(suffix) + 1) == suffix) {
                    candidates[$1] = 1
                    have_candidate = 1
                }
                targets++
            }
        }
        END {
            if (invalid || !have_root) { print "unknown"; exit }
            if (!targets) { print (source_covered ? "covered" : "open"); exit }
            # A stacked mount names the mount it covers as its parent. The
            # unique top must lead back through the entire stack.
            for (id in parents) if (!(id in is_parent)) { top = id; tops++ }
            for (id = top; id in parents && depth < targets; id = parents[id]) depth++
            if (tops != 1 || depth != targets || id in parents) print "unknown"
            else if (source_covered) print "covered"
            else if (top in candidates) print "candidate"
            else print (have_candidate ? "covered" : "base")
        }' "$MOUNTINFO" 2>/dev/null)" || hosts_layout=unknown
    case "$hosts_layout" in
        candidate)
            if [ "$HOSTS_TARGET" -ef "$HOSTS_GEN" ]; then echo ours; else echo unknown; fi
            ;;
        open|base)
            if [ "$HOSTS_TARGET" -ef "$HOSTS_GEN" ]; then echo unknown; else echo "$hosts_layout"; fi
            ;;
        covered) echo covered ;;
        *) echo unknown ;;
    esac
}

hosts_cleanup_blocked() {
    case "$1" in
        covered) echo "[-] /etc/hosts cleanup blocked: another mount covers the LGWS sink" ;;
        unknown) echo "[-] /etc/hosts sink ownership could not be verified" ;;
    esac
}

# Leave the foreign base in place, and confirm what is visible after detach.
hosts_unmount_owned() {
    hosts_detached=0
    while :; do
        hosts_cleanup_layout="$(hosts_mount_layout)"
        case "$hosts_cleanup_layout" in
            base|open) return 0 ;;
            covered|unknown) hosts_cleanup_blocked "$hosts_cleanup_layout"; return 1 ;;
        esac
        if [ "$hosts_detached" -ge 5 ]; then
            echo "[-] /etc/hosts cleanup stopped after five owned layers"
            return 1
        fi
        if ! umount "$HOSTS_TARGET" 2>/dev/null; then
            # The top may have changed since the ordinary unmount failed.
            hosts_cleanup_layout="$(hosts_mount_layout)"
            case "$hosts_cleanup_layout" in
                base|open) return 0 ;;
                covered|unknown) hosts_cleanup_blocked "$hosts_cleanup_layout"; return 1 ;;
            esac
            if ! umount -l "$HOSTS_TARGET" 2>/dev/null; then
                echo "[-] failed to unmount the LGWS /etc/hosts sink"
                return 1
            fi
        fi
        hosts_detached=$((hosts_detached + 1))
    done
}

# Exit 0 unless the topmost mount at path $1 is a bind of a file whose path ends
# in $2. The state file outlives a reboot, so a recorded path may by then hold
# nothing, or another tool's bind. When the mount table can't be read, this
# answers yes, so unmounting works as it did before the check.
mount_is_ours() {
    [ -r "$MOUNTINFO" ] || return 0
    awk -v p="$1" -v s="$2" '
        $5 == p { top = $4 }
        END {
            n = length(s)
            exit !(top != "" && length(top) >= n && substr(top, length(top) - n + 1) == s)
        }' "$MOUNTINFO"
}

# Exit 0 if the topmost mount at path $1 is a bind of a file whose path ends in
# $2. Unlike mount_is_ours, an unreadable mount table answers no, so the caller
# binds as it did before the check.
mount_is_shown() {
    [ -r "$MOUNTINFO" ] || return 1
    mount_is_ours "$1" "$2"
}

# Unmount our binds at path $1, made from a file whose path ends in $2, down to
# the first mount that isn't ours, so stacks left by earlier versions come off
# too. Bounded, in case an unmount keeps failing.
unbind_ours() {
    u_left=64
    while [ "$u_left" -gt 0 ] && mount_is_ours "$1" "$2"; do
        umount "$1" 2>/dev/null || umount -l "$1" 2>/dev/null || return 1
        u_left=$((u_left - 1))
        # without a mount table every check says yes: one unmount, as before
        [ -r "$MOUNTINFO" ] || return 0
    done
    return 0
}

# Bind the stub over one executable and remember it. Returns 2 for a path that
# already shows our stub, which is only recorded: a jail whose /usr is a
# shared peer of the host's /usr gets a copy of every bind made on the host
# path, so binding the jail path too would stack a second stub there, which
# propagates back. The stacks then double on every apply (seen on an LG B5,
# webOS 25: 512 deep and 36k mounts, until mount failed with ENOSPC).
stub_mount() {
    key="$1"
    path="$2"
    [ -f "$path" ] || return 1
    s_rc=0
    if mount_is_shown "$path" "/${STUB_FILE##*/}"; then
        s_rc=2
    else
        mount --bind "$STUB_FILE" "$path" 2>/dev/null || return 1
    fi
    echo "$key $path" >> "$STUB_STATE"
    return "$s_rc"
}

# Unmount everything stubbed for one category, and its service overrides.
stub_clear_key() {
    key="$1"
    service_clear_key "$key"
    [ -f "$STUB_STATE" ] || return 0
    awk -v k="$key" '$1 == k { print $2 }' "$STUB_STATE" |
        while IFS= read -r path; do
            [ -n "$path" ] || continue
            unbind_ours "$path" "/${STUB_FILE##*/}"
        done
    awk -v k="$key" '$1 != k' "$STUB_STATE" > "$STUB_STATE.tmp" 2>/dev/null ||
        : > "$STUB_STATE.tmp"
    mv "$STUB_STATE.tmp" "$STUB_STATE"
}

# Reconcile stubs for one category against the executable list in $2:
# unmount only paths no longer wanted, keep paths already showing our stub,
# and mount anything missing. Leaves STUB_MOUNTED and STUB_SHARED set.
stub_sync_key() {
    s_key="$1"
    s_execs="$2"
    STUB_MOUNTED=0
    STUB_SHARED=0
    s_kept="$STUB_STATE.kept.$$"
    s_drop="$STUB_STATE.drop.$$"
    : > "$s_kept"
    : > "$s_drop"
    if [ -f "$STUB_STATE" ] && [ -r "$MOUNTINFO" ]; then
        awk -v k="$s_key" -v s="/${STUB_FILE##*/}" \
            -v kept="$s_kept" -v drop="$s_drop" '
            FILENAME == ARGV[1] { want[$0] = 1; next }
            FILENAME == ARGV[2] { top[$5] = $4; next }
            $1 == k {
                p = $2
                if (p in want) {
                    t = top[p]
                    n = length(s)
                    if (t != "" && length(t) >= n && substr(t, length(t) - n + 1) == s) {
                        if (!seen[p]++) print p > kept
                        next
                    }
                }
                if (!dropped[p]++) print p > drop
            }
        ' "$s_execs" "$MOUNTINFO" "$STUB_STATE"
        while IFS= read -r s_path; do
            [ -n "$s_path" ] || continue
            unbind_ours "$s_path" "/${STUB_FILE##*/}"
        done < "$s_drop"
        awk -v k="$s_key" '$1 != k' "$STUB_STATE" > "$STUB_STATE.tmp" 2>/dev/null ||
            : > "$STUB_STATE.tmp"
        mv "$STUB_STATE.tmp" "$STUB_STATE"
    else
        stub_clear_key "$s_key"
    fi
    while IFS= read -r s_path; do
        [ -n "$s_path" ] || continue
        if [ -s "$s_kept" ] && grep -qxF "$s_path" "$s_kept" 2>/dev/null; then
            echo "$s_key $s_path" >> "$STUB_STATE"
            STUB_MOUNTED=$((STUB_MOUNTED + 1))
            continue
        fi
        stub_mount "$s_key" "$s_path"
        case $? in
            0) STUB_MOUNTED=$((STUB_MOUNTED + 1)) ;;
            2) STUB_SHARED=$((STUB_SHARED + 1)) ;;
        esac
    done < "$s_execs"
    rm -f "$s_kept" "$s_drop"
}

# Unmount every stub and service override we own.
stub_clear_all() {
    service_clear_all
    [ -f "$STUB_STATE" ] || return 0
    awk '{ print $2 }' "$STUB_STATE" |
        while IFS= read -r path; do
            [ -n "$path" ] || continue
            unbind_ours "$path" "/${STUB_FILE##*/}"
        done
    rm -f "$STUB_STATE"
}

# Services the hub starts through the jailer: their .service file runs
# "jailer ... <executable>", and the jail gets a fresh /usr when it is set up,
# so the stub bound over the host executable isn't inside it (seen on an LG B5,
# webOS 25: performer ran from its jail with voice.stop on). For those we bind
# a copy of the .service file whose Exec is the stub over the original, and
# have the hub rescan. Builds with no jailed targets, or without ls-control,
# are left as they were.
LUNA_SERVICE_DIR="/usr/share/luna-service2/services.d"
SERVICE_OVERRIDE_DIR="/var/lib/webosbrew/lifesgoodwithoutspying.services"
SERVICE_STATE="/var/lib/webosbrew/lifesgoodwithoutspying.overridden"

# Set when an override is added or removed, so the caller rescans once.
SERVICES_CHANGED=

# The .service files whose Exec runs, through the jailer, an executable listed
# in file $1. An existing override hides the original Exec, so this scan
# finds only the services that still need an override.
jailed_service_files() {
    [ -s "$1" ] || return 0
    o_execs="$1"
    set --
    for o_file in "$LUNA_SERVICE_DIR"/*.service; do
        [ -f "$o_file" ] && set -- "$@" "$o_file"
    done
    [ "$#" -gt 0 ] || return 0
    awk '
        FILENAME == ARGV[1] { want[$0] = 1; next }
        !(FILENAME in done) && /^Exec=/ {
            done[FILENAME] = 1
            line = substr($0, 6)
            if ((line ~ /^jailer / || line ~ /\/jailer /) && ($NF in want))
                print FILENAME
        }
    ' "$o_execs" "$@"
    return 0
}

# Write to stdout the .service file $1 with its Exec replaced by the stub.
service_override_body() {
    sed "s#^Exec=.*#Exec=$STUB_FILE#" "$1"
}

# The suffix mountinfo shows for our override of .service file $1.
service_override_suffix() {
    echo "/${SERVICE_OVERRIDE_DIR##*/}/${1##*/}"
}

# Bind an override over one jailed .service file and remember it.
service_override() {
    o_key="$1"
    o_path="$2"
    o_copy="$SERVICE_OVERRIDE_DIR/${o_path##*/}"
    # Save the original target before the bind hides it.
    o_exec="$(awk '/^Exec=/ { print $NF; exit }' "$o_path")"
    mkdir -p "$SERVICE_OVERRIDE_DIR" 2>/dev/null || return 1
    if ! mount_is_shown "$o_path" "$(service_override_suffix "$o_path")"; then
        service_override_body "$o_path" > "$o_copy" || return 1
        mount --bind "$o_copy" "$o_path" 2>/dev/null || return 1
    fi
    echo "$o_key $o_path $o_exec" >> "$SERVICE_STATE"
    SERVICES_CHANGED=1
    return 0
}

# With an executable list, keep our mounts for targets still in the category.
# Old two-column records have no target, so rebuild those once.
service_clear_key() {
    o_key="$1"
    o_execs="${2:-}"
    [ -f "$SERVICE_STATE" ] || return 0
    awk -v k="$o_key" '$1 != k' "$SERVICE_STATE" > "$SERVICE_STATE.tmp" || return 1
    while read -r o_category o_path o_exec; do
        [ "$o_category" = "$o_key" ] && [ -n "$o_path" ] || continue
        o_suffix="$(service_override_suffix "$o_path")"
        if [ -n "$o_execs" ] && [ -n "$o_exec" ] &&
            grep -Fqx "$o_exec" "$o_execs" && mount_is_shown "$o_path" "$o_suffix"; then
            echo "$o_key $o_path $o_exec" >> "$SERVICE_STATE.tmp"
            continue
        fi
        if mount_is_ours "$o_path" "$o_suffix"; then
            unbind_ours "$o_path" "$o_suffix"
            SERVICES_CHANGED=1
        fi
    done < "$SERVICE_STATE"
    mv "$SERVICE_STATE.tmp" "$SERVICE_STATE"
}

# Unmount every service override we own.
service_clear_all() {
    [ -f "$SERVICE_STATE" ] || return 0
    for o_all_key in $(awk '{ print $1 }' "$SERVICE_STATE" | sort -u); do
        service_clear_key "$o_all_key"
    done
    rm -f "$SERVICE_STATE"
    services_rescan
}

# Have the hub reread the service files, if anything changed since the last
# rescan. ls-control is run by its full path: the boot hook's PATH isn't
# exported, so a child that timeout starts can't find /usr/sbin/ls-control
# (rc=127 on every boot apply on a B5).
services_rescan() {
    [ -n "$SERVICES_CHANGED" ] || return 0
    SERVICES_CHANGED=
    o_lsc="$(command -v ls-control 2>/dev/null)"
    [ -n "$o_lsc" ] || return 0
    if bounded "$o_lsc" scan-services >/dev/null 2>&1; then
        echo "[+] hub rescanned the service files"
    else
        echo "[-] ls-control scan-services failed (rc=$?)"
    fi
}

# How many .service files we currently override.
service_count() {
    if [ -f "$SERVICE_STATE" ]; then
        grep -c . "$SERVICE_STATE" 2>/dev/null || echo 0
    else
        echo 0
    fi
}

# How many executables we currently have stubbed.
stub_count() {
    if [ -f "$STUB_STATE" ]; then
        grep -c . "$STUB_STATE" 2>/dev/null || echo 0
    else
        echo 0
    fi
}

# Answering stubs.
#
# The hub still lists a stubbed service, so a call to it gets no reply and some
# callers hang. For these services nospy-luna-stub.js takes the name and answers
# instead, with the real executable still stubbed. A worker restarts it if it
# exits, and retries while the hub still holds the name for the real service.
ANSWERED_SERVICES="com.webos.service.admanager com.webos.service.voiceconductor com.webos.service.voiceinput"
# Token of the current worker for a service, as "<prefix>.<service>"; removing it
# stops the worker. Companion .pid and .err files sit beside it.
ANSWER_PREFIX="/tmp/lifesgoodwithoutspying.answer"
# A service whose name another app answers for, as "<prefix>.<service>", holding
# "<pid> <start time> <app id>": the pid of the process answering and its start
# time, field 22 of /proc/<pid>/stat. Our stand-in steps aside while that
# process lives and the user allows the app's claim (see exception_entries), and
# comes back by itself after. The real executable stays stubbed either way, so a
# claim can only replace the stand-in, never bring LG's service back. To claim:
# write the file, then kill the pid in the "<ANSWER_PREFIX>.<service>.pid" file.
ANSWER_CLAIM_PREFIX="/tmp/lifesgoodwithoutspying.claim"
# A run this long counts as working, and clears the count of failed runs.
ANSWER_HEALTHY_SECONDS=60
ANSWER_MAX_FAILURES=20
ANSWER_RETRY_SECONDS=5

# Exit 0 if file $2 lists the executable of service $1.
answer_exec_listed() {
    grep -q "/${1##*.}\$" "$2" 2>/dev/null
}

# Print the services whose executables are in file $1. A category answers for
# whichever of its executables have a stand-in, so it needs no list of its own.
answered_in() {
    for a_service in $ANSWERED_SERVICES; do
        answer_exec_listed "$a_service" "$1" && echo "$a_service"
    done
    return 0
}

# The start time of process $1, in clock ticks since boot. Its name can hold
# spaces and parentheses, so fields are counted from the last ")".
proc_start_time() {
    sed 's/.*) //' "/proc/$1/stat" 2>/dev/null | cut -d' ' -f20
}

# Exit 0 if an app answers for service $1 in our stand-in's place, leaving its
# pid in c_pid and its id in c_app. The claimant must still be the process that
# wrote the claim, started at the time it gave and running from the app's own
# folder, so a pid reused after the app exits counts for nothing.
answer_claimed() {
    [ -f "$ANSWER_CLAIM_PREFIX.$1" ] && read -r c_pid c_start c_app c_rest < "$ANSWER_CLAIM_PREFIX.$1" || return 1
    case "$c_pid" in
        ''|*[!0-9]*) return 1 ;;
    esac
    case "$c_start" in
        ''|*[!0-9]*) return 1 ;;
    esac
    case "$c_app" in
        ''|.*|*[!A-Za-z0-9._-]*) return 1 ;;
    esac
    [ -z "$c_rest" ] && [ "$(proc_start_time "$c_pid")" = "$c_start" ] || return 1
    case " $(tr '\000' ' ' 2>/dev/null < "/proc/$c_pid/cmdline") " in
        *" $EXCEPT_APP_DIR/$c_app/"*) ;;
        *) return 1 ;;
    esac
    exception_allowed "$c_app" claim "$1"
}

# Exit 0 if the stub for service $1 is running, leaving its pid in a_pid. A pid
# file can outlive its process, and the pid can then name something else.
answer_running() {
    [ -f "$ANSWER_PREFIX.$1.pid" ] && read -r a_pid < "$ANSWER_PREFIX.$1.pid" || return 1
    case " $(tr '\000' ' ' 2>/dev/null < "/proc/$a_pid/cmdline") " in
        *"/nospy-luna-stub.js $1 "*) return 0 ;;
    esac
    return 1
}

# Include the script digest in the worker token. Old tokens and TVs without
# sha256sum fall back to restarting the stand-in on apply.
answer_digest() {
    sha256sum 2>/dev/null < "$DIR/nospy-luna-stub.js"
}

answer_current() {
    answer_running "$1" || return 1
    read -r a_saved < "$ANSWER_PREFIX.$1" || return 1
    a_digest="$(answer_digest)" || return 1
    [ -n "$a_digest" ] && [ "${a_saved#*:}" = "$a_digest" ]
}

# Start answering for one service, once its real executable is stubbed.
answer_start() {
    a_service="$1"
    a_name="${a_service##*.}"
    a_file="$ANSWER_PREFIX.$a_service"
    # Never take the name of a service whose real executable can still run.
    if ! answer_exec_listed "$a_service" "$STUB_STATE"; then
        echo "[~] $a_name is not stubbed on this TV; not answering for it"
        return 0
    fi
    if ! command -v node >/dev/null 2>&1; then
        echo "[-] answering for $a_name needs node, which this TV lacks"
        return 0
    fi
    a_token="$(date +%s)-$$:$(answer_digest || :)"
    echo "$a_token" > "$a_file"
    (
        trap - EXIT HUP INT TERM
        trap '' HUP
        a_failures=0
        while [ "$(cat "$a_file" 2>/dev/null)" = "$a_token" ]; do
            if [ "$a_failures" -ge "$ANSWER_MAX_FAILURES" ]; then
                echo "[-] gave up answering for $a_name: $(tail -n 1 "$a_file.err" 2>/dev/null)"
                exit 0
            fi
            if answer_claimed "$a_service"; then
                a_failures=0
                sleep "$ANSWER_RETRY_SECONDS"
                continue
            fi
            a_started="$(uptime_seconds)"
            NODE_PATH=/usr/lib/nodejs node "$DIR/nospy-luna-stub.js" "$a_service" \
                </dev/null >/dev/null 2>"$a_file.err" &
            a_pid=$!
            echo "$a_pid" > "$a_file.pid"
            # answer_stop removes the token and then reads the pid, so either
            # it sees this pid or this sees the token gone. Checking only before
            # the start could leave a stub holding the name of a restored service.
            if [ "$(cat "$a_file" 2>/dev/null)" != "$a_token" ]; then
                kill -KILL "$a_pid" 2>/dev/null
                exit 0
            fi
            # Likewise for a claim: the claimant writes it and then reads the pid.
            if answer_claimed "$a_service"; then
                kill -KILL "$a_pid" 2>/dev/null
                wait "$a_pid" 2>/dev/null
                continue
            fi
            wait "$a_pid"
            # A claim that ended this run is not a failure.
            if answer_claimed "$a_service" ||
                [ "$(($(uptime_seconds) - a_started))" -ge "$ANSWER_HEALTHY_SECONDS" ]; then
                a_failures=0
            else
                a_failures=$((a_failures + 1))
            fi
            sleep "$ANSWER_RETRY_SECONDS"
        done
    ) &
    echo "[+] answering for $a_name"
}

# Stop answering for one service, leaving its name free for the real one.
answer_stop() {
    a_file="$ANSWER_PREFIX.$1"
    rm -f "$a_file"
    answer_running "$1" && kill -KILL "$a_pid" 2>/dev/null
    rm -f "$a_file.pid" "$a_file.err"
    return 0
}

# Print "<pid> <exe-path>" for every process in one pass. readlink/grep per pid
# costs hundreds of forks, which is seconds slow on a TV this busy.
proc_exe_table() {
    ls -l /proc/[0-9]*/exe 2>/dev/null | awk '
        {
            target = ""
            pid_field = ""
            for (i = 1; i <= NF; i++) {
                if ($i == "->") target = $(i + 1)
                else if ($i ~ /^\/proc\/[0-9]+\/exe$/) pid_field = $i
            }
            if (target == "" || pid_field == "") next
            sub(/^\/proc\//, "", pid_field)
            sub(/\/exe$/, "", pid_field)
            print pid_field, target
        }'
}

# Pids whose exact exe path is listed in the given file.
pids_for_paths() {
    list="$1"
    [ -f "$list" ] || return 0
    proc_exe_table | awk -v list="$list" '
        BEGIN { while ((getline line < list) > 0) want[line] = 1; close(list) }
        $2 in want { print $1 }'
}

# Kill every process whose exact exe path is listed in the given file. This
# catches the copies already running when the stub was mounted; the stub stops
# anything Luna starts afterwards.
kill_by_paths() {
    list="$1"
    [ -f "$list" ] || return 0
    pids="$(pids_for_paths "$list" | tr '\n' ' ')"
    [ -n "$pids" ] || return 0
    kill -TERM $pids 2>/dev/null
    sleep 1
    # a copy that ignored SIGTERM, or one Luna respawned in the meantime
    pids="$(pids_for_paths "$list" | tr '\n' ' ')"
    [ -n "$pids" ] || return 0
    kill -KILL $pids 2>/dev/null
    echo "[+] stopped target pid(s): $pids"
}

# Print the state of every executable the service toggles target, one line
# per name, then one line per group:
#   proc.<group>.<name>=running|stopped|absent|unknown
#   <group>=running|stopped|unknown
# running  a live process runs from one of the name's paths
# stopped  one of its paths exists (our stub counts) and none is running
# absent   none of its paths exists on this TV
# unknown  the process table could not be read, so running and stopped can't
#          be told apart
# A group is running if any name in it is, else unknown if any name is. One
# /proc scan serves every group. $1 is a scratch file prefix.
proc_states() {
    tmp="$1"
    for group in $SERVICE_GROUPS; do
        group_targets "$group" | sed "s/^/$group /"
    done > "$tmp.targets"
    # One ls for every candidate path: a shell test per path costs about 0.1s
    # on a TV with many app jails. ls fails for the paths that don't exist,
    # which is expected; it still lists the ones that do.
    awk '{ print $3 }' "$tmp.targets" | xargs ls -d 2>/dev/null > "$tmp.exists" || :
    # The shell running this is always in the table, so an empty one means the
    # scan failed, not that nothing runs. A process that exits mid-scan only
    # drops its own line.
    scan=ok
    proc_exe_table > "$tmp.procs" || scan=failed
    [ -s "$tmp.procs" ] || scan=failed
    awk -v scan="$scan" -v procs="$tmp.procs" -v exists="$tmp.exists" '
        BEGIN {
            if (scan == "ok")
                while ((getline line < procs) > 0) { split(line, f, " "); run[f[2]] = 1 }
            while ((getline line < exists) > 0) present[line] = 1
        }
        {
            key = $1 "." $2
            if (!(key in state)) { order[++n] = key; group[key] = $1; state[key] = "absent" }
            if (scan == "ok" && ($3 in run)) state[key] = "running"
            else if (($3 in present) && state[key] == "absent") state[key] = (scan == "ok") ? "stopped" : "unknown"
        }
        END {
            for (i = 1; i <= n; i++) {
                key = order[i]
                print "proc." key "=" state[key]
                g = group[key]
                if (!(g in gstate)) { gorder[++m] = g; gstate[g] = "stopped" }
                if (state[key] == "running") gstate[g] = "running"
                else if (state[key] == "unknown" && gstate[g] != "running") gstate[g] = "unknown"
            }
            for (j = 1; j <= m; j++) print gorder[j] "=" gstate[gorder[j]]
        }' "$tmp.targets"
    echo "proc_scan=$scan"
    rm -f "$tmp.targets" "$tmp.exists" "$tmp.procs"
}

# Delete locally buffered ACR / speech-to-text files. Our own scratch files are
# excluded by name: they live in /tmp and match "voice", so without this a
# concurrent apply would delete the list a running status call is reading.
purge_residue() {
    total=0
    for base in /var/log /tmp /var/run; do
        [ -d "$base" ] || continue
        n="$(find "$base" -maxdepth 3 -type f ! -name 'lifesgoodwithoutspying*' \
            \( -iname '*acr*' -o -iname '*voice*' -o -iname '*alphonso*' -o -iname '*stt*' \) \
            2>/dev/null | wc -l)"
        [ "$n" -gt 0 ] || continue
        find "$base" -maxdepth 3 -type f ! -name 'lifesgoodwithoutspying*' \
            \( -iname '*acr*' -o -iname '*voice*' -o -iname '*alphonso*' -o -iname '*stt*' \) \
            -exec rm -f {} + 2>/dev/null
        total=$((total + n))
    done
    if [ "$total" -gt 0 ]; then
        echo "[+] purged $total ACR/voice residue file(s)"
    else
        echo "[~] no ACR/voice residue found"
    fi
}

# Set the clock to a Unix time in seconds. Ask the system service first, so
# webOS knows the time changed; fall back to setting the kernel clock directly.
# On webOS 9 with network time on, setSystemTime answers returnValue:true but
# leaves the clock alone, so the date fallback is what takes effect there.
# Succeeds only if the clock ends up within 10 seconds of the target.
set_clock() {
    target="$1"
    started="$(uptime_seconds)"
    if luna_call luna://com.webos.service.systemservice/time/setSystemTime \
        "{\"utc\":$target}" >/dev/null; then
        clock_close_to "$target" && { echo luna; return 0; }
    fi
    # setSystemTime can take seconds to answer (3 on webOS 4.4 during an
    # apply), so move the target on by that much before setting it directly.
    target=$((target + $(uptime_seconds) - started))
    date -u -s "@$target" >/dev/null 2>&1
    clock_close_to "$target" && { echo date; return 0; }
    return 1
}

clock_close_to() {
    now="$(date +%s)"
    diff=$((now - $1))
    [ "$diff" -ge -10 ] && [ "$diff" -le 10 ]
}

# Whole seconds since boot. Unlike date, setting the clock doesn't move it.
uptime_seconds() {
    read -r up _ < /proc/uptime
    echo "${up%.*}"
}

# Make one luna call and print its reply. luna-send answers directly on webOS
# 4.x, so try that first; some builds only print on a tty, so an empty reply
# is retried under script(1). util-linux script 2.28 (webOS 4.x) can hang
# after its child exits, which is why it is only the fallback.
luna_call() {
    command -v luna-send >/dev/null 2>&1 || return 1
    reply="$(bounded luna-send -n 1 -f "$1" "$2" </dev/null 2>/dev/null)"
    if [ -z "$reply" ] && command -v script >/dev/null 2>&1; then
        reply="$(bounded script -q -c "luna-send -n 1 -f $1 '$2'" \
            /dev/null </dev/null 2>/dev/null)"
    fi
    [ -n "$reply" ] || return 1
    printf '%s\n' "$reply"
}

# Print the process id of a running app, or nothing. Both service spellings
# exist across webOS versions, so try each.
app_pid() {
    for svc in com.webos.applicationManager com.webos.service.applicationmanager; do
        running="$(luna_call "luna://$svc/running" '{}')" || continue
        pid="$(printf '%s\n' "$running" | tr '{},' '\n' | awk -v id="$1" '
            index($0, "\"id\"") && index($0, id) { want = 1; next }
            want && index($0, "\"processid\"") { gsub(/[^0-9]/, ""); print; exit }')"
        if [ -n "$pid" ]; then
            echo "$pid"
            return 0
        fi
    done
}

# Ask the application manager to close an app by id. Both service spellings are
# tried; closing an app that is already down fails harmlessly.
app_close() {
    for id in "$@"; do
        [ -n "$id" ] || continue
        pid="$(app_pid "$id")"
        [ -n "$pid" ] || continue
        for svc in com.webos.applicationManager com.webos.service.applicationmanager; do
            luna_call "luna://$svc/close" "{\"processId\":\"$pid\"}" >/dev/null
        done
        echo "[+] asked the application manager to close $id (pid $pid)"
    done
}

# ---------------------------------------------------------------------------
# Restore helpers.
#
# Applying stubs executables and stops services. These put everything back when
# a toggle is switched off or protection is disabled. Without them a service
# stays down until the next reboot, which is surprising from the UI.
# ---------------------------------------------------------------------------

# Start every unit we may have stopped. Safe when already running.
units_restore() {
    has_unit_manager || return 0
    { ads_units; voice_units; thinq_units; } | sort -u |
        while IFS= read -r unit; do
            [ -n "$unit" ] || continue
            unit_ctl start "$unit"
        done
    return 0
}

# Restart the SSDP discovery daemon that apply_lan stops.
ssdp_restore() {
    has_unit_manager || return 0
    if unit_ctl start ssdp-discovery-lgtv; then
        echo "[+] restarted ssdp-discovery-lgtv"
    fi
}

# True if the real upnpd daemon is running (as opposed to our stub shell).
# Candidates are matched by comm, which is the basename of the executed file:
# for the stub that is the script name "upnpd", the same as the real binary.
# The exe link is what tells the two apart.
upnp_running() {
    for pid in $(pgrep -x upnpd 2>/dev/null); do
        case "$(readlink "/proc/$pid/exe" 2>/dev/null)" in
            */upnpd) return 0 ;;
        esac
    done
    return 1
}

# Kill a pid and its direct children. The upnpd stub is a shell script whose
# child is a very long sleep; killing only the shell would orphan the sleep.
kill_with_children() {
    for child in $(pgrep -P "$1" 2>/dev/null); do
        kill -9 "$child" 2>/dev/null
    done
    kill -9 "$1" 2>/dev/null
}

# Undo the upnpd stub: unmount it, then kill the stub shells the unmount leaves
# behind. A stub shell still holds the "upnpd" name, so the service supervising
# it would not spawn the real binary until it is gone. The exe check keeps a
# healthy real upnpd alive.
#
# Returns 0 if it unstubbed something, 1 if there was nothing to do.
upnp_unstub() {
    changed=0
    if head -n 2 /usr/sbin/upnpd 2>/dev/null | grep -q 'nospy-upnpd-stub'; then
        if umount /usr/sbin/upnpd 2>/dev/null || umount -l /usr/sbin/upnpd 2>/dev/null; then
            echo "[+] restored /usr/sbin/upnpd"
            changed=1
        else
            # Still mounted: killing the stub would only make the supervisor
            # respawn it, so leave it for a later run.
            echo "[-] failed to unmount /usr/sbin/upnpd"
            return 1
        fi
    fi
    for pid in $(pgrep -x upnpd 2>/dev/null); do
        case "$(readlink "/proc/$pid/exe" 2>/dev/null)" in
            */upnpd) ;; # real daemon, leave it alone
            *) kill_with_children "$pid"
               echo "[+] killed lingering upnpd stub ($pid)"
               changed=1 ;;
        esac
    done
    if [ "$changed" -eq 1 ]; then
        sleep 1
        return 0
    fi
    return 1
}

# upnpd has no systemd unit of its own: it is spawned by
# com.webos.service.upnp, which luna starts on demand. Pinging that service is
# what LG's own bootmode-firstuse.service does to bring UPnP up.
upnp_restore() {
    command -v luna-send >/dev/null 2>&1 || return 0
    # Already up: skip the luna round-trip, which can block for its timeout.
    upnp_running && return 0
    luna_call luna://com.webos.service.upnp/com/palm/luna/private/ping '{}' >/dev/null
    echo "[+] asked com.webos.service.upnp to start upnpd"
}

# Luna starts the HID helper on demand. Query the device list after its stub
# is removed, so the remote can capture audio again without a reboot.
voice_hidraw_restore() {
    voice_hidraw_kept || return 0
    h_service=com.webos.service.voiceinput.hidraw
    [ -f "$LUNA_SERVICE_DIR/$h_service.service" ] || return 0
    proc_exe_table | grep -q '/voiceinput_hidraw$' && return 0
    if luna_call "luna://$h_service/getDevices" '{}' >/dev/null; then
        echo "[+] asked $h_service to start"
    else
        echo "[-] could not reach $h_service"
    fi
}

# Put back everything the toggles may have stopped: unstub the executables
# first, then let the units come back up.
services_restore() {
    for a_service in $ANSWERED_SERVICES; do
        answer_stop "$a_service"
    done
    stub_clear_all
    upnp_unstub
    units_restore
    ssdp_restore
    upnp_restore
}
