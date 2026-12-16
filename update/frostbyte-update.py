#!/usr/bin/env python3
#
# FrostByte - Open-source fan & thermal control for Acer Nitro/Predator laptops
# Copyright (C) 2026 FrostByte contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
"""frostbyte-update - install newer FrostByte releases from GitHub.

    frostbyte-update.py check      look for a newer release
    frostbyte-update.py install    the same, then install it
    frostbyte-update.py auto       install, but only if the user chose
                                   automatic updates (run by the timer)

Runs as root in its own systemd service, frostbyte-update@<action>, because
installing a package restarts the daemon. Progress goes to UPDATE_STATE_PATH,
which the daemon shows to the GUI and frostctl.

Trust: every release carries latest.json, which names the version and the
SHA-256 of each package, and an Ed25519 signature of it. The signature is
checked before anything in the file is used, and the package before it is
given to the package manager. A version that isn't newer is never installed.
"""

import fcntl
import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import frostbyte_common as fb  # noqa: E402

RELEASES = fb.RELEASES_URL
PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAaQdj6R2nhHaNeQyeLF9t76R53IhDN4LTGkjKZvp9atY=
-----END PUBLIC KEY-----
"""
LOCK_PATH = "/run/frostbyte-update.lock"
CACHE_DIR = "/var/cache"
MAX_MANIFEST = 256 * 1024
MAX_PACKAGE = 100 * 1024 * 1024

# How each kind of package is recognised and installed. The packages aren't
# signed for the package manager; the signed manifest vouches for them.
OWNER_QUERY = {
    "deb": ["dpkg-query", "-S"],
    "rpm": ["rpm", "-qf"],
    "pacman": ["pacman", "-Qo"],
}

log = logging.getLogger("frostbyte-update")


class UpdateError(Exception):
    """Something went wrong; the text is shown to the user."""


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise UpdateError("the download was redirected to an unsafe address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit, progress=None):
    """Download an https URL and return its bytes."""
    req = urllib.request.Request(url, headers={"User-Agent": "frostbyte"})
    data = bytearray()
    try:
        with urllib.request.build_opener(HttpsOnly).open(req, timeout=30) as r:
            while chunk := r.read(65536):
                data += chunk
                if len(data) > limit:
                    raise UpdateError("the download is larger than expected")
                if progress:
                    progress(len(data))
    except (OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise UpdateError(f"couldn't download the update: {reason}") from exc
    return bytes(data)


def signature_ok(data, signature):
    with tempfile.TemporaryDirectory() as tmp:
        paths = {}
        for name, content in (("key", PUBLIC_KEY.encode()), ("data", data),
                              ("sig", signature)):
            paths[name] = os.path.join(tmp, name)
            with open(paths[name], "wb") as fh:
                fh.write(content)
        try:
            return subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey",
                 paths["key"], "-rawin", "-in", paths["data"], "-sigfile",
                 paths["sig"]], capture_output=True).returncode == 0
        except FileNotFoundError:
            raise UpdateError("openssl is needed to check updates") from None


def version_tuple(text):
    if not isinstance(text, str) or \
            not re.fullmatch(r"\d{1,6}\.\d{1,6}\.\d{1,6}", text):
        raise UpdateError(f"not a version number: {text!r}")
    return tuple(map(int, text.split(".")))


def read_manifest(data, signature):
    """Return the checked contents of latest.json, or raise UpdateError."""
    if not signature_ok(data, signature):
        raise UpdateError("the release isn't signed with FrostByte's key")
    try:
        manifest = json.loads(data)
        if manifest["app"] != "frostbyte":
            raise UpdateError("the release information is for another app")
        version_tuple(manifest["version"])
        for entry in manifest["files"].values():
            if not re.fullmatch(r"[\w.+~-]+", entry["name"]) or \
                    entry["name"].startswith(("-", ".")) or \
                    not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) or \
                    not 0 < entry["size"] <= MAX_PACKAGE:
                raise ValueError(entry)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise UpdateError(f"the release information is damaged: {exc}") from exc
    return manifest


def latest():
    base = f"{RELEASES}/latest/download/latest.json"
    return read_manifest(fetch(base, MAX_MANIFEST), fetch(base + ".sig", 1024))


def package_kind():
    """"deb", "rpm" or "pacman"; None if no package manager owns us."""
    for kind, query in OWNER_QUERY.items():
        try:
            if subprocess.run([*query, os.path.abspath(__file__)],
                              capture_output=True).returncode == 0:
                return kind
        except OSError:
            continue
    return None


def install_command(kind, path):
    if kind == "deb":
        return ["apt-get", "install", "-y", "--no-remove",
                "-o", "DPkg::Lock::Timeout=600",
                "-o", "Dpkg::Options::=--force-confold", path]
    if kind == "pacman":
        return ["pacman", "-U", "--noconfirm", path]
    if os.path.exists("/usr/bin/zypper"):
        return ["zypper", "--non-interactive", "install",
                "--allow-unsigned-rpm", path]
    return ["dnf", "install", "-y", path]


def run_installer(kind, path):
    command = install_command(kind, path)
    if os.path.isdir("/run/systemd/system"):    # don't sleep halfway through
        command = ["systemd-inhibit", "--what=shutdown:sleep", "--who=FrostByte",
                   "--why=Installing an update", *command]
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive",
               NEEDRESTART_SUSPEND="1", LC_ALL="C.UTF-8")
    r = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log.info("%s\n%s", " ".join(command), r.stdout)
    if r.returncode:
        raise UpdateError("the package manager couldn't install the update; see "
                          "journalctl -u 'frostbyte-update@*'")


def wait_for_daemon(version, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if fb.request({"cmd": "ping"}, timeout=2)["version"] == version:
                return
        except fb.DaemonError:
            pass
        time.sleep(1)
    raise UpdateError(f"{version} was installed, but its service didn't start")


def download(manifest, kind, folder):
    """Fetch and check the package; returns its path."""
    version, entry = manifest["version"], manifest["files"][kind]
    last = [0.0]

    def progress(done):
        if time.monotonic() - last[0] > .5:
            last[0] = time.monotonic()
            fb.write_update_state("downloading", version=version,
                                  progress=round(done / entry["size"], 2))
    data = fetch(f"{RELEASES}/download/v{version}/{entry['name']}",
                 entry["size"], progress)
    if len(data) != entry["size"] or \
            hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise UpdateError("the downloaded package is damaged or was changed")
    path = os.path.join(folder, entry["name"])
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def update(install):
    """Check for a newer release, and install it if asked to."""
    fb.write_update_state("checking")
    manifest = latest()
    version, kind = manifest["version"], package_kind()
    if version_tuple(version) <= version_tuple(fb.FROSTBYTE_VERSION):
        log.info("%s is up to date", fb.FROSTBYTE_VERSION)
        fb.write_update_state("current")
        return
    about = {"version": version, "notes": str(manifest.get("notes", ""))[:4000],
             "installable": kind in manifest["files"]}
    log.info("%s is available", version)
    if not install or not about["installable"]:
        fb.write_update_state("available", **about)
        return
    try:
        # Only root can write here, so the checked file can't be swapped.
        with tempfile.TemporaryDirectory(prefix="frostbyte-update-",
                                         dir=CACHE_DIR) as folder:
            os.chmod(folder, 0o755)     # apt reads it as another user
            path = download(manifest, kind, folder)
            fb.write_update_state("installing", version=version)
            run_installer(kind, path)
        wait_for_daemon(version)
    except UpdateError as exc:
        fb.write_update_state("error", error=str(exc), **about)
        raise
    log.info("updated from %s to %s", fb.FROSTBYTE_VERSION, version)
    fb.write_update_state("updated", version=version)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if action not in ("check", "install", "auto"):
        sys.exit("usage: frostbyte-update.py check|install|auto")
    if action == "auto" and fb.read_update_mode() != "auto":
        return
    with open(LOCK_PATH, "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another update check is running")
        try:
            update(install=action != "check")
        except UpdateError as exc:
            if fb.read_update_state().get("state") != "error":
                fb.write_update_state("error", error=str(exc))
            sys.exit(f"update failed: {exc}")
        except Exception:
            fb.write_update_state("error", error="unexpected problem; see "
                                  "journalctl -u 'frostbyte-update@*'")
            raise


if __name__ == "__main__":
    main()
