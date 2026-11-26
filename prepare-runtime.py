#!/usr/bin/env python3
"""Prepare Dot Relay's private runtime without starting the relay."""

import argparse
from hashlib import file_digest
from pathlib import Path
import shutil
import subprocess
import sys

from relay_paths import private_runtime


ROOT = Path(__file__).resolve().parent
ASSETS = {
    "kokoro-original-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    args = parser.parse_args()

    root = private_runtime(create=True)

    for name, expected in ASSETS.items():
        source = args.assets / name
        with source.open("rb") as model:
            if file_digest(model, "sha256").hexdigest() != expected:
                raise ValueError(f"Voice asset hash mismatch: {name}")
        destination = root / name
        if source.resolve() != destination.resolve():
            shutil.copyfile(source, destination)
    subprocess.run([
        "/usr/bin/swiftc", "-parse-as-library", str(ROOT / "transcribe_pcm.swift"),
        "-o", str(root / "transcribe_pcm"),
    ], check=True)
    py = root / "venv" / "bin" / "python"
    if not py.exists():
        subprocess.run([
            sys.executable, "-m", "venv", str(root / "venv"),
        ], check=True)
    subprocess.run([str(py), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")], check=True)

    print("Prepared the private runtime. Complete enrollment before running the relay.")


if __name__ == "__main__":
    main()
