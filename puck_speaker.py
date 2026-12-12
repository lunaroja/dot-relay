"""Synthesize in memory and speak on the enrolled encrypted Sendspin player."""

import asyncio
from contextlib import asynccontextmanager

from aiosendspin.audio.format import AudioFormat
from aiosendspin.models.types import ConnectionReason
from aiosendspin.noise.keys import Identity
from aiosendspin.noise.pairing_token import decode_psk_token
from aiosendspin.noise.trust_store import InMemoryServerPairingStore
from aiosendspin.server.server import SendspinServer
import numpy as np


class PuckSpeaker:
    def __init__(self, puck, target_url, voice):
        self.puck = puck
        self.target_url = target_url
        self.voice = voice

    async def _render(self, text: str) -> tuple[bytes, int]:
        clock = asyncio.get_running_loop().time
        started = clock()
        audio, rate = await asyncio.to_thread(self.voice.create, text, voice="af_heart", speed=1.0, lang="en-us")
        if rate != 24000 or not len(audio) or len(audio) > rate * 75 or not np.isfinite(audio).all():
            raise ValueError("Invalid rendered reply")
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        print(f"Dot timing: synthesis={clock() - started:.2f}s", flush=True)
        return pcm, rate

    async def speak(self, text: str) -> None:
        audio = asyncio.create_task(self._render(text))
        try:
            await self._play(audio)
        finally:
            if not audio.done():
                audio.cancel()
            await asyncio.gather(audio, return_exceptions=True)

    async def _play(self, audio: asyncio.Task[tuple[bytes, int]]) -> None:
        async with self.open_stream() as push_pcm:
            pcm, rate = await audio
            size = rate * 2 // 5
            for offset in range(0, len(pcm), size):
                await push_pcm(pcm[offset:offset + size], AudioFormat(rate, 16, 1))
                await asyncio.sleep(.2)
            await asyncio.sleep(1.2)

    @asynccontextmanager
    async def open_stream(self):
        clock = asyncio.get_running_loop().time
        started = clock()
        token = await asyncio.wait_for(self.puck.sendspin_pairing_token(), timeout=5)
        if token.status.name != "OK":
            raise RuntimeError("Encrypted speaker identity unavailable")
        expected = decode_psk_token(token.token).client_id
        server = SendspinServer(
            asyncio.get_running_loop(), Identity.generate(), "Dot Mac relay",
            pairing_store=InMemoryServerPairingStore(), allow_unencrypted=False,
        )
        group = None
        try:
            await server.trust_unpaired(expected, approved_roles=frozenset({"player"}))
            async with asyncio.timeout(10):
                await server.connect_to_client_and_wait(
                    self.target_url, connection_reason=ConnectionReason.PLAYBACK
                )
                while not server.connected_clients or not server.connected_clients[0].roles_by_family("player"):
                    await asyncio.sleep(.1)
            players = server.connected_clients
            if len(players) != 1 or players[0].connection_security is None or players[0].client_id != expected:
                raise RuntimeError("Speaker is not the enrolled encrypted puck")
            group = players[0].group
            stream = group.start_stream()
            print(f"Dot timing: speaker_setup={clock() - started:.2f}s", flush=True)
            async def push_pcm(pcm, fmt):
                if players[0] not in server.connected_clients:
                    raise RuntimeError("The enrolled speaker disconnected")
                stream.prepare_audio(pcm, fmt)
                scheduled = await stream.commit_audio()
                return max(0, (scheduled - stream.now_us()) / 1_000_000)

            yield push_pcm
        finally:
            if group is not None:
                group.stop_stream()
            await server.close()
