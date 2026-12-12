# Live Dot pilot

This pilot routes the Voice Preview Edition’s **Hey Jarvis** wake to an
ordinary browser call on the enrolled Dot conversation. It uses the puck’s
encrypted ESPHome microphone and encrypted Sendspin playback directly.
Incoming speech stays in memory. The bridge strips the firmware's wake
pre-roll and forwards the first command only once the call and its virtual
microphone are active. The existing Messages daemon is a separate rollback.
During replies, the pilot sends silence upstream until the speaker has had
time to finish. This supports sequential turns.

## Build and test

Use the Colima Docker context on the Apple silicon Mac. The browser profile volume belongs
to the dedicated browser and contains that account's sign-in state.

```sh
curl -fsSLo /tmp/dot-docker-seccomp.json \
  https://raw.githubusercontent.com/moby/profiles/refs/tags/seccomp/v0.2.1/seccomp/default.json
python3 live_browser/chromium_seccomp.py /tmp/dot-docker-seccomp.json > /tmp/dot-chromium-seccomp.json
docker --context colima build -t jarvis-live-browser:pilot live_browser
docker --context colima run --rm --init --network none --cap-drop ALL \
  --security-opt no-new-privileges --security-opt seccomp=/tmp/dot-chromium-seccomp.json \
  --shm-size 256m jarvis-live-browser:pilot timeout 75 python3 /app/test_worker.py
```

The test requires a loopback-only container and starts Chromium against a
synthetic call page. It exercises the actual browser worker and its audio
devices. It uses a temporary browser microphone permission only in that
fixture. The regular browser uses site consent and its own Linux sandbox.

## Enroll the browser

Run `python3 live_browser/enroll_console.py /tmp/dot-chromium-seccomp.json`
and open the temporary private launcher it prints on the Mac. Sign in normally
and open the intended personal Dot conversation. Enter `verify` in the
enrollment command once the Dot page is open. Use Chrome's site permission
prompt for virtual microphone access. The browser can open and end its
first call during enrollment to show that prompt. Its input is a virtual
device fed with silence during enrollment. The enrollment console is loopback-only,
requires a random short-lived console token, and is closed by the command
when enrollment finishes. Chrome owns its sign-in state and permissions.

## Stage and run

```sh
docker --context colima run -d --name jarvis-live-browser --init --cap-drop ALL \
  --security-opt no-new-privileges --security-opt seccomp=/tmp/dot-chromium-seccomp.json \
  --shm-size 256m --mount type=volume,src=jarvis-live-profile,dst=/profile \
  jarvis-live-browser:pilot sleep infinity
python live_daemon.py --browser-check
```

Start the pilot only after the browser check can see the correct Dot
conversation. Run `python live_daemon.py --browser-call-check` to confirm
the call opens and releases its virtual microphone with no puck attached.
Pause the established voice subscriber and start
`python live_daemon.py` with the existing enrolled puck and its
`DOT_PUCK_NOISE_PSK` supplied through the configured secret manager.
The browser process receives no puck credential. The pilot needs the
firmware's reported wake audio and Mute switch. A browser sign-out or
unrecognized call control prevents a call. The physical mute closes the
stream. Restore the previous voice subscriber if the pilot fails.

Validate the first prompt after the wake, an uninterrupted follow-up in that
call, stop, mute, and the next clean wake before changing the login service.
