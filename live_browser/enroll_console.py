"""Present a temporary authenticated console for the isolated browser only."""
import argparse
import base64
import http.client
import os
from pathlib import Path
import secrets
import select
import sys
import tempfile
import struct
import subprocess
import time
from urllib.parse import urlencode

DOCKER = ["docker", "--context", "colima"]
CONTAINER = "jarvis-live-enrollment"


def run(*args):
    return subprocess.check_output([*DOCKER, *args], text=True).strip()


def probe(port, token):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    path = "/websockify" + ("?" + urlencode({"token": token}) if token else "")
    conn.request("GET", path, headers={
        "Connection": "Upgrade", "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(secrets.token_bytes(16)).decode(),
        "Sec-WebSocket-Protocol": "binary",
    })
    response = conn.getresponse()
    if response.status != 101:
        response.read(500)
    status = response.status
    conn.close()
    return status


def enroll(profile, root):
    html = root / "Open Dot sign-in.html"
    token = secrets.token_hex(32)
    run("volume", "create", "jarvis-live-profile")
    run("run", "-d", "--name", CONTAINER, "--init", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--security-opt", f"seccomp={profile}",
        "--shm-size", "256m", "--mount", "type=volume,src=jarvis-live-profile,dst=/profile",
        "--publish", "127.0.0.1::6080", "jarvis-live-browser:pilot", "sleep", "3600")
    child = None
    try:
        endpoint = run("port", CONTAINER, "6080/tcp")
        address, port = endpoint.rsplit(":", 1)
        if address != "127.0.0.1":
            raise RuntimeError("Browser console has a non-loopback binding")
        child = subprocess.Popen(
            [*DOCKER, "exec", "-i", CONTAINER, "timeout", "1800", "/app/desktop", "--enroll"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        child.stdin.write(token.encode() + b"\n")
        child.stdin.flush()
        if child.stdout.read(5) != b"W\x00\x00\x00\x00":
            raise RuntimeError("Browser enrollment failed to start")
        failures = set()
        for _ in range(60):
            try:
                good = probe(int(port), token)
                failures.add(str(good))
                if good == 101:
                    for unauthorized in ("", "wrong-token"):
                        try:
                            bad = probe(int(port), unauthorized)
                        except http.client.RemoteDisconnected:
                            continue
                        if bad == 101:
                            raise RuntimeError("Browser console accepted an unauthorized request")
                    break
            except OSError as error:
                failures.add(type(error).__name__)
            time.sleep(0.2)
        else:
            raise RuntimeError("Browser enrollment console is unavailable: " + ", ".join(sorted(failures)))
        query = urlencode({"autoconnect": "1", "resize": "scale", "path": "websockify?token=" + token})
        address = f"http://127.0.0.1:{port}/vnc.html?{query}"
        with os.fdopen(os.open(html, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as page:
            page.write(f'<meta http-equiv="refresh" content="0;url={address}"><title>Dot browser sign-in</title>')
        print(f"Private sign-in launcher ready at {html} (console access expires in 30 minutes).", flush=True)
        deadline = time.monotonic() + 1740
        while time.monotonic() < deadline:
            print("Enter 'verify' when the intended Dot page is open, or 'quit' to close.", flush=True)
            readable, _, _ = select.select([sys.stdin], [], [], max(0, deadline - time.monotonic()))
            if not readable:
                break
            line = sys.stdin.readline()
            if not line:
                break
            action = line.strip()
            if action == "quit":
                break
            if action != "verify":
                continue
            child.stdin.write(b"R" + struct.pack("!I", 0))
            child.stdin.flush()
            reply = child.stdout.read(5)
            if reply == b"V\x00\x00\x00\x00":
                print("The exact Dot page and its call control are enrolled.", flush=True)
                break
            if reply != b"F\x00\x00\x00\x00":
                raise RuntimeError("Browser enrollment exited")
            print("The browser is not on a Dot conversation with its call control available.", flush=True)
    finally:
        html.unlink(missing_ok=True)
        if child is not None and child.stdin is not None:
            child.stdin.close()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.terminate()
        run("rm", "-f", CONTAINER)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", type=Path)
    profile = parser.parse_args().profile.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="dot-sign-in-") as directory:
        enroll(profile, Path(directory))
