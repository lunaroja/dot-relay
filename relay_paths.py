"""Resolve private runtime paths independently of the source checkout."""

import json
import os
from pathlib import Path
import stat


def runtime_directory() -> Path:
    default = Path.home() / "Library" / "Application Support" / "Dot Voice Relay"
    directory = Path(os.environ.get("DOT_RELAY_RUNTIME_DIR", default)).expanduser()
    if not directory.is_absolute():
        raise ValueError("DOT_RELAY_RUNTIME_DIR must be an absolute path")
    directory = directory.resolve()
    source = Path(__file__).resolve().parent
    if directory == source or source in directory.parents:
        raise ValueError("Keep the private runtime outside the source checkout")
    return directory


def private_runtime(*, create: bool = False) -> Path:
    directory = runtime_directory()
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = directory.stat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError("The runtime directory must be private to the relay owner")
    return directory


def read_enrollment(runtime: Path) -> dict:
    config = runtime / "enrollment.json"
    metadata = config.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError("The enrollment file must be private to the relay owner")
    with config.open() as stream:
        return json.load(stream)


def application_path(variable: str, default: Path) -> Path:
    path = Path(os.environ.get(variable, default)).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{variable} must be an absolute path")
    return path
