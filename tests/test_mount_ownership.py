"""Check that stub binds don't stack and that only our own mounts come off."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


LIB = Path(__file__).resolve().parents[1] / "app/init/nospy-lib.sh"
APPLY = LIB.with_name("nospy-apply.sh")
REMOVE = LIB.with_name("nospy-remove.sh")

# Mount IDs, parent, dev, root, mount point, ... as /proc/self/mountinfo has it.
MOUNTINFO = """\
22 1 253:1 / / ro,relatime shared:1 - squashfs /dev/root ro
90 59 179:59 /var/lib/webosbrew/lifesgoodwithoutspying.stub /usr/sbin/performer rw shared:39 - ext4 /dev/mmcblk0p59 rw
91 59 179:59 /var/lib/webosbrew/other.stub /usr/sbin/acr2 rw shared:39 - ext4 /dev/mmcblk0p59 rw
92 59 179:59 /var/lib/webosbrew/lifesgoodwithoutspying.stub /usr/sbin/nudge rw shared:39 - ext4 /dev/mmcblk0p59 rw
93 92 179:59 /var/lib/webosbrew/other.stub /usr/sbin/nudge rw shared:39 - ext4 /dev/mmcblk0p59 rw
"""


def sh(script, **env):
    full = dict(os.environ, LIB=str(LIB), **env)
    return subprocess.run(
        [os.environ.get("TEST_SHELL", "sh"), "-c", '. "$LIB"\n' + script],
        env=full, capture_output=True, text=True, timeout=5,
    )


class MountIsOursTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.info = Path(self.tmp.name) / "mountinfo"
        self.info.write_text(MOUNTINFO, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def ours(self, path, info=None):
        out = sh('MOUNTINFO="$M"; mount_is_ours "$P" /lifesgoodwithoutspying.stub',
                 M=info or str(self.info), P=path)
        return out.returncode == 0

    def test_our_bind(self):
        self.assertTrue(self.ours("/usr/sbin/performer"))

    def test_someone_elses_bind(self):
        self.assertFalse(self.ours("/usr/sbin/acr2"))

    def test_someone_else_on_top_of_ours(self):
        self.assertFalse(self.ours("/usr/sbin/nudge"))

    def test_nothing_mounted(self):
        # e.g. after a reboot, with the state file still listing the path
        self.assertFalse(self.ours("/usr/sbin/rdxd"))

    def test_unreadable_table_keeps_old_behaviour(self):
        self.assertTrue(self.ours("/usr/sbin/rdxd", info=self.tmp.name + "/missing"))

    def test_unreadable_table_is_not_shown(self):
        # stub_mount binds when it can't tell, as it did before the check
        out = sh('MOUNTINFO="$M"; mount_is_shown /usr/sbin/performer /lifesgoodwithoutspying.stub',
                 M=self.tmp.name + "/missing")
        self.assertNotEqual(out.returncode, 0)


# A fake umount that drops the last line for its mount point, as the kernel
# drops the topmost mount there.
UNSTACK = """
umount() {
    awk -v p="$1" '{ l[NR] = $0; if ($5 == p) last = NR }
        END { for (i = 1; i <= NR; i++) if (i != last) print l[i] }' "$MOUNTINFO" > "$MOUNTINFO.new"
    mv "$MOUNTINFO.new" "$MOUNTINFO"
}
unbind_ours "$P" /lifesgoodwithoutspying.stub
awk -v p="$P" '$5 == p { print $4 }' "$MOUNTINFO"
"""

STUB = "/var/lib/webosbrew/lifesgoodwithoutspying.stub"
OTHER = "/var/lib/webosbrew/other.stub"


class UnbindOursTest(unittest.TestCase):
    def unstack(self, roots):
        with tempfile.TemporaryDirectory() as tmp:
            info = Path(tmp) / "mountinfo"
            info.write_text("".join(
                f"{100 + i} 59 179:59 {root} /usr/sbin/x rw shared:39 - ext4 /dev/mmcblk0p59 rw\n"
                for i, root in enumerate(roots)), encoding="utf-8")
            out = sh('MOUNTINFO="$M"' + UNSTACK, M=str(info), P="/usr/sbin/x")
            self.assertEqual(out.returncode, 0, out.stderr)
            return out.stdout.split()

    def test_removes_a_stack_of_ours(self):
        self.assertEqual(self.unstack([STUB, STUB, STUB]), [])

    def test_stops_at_a_mount_that_is_not_ours(self):
        self.assertEqual(self.unstack([OTHER, STUB, STUB]), [OTHER])

    def test_leaves_someone_elses_bind_on_top(self):
        self.assertEqual(self.unstack([STUB, OTHER]), [STUB, OTHER])


# A fake mount that adds a line for its target, as the kernel adds a mount on
# top of whatever is there.
BIND = """
mount() {
    echo "200 59 179:59 /var/lib/webosbrew/${2##*/} $3 rw shared:39 - ext4 /dev/mmcblk0p59 rw" >> "$MOUNTINFO"
}
STUB_FILE=/var/lib/webosbrew/lifesgoodwithoutspying.stub
STUB_STATE="$T/stubbed"
stub_mount ads.stop "$P"
echo "rc=$?"
awk -v p="$P" '$5 == p' "$MOUNTINFO" | wc -l
cat "$STUB_STATE"
"""


class StubMountTest(unittest.TestCase):
    def bind(self, info_text, info_name="mountinfo"):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "performer"
            target.write_text("", encoding="utf-8")
            info = Path(tmp) / "mountinfo"
            info.write_text(info_text.replace("@P@", str(target)), encoding="utf-8")
            out = sh('MOUNTINFO="$T/' + info_name + '"' + BIND,
                     T=tmp, P=str(target))
            self.assertEqual(out.returncode, 0, out.stderr)
            rc, count, state = out.stdout.splitlines()
            return rc, int(count.strip()), state.replace(str(target), "@P@")

    def test_binds_a_fresh_path(self):
        self.assertEqual(self.bind(""), ("rc=0", 1, "ads.stop @P@"))

    def test_only_records_a_path_that_shows_our_stub(self):
        # e.g. a jail path that got the host bind through a shared /usr
        shown = ("90 59 179:59 /var/lib/webosbrew/lifesgoodwithoutspying.stub @P@ "
                 "rw shared:39 - ext4 /dev/mmcblk0p59 rw\n")
        self.assertEqual(self.bind(shown), ("rc=2", 1, "ads.stop @P@"))

    def test_binds_over_someone_elses_mount(self):
        other = ("90 59 179:59 /var/lib/webosbrew/other.stub @P@ "
                 "rw shared:39 - ext4 /dev/mmcblk0p59 rw\n")
        self.assertEqual(self.bind(other), ("rc=0", 2, "ads.stop @P@"))


# Scratch mountpoints use real file identity. Only mount/umount change the
# simulated table and which file is visible at the target.
MARKER = "# lifesgoodwithoutspying - blocked LG ad/ACR/telemetry endpoints"
GENERATION = MARKER + " generation 123-456\n"
OWNED_ROOT = "/lifesgoodwithoutspying.hosts"
BASE_ROOT = "/update-blocker.hosts"
FOREIGN_ROOT = "/other.hosts"

HOSTS_HARNESS = """
MOUNTINFO="$T/mountinfo"
HOSTS_TARGET="$T/hosts"
HOSTS_GEN="$T/lifesgoodwithoutspying.hosts"
HOSTS_PENDING="$T/pending"
BLOCKDIR="$T/blocklist.d"
CONF="$T/conf"
DOMAINS_TMP="$T/domains"
KEYS_TMP="$T/keys"
FOREIGN_TMP="$T/foreign"
DNS_BLOCKLIST="$T/dns"
DNS_FILTER_INIT="$T/dns-filter"
DNS_FILTER_STATE="$T/dns-state"
DNS_FILTER_PID="$T/dns-pid"
DOMAIN_ALLOW="$T/allow"
DOMAIN_ALLOW_APPLIED="$T/allow-applied"

