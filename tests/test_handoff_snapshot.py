"""A boot snapshot can be incomplete: ConnMan reports an active service before
DHCP fills in an IPv4 nameserver. That must be retryable like a missing service,
while ambiguous or unsafe snapshots remain fatal."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


HANDOFF = Path(__file__).resolve().parents[1] / "dns-filter/scripts/tv-handoff.sh"

HARNESS = r"""
configure_connman_bus() { return 0; }
active_service_ids() { cat "$SERVICES_FILE"; }
connman_unique_name() { cat "$UNIQUE_FILE"; }
connman_service_properties() { printf '%s\n' "$PROPS"; }
service_property() {
    case "$2" in
        State) printf '%s\n' "$STATE_VALUE" ;;
        Interface) printf '%s\n' "$INTERFACE_VALUE" ;;
    esac
}
service_nameservers() { cat "$NS_FILE"; }
sleep() {
    printf '%s\n' "$1" >> "$SLEEP_LOG"
    if [ "$SLEEP_ACTION" = add-ns ]; then
        printf '192.0.2.1\n' >> "$NS_FILE"
    fi
}
"""


def function_source(name):
    text = HANDOFF.read_text(encoding="utf-8")
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.M | re.S)
    if not match:
        raise AssertionError("%s() not found in %s" % (name, HANDOFF))
    return match.group(0)


def run(body, nameservers="", services="wifi_test\n", unique=":1.3\n",
        state="online", interface="wlan0", timeout=2, sleep_action="none"):
    with tempfile.TemporaryDirectory() as tmp:
        paths = {}
        for key, value in {
            "SERVICES_FILE": services,
            "UNIQUE_FILE": unique,
            "NS_FILE": nameservers,
            "SLEEP_LOG": "",
        }.items():
            path = Path(tmp) / key.lower()
            path.write_text(value, encoding="utf-8")
            paths[key] = str(path)
        connman_dir = Path(tmp) / "connman"
        settings = connman_dir / "wifi_test" / "settings"
        settings.parent.mkdir(parents=True)
        settings.write_text("", encoding="utf-8")
        env = dict(
            os.environ,
            PROPS="stub",
            STATE_VALUE=state,
            INTERFACE_VALUE=interface,
            SLEEP_ACTION=sleep_action,
            SERVICE_TIMEOUT_SECONDS=str(timeout),
            NOSPY_DNS_CONNMAN_SETTINGS_DIR=str(connman_dir),
            **paths,
        )
        script = (
            HARNESS
            + function_source("snapshot_fail")
            + function_source("is_ipv4_literal")
            + function_source("discover_service_snapshot")
            + function_source("wait_for_service_snapshot")
            + body
        )
        return subprocess.run(
            [os.environ.get("TEST_SHELL", "sh"), "-c", script],
            env=env, capture_output=True, text=True, timeout=5,
        )


def fields(out):
    result = {}
    for line in out.stdout.splitlines():
        key, _, value = line.partition("=")
        result[key] = value
    return result


class SnapshotRetryTest(unittest.TestCase):
    def discover(self, **kwargs):
        body = """
if discover_service_snapshot; then rc=0; else rc=1; fi
printf 'rc=%s\n' "$rc"
printf 'retry=%s\n' "$SNAPSHOT_RETRY"
printf 'error=%s\n' "$SNAPSHOT_ERROR"
printf 'upstream=%s\n' "$UPSTREAM"
"""
        out = run(body, **kwargs)
        self.assertEqual(out.returncode, 0, out.stderr)
        return fields(out)

    def test_no_ipv4_nameserver_is_retryable(self):
        for nameservers in ("", "2001:db8::1\n"):
            with self.subTest(nameservers=nameservers):
                result = self.discover(nameservers=nameservers)
                self.assertEqual(result["rc"], "1")
                self.assertEqual(result["retry"], "1")
                self.assertEqual(result["error"],
                                 "active ConnMan service has no IPv4 nameserver")

    def test_one_ipv4_nameserver_succeeds(self):
        result = self.discover(nameservers="2001:db8::1\n192.0.2.1\n")
        self.assertEqual((result["rc"], result["retry"], result["upstream"]),
                         ("0", "0", "192.0.2.1"))
        self.assertEqual(result["error"], "")

    def test_multiple_ipv4_nameservers_stay_fatal(self):
        result = self.discover(nameservers="192.0.2.1\n192.0.2.2\n")
        self.assertEqual((result["rc"], result["retry"]), ("1", "0"))
        self.assertIn("multiple IPv4 nameservers", result["error"])

    def test_unsafe_upstream_stays_fatal(self):
        result = self.discover(nameservers="127.0.0.1\n")
        self.assertEqual((result["rc"], result["retry"]), ("1", "0"))
        self.assertIn("not a safe upstream", result["error"])

    def test_no_active_service_is_retryable(self):
        result = self.discover(services="")
        self.assertEqual((result["rc"], result["retry"], result["error"]),
                         ("1", "1", "no active ConnMan service"))

    def test_multiple_active_services_stay_fatal(self):
        result = self.discover(services="wifi_a\nwifi_b\n")
        self.assertEqual((result["rc"], result["retry"]), ("1", "0"))
        self.assertIn("multiple active ConnMan services", result["error"])


class WaitForSnapshotTest(unittest.TestCase):
    def wait(self, **kwargs):
        body = """
if wait_for_service_snapshot; then rc=0; else rc=1; fi
printf 'rc=%s\n' "$rc"
printf 'retry=%s\n' "$SNAPSHOT_RETRY"
printf 'error=%s\n' "$SNAPSHOT_ERROR"
printf 'upstream=%s\n' "$UPSTREAM"
printf 'sleeps=%s\n' "$(wc -l < "$SLEEP_LOG" | tr -d ' ')"
"""
        out = run(body, **kwargs)
        self.assertEqual(out.returncode, 0, out.stderr)
        return fields(out)

    def test_retries_until_nameserver_appears(self):
        result = self.wait(nameservers="", timeout=2, sleep_action="add-ns")
        self.assertEqual(result["rc"], "0")
        self.assertEqual(result["sleeps"], "1")
        self.assertEqual(result["upstream"], "192.0.2.1")

    def test_stops_immediately_when_snapshot_is_fatal(self):
        result = self.wait(nameservers="192.0.2.1\n192.0.2.2\n", timeout=2)
        self.assertEqual((result["rc"], result["sleeps"], result["retry"]),
                         ("1", "0", "0"))

    def test_exhausts_timeout_with_retryable_snapshot(self):
        result = self.wait(nameservers="", timeout=2)
        self.assertEqual((result["rc"], result["sleeps"], result["retry"], result["error"]),
                         ("1", "2", "1",
                          "active ConnMan service has no IPv4 nameserver"))


if __name__ == "__main__":
    unittest.main()
