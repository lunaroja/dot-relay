"""Private stdio bridge to Chromium's ordinary microphone and speaker devices."""
import json
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import ExitStack, suppress
from urllib.parse import urlsplit

PCM = ["--raw", "--rate=16000", "--channels=1", "--format=s16le", "--latency-msec=60"]
FRAME_SIZE = 3200
MAX_PACKET = 16384
START_LABELS = ["Start call"]
END_LABELS = ["Hang up", "End call"]
ENROLLMENT = Path("/profile/.dot-call-page")
CALL_CONTROLS = r"""
const [origin, path, action, starts, ends] = arguments;
if (location.origin !== origin || location.pathname.replace(/\/$/, "") !== path)
    return {state: "wrong-page"};
if (document.visibilityState !== "visible") return {state: "hidden"};
const buttons = [...document.querySelectorAll("button")].filter(
    button => button.getClientRects().length && !button.disabled &&
        button.getAttribute("aria-disabled") !== "true");
const label = b => (b.getAttribute("aria-label") || b.textContent || "").trim();
const start = buttons.filter(b => starts.includes(label(b)));
const end = buttons.filter(b => ends.includes(label(b))
    || (starts.includes(label(b)) && b.getAttribute("aria-pressed") === "true"));
if (start.length > 1 || end.length > 1) return {state: "ambiguous"};
if (end.length === 1) return {state: "active", button: end[0]};
if (start.length === 1) return {state: "ready", button: start[0]};
if (action === "prepare") {
    const open = buttons.filter(b => /^open .+[’']s profile$/i.test(label(b))
        && b.getAttribute("aria-expanded") !== "true");
    if (open.length === 1) return {state: "profile", button: open[0]};
}
return {state: "missing"};
"""
OUTPUT_LOCK = threading.Lock()


def write_packet(kind, data=b""):
    with OUTPUT_LOCK:
        sys.stdout.buffer.write(kind + struct.pack("!I", len(data)) + data)
        sys.stdout.buffer.flush()


def pulse(*args):
    return subprocess.check_output(["pactl", *args], text=True, stderr=subprocess.DEVNULL)


def wait_for(check, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.1)
    raise TimeoutError


