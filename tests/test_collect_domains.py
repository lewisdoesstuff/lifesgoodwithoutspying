"""Run only collect_domains() in an isolated shell; never run TV apply hooks."""
import itertools
import os
from pathlib import Path
import shlex
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "app/init/nospy-apply.sh"
LIB = ROOT / "app/init/nospy-lib.sh"


class CollectDomainsTest(unittest.TestCase):
    def test_category_selection(self):
        source = SOURCE.read_text(encoding="utf-8")
        match = re.search(r"^collect_domains\(\) \{\n.*?^\}", source, re.M | re.S)
        self.assertIsNotNone(match, "collect_domains function not found")
        shell = os.environ.get("TEST_SHELL", "sh")
        for mode, sdp, ads in itertools.product(("initial", "full"), ("on", "off"), ("on", "off")):
            with self.subTest(mode=mode, sdp=sdp, ads=ads), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "sdp.txt").write_text("# SDP fixture\nsdp.example\n\n", encoding="utf-8", newline="\n")
                (root / "ads.txt").write_text("# Ads fixture\nads.example\nads.example\n\n", encoding="utf-8", newline="\n")
                harness = '''set -eu
. %s
BLOCKDIR=.
KEYS_TMP=./keys.tmp
domain_keys() { printf '%%s\\n' domains.sdp domains.ads; }
is_on() {
    case "$1" in
        domains.sdp) [ "$SDP" = on ] ;;
        domains.ads) [ "$ADS" = on ] ;;
        *) return 1 ;;
    esac
}
cat_file_for_key() {
    case "$1" in
        domains.sdp) echo sdp.txt ;;
        domains.ads) echo ads.txt ;;
    esac
}
''' % shlex.quote(str(LIB))
                harness += match.group(0) + '\ncollect_domains "$MODE" "$ALLOW"\n'
                (root / "test.sh").write_text(harness, encoding="utf-8", newline="\n")
                result = subprocess.run(
                    [shell, "test.sh"], cwd=tmp, capture_output=True, text=True,
                    env=dict(os.environ, MODE=mode, SDP=sdp, ADS=ads, ALLOW="./missing"),
                    check=True,
                )
                expected = []
                if sdp == "on" and mode != "initial":
                    expected.append("sdp.example")
                if ads == "on":
                    expected.append("ads.example")
                self.assertEqual(result.stdout.splitlines(), expected)

    def test_allow_filter_applies_after_union_and_respects_sdp_stage(self):
        source = SOURCE.read_text(encoding="utf-8")
        match = re.search(r"^collect_domains\(\) \{\n.*?^\}", source, re.M | re.S)
        self.assertIsNotNone(match, "collect_domains function not found")
        shell = os.environ.get("TEST_SHELL", "sh")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sdp.txt").write_text("sdp.example\nshared.example\n", encoding="utf-8")
            (root / "ads.txt").write_text("ads.example\nshared.example\n", encoding="utf-8")
            (root / "thinq.txt").write_text("shared.example\nthinq.example\n", encoding="utf-8")
            harness = '''set -eu
. %s
BLOCKDIR=.
KEYS_TMP=./keys.tmp
domain_keys() { printf '%%s\\n' domains.sdp domains.ads domains.thinq; }
is_on() {
    case "$1" in
        domains.sdp) [ "$SDP" = on ] ;;
        domains.ads) [ "$ADS" = on ] ;;
        domains.thinq) [ "$THINQ" = on ] ;;
        *) return 1 ;;
    esac
}
cat_file_for_key() {
    case "$1" in
        domains.sdp) echo sdp.txt ;;
        domains.ads) echo ads.txt ;;
        domains.thinq) echo thinq.txt ;;
    esac
}
''' % shlex.quote(str(LIB))
            harness += match.group(0) + '\ncollect_domains "$MODE" "$ALLOW"\n'
            (root / "test.sh").write_text(harness, encoding="utf-8", newline="\n")

            def output(mode, allow, sdp="on", ads="on", thinq="on"):
                allow_path = root / "allow"
                if allow is None:
                    allow_path.unlink(missing_ok=True)
                else:
                    allow_path.write_text(allow, encoding="utf-8")
                result = subprocess.run(
                    [shell, "test.sh"], cwd=tmp, capture_output=True, text=True,
                    env=dict(os.environ, MODE=mode, SDP=sdp, ADS=ads, THINQ=thinq,
                             ALLOW=str(allow_path)),
                )
                self.assertEqual(result.returncode, 0, result)
                return result.stdout.splitlines()

            # shared.example is in all three lists; one allow removes it
            # everywhere. A dormant name absent from lists has no effect.
            self.assertEqual(output("full", "shared.example\ndormant.example\n"),
                             ["sdp.example", "ads.example", "thinq.example"])
            self.assertEqual(output("initial", "shared.example\n"),
                             ["ads.example", "thinq.example"])
            self.assertEqual(output("full", "sdp.example\n"),
                             ["shared.example", "ads.example", "thinq.example"])
            # Missing and empty allow files leave the selection unchanged.
            self.assertEqual(output("full", None),
                             ["sdp.example", "shared.example", "ads.example", "thinq.example"])
            self.assertEqual(output("full", ""),
                             ["sdp.example", "shared.example", "ads.example", "thinq.example"])
            # Disabled categories stay absent even if their host is allowed.
            self.assertEqual(output("full", "thinq.example\n", thinq="off"),
                             ["sdp.example", "shared.example", "ads.example"])


if __name__ == "__main__":
    unittest.main()
