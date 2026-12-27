"""Fetch the public Chinook SQLite database (pinned release, checksum verified).

Source: https://github.com/lerocha/chinook-database (MIT-style license,
Copyright (c) 2008-2024 Luis Rocha). The database is not committed to this repo.
"""
import hashlib
import sys
import urllib.request
from pathlib import Path

VERSION = "v1.4.5"
URL = f"https://github.com/lerocha/chinook-database/releases/download/{VERSION}/Chinook_Sqlite.sqlite"
SIZE = 1067008
SHA256 = "bdf635be69850bd3be09c9a2dbeef7ddfb80036bd3ef3381383cd03b61e4a61a"
DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "chinook" / "Chinook_Sqlite.sqlite"


def sha256_of(data):
    return hashlib.sha256(data).hexdigest()


def verify(path):
    """True when the file at path is exactly the pinned release asset."""
    path = Path(path)
    return path.is_file() and path.stat().st_size == SIZE and sha256_of(path.read_bytes()) == SHA256


def download(path=DEFAULT_PATH, url=URL):
    path = Path(path)
    if verify(path):
        return path
    with urllib.request.urlopen(url, timeout=60) as response:
        data = response.read(SIZE + 1)
    digest = sha256_of(data)
    if len(data) != SIZE or digest != SHA256:
        raise RuntimeError(f"Checksum mismatch: got {len(data)} bytes, sha256 {digest}; expected {SIZE} bytes, {SHA256}")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)
    return path


if __name__ == "__main__":
    try:
        target = download()
    except Exception as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"Chinook {VERSION} ready and verified: data/chinook/{target.name}")
