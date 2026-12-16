#!/usr/bin/env python3
"""Write and sign latest.json, which the updater reads. Used by the release job.

    scripts/make_manifest.py <folder with the packages> <notes.md> <key.pem>
"""
import glob
import hashlib
import importlib.util
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import frostbyte_common as fb  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "updater", os.path.join(ROOT, "update", "frostbyte-update.py"))
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


def make(folder, notes, key, version=fb.FROSTBYTE_VERSION):
    files = {}
    for kind, pattern in (("deb", "*.deb"), ("rpm", "*.noarch.rpm"),
                          ("pacman", "*.pkg.tar.zst")):
        found = glob.glob(os.path.join(folder, pattern))
        if len(found) != 1:
            sys.exit(f"expected one {pattern}, found {found}")
        with open(found[0], "rb") as fh:
            data = fh.read()
        files[kind] = {"name": os.path.basename(found[0]), "size": len(data),
                       "sha256": hashlib.sha256(data).hexdigest()}
    path = os.path.join(folder, "latest.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"app": "frostbyte", "version": version,
                   "notes": notes.strip(), "files": files}, fh, indent=2)
    subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", key, "-rawin",
                    "-in", path, "-out", path + ".sig"], check=True)
    return path


if __name__ == "__main__":
    with open(sys.argv[2], encoding="utf-8") as fh:
        made = make(sys.argv[1], fh.read(), sys.argv[3])
    # Fails if the key isn't the one installed copies trust.
    with open(made, "rb") as fh, open(made + ".sig", "rb") as sig:
        print("signed", updater.read_manifest(fh.read(), sig.read())["version"])
