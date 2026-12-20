"""IPv6-off mode must also turn off webOS's persistent ipv6Enable preference.

webos-connman-adapter subscribes to settingsservice ipv6Enable and writes
ConnMan IPv6.method=auto back after network changes or resume. These tests
cover the settingsservice calls, rollback, drift detection, and apply
reconfiguration without needing a TV.
"""
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HANDOFF = ROOT / "dns-filter/scripts/tv-handoff.sh"
APPLY = ROOT / "app/init/nospy-apply.sh"
SH = os.environ.get("TEST_SHELL", "sh")

FAKE_LUNA = r'''#!/bin/sh
echo "$*" >> "$LUNA_CALLS"
uri="$4"
payload="$5"
case "$uri" in
    luna://com.webos.settingsservice/getSystemSettings)
        if [ "${FAIL_GET:-0}" = 1 ]; then
            echo '{"returnValue":false,"errorText":"Service does not exist"}'
            exit 0
        fi
        if [ -n "${GET_REPLY:-}" ]; then
            printf '%s\n' "$GET_REPLY"
            exit 0
        fi
        value="$(cat "$SETTINGS_FILE" 2>/dev/null || echo true)"
        if [ "${GET_BOOLEAN:-0}" = 1 ]; then
            shown="$value"
        else
            shown="\"$value\""
        fi
        printf '{\n  "subscribed": false,\n  "category": "network",\n  "method": "getSystemSettings",\n  "returnValue": true,\n  "settings": {\n    "ipv6Enable": %s\n  }\n}\n' "$shown"
        ;;
    luna://com.webos.settingsservice/setSystemSettings)
        printf '%s\n' "$payload" >> "$SET_PAYLOADS"
        if [ "${FAIL_SET:-0}" = 1 ]; then
            echo '{"method":"setSystemSettings","returnValue":false}'
            exit 0
        fi
        value="$(printf '%s' "$payload" | sed -n 's/.*"ipv6Enable":"\([a-z]*\)".*/\1/p')"
        if [ "${SET_PERSIST_FAIL:-0}" != 1 ]; then
            printf '%s\n' "$value" > "$SETTINGS_FILE"
        fi
        echo '{"method":"setSystemSettings","returnValue":true}'
        ;;
    *)
        echo '{"returnValue":false}'
        ;;
esac
'''


def function_source(path, name):
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(name), text, re.M | re.S)
    if match is None:
        raise AssertionError("%s() not found in %s" % (name, path))
    return match.group(0)


