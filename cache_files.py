import hashlib
import tempfile
from pathlib import Path

from filelock import FileLock


def read_cache(path: Path):
    if not path.parent.exists(): return None
    with FileLock(str(path) + ".lock"):
        return path.read_bytes() if path.is_file() else None


def write_cache(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + ".lock"), tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_bytes(data)
        temporary.replace(path)


def publish(source: Path, destination: Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(destination) + ".lock"):
        if destination.exists(): source.unlink()
        else: source.replace(destination)
    return destination


def store_bitcode(source: Path, directory: Path):
    with source.open("rb") as stream: digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return publish(source, directory / f"{digest}.bc")
