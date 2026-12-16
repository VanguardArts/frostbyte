"""Package script tests: driver-setup against a throwaway DKMS tree, and the
Debian scripts with stand-in commands. Nothing on the system is changed."""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETUP = os.path.join(ROOT, "packaging", "driver-setup")
NAME, VER = "acer-wmi-linuwu", "7.3.0.1"
KERNEL, ARCH = os.uname().release, os.uname().machine


def can_fake_root():
    return shutil.which("dkms") and shutil.which("unshare") and \
        subprocess.run(["unshare", "-r", "true"],
                       capture_output=True).returncode == 0


@unittest.skipUnless(can_fake_root(), "needs dkms and user namespaces")
class DriverSetup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree, self.src, self.inst = (
            os.path.join(tmp.name, d) for d in ("tree", "src", "inst"))
        for d in (self.tree, self.src, self.inst):
            os.mkdir(d)
        self.log = os.path.join(tmp.name, "log")

    def run_setup(self, action):
        env = dict(os.environ, FROSTBYTE_DKMS_TREE=self.tree,
                   FROSTBYTE_DKMS_SRC=self.src, FROSTBYTE_NO_MODPROBE="1",
                   FROSTBYTE_DRIVER_LOG=self.log,
                   FROSTBYTE_DKMS_OPTS=f"--dkmstree {self.tree} "
                   f"--sourcetree {self.src} --installtree {self.inst}")
        return subprocess.run(["unshare", "-r", SETUP, action], env=env,
                              capture_output=True, text=True, timeout=110)

    def installed(self, ver):
        """Lay out a version the way DKMS does after a normal install."""
        src = os.path.join(self.src, f"{NAME}-{ver}")
        os.mkdir(src)
        with open(os.path.join(src, "dkms.conf"), "w") as fh:
            fh.write(f'PACKAGE_NAME="{NAME}"\nPACKAGE_VERSION="{ver}"\n'
                     'BUILT_MODULE_NAME[0]="acer-wmi"\nMAKE[0]="false"\n'
                     'DEST_MODULE_LOCATION[0]='
                     '"/kernel/drivers/platform/x86"\n')
        base = os.path.join(self.tree, NAME, ver)
        mod = os.path.join(base, KERNEL, ARCH, "module")
        os.makedirs(mod)
        os.symlink(src, os.path.join(base, "source"))
        link = os.path.join(self.tree, NAME, f"kernel-{KERNEL}-{ARCH}")
        if not os.path.lexists(link):
            os.symlink(f"{ver}/{KERNEL}/{ARCH}", link)
        open(os.path.join(mod, "acer-wmi.ko"), "w").close()
        return src

    def registered(self):
        path = os.path.join(self.tree, NAME)
        return sorted(d for d in os.listdir(path) if d[0].isdigit()) \
            if os.path.isdir(path) else []

    def test_remove_unregisters_and_can_be_repeated(self):
        src = self.installed(VER)
        for _ in range(2):
            self.assertEqual(self.run_setup("remove").returncode, 0)
            self.assertEqual(self.registered(), [])
        self.assertTrue(os.path.isdir(src), "source belongs to the package")

    def test_remove_cleans_up_after_old_packages(self):
        shutil.rmtree(self.installed(VER))
        r = self.run_setup("remove")
        self.assertEqual((r.returncode, self.registered()), (0, []), r.stderr)
        self.assertEqual(os.listdir(self.src), [])

    def test_install_accepts_an_already_installed_driver(self):
        self.installed(VER)
        dest = os.path.join(self.inst, KERNEL, "updates", "dkms")
        os.makedirs(dest)
        open(os.path.join(dest, "acer-wmi.ko"), "w").close()
        r = self.run_setup("install")
        with open(self.log) as fh:
            self.assertEqual((r.returncode, r.stderr), (0, ""), fh.read())
        self.assertEqual(self.registered(), [VER])

    def test_install_reports_failure_and_drops_old_versions(self):
        shutil.rmtree(self.installed("7.0.0.1"))
        self.installed(VER)
        shutil.rmtree(os.path.join(self.tree, NAME, VER))
        r = self.run_setup("install")       # MAKE is "false": can't build
        self.assertEqual(r.returncode, 1)
        self.assertIn("WARNING", r.stderr)
        self.assertNotIn("7.0.0.1", self.registered())


@unittest.skipUnless(shutil.which("dpkg"), "needs dpkg")
class DebianScripts(unittest.TestCase):
    def run_script(self, script, *args, driver=0, enabled=True):
        """Run a maintainer script; return (output, commands it called)."""
        with tempfile.TemporaryDirectory() as tmp:
            calls = os.path.join(tmp, "calls")
            open(calls, "w").close()
            stubs = {"systemctl": f'[ "$1" = is-enabled ] && exit '
                                  f'{0 if enabled else 1}',
                     "driver-setup": f"exit {driver}",
                     "rm": "", "cp": "", "mkdir": ""}
            for name, body in stubs.items():
                path = os.path.join(tmp, name)
                with open(path, "w") as fh:
                    fh.write(f'#!/bin/sh\necho "{name} $*" >> {calls}\n{body}\n')
                os.chmod(path, 0o755)
            with open(os.path.join(ROOT, "packaging", "debian", script)) as fh:
                text = fh.read().replace("/usr/lib/frostbyte/driver-setup",
                                         f"{tmp}/driver-setup")
            r = subprocess.run(
                ["sh", "-c", text, script, *args], capture_output=True,
                text=True, env=dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}"))
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(calls) as fh:
                return r.stdout, fh.read()

    def test_fresh_install_enables_services(self):
        out, calls = self.run_script("postinst", "configure")
        self.assertIn("enable --now frostbyte-daemon", calls)
        self.assertIn("FrostByte installed.", out)

    def test_driver_failure_is_not_reported_as_success(self):
        out, _ = self.run_script("postinst", "configure", driver=1)
        self.assertIn("WITHOUT a working fan driver", out)

    def test_upgrade_from_old_package_enables_services(self):
        _, calls = self.run_script("postinst", "configure", "1.7.0-1",
                                   enabled=False)
        self.assertIn("enable --now frostbyte-daemon", calls)

    def test_later_upgrades_respect_disabled_services(self):
        _, calls = self.run_script("postinst", "configure", "1.7.1-1")
        self.assertIn("restart frostbyte-daemon", calls)
        _, calls = self.run_script("postinst", "configure", "1.7.1-1",
                                   enabled=False)
        self.assertNotIn("enable --now", calls)
        self.assertNotIn("restart", calls)

    def test_driver_is_removed_on_uninstall_but_not_on_upgrade(self):
        self.assertIn("driver-setup remove",
                      self.run_script("prerm", "remove")[1])
        calls = self.run_script("prerm", "upgrade", "1.7.2-1")[1]
        self.assertNotIn("driver-setup", calls)
        self.assertNotIn("disable", calls)
        self.assertIn("stop frostbyte-daemon", calls)


if __name__ == "__main__":
    unittest.main()