def install_fake_luna(tmp):
    script = Path(tmp) / "luna-send"
    script.write_text(FAKE_LUNA, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def settings_env(tmp, value="true"):
    settings_file = Path(tmp) / "settingsservice"
    settings_file.write_text(value + "\n", encoding="utf-8")
    env = dict(os.environ)
    env["NODE"] = os.environ.get("TEST_NODE", "node")
    env["PATH"] = tmp + os.pathsep + env.get("PATH", "")
    env["SETTINGS_FILE"] = str(settings_file)
    env["LUNA_CALLS"] = str(Path(tmp) / "luna.calls")
    env["SET_PAYLOADS"] = str(Path(tmp) / "set.payloads")
    return env, settings_file


def run_settings(tmp, body, value="true", extra=None):
    install_fake_luna(tmp)
    env, settings_file = settings_env(tmp, value)
    if extra:
        env.update(extra)
    prelude = (
        "bounded() { \"$@\"; }\n"
        "log() { printf 'log:%s\\n' \"$*\"; }\n"
        "die() { echo \"$*\" >&2; exit 1; }\n"
        "sleep() { :; }\n"
        + function_source(HANDOFF, "luna_call")
        + function_source(HANDOFF, "settings_ipv6_get")
        + function_source(HANDOFF, "settings_ipv6_set")
    )
    out = subprocess.run(
        [SH, "-c", prelude + body],
        cwd=tmp, env=env, capture_output=True, text=True,
    )
    return out, settings_file, Path(tmp)


class SettingsIPv6Test(unittest.TestCase):
    def test_reads_string_and_boolean_values(self):
        for value in ("true", "false"):
            with self.subTest(value=value):
                with tempfile.TemporaryDirectory() as tmp:
                    out, _, _ = run_settings(
                        tmp, "settings_ipv6_get; echo \"rc=$?\"\n", value=value
                    )
                    self.assertEqual(out.stdout.splitlines(), [value, "rc=0"], out.stderr)

    def test_reads_unquoted_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _, _ = run_settings(
                tmp, "settings_ipv6_get; echo \"rc=$?\"\n",
                value="false", extra={"GET_BOOLEAN": "1"},
            )
            self.assertEqual(out.stdout.splitlines(), ["false", "rc=0"], out.stderr)

    def test_valid_reply_without_key_is_unsupported(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _, _ = run_settings(
                tmp, "settings_ipv6_get; echo \"rc=$?\"\n",
                extra={"GET_REPLY": '{"returnValue":true,"settings":{}}'},
            )
            self.assertEqual(out.stdout.splitlines(), ["unsupported", "rc=0"], out.stderr)

    def test_incomplete_replies_are_not_unsupported(self):
        for reply in (
            '{"returnValue":true}',
            '{"returnValue":true,"settings":{}',
            '{"returnValue":true,"settings":[]}',
            '{"returnValue":true,"settings":{"ipv6Enable":null}}',
        ):
            with self.subTest(reply=reply), tempfile.TemporaryDirectory() as tmp:
                out, _, _ = run_settings(
                    tmp, "settings_ipv6_get; echo \"rc=$?\"\n", extra={"GET_REPLY": reply},
                )
                self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_error_reply_is_not_a_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _, _ = run_settings(
                tmp, "settings_ipv6_get; echo \"rc=$?\"\n",
                extra={"FAIL_GET": "1"},
            )
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_set_sends_network_ipv6_enable(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, settings_file, root = run_settings(
                tmp, "settings_ipv6_set false; echo \"rc=$?\"\n", value="true"
            )
            self.assertEqual(out.stdout.splitlines(), ["rc=0"], out.stderr)
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")
            payloads = (root / "set.payloads").read_text(encoding="utf-8").splitlines()
            self.assertEqual(payloads, [
                '{"category":"network","settings":{"ipv6Enable":"false"}}'
            ])

    def test_set_rejects_failed_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, settings_file, _ = run_settings(
                tmp, "settings_ipv6_set false; echo \"rc=$?\"\n",
                value="true", extra={"FAIL_SET": "1"},
            )
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")


class ConfigureIPv6OnTest(unittest.TestCase):
    def run_on(self, tmp, mode="off", extra=None, connman="auto", settings="true",
               original_enable="true"):
        install_fake_luna(tmp)
        env, settings_file = settings_env(tmp, settings)
        if extra:
            env.update(extra)
        connman_file = Path(tmp) / "connman"
        connman_file.write_text("IPv6.method=%s\n" % connman, encoding="utf-8")
        env["SETTINGS"] = str(connman_file)
        env["CONNMAN_CALLS"] = str(Path(tmp) / "connman.calls")
        prelude = (
            "bounded() { \"$@\"; }\n"
            "log() { printf 'log:%s\\n' \"$*\"; }\n"
            "die() { echo \"$*\" >&2; exit 1; }\n"
            "sleep() { :; }\n"
            "connman_config() {\n"
            "    printf '%s\\n' \"$*\" >> \"$CONNMAN_CALLS\"\n"
            "    [ \"${CONNMAN_PERSIST_FAIL:-0}\" = 1 ] && return 0\n"
            "    printf 'IPv6.method=%s\\n' \"$2\" > \"$SETTINGS\"\n"
            "    return 0\n"
            "}\n"
            + function_source(HANDOFF, "luna_call")
            + function_source(HANDOFF, "settings_ipv6_get")
            + function_source(HANDOFF, "settings_ipv6_set")
            + function_source(HANDOFF, "configure_connman_ipv6_on")
        )
        body = (
            "IPV6_MODE=%s\n"
            "ORIGINAL_IPV6_ENABLE=%s\n"
            "configure_connman_ipv6_on\n"
            "echo \"rc=$?\"\n" % (mode, original_enable)
        )
        out = subprocess.run(
            [SH, "-c", prelude + body],
            cwd=tmp, env=env, capture_output=True, text=True,
        )
        return out, connman_file, settings_file, Path(tmp)

    def test_off_sets_both_settings_and_connman(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_on(tmp)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0")
            self.assertIn("log:settingsservice ipv6Enable=false", out.stdout)
            self.assertIn("log:ConnMan IPv6 mode=off", out.stdout)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=off")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")

    def test_preserve_leaves_both_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_on(tmp, mode="preserve")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("log:ConnMan IPv6 configuration preserved", out.stdout)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")
            self.assertFalse((root / "connman.calls").exists())
            self.assertFalse((root / "set.payloads").exists())

    def test_settings_set_failure_is_tempfail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, _ = self.run_on(tmp, extra={"FAIL_SET": "1"})
            self.assertEqual(out.returncode, 75, out.stderr)
            self.assertIn("settingsservice IPv6 setting could not be set", out.stderr)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")

    def test_already_off_preference_skips_settings_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_on(
                tmp, settings="false", original_enable="false",
                extra={"FAIL_SET": "1"},
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0")
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=off")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")
            self.assertFalse((root / "set.payloads").exists())

    def test_already_off_preference_survives_settingsservice_outage(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_on(
                tmp, settings="false", original_enable="false",
                extra={"FAIL_SET": "1", "FAIL_GET": "1"},
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0")
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=off")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")
            self.assertFalse((root / "set.payloads").exists())

    def test_unsupported_preference_falls_back_to_connman(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_on(
                tmp, original_enable="unsupported",
                extra={"FAIL_SET": "1", "FAIL_GET": "1"},
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("log:settingsservice ipv6Enable unsupported; using ConnMan only", out.stdout)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=off")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")
            self.assertFalse((root / "set.payloads").exists())

    def test_settings_persistence_failure_is_tempfail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _, settings_file, _ = self.run_on(tmp, extra={"SET_PERSIST_FAIL": "1"})
            self.assertEqual(out.returncode, 75, out.stderr)
            self.assertIn("settingsservice IPv6 setting was not persisted", out.stderr)
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")

    def test_connman_persistence_failure_is_tempfail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, _ = self.run_on(
                tmp, extra={"CONNMAN_PERSIST_FAIL": "1"}
            )
            self.assertEqual(out.returncode, 75, out.stderr)
            self.assertIn("ConnMan IPv6 setting was not persisted", out.stderr)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")


class ConfigureIPv6OffTest(unittest.TestCase):
    def run_off(self, tmp, original_enable="true", extra=None,
                connman="off", settings="false"):
        install_fake_luna(tmp)
        env, settings_file = settings_env(tmp, settings)
        if extra:
            env.update(extra)
        connman_file = Path(tmp) / "connman"
        connman_file.write_text("IPv6.method=%s\n" % connman, encoding="utf-8")
        env["SETTINGS"] = str(connman_file)
        env["CONNMAN_CALLS"] = str(Path(tmp) / "connman.calls")
        prelude = (
            "bounded() { \"$@\"; }\n"
            "log() { printf 'log:%s\\n' \"$*\"; }\n"
            "die() { echo \"$*\" >&2; exit 1; }\n"
            "sleep() { :; }\n"
            "connman_config() {\n"
            "    printf '%s\\n' \"$*\" >> \"$CONNMAN_CALLS\"\n"
            "    [ \"${CONNMAN_FAIL:-0}\" = 1 ] && return 1\n"
            "    printf 'IPv6.method=%s\\n' \"$2\" > \"$SETTINGS\"\n"
            "    return 0\n"
            "}\n"
            + function_source(HANDOFF, "luna_call")
            + function_source(HANDOFF, "settings_ipv6_get")
            + function_source(HANDOFF, "settings_ipv6_set")
            + function_source(HANDOFF, "connman_setting_value")
            + function_source(HANDOFF, "verify_connman_restore")
            + function_source(HANDOFF, "configure_connman_off")
        )
        body = (
            "IPV6_MODE=off\n"
            "ORIGINAL_IPV6=auto\n"
            "ORIGINAL_IPV6_ENABLE=%s\n"
            "configure_connman_off\n"
            "echo \"rc=$?\"\n" % original_enable
        )
        out = subprocess.run(
            [SH, "-c", prelude + body],
            cwd=tmp, env=env, capture_output=True, text=True,
        )
        return out, connman_file, settings_file, Path(tmp)

    def test_restores_settings_and_connman(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, _ = self.run_off(tmp)
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0", out.stderr)
            self.assertIn("log:ConnMan IPv6 configuration restored", out.stdout)
            self.assertIn("log:settingsservice IPv6 configuration restored", out.stdout)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")

    def test_old_state_without_settings_value_leaves_it_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_off(tmp, original_enable="")
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0", out.stderr)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")
            self.assertFalse((root / "set.payloads").exists())

    def test_unsupported_settings_value_leaves_it_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_off(
                tmp, original_enable="unsupported",
                extra={"FAIL_SET": "1", "FAIL_GET": "1"},
            )
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0", out.stderr)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")
            self.assertFalse((root / "set.payloads").exists())

    def test_unchanged_settings_rolls_back_without_rewriting_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, settings_file, root = self.run_off(
                tmp, settings="true", extra={"FAIL_SET": "1"}
            )
            self.assertEqual(out.stdout.splitlines()[-1], "rc=0", out.stderr)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=auto")
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "true")
            self.assertFalse((root / "set.payloads").exists())

    def test_settings_restore_failure_keeps_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _, settings_file, _ = self.run_off(tmp, extra={"FAIL_SET": "1"})
            self.assertEqual(out.stdout.splitlines()[-1], "rc=1", out.stderr)
            self.assertIn("log:IPv6 rollback was incomplete; retaining handoff state", out.stdout)
            self.assertEqual(settings_file.read_text(encoding="utf-8").strip(), "false")

    def test_connman_restore_failure_keeps_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, connman_file, _, _ = self.run_off(tmp, extra={"CONNMAN_FAIL": "1"})
            self.assertEqual(out.stdout.splitlines()[-1], "rc=1", out.stderr)
            self.assertIn("log:IPv6 rollback was incomplete; retaining handoff state", out.stdout)
            self.assertEqual(connman_file.read_text(encoding="utf-8").strip(), "IPv6.method=off")


class ConsistencyTest(unittest.TestCase):
    def run_check(self, tmp, mode="off", original="true", connman="off",
                  settings="false", extra=None):
        install_fake_luna(tmp)
        env, settings_file = settings_env(tmp, settings)
        env["NAT_STARTED"] = "1"
        if extra:
            env.update(extra)
        connman_file = Path(tmp) / "connman"
        connman_file.write_text("IPv6.method=%s\n" % connman, encoding="utf-8")
        env["SETTINGS"] = str(connman_file)
        env["TEST_MODE"] = mode
        env["TEST_ORIGINAL"] = original
        prelude = (
            "bounded() { \"$@\"; }\n"
            "log() { printf 'log:%s\\n' \"$*\"; }\n"
            "die() { echo \"$*\" >&2; exit 1; }\n"
            "load_state() {\n"
            "    IPV6_MODE=\"$TEST_MODE\"\n"
            "    ORIGINAL_IPV6_ENABLE=\"$TEST_ORIGINAL\"\n"
            "    return 0\n"
            "}\n"
            + function_source(HANDOFF, "luna_call")
            + function_source(HANDOFF, "settings_ipv6_get")
            + function_source(HANDOFF, "connman_setting_value")
            + function_source(HANDOFF, "ipv6_consistent")
        )
        out = subprocess.run(
            [SH, "-c", prelude + "ipv6_consistent\necho \"rc=$?\"\n"],
            cwd=tmp, env=env, capture_output=True, text=True,
        )
        return out

    def test_consistent_when_both_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp)
            self.assertEqual(out.stdout.splitlines(), ["rc=0"], out.stderr)

    def test_retained_state_without_redirect_requires_reconfiguration(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, extra={"NAT_STARTED": "0"})
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_drift_when_settings_re_enabled_ipv6(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, settings="true")
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_drift_when_connman_re_enabled_ipv6(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, connman="auto")
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_old_state_without_settings_value_is_not_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, original="")
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_unsupported_setting_does_not_require_settingsservice(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, original="unsupported", extra={"FAIL_GET": "1"})
            self.assertEqual(out.stdout.splitlines(), ["rc=0"], out.stderr)

    def test_unsupported_setting_still_checks_connman(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, original="unsupported", connman="auto")
            self.assertEqual(out.stdout.splitlines(), ["rc=1"], out.stderr)

    def test_preserve_mode_does_not_require_ipv6_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_check(tmp, mode="preserve", connman="auto", settings="true")
            self.assertEqual(out.stdout.splitlines(), ["rc=0"], out.stderr)


class EnableFailedTest(unittest.TestCase):
    def run_failed_enable(self, tmp, fail_get):
        install_fake_luna(tmp)
        env, _ = settings_env(tmp, value="true")
        env.update({"FAIL_SET": "1", "FAIL_GET": "1" if fail_get else "0"})
        state = Path(tmp) / "state"
        state.write_text("IPV6_MODE=off\n", encoding="utf-8")
        stopped = Path(tmp) / "helper-stopped"
        connman = Path(tmp) / "connman"
        connman.write_text("IPv6.method=auto\n", encoding="utf-8")
        env.update({
            "STATE_FILE": str(state),
            "HELPER_STOPPED": str(stopped),
            "SETTINGS": str(connman),
        })
        prelude = (
            "bounded() { \"$@\"; }\n"
            "log() { printf 'log:%s\\n' \"$*\"; }\n"
            "die() { echo \"$*\" >&2; exit 1; }\n"
            "sleep() { :; }\n"
            "resolv_off() { :; }\n"
            "nat_off() { :; }\n"
            "legacy_firewall_cleanup() { :; }\n"
            "legacy_nameservers_restore() { return 0; }\n"
            "helper_stop() { touch \"$HELPER_STOPPED\"; return 0; }\n"
            "load_state() {\n"
            "    IPV6_MODE=off\n"
            "    ORIGINAL_IPV6=auto\n"
            "    ORIGINAL_IPV6_ENABLE=true\n"
            "    return 0\n"
            "}\n"
            "connman_config() {\n"
            "    printf 'IPv6.method=%s\\n' \"$2\" > \"$SETTINGS\"\n"
            "    return 0\n"
            "}\n"
            + function_source(HANDOFF, "luna_call")
            + function_source(HANDOFF, "settings_ipv6_get")
            + function_source(HANDOFF, "settings_ipv6_set")
            + function_source(HANDOFF, "connman_setting_value")
            + function_source(HANDOFF, "verify_connman_restore")
            + function_source(HANDOFF, "configure_connman_off")
            + function_source(HANDOFF, "clear_state")
            + function_source(HANDOFF, "enable_failed")
        )
        out = subprocess.run(
            [SH, "-c", prelude + "trap enable_failed EXIT\nexit 75\n"],
            cwd=tmp, env=env, capture_output=True, text=True,
        )
        return out, state, stopped

    def test_retained_state_is_not_a_tempfail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, state, stopped = self.run_failed_enable(tmp, fail_get=True)
            self.assertEqual(out.returncode, 1, out.stderr)
            self.assertTrue(state.exists())
            self.assertFalse(stopped.exists())

    def test_complete_rollback_preserves_tempfail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, state, stopped = self.run_failed_enable(tmp, fail_get=False)
            self.assertEqual(out.returncode, 75, out.stderr)
            self.assertFalse(state.exists())
            self.assertTrue(stopped.exists())


class StateFieldTest(unittest.TestCase):
    def test_state_records_original_settings_ipv6(self):
        with tempfile.TemporaryDirectory() as tmp:
            prelude = (
                "die() { echo \"$*\" >&2; exit 1; }\n"
                + function_source(HANDOFF, "read_state_value")
                + function_source(HANDOFF, "save_state")
            )
            body = (
                'STATE_DIR="%s"\n'
                'STATE_FILE="%s/state"\n'
                'SERVICE="wifi_test"\n'
                'HELPER_ADDRESS="127.0.0.1"\n'
                'UPSTREAM="192.0.2.1"\n'
                'INTERFACE="wlan0"\n'
                'ORIGINAL_NAMESERVERS=""\n'
                'ORIGINAL_IPV6="auto"\n'
                'ORIGINAL_IPV6_ENABLE="true"\n'
                'IPV6_MODE="off"\n'
                'LEGACY_FIREWALL_STARTED=0\n'
                'NAT_STARTED=1\n'
                'save_state\n'
                'read_state_value ORIGINAL_IPV6_ENABLE\n'
                'read_state_value IPV6_MODE\n' % (tmp, tmp)
            )
            out = subprocess.run(
                [SH, "-c", prelude + body],
                cwd=tmp, capture_output=True, text=True,
            )
            self.assertEqual(out.stdout.splitlines(), ["true", "off"], out.stderr)


class ApplyDriftTest(unittest.TestCase):
    def run_apply(self, tmp, reload_rc=0, consistent_rc=0,
                  disable_rc=0, enable_rc=0):
        dir_path = Path(tmp)
        handoff = dir_path / "handoff"
        handoff.write_text(
            '#!/bin/sh\n'
            'echo "$1" >> "%s"\n'
            'case "$1" in\n'
            '  reload) exit "${RELOAD_RC:-0}" ;;\n'
            '  consistent) exit "${CONSISTENT_RC:-0}" ;;\n'
            '  disable) exit "${DISABLE_RC:-0}" ;;\n'
            '  enable) exit "${ENABLE_RC:-0}" ;;\n'
            'esac\n' % (dir_path / "calls"),
            encoding="utf-8",
        )
        handoff.chmod(handoff.stat().st_mode | stat.S_IXUSR)
        (dir_path / "nospy-dns-filter.js").write_text("", encoding="utf-8")
        (dir_path / "state").write_text("IPV6_MODE=off\n", encoding="utf-8")
        (dir_path / "conf").write_text(
            "dns.filter=on\ndns.disable_ipv6=on\n", encoding="utf-8"
        )
        env = dict(os.environ)
        env.update({
            "RELOAD_RC": str(reload_rc),
            "CONSISTENT_RC": str(consistent_rc),
            "DISABLE_RC": str(disable_rc),
            "ENABLE_RC": str(enable_rc),
        })
        prelude = (
            'DIR="%s"\n'
            'DNS_FILTER_STATE="%s/state"\n'
            'DNS_FILTER_INIT="%s/handoff"\n'
            'DNS_RETRY_TOKEN="%s/retry"\n'
            'DNS_NAT_CACHE="%s/nat"\n'
            'CONF="%s/conf"\n'
            'CONF_APPLIED="%s/conf-applied"\n'
            'is_on() { grep -qx "$1=on" "$CONF"; }\n'
            'conf_set() { :; }\n'
            'dns_filter_nat_check() { echo yes; }\n'
            'dns_filter_ipv6_mode() { echo off; }\n'
            'schedule_dns_filter_retry() { echo scheduled >> "%s/calls"; }\n'
            % ((tmp,) * 7 + (tmp,))
            + function_source(APPLY, "apply_dns_filter")
        )
        out = subprocess.run(
            [SH, "-c", prelude + "apply_dns_filter\necho \"rc=$?\"\n"],
            cwd=tmp, env=env, capture_output=True, text=True,
        )
        calls = []
        calls_file = dir_path / "calls"
        if calls_file.exists():
            calls = calls_file.read_text(encoding="utf-8").splitlines()
        return out.stdout.splitlines(), calls

    def test_reloads_in_place_when_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines, calls = self.run_apply(tmp)
            self.assertEqual(lines[-1], "rc=0")
            self.assertEqual(calls, ["reload", "consistent"])

    def test_reconfigures_when_ipv6_drifted(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines, calls = self.run_apply(tmp, consistent_rc=1)
            self.assertEqual(lines[-1], "rc=0")
            self.assertEqual(calls, ["reload", "consistent", "disable", "enable"])

    def test_reconfigures_when_helper_is_not_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines, calls = self.run_apply(tmp, reload_rc=1)
            self.assertEqual(lines[-1], "rc=0")
            self.assertEqual(calls, ["reload", "disable", "enable"])

    def test_tempfail_enable_schedules_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines, calls = self.run_apply(tmp, consistent_rc=1, enable_rc=75)
            self.assertEqual(lines[-1], "rc=0")
            self.assertEqual(calls, ["reload", "consistent", "disable", "enable", "scheduled"])

    def test_retained_state_failure_does_not_schedule_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines, calls = self.run_apply(tmp, consistent_rc=1, enable_rc=1)
            self.assertEqual(lines[-1], "rc=1")
            self.assertEqual(calls, ["reload", "consistent", "disable", "enable"])

    def test_disable_failure_stops_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines, calls = self.run_apply(tmp, reload_rc=1, disable_rc=1)
            self.assertEqual(lines[-1], "rc=1")
            self.assertEqual(calls, ["reload", "disable"])


if __name__ == "__main__":
    unittest.main()