umount() {
    printf 'umount%s\\n' "${2:+ $1}" >> "$T/calls"
    if [ "$DETACH" = lazy ] && [ "$1" != -l ]; then return 1; fi
    if [ "$DETACH" = fail ]; then return 1; fi
    # Fixture IDs increase from bottom to top even when the input is reversed.
    top=$(awk -v path="$HOSTS_TARGET" '$5 == path && $1 > top { top = $1 } END { print top }' "$MOUNTINFO")
    [ -n "$top" ] || return 1
    awk -v top="$top" '$1 != top' "$MOUNTINFO" > "$MOUNTINFO.next" &&
        mv "$MOUNTINFO.next" "$MOUNTINFO" || return 1
    if [ "$top" = "$LAST_OWNED" ]; then
        rm "$HOSTS_TARGET" && ln "$T/base" "$HOSTS_TARGET" || return 1
    fi
    [ "$DETACH" != changed ]
}
mount() {
    echo mount >> "$T/calls"
    [ "$1" = --bind ] && [ "$2" = "$HOSTS_GEN" ] && [ "$3" = "$HOSTS_TARGET" ] || return 1
    parent=$(awk -v path="$HOSTS_TARGET" '$5 == path && $1 > top { top = $1 } END { print top }' "$MOUNTINFO")
    rm "$HOSTS_TARGET" && ln "$HOSTS_GEN" "$HOSTS_TARGET" || return 1
    printf '99 %s 179:59 /%s %s rw - ext4 /dev/mmcblk0p59 rw\\n' "${parent:-22}" "${HOSTS_GEN##*/}" "$HOSTS_TARGET" >> "$MOUNTINFO"
}
refresh_jail_hosts() { echo jail >> "$T/calls"; }
"""


class HostsMountTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = ("apply_hosts", "collect_domains", "mount_generated_hosts", "write_dns_artifact",
                 "write_empty_generated_hosts", "append_sdp_domains", "append_sdp_dns_artifact",
                 "sdp_domain_count", "hosts_generation_active", "schedule_sdp_block")
        source = APPLY.read_text(encoding="utf-8")
        cls.apply_functions = "\n".join(
            re.search(rf"^{name}\(\) \{{\n.*?^\}}", source, re.M | re.S).group()
            for name in names
        )

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.root / "hosts"
        self.gen = self.root / "lifesgoodwithoutspying.hosts"
        self.info = self.root / "mountinfo"
        self.dns = self.root / "dns"
        self.pending = self.root / "pending"
        self.base = self.root / "base"
        self.base.write_text("127.0.0.1 localhost\n" + GENERATION + "0.0.0.0 base.example\n")
        self.target.hardlink_to(self.base)
        self.gen.write_text(self.base.read_text() + GENERATION + "0.0.0.0 ads.example\n")
        self.dns.write_text("# lifesgoodwithoutspying dns-filter generation 123-456 rules 1\nads.example\n")
        self.pending.write_text(f"{os.getpid()} 123-456\n")
        lists = self.root / "blocklist.d"
        lists.mkdir()
        (lists / "10-smartad.txt").write_text("ads.example\n")
        (lists / "45-sdp.txt").write_text("clock.nextlgsdp.com\n")
        (self.root / "conf").write_text("domains.sdp=off\n")

    def row(self, mid, parent, root, target=None):
        target = self.target if target is None else target
        return f"{mid} {parent} 179:59 {root} {target} rw - ext4 /dev/mmcblk0p59 rw\n"

    def table(self, *rows):
        self.info.write_text(MOUNTINFO + "".join(rows))

    def same_file(self):
        self.target.unlink()
        self.target.hardlink_to(self.gen)

    def set_allow(self, saved=None, applied=None):
        for path, text in ((self.root / "allow", saved), (self.root / "allow-applied", applied)):
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(text, encoding="utf-8")

    def shell(self, script, *, last_owned=0, detach=""):
        return sh(HOSTS_HARNESS + self.apply_functions + "\n" + script,
                  T=str(self.root), LAST_OWNED=str(last_owned), DETACH=detach)

    def calls(self):
        path = self.root / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def assert_blocked(self, status, reason):
        contents = [path.read_bytes() for path in (self.gen, self.dns, self.pending)]
        out = self.shell('hosts_state; if hosts_generation_active 123-456; then exit 3; fi; '
                         'if apply_hosts; then exit 4; fi; hosts_unmount_owned')
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(out.stdout.splitlines(), [status, reason, reason])
        self.assertEqual(self.calls(), [])
        self.assertEqual([path.read_bytes() for path in (self.gen, self.dns, self.pending)], contents)

    def test_plain_file_and_base_with_retained_marker(self):
        for rows, state in (([self.row(40, 22, OWNED_ROOT, str(self.target) + ".backup")], "open"),
                            ([self.row(40, 22, BASE_ROOT)], "external")):
            with self.subTest(state=state):
                self.table(*rows)
                (self.root / "calls").unlink(missing_ok=True)
                out = self.shell("hosts_state; apply_hosts && hosts_state && hosts_unmount_owned && hosts_state",
                                 last_owned=99)
                self.assertEqual(out.returncode, 0, out)
                states = [line for line in out.stdout.splitlines() if line in ("open", "external", "ours")]
                self.assertEqual(states, [state, "ours", state])
                self.assertEqual(self.calls(), ["mount", "umount"])
                self.assertIn(self.base.read_text(), self.gen.read_text())
                self.assertIn(":: ads.example", self.gen.read_text())

    def test_allow_exception_filters_hosts_and_dns_and_preserves_base(self):
        (self.root / "blocklist.d" / "10-smartad.txt").write_text(
            "ads.example\nneighbor.example\n", encoding="utf-8")
        self.set_allow(applied="ads.example\n")
        self.table(self.row(40, 22, BASE_ROOT))
        out = self.shell("apply_hosts", last_owned=0)
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(self.calls(), ["mount"])
        gen = self.gen.read_text(encoding="utf-8")
        self.assertIn(":: neighbor.example\n", gen)
        self.assertNotIn("ads.example", gen)
        self.assertIn(self.base.read_text(encoding="utf-8").rstrip(), gen)
        dns = self.dns.read_text(encoding="utf-8").splitlines()
        self.assertEqual(dns[0].split(" rules ")[-1], "1")
        self.assertEqual(dns[1:], ["neighbor.example"])

    def test_allow_duplicate_hostname_removed_from_both_categories(self):
        lists = self.root / "blocklist.d"
        (lists / "10-smartad.txt").write_text("ads.example\nshared.example\n", encoding="utf-8")
        (lists / "50-thinq.txt").write_text("thinq.example\nshared.example\n", encoding="utf-8")
        (self.root / "conf").write_text("domains.sdp=off\ndomains.thinq=on\n", encoding="utf-8")
        self.set_allow(applied="shared.example\n")
        self.table()
        out = self.shell("apply_hosts", last_owned=0)
        self.assertEqual(out.returncode, 0, out)
        gen = self.gen.read_text(encoding="utf-8")
        self.assertIn(":: ads.example\n", gen)
        self.assertIn(":: thinq.example\n", gen)
        self.assertNotIn("shared.example", gen)
        dns = self.dns.read_text(encoding="utf-8").splitlines()
        self.assertEqual(dns[0].split(" rules ")[-1], "2")
        self.assertEqual(dns[1:], ["ads.example", "thinq.example"])

    def test_all_hostnames_allowed_writes_intentional_empty_artifacts(self):
        (self.root / "blocklist.d" / "10-smartad.txt").write_text("ads.example\n", encoding="utf-8")
        (self.root / "blocklist.d" / "45-sdp.txt").write_text(
            "clock.nextlgsdp.com\nsdp-b.example\n", encoding="utf-8")
        (self.root / "conf").write_text("domains.sdp=on\n", encoding="utf-8")
        self.set_allow(applied="ads.example\nclock.nextlgsdp.com\nsdp-b.example\n")
        self.table()
        out = self.shell("apply_hosts", last_owned=0)
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.pending.exists())
        gen = self.gen.read_text(encoding="utf-8")
        self.assertIn("generation empty-", gen)
        self.assertNotIn("ads.example", gen)
        self.assertNotIn("sdp-b.example", gen)
        dns = self.dns.read_text(encoding="utf-8").splitlines()
        self.assertEqual(dns[0].split(" rules ")[-1], "0")
        self.assertEqual(dns[1:], [])

    def test_delayed_sdp_uses_its_captured_allow_snapshot(self):
        (self.root / "blocklist.d" / "45-sdp.txt").write_text(
            "clock.nextlgsdp.com\nsdp-b.example\n", encoding="utf-8")
        os.mkfifo(self.root / "grace")
        self.same_file()
        self.table(self.row(41, 22, OWNED_ROOT))
        self.gen.write_text(GENERATION + "0.0.0.0 ads.example\n")
        (self.root / "conf").write_text("domains.sdp=on\n", encoding="utf-8")
        self.set_allow(applied="sdp-b.example\n")
        script = """
