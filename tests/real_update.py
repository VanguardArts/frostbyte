#!/usr/bin/env python3
"""CI only: install an older FrostByte, then let it update itself for real.

    sudo tests/real_update.py dist/frostbyte_X_all.deb

Uses the real apt, systemd services and daemon. Only the download is faked:
the "older" copy reads a release signed with a throwaway key from a folder.
NOT part of `make test`: it installs packages on the machine it runs on.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

if not os.path.isdir("/home/runner"):       # sudo drops the CI variable
    sys.exit("this installs packages; it only runs in CI")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "common"), os.path.join(ROOT, "scripts")]
import make_manifest  # noqa: E402

fb, LIB = make_manifest.fb, "/usr/lib/frostbyte"


def run(*cmd, **kw):
    print("+", *cmd, flush=True)
    return subprocess.run(cmd, check=True, text=True, **kw)


new = os.path.abspath(sys.argv[1])
work = tempfile.mkdtemp(dir="/var/tmp")
release = os.path.join(work, "release")
os.mkdir(release)
shutil.copy(new, release)
for name in ("x.noarch.rpm", "x.pkg.tar.zst"):
    with open(os.path.join(release, name), "w", encoding="utf-8") as fh:
        fh.write("not used on this machine")
key = os.path.join(work, "key.pem")
run("openssl", "genpkey", "-algorithm", "ed25519", "-out", key)
public = run("openssl", "pkey", "-in", key, "-pubout",
             stdout=subprocess.PIPE).stdout

# The same package, pretending to be 1.8.9 and trusting the throwaway key.
old = os.path.join(work, "old")
run("dpkg-deb", "-R", new, old)
for path, pattern, text in (
        ("DEBIAN/control", r"(?m)^Version: .*$", "Version: 1.8.9-1"),
        ("usr/lib/frostbyte/frostbyte_common.py",
         r'(?m)^FROSTBYTE_VERSION = .*$', 'FROSTBYTE_VERSION = "1.8.9"'),
        ("usr/lib/frostbyte/frostbyte-update.py",
         r'(?s)PUBLIC_KEY = """.*?"""', f'PUBLIC_KEY = """{public}"""'),
        ("usr/lib/frostbyte/frostbyte-update.py",
         r"(?m)^def fetch\(", "def fetch(url, limit, progress=None):\n"
         f"    with open({release!r} + '/' + url.rsplit('/', 1)[1], 'rb') as f:\n"
         "        return f.read()\n\n\ndef real_fetch(")):
    with open(os.path.join(old, path), encoding="utf-8") as fh:
        content, count = re.subn(pattern, lambda _m, t=text: t, fh.read(),
                                 count=1)
    assert count == 1, path
    with open(os.path.join(old, path), "w", encoding="utf-8") as fh:
        fh.write(content)
run("dpkg-deb", "--root-owner-group", "-b", old, work + "/old.deb")
make_manifest.make(release, "notes", key)
os.chmod(work, 0o755)

run("apt-get", "install", "-y", work + "/old.deb")
run("systemctl", "is-active", "frostbyte-daemon", "frostbyte-update.timer")
assert fb.get_status()["daemon_version"] == "1.8.9"
run("frostctl", "update", "--mode", "manual")
run("frostctl", "update")
assert fb.get_status()["update"]["state"] == "available"
run("frostctl", "update", "--mode", "auto")     # installs it right away
end = time.time() + 300
while time.time() < end:
    try:
        status = fb.get_status()
        if status["update"]["state"] in ("updated", "error"):
            break
    except fb.DaemonError:
        pass
    time.sleep(1)
subprocess.run(["journalctl", "-u", "frostbyte-update@*", "--no-pager"])
print(status["update"], status["daemon_version"])
assert status["update"]["state"] == "updated"
assert status["daemon_version"] == fb.FROSTBYTE_VERSION
assert status["config"]["update_mode"] == "auto", "the setting was lost"
run("systemctl", "is-active", "frostbyte-daemon", "frostbyte-update.timer")
run("apt-get", "remove", "-y", "frostbyte")
assert subprocess.run(["systemctl", "is-active", "frostbyte-update.timer"]
                      ).returncode, "the timer outlived the package"
print("real update: OK")
