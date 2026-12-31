"""Hostname allow sidecar helpers in nospy-lib.sh."""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "app/init/nospy-lib.sh"
CTL = ROOT / "app/init/nospy-ctl.sh"
SHELL = os.environ.get("TEST_SHELL", "sh")


def q(value):
    return "'" + str(value).replace("'", "'\\''") + "'"


class DomainAllowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.blockdir = self.root / "blocklist.d"
        self.blockdir.mkdir()
        (self.blockdir / "10-smartad.txt").write_text(
            "# comment\nads.example\nshared.example\n", encoding="utf-8")
        (self.blockdir / "45-sdp.txt").write_text("sdp.example\n", encoding="utf-8")
        (self.blockdir / "50-thinq.txt").write_text(
            "shared.example\nthinq.example\n", encoding="utf-8")
        self.allow = self.root / "domain-allow"
        self.applied = self.root / "domain-allow-applied"

    def sh(self, script, **env):
        full = dict(os.environ, LIB=str(LIB), **env)
        prefix = (
            '. "$LIB"\n'
            'BLOCKDIR=%s\n'
            'DOMAIN_ALLOW=%s\n'
            'DOMAIN_ALLOW_APPLIED=%s\n'
            % (q(self.blockdir), q(self.allow), q(self.applied))
        )
        return subprocess.run(
            [SHELL, "-c", prefix + script],
            env=full, capture_output=True, text=True, timeout=5,
        )

    def test_valid_names_and_list_membership(self):
        for name in ("aic-ocp.lgtviot.com", "a.b", "a-b.example", "x1.y2"):
            with self.subTest(valid=name):
                out = self.sh('domain_name_valid "$N"', N=name)
                self.assertEqual(out.returncode, 0, out)

        invalid = ["", "UPPER.example", "bad name", "-a.example", "a-.example",
                   ".example", "example.", "a..b", "../x", "a_b.example",
                   "a/b.example", "a" * 64 + ".com", "a" * 254]
        for name in invalid:
            with self.subTest(invalid=name):
                out = self.sh('domain_name_valid "$N"', N=name)
                self.assertNotEqual(out.returncode, 0, out)
        out = self.sh("domain_name_valid \"$(printf 'a\\nb')\"")
        self.assertNotEqual(out.returncode, 0, out)

        for name, rc in (("ads.example", 0), ("shared.example", 0), ("thinq.example", 0),
                         ("missing.example", 1), ("UPPER.example", 1), ("", 1)):
            with self.subTest(list_name=name):
                out = self.sh('domain_in_lists "$N"', N=name)
                self.assertEqual(out.returncode, rc, out)

    def test_allow_set_sorted_unique_private_and_restore(self):
        self.assertEqual(self.sh("domain_allow_set thinq.example allow").returncode, 0)
        self.assertEqual(self.allow.read_text(encoding="utf-8"), "thinq.example\n")
        self.assertEqual(stat.S_IMODE(self.allow.stat().st_mode), 0o600)

        self.assertEqual(self.sh("domain_allow_set ads.example allow").returncode, 0)
        self.assertEqual(self.sh("domain_allow_set thinq.example allow").returncode, 0)
        self.assertEqual(self.allow.read_text(encoding="utf-8"),
                         "ads.example\nthinq.example\n")

        self.assertEqual(self.sh("domain_allow_set shared.example allow").returncode, 0)
        self.assertEqual(self.allow.read_text(encoding="utf-8"),
                         "ads.example\nshared.example\nthinq.example\n")

        self.assertEqual(self.sh("domain_allow_set thinq.example inherit").returncode, 0)
        self.assertEqual(self.allow.read_text(encoding="utf-8"),
                         "ads.example\nshared.example\n")
        self.assertEqual(stat.S_IMODE(self.allow.stat().st_mode), 0o600)

        for name in ("ads.example", "shared.example"):
            self.assertEqual(self.sh("domain_allow_set %s inherit" % name).returncode, 0)
        self.assertEqual(self.allow.read_text(encoding="utf-8"), "")
        self.assertEqual(stat.S_IMODE(self.allow.stat().st_mode), 0o600)

    def test_inherit_clears_hostname_removed_from_lists(self):
        self.allow.write_text("ads.example\nremoved.example\n", encoding="utf-8")
        out = self.sh("domain_allow_set removed.example inherit")
        self.assertEqual(out.returncode, 0, out)
        self.assertTrue(out.stderr == "", out.stderr)
        self.assertEqual(self.allow.read_text(encoding="utf-8"), "ads.example\n")
        self.assertEqual(stat.S_IMODE(self.allow.stat().st_mode), 0o600)

        # Clearing a name that is already absent is an idempotent no-op.
        out = self.sh("domain_allow_set missing.example inherit")
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(self.allow.read_text(encoding="utf-8"), "ads.example\n")

        # allow still requires a bundled hostname; syntax is checked for inherit.
        for script in ("domain_allow_set missing.example allow",
                       "domain_allow_set 'bad name' inherit"):
            with self.subTest(script=script):
                out = self.sh(script)
                self.assertEqual(out.returncode, 2, out)
                self.assertEqual(self.allow.read_text(encoding="utf-8"), "ads.example\n")

    def test_allow_set_rejects_bad_input_and_malformed_existing_state(self):
        self.allow.write_text("ads.example\n", encoding="utf-8")
        before = self.allow.read_bytes()
        for script in ("domain_allow_set unknown.example allow",
                       "domain_allow_set UPPER.example allow",
                       "domain_allow_set ads.example maybe",
                       "domain_allow_set ads.example",
                       "domain_allow_set"):
            with self.subTest(script=script):
                out = self.sh(script)
                self.assertEqual(out.returncode, 2, out)
                self.assertTrue(out.stderr.strip())
                self.assertEqual(self.allow.read_bytes(), before)

        self.allow.write_text("bad name\n", encoding="utf-8")
        before = self.allow.read_bytes()
        out = self.sh("domain_allow_set ads.example allow")
        self.assertEqual(out.returncode, 1, out)
        self.assertTrue(out.stderr.strip())
        self.assertEqual(self.allow.read_bytes(), before)

        self.allow.unlink()
        self.allow.mkdir()
        out = self.sh("domain_allow_set ads.example inherit")
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(self.allow.is_dir(), True)

    def test_validate_file(self):
        missing = self.root / "missing"
        empty = self.root / "empty"
        empty.write_text("", encoding="utf-8")
        valid = self.root / "valid"
        valid.write_text("ads.example\nthinq.example\n", encoding="utf-8")
        malformed = self.root / "malformed"
        malformed.write_text("ads.example\n\n", encoding="utf-8")
        unreadable = self.root / "unreadable"
        unreadable.write_text("ads.example\n", encoding="utf-8")
        unreadable.chmod(0o000)
        self.addCleanup(lambda: unreadable.chmod(0o600))

        for path, rc in ((missing, 0), (empty, 0), (valid, 0), (self.root, 1),
                         (malformed, 1)):
            with self.subTest(path=path.name):
                out = self.sh('domain_allow_validate_file "$P"', P=str(path))
                self.assertEqual(out.returncode, rc, out)
        if os.geteuid() != 0:
            out = self.sh('domain_allow_validate_file "$P"', P=str(unreadable))
            self.assertEqual(out.returncode, 1, out)

    def test_snapshot_copies_valid_saved_atomically_and_keeps_prior_on_error(self):
        # Missing saved file produces an empty private applied file.
        out = self.sh("domain_allow_snapshot")
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(self.applied.read_text(encoding="utf-8"), "")
        self.assertEqual(stat.S_IMODE(self.applied.stat().st_mode), 0o600)

        # Valid saved is canonicalized into applied.
        self.allow.write_text("thinq.example\nads.example\nthinq.example\n", encoding="utf-8")
        out = self.sh("domain_allow_snapshot")
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(self.applied.read_text(encoding="utf-8"),
                         "ads.example\nthinq.example\n")
        self.assertEqual(stat.S_IMODE(self.applied.stat().st_mode), 0o600)

        # Invalid saved must not replace the prior applied snapshot.
        prior = self.applied.read_bytes()
        self.allow.write_text("bad name\n", encoding="utf-8")
        out = self.sh("domain_allow_snapshot")
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(self.applied.read_bytes(), prior)

    def test_state_compares_canonical_sets_or_reports_unavailable(self):
        cases = [
            ("both missing", None, None, "none"),
            ("saved only", "ads.example\n", None, "pending"),
            ("same unsorted", "thinq.example\nads.example\n", "ads.example\nthinq.example\n", "none"),
            ("added", "ads.example\nthinq.example\n", "ads.example\n", "pending"),
            ("removed", "ads.example\n", "ads.example\nthinq.example\n", "pending"),
            ("malformed saved", "bad name\n", "ads.example\n", "unavailable"),
            ("malformed applied", "ads.example\n", "bad name\n", "unavailable"),
        ]
        for label, saved, applied, expected in cases:
            with self.subTest(case=label):
                for path, text in ((self.allow, saved), (self.applied, applied)):
                    if path.exists():
                        path.unlink()
                    if text is not None:
                        path.write_text(text, encoding="utf-8")
                out = self.sh("domain_allow_state")
                self.assertEqual(out.returncode, 0, out)
                self.assertEqual(out.stdout.strip(), expected)

        unreadable = self.applied
        unreadable.write_text("ads.example\n", encoding="utf-8")
        unreadable.chmod(0o000)
        self.addCleanup(lambda: unreadable.chmod(0o600))
        if os.geteuid() != 0:
            out = self.sh("domain_allow_state")
            self.assertEqual(out.stdout.strip(), "unavailable")

    def test_list_rows_include_saved_applied_and_all_memberships(self):
        self.allow.write_text("shared.example\nthinq.example\n", encoding="utf-8")
        self.applied.write_text("shared.example\n", encoding="utf-8")
        out = self.sh('domain_allow_list domains.smartad')
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(out.stdout.splitlines(), [
            "ads.example\tinherit\tinherit\tdomains.smartad",
            "shared.example\tallow\tallow\tdomains.smartad,domains.thinq",
        ])
        out = self.sh('domain_allow_list domains.thinq')
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(out.stdout.splitlines(), [
            "shared.example\tallow\tallow\tdomains.smartad,domains.thinq",
            "thinq.example\tallow\tinherit\tdomains.thinq",
        ])

        for script, rc in (
            ("domain_allow_list domains.unknown", 2),
            ("domain_allow_list", 2),
            ("domain_allow_list domains.smartad extra", 2),
        ):
            with self.subTest(script=script):
                out = self.sh(script)
                self.assertEqual(out.returncode, rc, out)
                self.assertEqual(out.stdout, "")
                self.assertTrue(out.stderr.strip())

        self.blockdir.joinpath("45-sdp.txt").unlink()
        out = self.sh("domain_allow_list domains.sdp")
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(out.stdout, "")

        for path in (self.allow, self.applied):
            self.allow.write_text("shared.example\n", encoding="utf-8")
            self.applied.write_text("shared.example\n", encoding="utf-8")
            path.write_text("bad name\n", encoding="utf-8")
            with self.subTest(malformed=path.name):
                out = self.sh("domain_allow_list domains.smartad")
                self.assertEqual(out.returncode, 1, out)
                self.assertEqual(out.stdout, "")
                self.assertTrue(out.stderr.strip())

    def test_list_succeeds_for_readable_empty_category(self):
        (self.blockdir / "10-smartad.txt").write_text("", encoding="utf-8")
        out = self.sh("domain_allow_list domains.smartad")
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(out.stdout, "")
        self.assertEqual(out.stderr, "")

    @unittest.skipIf(os.geteuid() == 0, "root can read files with no permission bits")
    def test_list_rejects_unreadable_category(self):
        (self.blockdir / "10-smartad.txt").chmod(0o000)
        out = self.sh("domain_allow_list domains.smartad")
        self.assertEqual(out.returncode, 1, out)
        self.assertEqual(out.stdout, "")
        self.assertIn("category list unreadable: 10-smartad.txt", out.stderr)

    def test_ctl_dispatches_domain_commands_and_rejects_bad_input(self):
        out = subprocess.run(
            [SHELL, str(CTL), "domains-list", "domains.unknown"],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(out.returncode, 2, out)
        self.assertTrue(out.stderr.strip())
        for args in (("domain-allow", "unknown.example", "allow"),
                     ("domain-allow", "shared.example", "maybe"),
                     ("domain-allow",)):
            with self.subTest(args=args):
                out = subprocess.run(
                    [SHELL, str(CTL), *args],
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(out.returncode, 2, out)
                self.assertTrue(out.stderr.strip())

    def test_blocklist_count_subtracts_saved_allow_when_available(self):
        source = CTL.read_text(encoding="utf-8")
        match = re.search(r"^blocklist_count\(\) \{\n.*?^\}", source, re.M | re.S)
        self.assertIsNotNone(match, "blocklist_count function not found")
        tmp = self.root / "count.tmp"
        (self.root / "conf").write_text("domains.smartad=on\n", encoding="utf-8")
        harness = (
            '. "$LIB"\n'
            'DIR=%s\n'
            'DOMAIN_ALLOW=%s\n'
            'DOMAIN_ALLOW_APPLIED=%s\n'
            'CONF=%s\n'
            'TMP=%s\n'
            'conf_effective() { cat "$1"; }\n'
            % (q(self.root), q(self.allow), q(self.applied),
               q(self.root / "conf"), q(tmp))
        ) + match.group(0) + "\nblocklist_count\n"
        self.allow.write_text("shared.example\n", encoding="utf-8")
        out = self.sh(harness)
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(out.stdout.strip(), "1")
        self.allow.write_text("bad name\n", encoding="utf-8")
        out = self.sh(harness)
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(out.stdout.strip(), "2")

    def test_apply_preflight_refuses_malformed_allow_before_config_snapshot(self):
        copy = self.root / "applycopy"
        state = copy / "state"
        (copy / "blocklist.d").mkdir(parents=True)
        state.mkdir()
        apply_source = (
            (ROOT / "app/init/nospy-apply.sh").read_text(encoding="utf-8")
            .replace("/var/lib/webosbrew", str(state))
            .replace(
                'cat "$CONF" > "$CONF_APPLIED" 2>/dev/null || : > "$CONF_APPLIED"',
                'cat "$CONF" > "$CONF_APPLIED" 2>/dev/null || : > "$CONF_APPLIED"\nexit 77',
            )
        )
        (copy / "nospy-apply.sh").write_text(apply_source, encoding="utf-8")
        (copy / "nospy-lib.sh").write_text(
            LIB.read_text(encoding="utf-8").replace("/var/lib/webosbrew", str(state)),
            encoding="utf-8")
        conf = state / "lifesgoodwithoutspying.conf"
        conf.write_text("domains.sdp=off\n", encoding="utf-8")
        applied_conf = state / "lifesgoodwithoutspying.conf-applied"
        applied_conf.write_text("previous-config\n", encoding="utf-8")
        allow = state / "lifesgoodwithoutspying.domain-allow"
        allow.write_text("bad name\n", encoding="utf-8")
        applied_allow = state / "lifesgoodwithoutspying.domain-allow-applied"
        applied_allow.write_text("shared.example\n", encoding="utf-8")

        out = subprocess.run(
            [SHELL, str(copy / "nospy-apply.sh")],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(out.returncode, 1, out)
        log = (state / "lifesgoodwithoutspying.log").read_text(encoding="utf-8")
        self.assertIn("hostname exceptions unavailable; refusing to apply", log)
        self.assertEqual(conf.read_text(encoding="utf-8"), "domains.sdp=off\n")
        self.assertEqual(applied_conf.read_text(encoding="utf-8"), "previous-config\n")
        self.assertEqual(applied_allow.read_text(encoding="utf-8"), "shared.example\n")

    def test_filter_drops_listed_names_and_preserves_order(self):
        self.allow.write_text("ads.example\n", encoding="utf-8")
        out = self.sh(
            "printf 'ads.example\\nkeep.example\\nads.example\\nshared.example\\n' | "
            "domain_allow_filter \"$DOMAIN_ALLOW\"")
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(out.stdout.splitlines(), ["keep.example", "shared.example"])

        for path in (self.allow, self.root / "missing"):
            if path == self.allow:
                path.write_text("", encoding="utf-8")
                arg = str(path)
            else:
                arg = str(path)
            with self.subTest(filter=arg):
                out = self.sh(
                    "printf 'ads.example\\nkeep.example\\n' | domain_allow_filter %s" % q(arg))
                self.assertEqual(out.stdout.splitlines(), ["ads.example", "keep.example"])


if __name__ == "__main__":
    unittest.main()
