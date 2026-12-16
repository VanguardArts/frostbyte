"""Updater tests with a throwaway signing key; no network, nothing installed."""
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "common"), os.path.join(ROOT, "scripts")]
import make_manifest  # noqa: E402

up = make_manifest.updater
fb = up.fb
SHIPPED_KEY = up.PUBLIC_KEY       # setUp() replaces it


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class Update(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.key = os.path.join(self.dir, "key.pem")
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out",
                        self.key], check=True, capture_output=True)
        public = subprocess.run(["openssl", "pkey", "-in", self.key, "-pubout"],
                                check=True, capture_output=True, text=True)
        self.installed, self.server = [], {}
        self.conf = os.path.join(self.dir, "conf")
        for target, name, value in (
                (up, "PUBLIC_KEY", public.stdout),
                (up, "CACHE_DIR", self.dir),
                (up, "LOCK_PATH", os.path.join(self.dir, "lock")),
                (up, "fetch", self.fetch),
                (up, "package_kind", lambda: "deb"),
                (up, "run_installer", self.install),
                (up, "wait_for_daemon", lambda version: None),
                (fb, "CONFIG_PATH", self.conf),
                (fb, "UPDATE_STATE_PATH", os.path.join(self.dir, "state"))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.release("99.0.0")

    def release(self, version):
        folder = os.path.join(self.dir, "release")
        shutil.rmtree(folder, ignore_errors=True)
        os.mkdir(folder)
        for name in ("f.deb", "f.noarch.rpm", "f.pkg.tar.zst"):
            with open(os.path.join(folder, name), "w") as fh:
                fh.write(f"package {name} {version}")
        make_manifest.make(folder, "notes", self.key, version)
        self.server = {}
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), "rb") as fh:
                self.server[name] = fh.read()

    def fetch(self, url, limit, progress=None):
        return self.server[url.rsplit("/", 1)[1]]

    def install(self, kind, path):
        with open(path) as fh:
            self.installed.append((kind, fh.read()))

    def run_main(self, action):
        """Run the updater; return its final state."""
        with mock.patch.object(sys, "argv", ["x", action]):
            try:
                up.main()
            except SystemExit:
                pass
        return fb.read_update_state()

    def refused(self, words):
        state = self.run_main("install")
        self.assertEqual((state["state"], self.installed), ("error", []))
        self.assertIn(words, state["error"])

    def test_check_then_install(self):
        state = self.run_main("check")
        self.assertEqual((state["state"], state["version"], state["notes"],
                          state["installable"], self.installed),
                         ("available", "99.0.0", "notes", True, []))
        self.assertEqual(self.run_main("install")["state"], "updated")
        self.assertEqual(self.installed, [("deb", "package f.deb 99.0.0")])
        self.assertFalse([n for n in os.listdir(self.dir)
                          if n.startswith("frostbyte-update-")])

    def test_same_or_older_release_is_never_installed(self):
        for version in (fb.FROSTBYTE_VERSION, "1.7.0"):
            self.release(version)
            self.assertEqual(self.run_main("install")["state"], "current")
        self.assertEqual(self.installed, [])

    def test_the_timer_respects_the_setting(self):
        for text in ("", "[updates]\nmode=manual\n", "[updates]\nmode=off\n",
                     "[updates]\nmode=banana\n", "garbage"):
            with open(self.conf, "w") as fh:
                fh.write(text)
            self.assertEqual(self.run_main("auto")["state"], "idle")
        with open(self.conf, "w") as fh:
            fh.write("[updates]\nmode = auto\n")
        self.assertEqual(self.run_main("auto")["state"], "updated")

    def test_changed_release_information_is_refused(self):
        self.server["latest.json"] = self.server["latest.json"].replace(
            b"99.0.0", b"99.0.1")
        self.refused("isn't signed")

    def test_wrong_key_is_refused(self):
        with mock.patch.object(up, "PUBLIC_KEY", SHIPPED_KEY):
            self.refused("isn't signed")
        self.server["latest.json.sig"] = b""
        self.refused("isn't signed")

    def test_swapped_package_is_refused(self):
        good = self.server["f.deb"]
        for bad in (good[:-1] + b"!", good[:-1], b""):
            self.server["f.deb"] = bad
            self.refused("damaged")

    def test_signed_but_unsafe_information_is_refused(self):
        good = json.loads(self.server["latest.json"])
        for change in ({"app": "other"}, {"version": "1.0"}, {"files": []},
                       {"files": {"deb": dict(good["files"]["deb"],
                                              name="../../x")}},
                       {"files": {"deb": dict(good["files"]["deb"],
                                              name="-oFoo")}}):
            with self.subTest(change), \
                    mock.patch.object(up, "signature_ok", return_value=True), \
                    self.assertRaises(up.UpdateError):
                up.read_manifest(json.dumps({**good, **change}).encode(), b"")

    def test_copy_without_a_package_only_reports(self):
        with mock.patch.object(up, "package_kind", return_value=None):
            state = self.run_main("install")
        self.assertEqual((state["state"], state["installable"],
                          self.installed), ("available", False, []))

    def test_failed_install_can_be_retried(self):
        with mock.patch.object(up, "run_installer",
                               side_effect=up.UpdateError("no")):
            state = self.run_main("install")
        self.assertEqual((state["state"], state["error"], state["version"],
                          state["installable"]),
                         ("error", "no", "99.0.0", True))

    def test_only_https(self):
        with self.assertRaises(up.UpdateError):
            up.HttpsOnly().redirect_request(None, None, 302, "", {},
                                            "http://example.com/")

    def test_shipped_key_is_readable(self):
        r = subprocess.run(["openssl", "pkey", "-pubin", "-noout", "-text"],
                           input=SHIPPED_KEY, capture_output=True, text=True)
        self.assertIn("ED25519", r.stdout.upper())


if __name__ == "__main__":
    unittest.main()
