# Dot Relay

Dot Relay lets you ask ChatGPT Dot a question out loud and hear its answer on a Home Assistant Voice Preview Edition. A Mac on the same network handles the voice turn. [Home Assistant Voice Preview Edition](https://www.home-assistant.io/voice-pe/)

## How it works

1. Say **Hey Jarvis** and ask a question. The puck sends microphone audio to the Mac over encrypted ESPHome. The Mac transcribes it locally.
2. Apple Messages sends the transcript to an existing iMessage conversation with Dot. The relay uses iMCP on the Mac to read replies from that conversation. [iMCP](https://github.com/mattt/iMCP) · [Dot texting](https://learn.chatgpt.com/docs/dots/channels#texting)
3. The Mac synthesizes the matched reply with Kokoro and sends the audio back to the puck over encrypted Sendspin. [Kokoro ONNX](https://github.com/thewh1teagle/kokoro-onnx)

## Prototype setup

The setup uses a signed-in Mac with Messages Automation permission, an enrolled Dot conversation, an iMCP client with Messages read access, and a Voice Preview Edition running compatible ESPHome firmware. The relay processes microphone audio in memory. The question and reply are retained as text in Messages.

Native inline replies require the iMCP fork's `threadRootId` support. Outgoing voice requests still carry a short `v:` ID to identify the sent message and match ordinary replies. Dot can omit that ID when replying inline. [iMCP thread reply support](https://github.com/lunaroja/iMCP/commit/2811376974f965c697782b73aa579e62d3414f55)
