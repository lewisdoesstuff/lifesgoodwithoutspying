"""Verify stub_sync_key keeps unchanged stubs mounted and only unmounts/mounts diffs."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


LIB = Path(__file__).resolve().parents[1] / "app/init/nospy-lib.sh"


HARNESS = """
mount() {
    echo "mount $3" >> "$T/ops"
    echo "200 59 179:59 $2 $3 rw shared:39 - ext4 /dev/mmcblk0p59 rw" >> "$MOUNTINFO"
}
umount() {
    echo "umount $1" >> "$T/ops"
    awk -v p="$1" '{ l[NR] = $0; if ($5 == p) last = NR }
        END { for (i = 1; i <= NR; i++) if (i != last) print l[i] }' "$MOUNTINFO" > "$MOUNTINFO.new"
    mv "$MOUNTINFO.new" "$MOUNTINFO"
}
MOUNTINFO="$T/mountinfo"; : > "$MOUNTINFO"
STUB_FILE="$T/lifesgoodwithoutspying.stub"
STUB_STATE="$T/stubbed"
SERVICE_STATE="$T/overridden"
: > "$T/ops"
printf '#!/bin/sh\\nexit 0\\n' > "$STUB_FILE"
chmod 755 "$STUB_FILE"
touch "$T/bin_a" "$T/bin_b" "$T/bin_c"
"""


def run_sh(script, tmp):
    return subprocess.run(
        [os.environ.get("TEST_SHELL", "sh"), "-c", '. "$LIB"\n' + HARNESS + script],
        env=dict(os.environ, LIB=str(LIB), T=tmp.replace("\\", "/")),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


class StubSyncKeyTest(unittest.TestCase):
    def test_service_override_reapply(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run_sh("""
SERVICE_OVERRIDE_DIR="$T/overrides"
file="$T/example.service"
echo 'Exec=jailer /bin/example' > "$file"
echo /bin/example > "$T/execs"
service_override voice.stop "$file"
SERVICES_CHANGED=
service_clear_key voice.stop "$T/execs"
echo "kept=$(wc -l < "$SERVICE_STATE") changed=$SERVICES_CHANGED"
: > "$T/execs"
service_clear_key voice.stop "$T/execs"
echo "removed=$(wc -l < "$SERVICE_STATE") changed=$SERVICES_CHANGED"

# Older versions recorded only the key and path. Rebuild once on upgrade.
service_override voice.stop "$file"
echo "voice.stop $file" > "$SERVICE_STATE"
echo /bin/example > "$T/execs"
SERVICES_CHANGED=
service_clear_key voice.stop "$T/execs"
echo "legacy=$(wc -l < "$SERVICE_STATE") changed=$SERVICES_CHANGED"

# After a reboot, state can survive without the corresponding mount.
echo "voice.stop $file /bin/example" > "$SERVICE_STATE"
service_clear_key voice.stop "$T/execs"
echo "stale=$(wc -l < "$SERVICE_STATE")"
awk '{print $1}' "$T/ops"
""", tmp)
        self.assertEqual(out.splitlines(), [
            "kept=1 changed=", "removed=0 changed=1", "legacy=0 changed=1",
            "stale=0", "mount", "umount", "mount", "umount",
        ])

    def test_rescan_before_kill_and_refresh_changed_stand_in(self):
        apply = LIB.with_name("nospy-apply.sh").read_text(encoding="utf-8")
        category = apply[apply.index("apply_stub_category() {"):].split("\n}", 1)[0] + "\n}\n"
        with tempfile.TemporaryDirectory() as tmp:
            out = run_sh(category + """
DIR="$T"
EXECS_TMP="$T/execs"
ANSWER_PREFIX="$T/answer"
execs() { echo /bin/example; }
answered_in() { echo example; }
is_on() { return 0; }
has_unit_manager() { return 1; }
answer_running() { test -f "$ANSWER_PREFIX.$1"; }
answer_claimed() { return 1; }
answer_stop() { echo stop >> "$T/events"; rm -f "$ANSWER_PREFIX.$1"; }
answer_start() { echo start >> "$T/events"; echo "token:$(answer_digest)" > "$ANSWER_PREFIX.$1"; }
stub_write() { :; }
stub_sync_key() { STUB_SHARED=0; STUB_MOUNTED=1; SERVICES_CHANGED="$changed"; }
jailed_service_files() { :; }
SERVICES_TMP="$T/services"
command() { echo ls-control; }
bounded() { echo rescan >> "$T/events"; }
kill_by_paths() { echo kill >> "$T/events"; }
echo old-token > "$ANSWER_PREFIX.example"
echo v1 > "$DIR/nospy-luna-stub.js"
changed=1
apply_stub_category ads.stop units execs >/dev/null
changed=
apply_stub_category ads.stop units execs >/dev/null
echo v2 > "$DIR/nospy-luna-stub.js"
apply_stub_category ads.stop units execs >/dev/null
cat "$T/events"
""", tmp)
        self.assertEqual(out.splitlines(), [
            "stop", "rescan", "kill", "start",
            "kill",
            "stop", "kill", "start",
        ])


    def test_reconciles_in_place_without_remounting_unchanged_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run_sh(
                """
printf '%s\\n' "$T/bin_a" "$T/bin_b" > "$T/execs"
stub_sync_key ads.stop "$T/execs"
echo "run1=$STUB_MOUNTED/$STUB_SHARED"
: > "$T/ops"

# Second apply with identical list: zero mounts or unmounts.
stub_sync_key ads.stop "$T/execs"
echo "run2=$STUB_MOUNTED/$STUB_SHARED"
echo "ops2=$(wc -l < "$T/ops" | tr -d ' ')"

# Drop bin_b, add bin_c: bin_a stays mounted, bin_b unmounted, bin_c mounted.
printf '%s\\n' "$T/bin_a" "$T/bin_c" > "$T/execs"
stub_sync_key ads.stop "$T/execs"
echo "run3=$STUB_MOUNTED/$STUB_SHARED"
sed "s|$T|@T@|g" "$T/ops"

# Empty execs list: unmounts remaining paths for this category.
: > "$T/ops"
: > "$T/execs"
stub_sync_key ads.stop "$T/execs"
echo "run4=$STUB_MOUNTED/$STUB_SHARED"
sed "s|$T|@T@|g" "$T/ops"
""",
                tmp,
            )
        self.assertEqual(
            out.splitlines(),
            [
                "run1=2/0",
                "run2=2/0",
                "ops2=0",
                "run3=2/0",
                "umount @T@/bin_b",
                "mount @T@/bin_c",
                "run4=0/0",
                "umount @T@/bin_a",
                "umount @T@/bin_c",
            ],
        )


if __name__ == "__main__":
    unittest.main()