sleep() { read -r released < "$T/grace"; }
CLOCK_SYNC_DELAY=1
schedule_sdp_block 123-456 "$T/allow-applied"
printf 'clock.nextlgsdp.com\\n' > "$T/allow-applied"
echo go > "$T/grace"
wait "$pending_pid"
"""
        out = self.shell(script)
        self.assertEqual(out.returncode, 0, out)
        self.assertFalse(self.pending.exists())
        gen = self.target.read_text(encoding="utf-8")
        self.assertIn(":: clock.nextlgsdp.com\n", gen)
        self.assertNotIn("sdp-b.example", gen)
        dns = self.dns.read_text(encoding="utf-8").splitlines()
        self.assertEqual(dns[0].split(" rules ")[-1], "2")
        self.assertEqual(dns[1:], ["ads.example", "clock.nextlgsdp.com"])
        self.assertFalse(Path("/tmp/lifesgoodwithoutspying.allow.123-456").exists())

    def test_reapply_preserves_base_and_appended_lines_once(self):
        base = self.row(40, 22, BASE_ROOT)
        self.table(self.row(99, 40, OWNED_ROOT), base)
        self.same_file()
        with self.gen.open("a") as generated:
            generated.write("0.0.0.0 appended.example\n")
        out = self.shell("hosts_state; apply_hosts && apply_hosts && hosts_state; hosts_unmount_owned && hosts_state",
                         last_owned=99)
        self.assertEqual(out.returncode, 0, out)
        states = [line for line in out.stdout.splitlines() if line in ("waiting", "ours", "external")]
        self.assertEqual(states, ["waiting", "ours", "external"])
        self.assertEqual(self.calls(), ["umount", "mount", "umount", "mount", "umount"])
        self.assertEqual(self.info.read_text(), MOUNTINFO + base)
        self.assertEqual(self.target.stat().st_ino, self.base.stat().st_ino)
        self.assertEqual(self.gen.read_text().count("0.0.0.0 base.example\n"), 1)
        self.assertEqual(self.gen.read_text().count("0.0.0.0 appended.example\n"), 1)

    def test_propagation_covers_both_paths_even_when_identical(self):
        self.table(self.row(41, 22, OWNED_ROOT), self.row(42, 41, FOREIGN_ROOT),
                   self.row(43, 22, FOREIGN_ROOT, self.gen))
        for same_file in (False, True):
            with self.subTest(same_file=same_file):
                if same_file:
                    self.same_file()
                self.assert_blocked("external", "[-] /etc/hosts cleanup blocked: another mount covers the LGWS sink")

    def test_reversed_foreign_cover_without_propagation(self):
        self.table(self.row(42, 41, FOREIGN_ROOT), self.row(41, 22, OWNED_ROOT))
        self.assert_blocked("external", "[-] /etc/hosts cleanup blocked: another mount covers the LGWS sink")

    def test_can_only_peel_owned_layers_above_foreign_cover(self):
        rows_below = self.row(42, 41, FOREIGN_ROOT) + self.row(41, 22, OWNED_ROOT)
        self.same_file()
        for detach in ("", "changed"):
            with self.subTest(ordinary_umount_reports_failure=bool(detach)):
                self.table(self.row(43, 42, OWNED_ROOT), rows_below)
                (self.root / "calls").unlink(missing_ok=True)
                self.same_file()
                out = self.shell("hosts_unmount_owned", last_owned=43, detach=detach)
                self.assertEqual(out.returncode, 1, out)
                self.assertEqual(self.calls(), ["umount"])
                self.assertEqual(self.info.read_text(), MOUNTINFO + rows_below)

    def test_root_mount_with_parent_zero_is_valid(self):
        # webOS 4.4 reports parent mount ID 0 for the root mount (#95).
        self.info.write_text(MOUNTINFO.replace("22 1 253:1", "22 0 253:1"))
        out = self.shell("hosts_state; apply_hosts && hosts_state && hosts_unmount_owned && hosts_state",
                         last_owned=99)
        self.assertEqual(out.returncode, 0, out)
        states = [line for line in out.stdout.splitlines() if line in ("open", "external", "ours")]
        self.assertEqual(states, ["open", "ours", "open"])
        self.assertEqual(self.calls(), ["mount", "umount"])

    def test_ambiguous_or_unavailable_evidence_blocks_changes(self):
        a = self.row(41, 22, OWNED_ROOT)
        b = self.row(42, 22, FOREIGN_ROOT)
        cases = {
            "missing": None, "read error": self.root, "empty": "", "no root": a,
            "malformed root": MOUNTINFO.replace("253:1", "invalid") + a,
            "non-root parent zero": MOUNTINFO.replace("22 1 253:1", "22 0 253:1") + self.row(41, 0, OWNED_ROOT),
            "truncated row": MOUNTINFO + f"41 22 179:59 {OWNED_ROOT} {self.target}\n",
            "duplicate id": MOUNTINFO + a + a,
            "two tops": MOUNTINFO + a + b,
            "cycle": MOUNTINFO + a + self.row(42, 43, FOREIGN_ROOT) + self.row(43, 42, FOREIGN_ROOT),
            "different inode": MOUNTINFO + a,
        }
        for case, table in cases.items():
            with self.subTest(case=case):
                if table is None:
                    self.info.unlink(missing_ok=True)
                elif table == self.root:
                    self.info.mkdir()
                else:
                    self.info.write_text(table)
                self.assert_blocked("unknown", "[-] /etc/hosts sink ownership could not be verified")
                if table == self.root:
                    self.info.rmdir()

    def test_open_or_base_must_not_alias_the_source(self):
        self.same_file()
        for rows in ([], [self.row(41, 22, "/not" + OWNED_ROOT[1:])]):
            self.table(*rows)
            self.assert_blocked("unknown", "[-] /etc/hosts sink ownership could not be verified")

    def test_failed_or_lazy_detach_and_readback(self):
        for detach, rc, calls in (("fail", 1, ["umount", "umount -l"]),
                                  ("lazy", 0, ["umount", "umount -l"]),
                                  ("changed", 0, ["umount"])):
            with self.subTest(detach=detach):
                self.table(self.row(41, 22, OWNED_ROOT))
                (self.root / "calls").unlink(missing_ok=True)
                self.same_file()
                out = self.shell("hosts_unmount_owned", last_owned=41, detach=detach)
                self.assertEqual(out.returncode, rc, out)
                self.assertEqual(self.calls(), calls)
                self.assertEqual(self.info.read_text(), MOUNTINFO + (self.row(41, 22, OWNED_ROOT) if rc else ""))

    def test_six_owned_layers_exceed_the_detach_limit(self):
        first = self.row(41, 22, OWNED_ROOT)
        self.table(first, *(self.row(mid, mid - 1, OWNED_ROOT) for mid in range(42, 47)))
        self.same_file()
        out = self.shell("hosts_unmount_owned", last_owned=41)
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(self.calls(), ["umount"] * 5)
        self.assertEqual(self.info.read_text(), MOUNTINFO + first)

    def test_dns_publish_failure_cannot_remove_a_new_foreign_cover(self):
        self.table(self.row(40, 22, BASE_ROOT))
        out = self.shell("""
