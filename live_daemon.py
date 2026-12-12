"""Serve the existing Jarvis wake model using the opt-in live Dot browser."""
import argparse
import asyncio
import contextlib
import os
import re
import shutil
import signal
from base64 import b64decode

from aioesphomeapi import APIClient, APIConnectionError, SwitchInfo, SwitchState

from live_call import BrowserPipe, LiveCall
from puck_speaker import PuckSpeaker
from relay_paths import private_runtime, read_enrollment


async def puck_session(host, node, key, browser):
    lost = asyncio.Event()
    puck = APIClient(host, 6053, None, noise_psk=key, client_info="Live Dot")
    receiver = None
    subscription = None

    async def disconnected(_expected):
        lost.set()

    try:
        await asyncio.wait_for(puck.connect(login=True, on_stop=disconnected), 8)
        info = await puck.device_info()
        if info.name != node:
            raise ValueError("Encrypted peer does not match the enrollment")
        entities, _ = await asyncio.wait_for(puck.list_entities_services(), 8)
        mutes = [entity.key for entity in entities
                 if isinstance(entity, SwitchInfo) and entity.object_id == "mute"]
        if len(mutes) != 1:
            raise ValueError("The enrolled puck did not advertise its Mute switch")
        mute_key = mutes[0]
        speaker = PuckSpeaker(puck, f"ws://{host}:8928/sendspin", None)
        receiver = LiveCall(puck, speaker.open_stream, browser)
        mute_ready = asyncio.Event()

        def state_changed(state):
            if isinstance(state, SwitchState) and state.key == mute_key:
                receiver.update_mute(state.missing_state or state.state)
                mute_ready.set()

        puck.subscribe_states(state_changed)
        await asyncio.wait_for(mute_ready.wait(), 4)
        subscription = puck.subscribe_voice_assistant(
            handle_start=receiver.start, handle_stop=receiver.stop,
            handle_audio=receiver.audio, wake_word_audio=True,
        )
        configuration = await puck.get_voice_assistant_configuration(timeout=4)
        if configuration.active_wake_words != ["hey_jarvis"]:
            raise ValueError("The current voice configuration is not Jarvis only")
        print("Live Dot listener ready for Hey Jarvis.", flush=True)
        await lost.wait()
    finally:
        if receiver is not None:
            await receiver.stop(True)
        if subscription is not None:
            with contextlib.suppress(APIConnectionError, OSError):
                subscription()
        with contextlib.suppress(APIConnectionError, OSError):
            await puck.disconnect()


async def main(check, call_check):
    # The browser launches independently of the puck and gets no ESPHome secret.
    key = os.environ.pop("DOT_PUCK_NOISE_PSK", None)
    if not (check or call_check) and (not key or len(b64decode(key, validate=True)) != 32):
        raise ValueError("The approved ESPHome credential is required")
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("The Docker client is unavailable")
    process = await asyncio.create_subprocess_exec(
        docker, "--context", "colima", "exec", "-i", "jarvis-live-browser",
        "/app/desktop", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        env={name: os.environ[name] for name in ("HOME", "PATH") if name in os.environ},
    )
    browser = BrowserPipe(process)
    try:
        async with asyncio.timeout(26):
            await browser.until(b"W")
            await browser.send(b"R")
            await browser.until(b"V")
        print("Enrolled Dot page has call controls.", flush=True)
        if call_check:
            try:
                async with asyncio.timeout(18):
                    await browser.send(b"S")
                    await browser.until(b"C")
                print("Live Dot call and its normally authorized virtual mic opened.", flush=True)
            finally:
                await browser.end()
            print("Live Dot call closed and released its mic.", flush=True)
            return
        if check:
            return
        enrollment = read_enrollment(private_runtime())
        host, node = enrollment["puck_host"], enrollment["puck_node"]
        if not re.fullmatch(r"[a-z0-9-]+", node) or host != node + ".local":
            raise ValueError("Expected one enrolled local ESPHome node")
        while process.returncode is None:
            browser_ended = asyncio.create_task(process.wait())
            session = asyncio.create_task(puck_session(host, node, key, browser))
            try:
                await asyncio.wait([browser_ended, session], return_when=asyncio.FIRST_COMPLETED)
                if session.done():
                    try:
                        await session
                    except (APIConnectionError, OSError, TimeoutError):
                        print("The puck transport is unavailable. Retrying.", flush=True)
            finally:
                for task in (browser_ended, session):
                    task.cancel()
                await asyncio.gather(browser_ended, session, return_exceptions=True)
            await asyncio.sleep(2)
    finally:
        if process.returncode is None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                process.terminate()
                await process.wait()


async def entry(check, call_check):
    loop = asyncio.get_running_loop()
    job = asyncio.create_task(main(check, call_check))
    loop.add_signal_handler(signal.SIGTERM, job.cancel)
    await job


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--browser-check", action="store_true")
    mode.add_argument("--browser-call-check", action="store_true")
    arguments = parser.parse_args()
    try:
        asyncio.run(entry(arguments.browser_check, arguments.browser_call_check))
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    except Exception as exc:
        print(f"Live Dot listener stopped ({type(exc).__name__}).", flush=True)
        raise SystemExit(1) from None
