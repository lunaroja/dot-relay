"""Hold the puck’s voice connection and feed one bounded turn at a time to Dot."""

import asyncio
import contextlib
import re
from array import array

import numpy as np
import webrtcvad

from aioesphomeapi import APIConnectionError, VoiceAssistantEventType as Event

from relay_paths import runtime_directory

SAMPLE_RATE = 16_000
MAX_CAPTURE_SECONDS = 12
MAX_PCM_BYTES = SAMPLE_RATE * 2 * MAX_CAPTURE_SECONDS
MAX_WAKE_PCM_BYTES = SAMPLE_RATE * 2 * 3
VAD_FRAME_BYTES = SAMPLE_RATE * 2 * 30 // 1000
MIN_CAPTURE_FRAMES = 60
MIN_SPEECH_FRAMES = 8
END_SILENCE_FRAMES = 28


class SpeechEndpoint:
    def __init__(self):
        self.detector = webrtcvad.Vad(2)
        self.processed = 0
        self.speech_frames = 0
        self.silent_frames = 0

    def finished(self, pcm: bytearray) -> bool:
        while self.processed + VAD_FRAME_BYTES <= len(pcm):
            end = self.processed + VAD_FRAME_BYTES
            voiced = self.detector.is_speech(bytes(pcm[self.processed:end]), SAMPLE_RATE)
            self.processed = end
            if voiced:
                self.speech_frames += 1
                self.silent_frames = 0
            else:
                self.silent_frames += 1
        return (
            self.processed >= MIN_CAPTURE_FRAMES * VAD_FRAME_BYTES
            and self.speech_frames >= MIN_SPEECH_FRAMES
            and self.silent_frames >= END_SILENCE_FRAMES
        )