write_dns_artifact() {
    printf '100 99 0:20 /other.hosts %s rw - tmpfs tmpfs rw\\n' "$HOSTS_TARGET" >> "$MOUNTINFO"
    return 1
}
apply_hosts
""")
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(self.calls(), ["mount"])
        self.assertIn("/etc/hosts cleanup incomplete after DNS artifact failure", out.stdout)

    def test_delayed_sdp_writes_only_for_exact_owned_generation(self):
        os.mkfifo(self.root / "grace")
        self.same_file()
        self.table(self.row(41, 22, OWNED_ROOT))
        self.gen.write_text(GENERATION.replace("123-456", "123-4567"))
        (self.root / "conf").write_text("domains.sdp=on\ndns.filter=on\n")
        script = """
sleep() { read -r released < "$T/grace"; }
CLOCK_SYNC_DELAY=1
schedule_sdp_block 123-456 "$T/allow-applied"
echo go > "$T/grace"
wait "$pending_pid"
"""
        dns_init = self.root / "dns-filter"
        dns_init.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$T/calls"\n')
        dns_init.chmod(0o700)
        (self.root / "dns-state").touch()
        dns_before = self.dns.read_bytes()
        for label in ("different token", "foreign", "owned"):
            with self.subTest(label=label):
                if label != "different token":
                    self.gen.write_text(GENERATION)
                if label == "foreign":
                    self.table(self.row(42, 41, FOREIGN_ROOT), self.row(41, 22, OWNED_ROOT))
                if label == "owned":
                    self.table(self.row(41, 22, OWNED_ROOT))
                out = self.shell(script)
                self.assertEqual(out.returncode, 0, out)
                self.assertFalse(self.pending.exists())
                if label == "owned":
                    self.assertIn(":: clock.nextlgsdp.com\n", self.target.read_text())
                    self.assertIn("clock.nextlgsdp.com\n", self.dns.read_text())
                    self.assertEqual(self.calls(), ["jail", "reload"])
                else:
                    self.assertNotIn("clock.nextlgsdp.com", self.target.read_text())
                    self.assertEqual(self.dns.read_bytes(), dns_before)
                    self.assertEqual(self.calls(), [])

    def test_disable_reports_either_failure_after_restoring_services(self):
        # Run only the cleanup stage, not the executable's root setup.
        cleanup = REMOVE.read_text(encoding="utf-8").split("\ndns_remove_ok=1\n", 1)[1]
        dns_init = self.root / "dns-filter"
        dns_init.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$T/calls"\nexit "$DNS_RC"\n')
        dns_init.chmod(0o700)
        (self.root / "dns-state").touch()
        for conflict, dns_rc in ((False, 0), (False, 1), (True, 0), (True, 1)):
            with self.subTest(conflict=conflict, dns_rc=dns_rc):
                (self.root / "calls").unlink(missing_ok=True)
                if conflict:
                    self.table(self.row(41, 22, OWNED_ROOT), self.row(42, 41, FOREIGN_ROOT))
                else:
                    self.table(self.row(40, 22, BASE_ROOT))
                out = self.shell(f"""
export DNS_RC={dns_rc}
jail_hosts_sync() {{ echo jail >> "$T/calls"; echo 0; }}
mfi_flag_release() {{ echo mfi >> "$T/calls"; }}
services_restore() {{ echo restore >> "$T/calls"; }}
dns_remove_ok=1
""" + cleanup)
                self.assertEqual(out.returncode, int(conflict or dns_rc), out)
                self.assertEqual(self.calls(), ["disable", "jail", "mfi", "restore"])
                self.assertEqual("resolve the mount conflict before uninstalling" in out.stdout, conflict)
                self.assertEqual("DNS handoff rollback operations failed" in out.stdout, bool(dns_rc))


if __name__ == "__main__":
    unittest.main()
