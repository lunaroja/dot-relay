"""Handle one live browser call at a time on an authenticated ESPHome satellite."""
import asyncio
import contextlib
import math
import struct
from array import array

from aioesphomeapi import APIConnectionError, VoiceAssistantEventType as Event
from aiosendspin.audio.format import AudioFormat

MIC_QUEUE_BYTES = 16000 * 2 * 6
BROWSER_FORMAT = AudioFormat(16000, 16, 1)
FRAME_BYTES = 3200


class BrowserPipe:
    def __init__(self, process):
        self.process = process
        self.call_ended = False

    async def send(self, kind, payload=b""):
        if kind == b"S":
            self.call_ended = False
        self.process.stdin.write(kind + struct.pack("!I", len(payload)) + payload)
        await self.process.stdin.drain()

    async def receive(self):
        header = await self.process.stdout.readexactly(5)
        kind, size = header[:1], struct.unpack("!I", header[1:])[0]
        if kind == b"A" and size == FRAME_BYTES:
            return kind, await self.process.stdout.readexactly(size)
        if kind in {b"W", b"V", b"C", b"F", b"D"} and size == 0:
            if kind == b"D":
                self.call_ended = True
            return kind, b""
        raise RuntimeError("Invalid browser audio response")

    async def until(self, target):
        while True:
            kind, _ = await self.receive()
            if kind == target:
                return
            if kind != b"A":
                raise RuntimeError("Browser call did not reach the expected state")

    async def play(self, push_pcm, set_speaking):
        while True:
            kind, pcm = await asyncio.wait_for(self.receive(), 3)
            if kind != b"A":
                raise RuntimeError("Browser stopped producing audio")
            samples = array("h", pcm)
            loud = math.sqrt(sum(value * value for value in samples) / len(samples)) > 300
            set_speaking(loud)
            delay = await push_pcm(pcm, BROWSER_FORMAT)
            if loud:
                set_speaking(True, delay + len(pcm) / 32000)

    async def end(self):
        if self.call_ended:
            return
        async with asyncio.timeout(5):
            await self.send(b"E")
            while (await self.receive())[0] != b"D":
                pass


class LiveCall:
    def __init__(self, puck, speaker, browser):
        self.puck = puck
        self.speaker = speaker
        self.browser = browser
        self.muted = True
        self.task = None
        self.started = False
        self.pending = asyncio.Queue()
        self.pending_bytes = 0
        self.preroll = 0
        self.speaker_until = 0.0

    def update_mute(self, is_muted):
        self.muted = is_muted
        if is_muted and self.task is not None:
            self.task.cancel()

    async def start(self, _conversation, _flags, _settings, phrase, detection=None):
        if (self.muted or self.task is not None or (phrase or "").casefold() != "hey jarvis"
                or detection is None or detection.wake_word_id != "hey_jarvis"
                or not 0 < detection.audio_bytes <= 96000 or detection.audio_bytes % 2):
            return None
        self.preroll = detection.audio_bytes
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_WAKE_WORD_END, {})
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_RUN_START, {})
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_STT_START, {})
        self.task = asyncio.create_task(self.run())
        self.task.add_done_callback(self.clear_cancelled_start)
        return 0

    def clear_cancelled_start(self, task):
        if self.task is task:
            self.reset()

    async def audio(self, pcm, _secondary):
        if self.muted or self.task is None or not pcm or len(pcm) > 8192 or len(pcm) % 2:
            return
        discard = min(self.preroll, len(pcm))
        self.preroll -= discard
        pcm = pcm[discard:]
        if not pcm:
            return
        if self.pending_bytes + len(pcm) > MIC_QUEUE_BYTES:
            self.task.cancel()
            return
        self.pending_bytes += len(pcm)
        self.pending.put_nowait(pcm)

    async def stop(self, _aborted):
        if self.task is not None:
            task = self.task
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self.task is task:
                self.reset()

    def set_speaking(self, loud, delay=0.0):
        now = asyncio.get_running_loop().time()
        if loud:
            if now >= self.speaker_until:
                self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_TTS_START, {})
            self.speaker_until = max(self.speaker_until, now + max(0.6, delay + 0.35))
        elif self.speaker_until and now >= self.speaker_until:
            self.speaker_until = 0.0
            self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_STT_START, {})

    async def upload(self):
        while True:
            pcm = await asyncio.wait_for(self.pending.get(), timeout=3)
            self.pending_bytes -= len(pcm)
            if self.muted:
                return
            if self.speaker_until:
                pcm = bytes(len(pcm))
            await self.browser.send(b"M", pcm)
            await asyncio.sleep(len(pcm) / 32000)

    async def run(self):
        workers = []
        try:
            async with self.speaker() as stream:
                async with asyncio.timeout(14):
                    await self.browser.send(b"S")
                    self.started = True
                    await self.browser.until(b"C")
                workers = [asyncio.create_task(self.upload()),
                           asyncio.create_task(self.browser.play(stream, self.set_speaking))]
                async with asyncio.timeout(600):
                    done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        await task
        except (RuntimeError, OSError, TimeoutError, asyncio.IncompleteReadError, APIConnectionError):
            print("Live Dot call ended or could not connect.", flush=True)
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            try:
                if self.started:
                    await self.browser.end()
            except (RuntimeError, OSError, TimeoutError, asyncio.IncompleteReadError):
                # A fresh browser process is required after an uncertain hangup.
                with contextlib.suppress(ProcessLookupError):
                    self.browser.process.terminate()
            finally:
                self.reset()

    def reset(self):
        self.started = False
        self.pending = asyncio.Queue()
        self.pending_bytes = self.preroll = 0
        self.speaker_until = 0.0
        self.task = None
        with contextlib.suppress(APIConnectionError, OSError):
            self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_RUN_END, {})