class Browser:
    ELEMENT = "element-6066-11e4-a52e-4f735466cecf"

    def __init__(self, url, fixture=False, enroll=False):
        self.fixture = fixture
        self.origin = "http://127.0.0.1:8764" if fixture else "https://chatgpt.com"
        self.endpoint = "http://127.0.0.1:9515"
        self.session = None
        if fixture:
            if set(os.listdir("/sys/class/net")) != {"lo"} or url != self.origin + "/dots/fixture":
                raise ValueError("Fixtures require a network-disabled container")
        self.url = None
        self.path = None
        if enroll:
            self.url = self.origin + "/dots"
        else:
            self.set_target(url)

    def set_target(self, url):
        parsed = urlsplit(url)
        path = parsed.path.rstrip("/")
        if (f"{parsed.scheme}://{parsed.netloc}" != self.origin
                or not path.startswith("/dots/") or path.count("/") != 2
                or path == "/dots/home" or not path.split("/")[-1]
                or parsed.query or parsed.fragment):
            raise ValueError("Open the exact conversation page for the enrolled Dot")
        self.url = url
        self.path = path

    def request(self, path, payload=None, method=None):
        request = urllib.request.Request(
            self.endpoint + path, data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type": "application/json"}, method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=4) as response:
                return json.load(response)["value"]
        except urllib.error.HTTPError as exc:
            if self.fixture:
                result = json.loads(exc.read())["value"]
                print("Offline driver error:", result.get("error"), result.get("message"), file=sys.stderr)
            raise RuntimeError("Chromium control failed") from exc
        except (OSError, ValueError) as exc:
            raise RuntimeError("Chromium control failed") from exc

    def open(self):
        def driver_ready():
            try:
                return self.request("/status")["ready"]
            except RuntimeError:
                return False
        wait_for(driver_ready, 8)
        options = {"binary": "/usr/bin/chromium", "args": [
            "--user-data-dir=/profile", "--no-first-run", "--disable-setuid-sandbox",
            "--remote-debugging-pipe",
        ]}
        if self.fixture:
            options["args"].append("--use-fake-ui-for-media-stream")
        capabilities = {"browserName": "chrome", "goog:chromeOptions": options,
                        "pageLoadStrategy": "none"}
        self.session = self.request("/session", {"capabilities": {"alwaysMatch": capabilities}})["sessionId"]
        self.navigate(self.url)

    def command(self, path, payload=None, method=None):
        return self.request("/session/" + self.session + path, payload, method)

    def navigate(self, url):
        self.command("/url", {"url": url})

    def control(self, action=""):
        return self.command("/execute/sync", {
            "script": CALL_CONTROLS,
            "args": [self.origin, self.path, action, START_LABELS, END_LABELS],
        })

    def click(self, result):
        self.command("/element/" + result["button"][self.ELEMENT] + "/click", {})

    def ready_control(self):
        opened_profile = False

        def find_start():
            nonlocal opened_profile
            result = self.control("prepare" if not opened_profile else "")
            if result["state"] == "profile":
                self.click(result)
                opened_profile = True
            if result["state"] == "ready":
                return result
            if result["state"] in {"active", "ambiguous"}:
                raise RuntimeError("Call controls are already active or ambiguous")
            return None

        return wait_for(find_start, 7)

    def start(self):
        self.click(self.ready_control())
        wait_for(self.active, 10)

    def active(self):
        # The exact page must expose its active control and Chrome must have a
        # real PipeWire input stream after normal site consent.
        return (self.control()["state"] == "active"
                and 'application.process.binary = "chromium"' in pulse("list", "source-outputs"))

    def stop(self):
        # A fresh navigation drops the media track even if the page changed its controls.
        self.navigate("about:blank")
        wait_for(lambda: 'application.process.binary = "chromium"'
                 not in pulse("list", "source-outputs"), 3)
        self.navigate(self.url)


def spawn(cleanup, args, **kwargs):
    child = subprocess.Popen(args, stderr=subprocess.DEVNULL, **kwargs)

    def stop():
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    cleanup.callback(stop)
    return child


def read_commands(commands, microphone):
    stream = sys.stdin.buffer
    while header := stream.read(5):
        if len(header) != 5:
            break
        kind, size = header[:1], struct.unpack("!I", header[1:])[0]
        if size > MAX_PACKET:
            break
        data = stream.read(size)
        if len(data) != size:
            break
        if kind == b"M" and size and not size % 2:
            try:
                microphone.put_nowait(data)
            except queue.Full:
                break
        elif kind in {b"S", b"E", b"R"} and not size:
            commands.put(kind)
        else:
            break
    commands.put(b"Q")


def main():
    fixture = sys.argv[1:] == ["--fixture"]
    enroll = sys.argv[1:] == ["--enroll"]
    token = None
    if enroll:
        token = sys.stdin.buffer.readline(120).strip()
        if len(token) != 64 or any(c not in b"0123456789abcdef" for c in token):
            raise ValueError("Expected a private one-time browser console token")
    url = os.environ.get("DOT_CALL_URL") or (ENROLLMENT.read_text().strip() if not enroll else "")
    browser = Browser(url, fixture, enroll)
    with ExitStack() as cleanup:
        for program in ("pipewire", "pipewire-pulse", "wireplumber"):
            spawn(cleanup, [program], stdout=subprocess.DEVNULL)

        def pipewire_ready():
            try:
                return pulse("info")
            except subprocess.CalledProcessError:
                return False

        wait_for(pipewire_ready, 8)
        for sink in ("dot_mic_input", "dot_speaker"):
            pulse("load-module", "module-null-sink", f"sink_name={sink}", "rate=48000", "channels=1")
        pulse("load-module", "module-remap-source", "source_name=dot_mic", "master=dot_mic_input.monitor")
        pulse("set-default-source", "dot_mic")
        pulse("set-default-sink", "dot_speaker")
        os.environ.update(PULSE_SOURCE="dot_mic", PULSE_SINK="dot_speaker")
        spawn(cleanup, ["chromedriver", "--port=9515", "--allowed-ips=127.0.0.1"],
              stdout=subprocess.DEVNULL)
        browser.open()
        cleanup.callback(browser.command, "", None, "DELETE")
        if enroll:
            token_file = Path(os.environ["XDG_RUNTIME_DIR"]) / "console-token"
            token_file.write_bytes(token + b": 127.0.0.1:5900\n")
            spawn(cleanup, [
                "x11vnc", "-localhost", "-rfbport", "5900", "-forever", "-quiet",
                "-nopw", "-noxdamage", "-nosel",
            ], stdout=subprocess.DEVNULL)
            spawn(cleanup, [
                "websockify", "--web", "/usr/share/novnc", "--token-plugin", "TokenFile",
                "--token-source", str(token_file), "6080",
            ], stdout=subprocess.DEVNULL)

        commands = queue.SimpleQueue()
        microphone = queue.Queue(maxsize=20)
        threading.Thread(target=read_commands, args=(commands, microphone), daemon=True).start()
        write_packet(b"W")
        while True:
            command = commands.get()
            if command == b"Q":
                return
            if enroll and command != b"R":
                continue
            if command == b"R":
                if enroll:
                    try:
                        browser.set_target(browser.command("/url"))
                    except ValueError:
                        write_packet(b"F")
                        continue
                try:
                    ready = bool(browser.ready_control())
                except (RuntimeError, TimeoutError):
                    ready = False
                if enroll and ready:
                    ENROLLMENT.write_text(browser.url + "\n")
                write_packet(b"V" if ready else b"F")
                continue
            if command == b"E":
                continue
            try:
                browser.start()
                with ExitStack() as call:
                    active = threading.Event()
                    active.set()
                    uplink = spawn(call, ["pacat", "--playback", "--device=dot_mic_input", *PCM],
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
                    downlink = spawn(call, ["pacat", "--record", "--device=dot_speaker.monitor", *PCM],
                                     stdout=subprocess.PIPE)

                    def upload():
                        try:
                            while active.is_set():
                                try:
                                    data = microphone.get(timeout=0.1)
                                except queue.Empty:
                                    continue
                                if active.is_set():
                                    uplink.stdin.write(data)
                                    uplink.stdin.flush()
                        except OSError:
                            commands.put(b"E")

                    def download():
                        try:
                            while active.is_set():
                                data = downlink.stdout.read(FRAME_SIZE)
                                if len(data) != FRAME_SIZE:
                                    break
                                if active.is_set():
                                    write_packet(b"A", data)
                        finally:
                            if active.is_set():
                                commands.put(b"E")

                    write_packet(b"C")
                    threading.Thread(target=upload, daemon=True).start()
                    threading.Thread(target=download, daemon=True).start()
                    try:
                        while True:
                            try:
                                command = commands.get(timeout=0.5)
                            except queue.Empty:
                                if not browser.active() or uplink.poll() is not None or downlink.poll() is not None:
                                    break
                                continue
                            if command in {b"E", b"Q"}:
                                break
                    finally:
                        active.clear()
            except (RuntimeError, TimeoutError, subprocess.CalledProcessError):
                write_packet(b"F")
            finally:
                browser.stop()
                while not microphone.empty():
                    with suppress(queue.Empty):
                        microphone.get_nowait()
                write_packet(b"D")
            if command == b"Q":
                return


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
