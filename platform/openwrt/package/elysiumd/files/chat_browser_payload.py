"""Verify the browser engine's pinned file tree independently of archive metadata."""
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tarfile
from pathlib import Path, PurePosixPath

MAX_SIZE = 480 * 1024 * 1024


def checksum(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda:stream.read(1024*1024),b""):
        digest.update(chunk)
    return digest.hexdigest()


def tree(entries):
    digest = hashlib.sha256()
    for name, executable, size, file_hash in sorted(entries):
        digest.update(json.dumps([name, executable, size, file_hash], ensure_ascii=True, separators=(",",":")).encode()+b"\n")
    return digest.hexdigest()


def installed(root):
    entries = []
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ValueError("Unexpected browser filesystem entry")
        with path.open("rb") as source:
            entries.append((path.relative_to(root).as_posix(), bool(mode & 0o111), path.stat().st_size, checksum(source)))
    return tree(entries)


def inspect_archive(archive, target=None):
    entries, names, total = [], set(), 0
    # Stream through a bounded, uncompressed regular tar. No links, devices or absolute names.
    with tarfile.open(archive,"r|") as tar:
        for entry in tar:
            name = entry.name
            pieces = PurePosixPath(name).parts
            if (not pieces or pieces[0] != "firefox" or len(name)>512 or os.path.isabs(name)
                or any(p in ("..",".","") for p in name.rstrip("/").split("/"))
                or "\\" in name or ":" in name or len(names)>3000 or name in names):
                raise ValueError("Invalid browser component path")
            names.add(name)
            if entry.isdir():
                continue
            if len(pieces)<2 or not entry.isfile() or entry.size<0 or entry.size > MAX_SIZE-total:
                raise ValueError("Invalid browser component entry")
            total += entry.size
            relative = "/".join(pieces[1:])
            executable = bool(entry.mode & 0o111)
            source = tar.extractfile(entry)
            if target is None:
                digest = checksum(source)
            else:
                path = target / relative
                path.parent.mkdir(mode=0o755, parents=True,exist_ok=True)
                with path.open("xb") as output:
                    shutil.copyfileobj(source,output,length=1024*1024)
                path.chmod(0o555 if executable else 0o444)
                with path.open("rb") as stream:
                    digest = checksum(stream)
            entries.append((relative, executable, entry.size, digest))
    return tree(entries)


if __name__ == "__main__":
    action, path = sys.argv[1:3]
    if action == "fingerprint":
        print(installed(Path(path)))
    elif action == "install":
        manifest = json.loads(Path(sys.argv[3]).read_bytes())
        root = Path(sys.argv[4])
        destination = root/manifest["engineTree"]
        # Root-owned volume: only this offline installer may write it.
        if destination.exists():
            try:
                if installed(destination)==manifest["engineTree"]:
                    sys.exit(0)
            except (OSError,ValueError):
                pass
        temp = root/".browser-incoming"
        stale = root/".browser-previous"
        if temp.exists():
            shutil.rmtree(temp)
        temp.mkdir(mode=0o755)
        try:
            if inspect_archive(path,temp) != manifest["engineTree"]:
                raise ValueError("Browser engine fingerprint mismatch")
            if stale.exists():
                shutil.rmtree(stale)
            if destination.exists():
                os.replace(destination,stale)
            os.replace(temp,destination)
            if stale.exists():
                shutil.rmtree(stale)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
