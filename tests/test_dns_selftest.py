"""Exercise Self-test and handoff status functions without running TV entrypoints."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CTL = ROOT / "app/init/nospy-ctl.sh"
HANDOFF = ROOT / "dns-filter/scripts/tv-handoff.sh"
SHELL = os.environ.get("TEST_SHELL", "sh")


def functions(path, *names):
    source = path.read_text(encoding="utf-8")
    return "\n".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}", source, re.M | re.S)[0]
                     for name in names)


class DnsSelftestTest(unittest.TestCase):
    def run_selftest(self, *, configured="on", nat="yes", running="42", pid="42",
                     ready="1", reload_ok="1", listener="127.0.0.1:5354",
                     generation="test-gen", rules="2", extra="", missing=None, probe_rc="0"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("handoff.state", "domains", "resolv.conf", "nospy-dns-filter.js"):
                if name != missing:
                    (root / name).touch()
            if missing != "helper.status":
                (root / "helper.status").write_text(
                    f"version=1\npid={pid}\nready={ready}\nreload_ok={reload_ok}\n"
                    f"listener={listener}\n"
                    f"generation={generation}\nrules={rules}\ndeclared_rules=2\n{extra}", encoding="utf-8",
                )
            handoff = root / "nospy-dns-filter.sh"
            handoff.write_text(f"#!{SHELL if os.path.isabs(SHELL) else '/bin/sh'}\n" + '''
[ "$1" = status ] || exit 99
printf '%s\n' status >> status.calls
STATE_FILE=handoff.state
STATUS_FILE=helper.status
HELPER_ADDRESS=127.0.0.1
HELPER_PORT=5354
load_state() {
    SERVICE=fixture
    SETTINGS=fixture.settings
    UPSTREAM=192.0.2.1
    INTERFACE=fixture
    IPV6_MODE=preserve
}
helper_pid() {
    printf '%s\n' verified >> pid.calls
    [ -n "$RUNNING_PID" ] && printf '%s\n' "$RUNNING_PID"
}
resolv_ours_active() { return 1; }
''' + functions(HANDOFF, "helper_running", "status_acknowledgement", "status_handoff") + "\nstatus_handoff\n",
                encoding="utf-8")
            handoff.chmod(0o700)
            script = '''
DIR=$PWD
DNS_BLOCKLIST=$PWD/domains
DNS_RESOLV_CONF=$PWD/resolv.conf
DNS_STATUS_CACHE=""
DNS_STATUS_LOADED=0
is_on() { [ "$1" = dns.filter ] && [ "$CONFIGURED" = on ]; }
dns_filter_nat_check() { printf '%s\n' check >> nat.calls; printf '%s\n' "$NAT"; }
node() { return 99; }
bounded_for() { printf '%s\n' "$@" >> probe.calls; return "$PROBE_RC"; }
''' + functions(CTL, "dns_filter_load", "dns_filter_status", "dns_filter_runtime", "dns_filter_field",
                "dns_path_samples", "selftest_dns") + "\nselftest_dns\n"
            result = subprocess.run(
                [SHELL, "-c", script], cwd=root, capture_output=True, text=True, check=True, timeout=5,
                env=dict(os.environ, CONFIGURED=configured, NAT=nat, RUNNING_PID=running,
                         PROBE_RC=probe_rc),
            )
            self.assertEqual((root / "nat.calls").read_text().splitlines(), ["check"])
            self.assertIn("== DNS filter (ConnMan handoff) ==", result.stdout)
            self.assertIn("== DNS path samples (UDP A) ==", result.stdout)
            for name, line in (("status.calls", "status"), ("pid.calls", "verified")):
                if configured == "on":
                    self.assertEqual((root / name).read_text().splitlines(), [line])
                else:
                    self.assertFalse((root / name).exists())
            path = root / "probe.calls"
            args = path.read_text().splitlines() if path.exists() else []
            if args:
                self.assertEqual(args, ["4", "node", str(root / "nospy-dns-filter.js"), "--probe", listener,
                                        generation, rules, str(root / "domains"), str(root / "resolv.conf")])
            return result.stdout, bool(args)

    def test_ready_helper_passes_the_acknowledged_artifact_to_one_bounded_probe(self):
        # Use the verified process's actual endpoint, not the handoff script's default.
        report, called = self.run_selftest(listener="[::1]:15354")
        self.assertTrue(called)
        self.assertIn("runtime: yes", report)
        self.assertIn("loaded generation: test-gen", report)
        self.assertIn("loaded rules: 2", report)

    def test_configuration_and_nat_gates(self):
        for options, reason in (({"configured": "off"}, "configured off"),
                                ({"nat": "no"}, "NAT is unsupported"),
                                ({"nat": "unknown"}, "NAT support could not be confirmed")):
            with self.subTest(options=options):
                report, called = self.run_selftest(**options)
                self.assertFalse(called)
                self.assertIn(reason, report)

    def test_stale_missing_or_unsuccessful_acknowledgement_does_not_probe(self):
        for options in ({"pid": "41"}, {"ready": "0"}, {"reload_ok": "0"},
                        {"listener": ""}, {"extra": "listener=127.0.0.1:5354\n"},
                        {"extra": "pid=42\n"}, {"missing": "helper.status"}):
            with self.subTest(options=options):
                report, called = self.run_selftest(**options)
                self.assertFalse(called)
                self.assertIn("runtime: yes", report)
                self.assertIn("no ready, successful acknowledgement", report)

    def test_running_helper_valid_inputs_and_readable_files_are_required(self):
        for options, reason in (({"running": ""}, "no verified running helper"),
                                ({"generation": "unknown"}, "invalid acknowledged generation"),
                                ({"rules": "-1"}, "invalid acknowledged rule count"),
                                ({"missing": "nospy-dns-filter.js"}, "packaged DNS helper"),
                                ({"missing": "domains"}, "generated domain artifact"),
                                ({"missing": "resolv.conf"}, "effective /etc/resolv.conf")):
            with self.subTest(options=options):
                report, called = self.run_selftest(**options)
                self.assertFalse(called)
                self.assertIn(reason, report)

    def test_probe_failure_is_a_diagnostic_observation(self):
        report, called = self.run_selftest(probe_rc="124")
        self.assertTrue(called)
        self.assertIn("DNS path sampling did not complete", report)


if __name__ == "__main__":
    unittest.main()
