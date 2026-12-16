#!/usr/bin/env python3
"""CI only, in a throwaway container: install a package exactly the way the
updater does, then check that the updater recognises how it was installed.

    tests/install_command.py rpm|pacman <package>
"""
import importlib.util
import os
import subprocess
import sys

if not os.path.exists("/.dockerenv") and \
        not os.path.exists("/run/.containerenv"):
    sys.exit("this installs packages; run it in a container")


def load(folder, path):
    sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location("updater", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


kind, package = sys.argv[1:]
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
updater = load(os.path.join(root, "common"),
               os.path.join(root, "update", "frostbyte-update.py"))
subprocess.run(updater.install_command(kind, os.path.abspath(package)),
               check=True)
installed = load("/usr/lib/frostbyte", "/usr/lib/frostbyte/frostbyte-update.py")
assert installed.package_kind() == kind, installed.package_kind()
assert installed.signature_ok(b"x", b"y") is False      # openssl is there
print("OK: installed and recognised as", kind)
