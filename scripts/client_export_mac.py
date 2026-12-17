#!/usr/bin/env python3
"""Pull every client's file from the hosted portal onto this Mac (read-only copy).

    python3 scripts/client_export_mac.py init       # once: make this Mac's key
    python3 scripts/client_export_mac.py run        # fetch now (launchd runs this nightly)

The portal stays the original. Each run replaces ~/MT Legal Clients/ with a
fresh copy, one folder per client; anything saved into it by hand is lost at
the next run. If a run fails, the previous copy stays as it was.

The key file (~/Library/Application Support/MT Legal Export/key.json) is the
only thing that can request or read an export: keep it on this Mac only, with
FileVault on. Setup and revoking: docs/CLIENT_EXPORT_MAC.md.

Needs only Python 3 and the `cryptography` and `requests` packages; it does
not load the app or its settings.
"""

import argparse
import json
import os
import secrets
import shutil
import stat
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import export_crypto  # noqa: E402  (imports only `cryptography`)

DEFAULT_URL = "https://portal.midtennlegal.com"
DEFAULT_DEST = Path.home() / "MT Legal Clients"
KEY_DIR = Path.home() / "Library" / "Application Support" / "MT Legal Export"
KEY_FILE = KEY_DIR / "key.json"
ROUTE = "/export/client-files"


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


# ── Keys ─────────────────────────────────────────────────────────────────────

def init(key_file: Path, force: bool = False) -> str:
    if key_file.exists() and not force:
        key = export_crypto.load_key_file(key_file.read_text())
        print(f"A key already exists at {key_file}. (Use --force to replace it; "
              "the old one then stops working once Render has the new setting.)")
    else:
        key = export_crypto.new_key_file()
        key_file.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(key_file.parent, 0o700)
        fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(key, fh)
        print(f"New key saved to {key_file} (readable by you only).")
    setting = export_crypto.public_setting(key)
    print("\nAdd this to the portal's environment on Render, then redeploy:\n")
    print(f"CLIENT_EXPORT_PUBLIC_KEY={setting}\n")
    return setting


def load_key(key_file: Path) -> dict:
    if not key_file.exists():
        raise SystemExit(f"No key at {key_file}. Run `init` first.")
    mode = stat.S_IMODE(key_file.stat().st_mode)
    if os.name != "nt" and mode & 0o077:     # Windows has no such modes (tests)
        raise SystemExit(f"{key_file} is readable by other users (mode {oct(mode)}). "
                         f"Fix with: chmod 600 \"{key_file}\"")
    return export_crypto.load_key_file(key_file.read_text())


# ── Fetch, decrypt, unpack ───────────────────────────────────────────────────

def fetch(url: str, key: dict, out_fh) -> int:
    """Request an export and decrypt it into `out_fh`. Returns its size."""
    import requests
    ts, nonce = str(int(time.time())), secrets.token_urlsafe(24)
    headers = {"X-Export-Timestamp": ts, "X-Export-Nonce": nonce,
               "X-Export-Signature": export_crypto.sign_request(key, ts, nonce),
               "User-Agent": "mt-legal-client-export/1"}
    with requests.post(url.rstrip("/") + ROUTE, headers=headers, stream=True,
                       timeout=(30, 1800)) as resp:   # the server zips everything before the first byte
        if resp.status_code == 429:
            raise SystemExit("The portal says an export ran in the last 10 minutes. Try later.")
        if resp.status_code == 404:
            raise SystemExit("The portal refused the request (404). Check that "
                             "CLIENT_EXPORT_PUBLIC_KEY on Render matches this Mac's key "
                             "(`init` prints it) and that this Mac's clock is right.")
        resp.raise_for_status()
        resp.raw.decode_content = True
        return export_crypto.decrypt_stream(resp.raw.read, key, out_fh)


def _make_read_only(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for f in filenames:
            os.chmod(os.path.join(dirpath, f), 0o400)
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        os.chmod(dirpath, 0o500)


def _make_writable(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        os.chmod(dirpath, 0o700)
        for f in filenames:
            os.chmod(os.path.join(dirpath, f), 0o600)


def _remove(path: Path) -> None:
    if path.exists():
        _make_writable(path)
        shutil.rmtree(path)


def unpack(zip_path: Path, dest: Path) -> int:
    """Unpack into a fresh folder next to `dest`, then swap it in. Returns the
    number of files. The previous copy is removed only after the swap."""
    dest = dest.expanduser()
    incoming = dest.with_name(dest.name + ".incoming")
    previous = dest.with_name(dest.name + ".previous")
    _remove(incoming)
    incoming.mkdir(parents=True)
    root = incoming.resolve()
    n = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            target = (incoming / info.filename).resolve()
            if target != root and root not in target.parents:
                _remove(incoming)
                raise SystemExit(f"Refusing unsafe path in export: {info.filename}")
        z.extractall(incoming)
        n = sum(1 for i in z.infolist() if not i.is_dir())
    _make_read_only(incoming)
    _remove(previous)
    if dest.exists():
        dest.rename(previous)
    incoming.rename(dest)
    _remove(previous)
    return n


def run(url: str, dest: Path, key_file: Path) -> int:
    key = load_key(key_file)
    log(f"Requesting export from {url}")
    with tempfile.TemporaryDirectory(prefix="mtl-export-") as tmp:
        zip_path = Path(tmp) / "export.zip"
        with open(zip_path, "wb") as fh:
            size = fetch(url, key, fh)
        log(f"Received and decrypted {size:,} bytes")
        n = unpack(zip_path, dest)
    log(f"Done: {n} files in {dest}")
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--key", type=Path, default=KEY_FILE, help="key file (default: %(default)s)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="make this Mac's key and print the Render setting")
    i.add_argument("--force", action="store_true", help="replace an existing key")
    r = sub.add_parser("run", help="fetch and unpack an export now")
    r.add_argument("--url", default=os.getenv("MTL_PORTAL_URL", DEFAULT_URL))
    r.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    args = ap.parse_args()
    if args.cmd == "init":
        init(args.key, args.force)
    else:
        try:
            run(args.url, args.dest, args.key)
        except SystemExit:
            raise
        except Exception as exc:
            log(f"Export failed: {exc}. The previous copy is unchanged.")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
