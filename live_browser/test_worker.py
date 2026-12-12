"""Exercise the actual browser, audio devices and stdio protocol offline."""
import array
import contextlib
import http.server
import math
import os
import struct
import subprocess
import threading
import time
import unittest

from worker import FRAME_SIZE

PAGE = b"""<!doctype html><button aria-label="Start call">Start call</button>
<script>
document.querySelector('button').onclick = async event => {
    const media = await navigator.mediaDevices.getUserMedia({audio: {
        echoCancellation: false, noiseSuppression: false, autoGainControl: false
    }});
    event.target.setAttribute("aria-pressed", "true");
    const context = new AudioContext();
    await context.resume();
    const input = context.createMediaStreamSource(media);
    const analyser = context.createAnalyser();
    input.connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    async function waitForAudio(active) {
        while (true) {
            await new Promise(resolve => setTimeout(resolve, 20));
            analyser.getFloatTimeDomainData(samples);
            if (samples.some(sample => Math.abs(sample) > 0.08) === active) return;
        }
    }
    for (const frequency of [829, 1153]) {
        await waitForAudio(true);
        const tone = context.createOscillator();
        const gain = context.createGain();
        tone.frequency.value = frequency;
        gain.gain.value = 0.2;
        tone.connect(gain).connect(context.destination);
        tone.start();
        tone.stop(context.currentTime + 0.4);
        await new Promise(resolve => setTimeout(resolve, 450));
        await waitForAudio(false);
    }
};
</script>"""


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/dots/fixture":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)
        else:
            self.send_error(404)

    def log_message(self, *_args):
        pass


def tone(hz):
    return array.array("h", [
        int(9000 * math.sin(math.tau * hz * i / 16000)) for i in range(FRAME_SIZE // 2)
    ]).tobytes()


def strength(data, hz):
    samples = array.array("h", data)
    sine = cosine = 0
    for i, sample in enumerate(samples):
        phase = math.tau * hz * i / 16000
        sine += sample * math.sin(phase)
        cosine += sample * math.cos(phase)
    return 2 * math.hypot(sine, cosine) / (32768 * len(samples))


class ChromiumTest(unittest.TestCase):
    def test_two_exchanges_stop_and_reopen(self):
        self.assertEqual(set(os.listdir("/sys/class/net")), {"lo"})
        with contextlib.ExitStack() as cleanup:
            site = cleanup.enter_context(http.server.ThreadingHTTPServer(("127.0.0.1", 8764), Page))
            threading.Thread(target=site.serve_forever, daemon=True).start()
            cleanup.callback(site.shutdown)
            worker = cleanup.enter_context(subprocess.Popen(
                ["/app/desktop", "--fixture"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                env=dict(os.environ, DOT_CALL_URL="http://127.0.0.1:8764/dots/fixture"),
            ))
            cleanup.callback(lambda: worker.terminate() if worker.poll() is None else None)

            def send(kind, data=b""):
                worker.stdin.write(kind + struct.pack("!I", len(data)) + data)
                worker.stdin.flush()

            def receive():
                header = worker.stdout.read(5)
                self.assertEqual(len(header), 5)
                size = struct.unpack("!I", header[1:])[0]
                return header[:1], worker.stdout.read(size)

            def until(kind):
                for _ in range(120):
                    actual, payload = receive()
                    if actual == kind:
                        return
                    self.assertEqual(actual, b"A", (actual, payload))
                self.fail(f"Missing control message {kind}")

            until(b"W")
            for _ in range(2):
                send(b"S")
                until(b"C")
                for source_hz, reply_hz in ((431, 829), (521, 1153)):
                    for i in range(12):
                        send(b"M", tone(source_hz) if i < 4 else bytes(FRAME_SIZE))
                        kind, payload = receive()
                        self.assertEqual(kind, b"A")
                        if strength(payload, reply_hz) > 0.06:
                            break
                    else:
                        self.fail(f"No browser reply at {reply_hz} Hz")
                    for _ in range(12):
                        send(b"M", bytes(FRAME_SIZE))
                        kind, payload = receive()
                        self.assertEqual(kind, b"A")
                        self.assertLess(strength(payload, source_hz), 0.02)
                send(b"E")
                until(b"D")
                time.sleep(0.2)
            worker.stdin.close()
            self.assertEqual(worker.wait(timeout=8), 0)


if __name__ == "__main__":
    unittest.main()