async def transcribe(pcm: bytes) -> str:
    if not pcm or len(pcm) > MAX_PCM_BYTES or len(pcm) % 2:
        return ""
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    peak = float(np.max(np.abs(samples)))
    gain = min(16.0, 20000.0 / max(1.0, peak))
    if gain > 1:
        pcm = (samples * gain).astype("<i2").tobytes()
    process = await asyncio.create_subprocess_exec(
        str(runtime_directory() / "transcribe_pcm"), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        raw_text, _ = await asyncio.wait_for(process.communicate(pcm), timeout=15)
        if process.returncode != 0:
            raise RuntimeError("Local speech recognition failed")
        return raw_text.decode().strip()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


class WakeReceiver:
    def __init__(self, puck, relay, *, wake_phrase="Hey Jarvis", additional_wake_phrases=()):
        self.puck = puck
        self.relay = relay
        self._wake_phrase = wake_phrase.casefold()
        self._wake_phrases = {self._wake_phrase, *(phrase.casefold() for phrase in additional_wake_phrases)}
        self._turn = None
        self._pcm = None
        self._endpoint = None
        self._ended = asyncio.Event()
        self._wake_pcm = bytearray()
        self._wake_secondary = bytearray()
        self._live_secondary = bytearray()
        self._wake_remaining = 0
        self._wake_secondary_remaining = 0
        self._has_secondary_wake = False
        self._wake_ready = asyncio.Event()
        self._verified = False
        self._aborted = False
        self._use_secondary = False
        self._verification = None

    async def start(self, _conversation, _flags, _settings, wake_word, detection=None):
        phrase = (wake_word or "").strip().casefold()
        if phrase not in self._wake_phrases:
            return None
        primary = detection.audio_bytes if detection is not None else 0
        secondary = detection.audio_bytes2 if detection is not None else 0
        if any(length < 0 or length > MAX_WAKE_PCM_BYTES or length % 2
               for length in (primary, secondary)):
            return None
        if phrase == "hey dot" and not primary:
            return None
        if self._turn is not None:
            if phrase != "hey jarvis":
                return None
            await self.stop(True)
        self._wake_phrase = phrase
        if self._wake_phrase == "hey dot":
            self._wake_pcm.clear()
            self._wake_secondary.clear()
            self._live_secondary.clear()
            self._wake_ready.clear()
            self._verified = False
        else:
            self._verified = True
        self._wake_remaining = primary
        self._wake_secondary_remaining = secondary
        self._has_secondary_wake = bool(secondary)
        self._aborted = False
        self._use_secondary = False
        self._pcm = bytearray()
        self._endpoint = SpeechEndpoint()
        self._ended.clear()
        self._turn = asyncio.create_task(self._finish_turn())
        if not self._verified:
            self._verification = asyncio.create_task(self._verify_phrase())
        else:
            self._confirm_phrase()
        return 0

    def _confirm_phrase(self):
        self._verified = True
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_WAKE_WORD_END, {})
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_RUN_START, {})
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_STT_START, {})
        print(f"Dot accepted the {self._wake_phrase} wake.", flush=True)

    async def _verify_phrase(self):
        try:
            await asyncio.wait_for(self._wake_ready.wait(), timeout=1)
            await asyncio.sleep(.45)
            pcm = bytes(self._wake_pcm) + bytes(self._pcm or b"")[:SAMPLE_RATE]
            secondary = bytes(self._wake_secondary) + bytes(self._live_secondary)[:SAMPLE_RATE]
            primary_samples = array("h", pcm)
            secondary_samples = array("h", secondary)
            primary_rms = (sum(value * value for value in primary_samples) / max(1, len(primary_samples))) ** .5 / 32768
            secondary_rms = (sum(value * value for value in secondary_samples) / max(1, len(secondary_samples))) ** .5 / 32768
            print(f"Dot wake levels: primary={primary_rms:.4f} secondary={secondary_rms:.4f}", flush=True)
            if self._has_secondary_wake and secondary_rms > primary_rms * 2 and secondary_rms < .4:
                pcm = secondary
                self._use_secondary = True
            text = await asyncio.wait_for(transcribe(pcm), timeout=2)
            if self._aborted:
                return
            if re.search(r"\bhey[\s,.!?-]+dot\b", text, flags=re.IGNORECASE):
                self._confirm_phrase()
                return
            words = set(re.findall(r"[a-z]+", text.casefold()))
            print(
                f"Dot rejected a different phrase. wake_bytes={len(self._wake_pcm)} "
                f"tail_bytes={len(self._pcm or b'')} "
                f"recognized={bool(words)} hey={'hey' in words} dot={'dot' in words}",
                flush=True,
            )
        except (RuntimeError, ValueError, TimeoutError):
            print("Dot wake verification unavailable.", flush=True)
        self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_WAKE_WORD_REJECTED, {})
        self._ended.set()

    async def stop(self, aborted):
        self._aborted = self._aborted or aborted
        if aborted and self._pcm is not None:
            self._pcm.clear()
        self._ended.set()
        if aborted and self._turn is not None:
            task = self._turn
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if self._turn is task:
                await self._reset_turn()

    def _append_channel(self, frames, remaining, wake, live):
        if frames is None or len(frames) > 8192 or len(frames) % 2:
            return remaining
        count = min(len(frames), remaining)
        if self._wake_phrase == "hey dot":
            wake.extend(frames[:count])
        available = MAX_PCM_BYTES - len(wake) - len(live)
        live.extend(frames[count:count + available])
        return remaining - count

    async def audio(self, frames, secondary):
        if self._pcm is None or self._ended.is_set():
            return
        self._wake_remaining = self._append_channel(
            frames, self._wake_remaining, self._wake_pcm, self._pcm,
        )
        self._wake_secondary_remaining = self._append_channel(
            secondary, self._wake_secondary_remaining, self._wake_secondary, self._live_secondary,
        )
        if self._wake_remaining or self._wake_secondary_remaining:
            return
        self._wake_ready.set()
        if len(self._wake_pcm) + len(self._pcm) == MAX_PCM_BYTES or self._endpoint.finished(self._pcm):
            self._ended.set()

    async def _finish_turn(self):
        clock = asyncio.get_running_loop().time
        started = clock()
        try:
            try:
                await asyncio.wait_for(self._ended.wait(), timeout=MAX_CAPTURE_SECONDS)
            except TimeoutError:
                pass
            if self._verification is not None:
                await self._verification
                self._verification = None
            if not self._verified or self._aborted:
                return
            if self._use_secondary:
                pcm = bytes(self._wake_secondary) + bytes(self._live_secondary)
            else:
                pcm = bytes(self._wake_pcm) + bytes(self._pcm)
            self._pcm.clear()
            self._pcm = None
            self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_STT_VAD_END, {})
            self.puck.send_voice_assistant_event(Event.VOICE_ASSISTANT_RUN_END, {})
            capture_end = clock()
            message = await transcribe(pcm)
            if self._wake_phrase == "hey dot":
                match = re.search(r"\bhey[\s,.!?-]+dot\b[\s,.!?-]*", message, flags=re.IGNORECASE)
                if match is None:
                    print("Dot stopped an unverified turn.", flush=True)
                    return
                message = message[match.end():].strip()
            print(f"Dot timing: capture={capture_end - started:.2f}s transcription={clock() - capture_end:.2f}s", flush=True)
            del pcm
            if message:
                if {"hey jarvis", "hey dot"} <= self._wake_phrases:
                    await self.puck.set_voice_assistant_configuration(["hey_jarvis"])
                await self.relay.ask(" ".join(message.split()))
                print("Dot reply played on the puck.", flush=True)
            else:
                print("Dot turn stopped because no speech was transcribed.", flush=True)
        except (RuntimeError, ValueError, TimeoutError) as error:
            print("Dot turn failed:", type(error).__name__, flush=True)
        finally:
            await self._reset_turn()

    async def _reset_turn(self):
        if self._pcm is not None:
            self._pcm.clear()
            self._pcm = None
        self._endpoint = None
        self._wake_pcm.clear()
        self._wake_secondary.clear()
        self._live_secondary.clear()
        self._wake_remaining = 0
        self._wake_secondary_remaining = 0
        if self._verification is not None:
            self._verification.cancel()
            await asyncio.gather(self._verification, return_exceptions=True)
            self._verification = None
        if {"hey jarvis", "hey dot"} <= self._wake_phrases:
            with contextlib.suppress(APIConnectionError, OSError):
                await self.puck.set_voice_assistant_configuration(["hey_jarvis", "hey_dot"])
        self._turn = None

    async def close(self):
        if self._turn is not None:
            await self.stop(True)
