"""Verify dns_filter_load skips the helper without a state file and parses fields once."""
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest


CTL = Path(__file__).resolve().parents[1] / "app/init/nospy-ctl.sh"


def extract_dns_helpers():
    source = CTL.read_text(encoding="utf-8")
    match = re.search(
        r"^DNS_FILTER_STATE=.*?\ndns_filter_field\(\) \{\n.*?^\}",
        source,
        re.M | re.S,
    )
    if match is None:
        raise AssertionError("dns_filter helpers not found in nospy-ctl.sh")
    return match.group(0)


class DnsFilterLoadTest(unittest.TestCase):
    def run_snippet(self, body, with_helper=True, with_state=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            helper = root / "nospy-dns-filter.sh"
            calls = root / "helper.calls"
            if with_helper:
                helper.write_text(
                    "#!/bin/sh\n"
                    f'echo called >> "{calls.as_posix()}"\n'
                    "cat <<'EOF'\n"
                    "enabled=yes\n"
                    "enabled=no\n"
                    "loaded_generation=gen-1\n"
                    "loaded_rules=458\n"
                    "connman_nameservers=127.0.0.1\n"
                    "handoff_ipv6_mode=preserve\n"
                    "connman_ipv6=auto\n"
                    "extra_field=hello\n"
                    "EOF\n",
                    encoding="utf-8",
                    newline="\n",
                )
                helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
            state = root / "dns-filter.state"
            if with_state:
                state.write_text("IPV6_MODE=preserve\n", encoding="utf-8", newline="\n")
            script = (
                "set -eu\n"
                f'DIR="{root.as_posix()}"\n'
                f'TMP="{(root / "tmp").as_posix()}"\n'
                + extract_dns_helpers()
                + f'\nDNS_FILTER_STATE="{state.as_posix()}"\n'
                + body
            )
            out = subprocess.check_output(
                [os.environ.get("TEST_SHELL", "sh"), "-c", script],
                cwd=tmp,
                text=True,
                stdin=subprocess.DEVNULL,
            )
            call_count = len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0
            return out.splitlines(), call_count

    def test_skips_helper_when_state_file_is_absent(self):
        lines, calls = self.run_snippet(
            "dns_filter_load\n"
            'printf "%s\\n" "$DNS_F_ENABLED" "$DNS_F_LOADED_GENERATION" "$(dns_filter_runtime)"\n',
            with_helper=True,
            with_state=False,
        )
        self.assertEqual(calls, 0)
        self.assertEqual(lines, ["no", "", "no"])

    def test_parses_all_fields_in_one_call_when_state_file_exists(self):
        lines, calls = self.run_snippet(
            "dns_filter_load\n"
            'printf "%s\\n" "$DNS_F_ENABLED" "$DNS_F_LOADED_GENERATION" "$DNS_F_LOADED_RULES" '
            '"$DNS_F_CONNMAN_NAMESERVERS" "$DNS_F_HANDOFF_IPV6_MODE" "$DNS_F_CONNMAN_IPV6" '
            '"$(dns_filter_field extra_field)"\n',
            with_helper=True,
            with_state=True,
        )
        self.assertEqual(calls, 1)
        self.assertEqual(lines, ["yes", "gen-1", "458", "127.0.0.1", "preserve", "auto", "hello"])

    def test_missing_helper_leaves_fields_empty(self):
        lines, calls = self.run_snippet(
            "dns_filter_load\n"
            'printf "e=%s\\n" "$DNS_F_ENABLED"\n',
            with_helper=False,
            with_state=False,
        )
        self.assertEqual(calls, 0)
        self.assertEqual(lines, ["e="])


if __name__ == "__main__":
    unittest.main()
