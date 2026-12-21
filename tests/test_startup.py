"""Exercise startup with delayed TV replies and count domains in a fixture."""
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "app/init/nospy-lib.sh"


class StartupTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_refresh(self):
        subprocess.run(["node", "tests/startup.js"], cwd=ROOT, check=True)

    def test_blocklist_count(self):
        ctl = (ROOT / "app/init/nospy-ctl.sh").read_text(encoding="utf-8")
        count = re.search(r"^blocklist_count\(\) \{\n.*?^\}", ctl, re.M | re.S).group()
        with tempfile.TemporaryDirectory() as tmp:
            files = Path(tmp) / "blocklist.d"
            files.mkdir()
            (files / "domains.one").write_bytes(b" # comment\n \na\nb\n")
            (files / "domains.two").write_bytes(b"b\nc\n")
            script = """
set -eu
. %s
DIR=. TMP=./keys CONF=./config DOMAIN_ALLOW=./domain-allow
conf_effective() { cat "$1"; }
cat_file_for_key() { echo "$1"; }
""" % shlex.quote(str(LIB)) + count + """
for mode in off on; do
    printf '%s\\n' domains.one=$mode domains.two=$mode domains.missing=on other=on > "$CONF"
    blocklist_count
done
"""
            out = subprocess.check_output([os.environ.get("TEST_SHELL", "sh"), "-c", script],
                                          cwd=tmp, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(out.splitlines(), ["0", "3"])
