# Dot Relay

Dot Relay lets you ask ChatGPT Dot a question out loud and hear its answer on a Home Assistant Voice Preview Edition. A Mac on the same network handles the voice turn. [Home Assistant Voice Preview Edition](https://www.home-assistant.io/voice-pe/)

## How it works

1. Say **Hey Jarvis** and ask a question. The puck sends microphone audio to the Mac over encrypted ESPHome. The Mac transcribes it locally.
2. Apple Messages sends the transcript to an existing iMessage conversation with Dot. The relay uses iMCP on the Mac to read replies from that conversation. [iMCP](https://github.com/mattt/iMCP) · [Dot texting](https://learn.chatgpt.com/docs/dots/channels#texting)
3. The Mac synthesizes the matched reply with Kokoro and sends the audio back to the puck over encrypted Sendspin. [Kokoro ONNX](https://github.com/thewh1teagle/kokoro-onnx)

## What you need

- A signed-in Mac with macOS 26 or later, Xcode or Command Line Tools, and Python 3.13. The transcriber uses Apple's on-device English SpeechAnalyzer model.
- A Home Assistant Voice Preview Edition with compatible ESPHome firmware, native API encryption, and encrypted Sendspin. Set aside this puck for the relay by disabling its native Home Assistant Assist satellite. Start with the built-in **Hey Jarvis** model.
- An existing Dot iMessage conversation, a local code-signing identity, and an iMCP build with native `threadRootId` lookup and **Fetch messages** enabled. Grant iMCP access to the Messages folder, leave attachment reading off, and enroll a client for the relay. [iMCP native thread lookup](https://github.com/lunaroja/iMCP/commit/2811376974f965c697782b73aa579e62d3414f55)

## Set up the Mac relay

1. Download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from the original model-files-v1.0 release. Save them as `kokoro-original-v1.0.onnx` and `voices-v1.0.bin` in the same directory. The setup script checks both file hashes. [Kokoro ONNX model files](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0)
2. From this checkout, run `python3.13 prepare-runtime.py /absolute/path/to/model-files`. The script compiles the local transcriber and installs Python dependencies in the private runtime directory at `~/Library/Application Support/Dot Voice Relay`. Set `DOT_RELAY_RUNTIME_DIR` to use a different absolute path outside the checkout.
3. Create `enrollment.json` in that directory with mode `0600`. Set `puck_node` to the ESPHome node name and `puck_host` to that name plus `.local`. Set `chat_id` to the conversation's `isPartOf.@id` and `sender_id` to Dot's `sender.@id` from a scoped iMCP Messages read. The relay defaults to `hey_jarvis`.
4. Run `python3.13 prepare-sender.py --identity "YOUR CODE-SIGNING IDENTITY"`. Open the resulting `Dot Messages Sender.app` in the runtime directory and authorize it to control Messages. The bundle is tied to the conversation in your enrollment file.
5. In the signed-in desktop session, use your secret manager to supply `DOT_PUCK_NOISE_PSK` and `IMCP_CLIENT_CREDENTIAL` to the relay process. Run `"$HOME/Library/Application Support/Dot Voice Relay/venv/bin/python" jarvis_daemon.py` from the checkout. If you use a different runtime path, invoke Python from that directory's `venv`. Use `DOT_IMCP_SERVER` or `DOT_MESSAGES_SENDER_APP` to point to alternate absolute paths for the iMCP executable or signed sender app.
6. Ask Dot once to use iMessage's native inline reply for questions in that conversation. Once the worker reports that it is listening, ask a short question with **Hey Jarvis** and hear the reply on the puck.

The relay processes microphone audio in memory. The question and reply remain
in Messages. Keep the runtime, local signing artifacts, and credentials outside
the source checkout.

The relay sends only the transcribed question. It compares bounded iMCP
reads before and after sending to identify the new outgoing iMessage, then
looks up replies to that exact native thread. If the sent message cannot be
identified uniquely or Dot replies outside the thread, the puck stays silent.
The relay sends the question only once.

Reply batches use iMCP's newest-first fetch order to recover chronological
order within a serialized second. Message IDs are used for deduplication,
not ordering. A completion marker ends the turn after all accepted parts in
that batch have been handled.

## Run the tests

From the checkout, run `python -m unittest discover -p 'test_*.py'` in a virtual
environment with `requirements.txt` installed. The tests use synthetic messages
and audio and require no enrolled device or signed-in account.
