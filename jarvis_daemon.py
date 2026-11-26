"""Connect the authorized local Dot sender, receiver, and one puck."""

import asyncio
import contextlib
import signal
from base64 import b64decode
import os
import re

from aioesphomeapi import APIClient, APIConnectionError
from kokoro_onnx import Kokoro
import onnxruntime as ort

from messages_io import connect_reply_reader, send_message, verify_sender
from messages_reply import DotConversation
from puck_speaker import PuckSpeaker
from relay_paths import private_runtime, read_enrollment
from text_relay import DotTextRelay
from wake_receiver import WakeReceiver

WAKE_PHRASES = {"hey_jarvis": "Hey Jarvis", "hey_dot": "Hey Dot"}


async def main():
    runtime = private_runtime()
    enrollment = read_enrollment(runtime)
    host = enrollment["puck_host"]
    node = enrollment["puck_node"]
    wake_ids = enrollment.get("wake_ids", [enrollment.get("wake_id", "hey_jarvis")])
    if not isinstance(wake_ids, list) or not wake_ids or len(wake_ids) > 2:
        raise ValueError("Expected one or two enrolled wake words")
    if len(set(wake_ids)) != len(wake_ids) or any(word not in WAKE_PHRASES for word in wake_ids):
        raise ValueError("Unknown or duplicate enrolled wake word")
    puck_key = os.environ.pop("DOT_PUCK_NOISE_PSK")
    credential = os.environ.pop("IMCP_CLIENT_CREDENTIAL")
    conversation = DotConversation(enrollment["chat_id"], enrollment["sender_id"])
    if not re.fullmatch(r"[a-z0-9-]+\.local", host) or host != node + ".local":
        raise ValueError("Expected one enrolled local ESPHome node")
    if len(b64decode(puck_key, validate=True)) != 32:
        raise ValueError("Invalid enrolled puck key")

    await verify_sender(conversation.chat_id)
    ort.disable_telemetry_events()
    neural = Kokoro(str(runtime / "kokoro-original-v1.0.onnx"), str(runtime / "voices-v1.0.bin"))
    async with connect_reply_reader(credential) as (fetch, native_threads):
        while True:
            await handle_connection(host, node, puck_key, neural, conversation, fetch, wake_ids,
                                    native_threads=native_threads)
            await asyncio.sleep(3)


async def handle_connection(host, node, key, neural, conversation, fetch, wake_ids=("hey_jarvis",),
                            *, native_threads=False):
    lost = asyncio.Event()
    puck = APIClient(host, 6053, None, noise_psk=key, client_info="Dot Mac relay")
    unsubscribe = None
    receiver = None

    async def disconnected(_expected):
        lost.set()

    try:
        await asyncio.wait_for(puck.connect(login=True, on_stop=disconnected), timeout=8)
        info = await puck.device_info()
        if info.name != node:
            raise ValueError("Encrypted peer is not the enrolled puck")
        speaker = PuckSpeaker(puck, f"ws://{host}:8928/sendspin", neural)
        receiver = WakeReceiver(
            puck, DotTextRelay(conversation, send_message, fetch, speaker.speak,
                               native_threads=native_threads),
            wake_phrase=WAKE_PHRASES[wake_ids[0]],
            additional_wake_phrases=[WAKE_PHRASES[word] for word in wake_ids[1:]],
        )
        unsubscribe = puck.subscribe_voice_assistant(
            handle_start=receiver.start, handle_stop=receiver.stop, handle_audio=receiver.audio,
            wake_word_audio="hey_dot" in wake_ids,
        )
        await asyncio.sleep(.5)
        configuration = await puck.get_voice_assistant_configuration(timeout=4)
        if set(configuration.active_wake_words) != set(wake_ids):
            available = {word.id: word.wake_word for word in configuration.available_wake_words}
            if any(available.get(word) != WAKE_PHRASES[word] for word in wake_ids):
                print("Waiting for the puck voice subscription and wake catalog.", flush=True)
                return
            await puck.set_voice_assistant_configuration(list(wake_ids))
            configuration = await puck.get_voice_assistant_configuration(timeout=4)
        if set(configuration.active_wake_words) != set(wake_ids):
            print("Puck wake word selection has not settled. Retrying.", flush=True)
            return
        labels = ", ".join(WAKE_PHRASES[word] for word in wake_ids)
        print(f"Dot Mac relay is listening for {labels}.", flush=True)
        await lost.wait()
    except (APIConnectionError, OSError, TimeoutError):
        print("Puck connection unavailable. Retrying.", flush=True)
    finally:
        if receiver is not None:
            await receiver.close()
        if unsubscribe:
            unsubscribe()
        with contextlib.suppress(APIConnectionError, OSError):
            await puck.disconnect()


async def run_with_login_service():
    shutdown = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, shutdown.set)
    owner_pid = os.environ.pop("DOT_RELAY_OWNER_PID", None)

    async def wait_for_owner_exit():
        if owner_pid is None:
            await shutdown.wait()
            return
        pid = int(owner_pid)
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            await asyncio.sleep(0.25)

    # The guarded credential loader can outlive its launchd job. Shut down the
    # voice subscription when that specific job stops so restarts leave one worker.
    worker = asyncio.create_task(main())
    owner = asyncio.create_task(wait_for_owner_exit())
    termination = asyncio.create_task(shutdown.wait())
    try:
        done, _ = await asyncio.wait((worker, owner, termination), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            await task
    finally:
        for task in (worker, owner, termination):
            task.cancel()
        await asyncio.gather(worker, owner, termination, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(run_with_login_service())
    except Exception as error:
        print("Dot Mac relay stopped:", type(error).__name__, flush=True)
        raise SystemExit(1) from None
