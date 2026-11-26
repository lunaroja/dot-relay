"""Native Messages sender and local iMCP reply reader for a single pinned chat."""

import asyncio
from contextlib import asynccontextmanager
import errno
import json
import os
from pathlib import Path
import re
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Implementation

from messages_reply import ReplyLookupError
from relay_paths import application_path, runtime_directory

SENDER_SUCCESS = {
    "--verify-chat": "Verified one enrolled iMessage conversation.",
    "--send": "Messages accepted one request.",
}


async def _write_request(pipe: Path, data: bytes) -> None:
    while True:
        try:
            fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError as error:
            if error.errno != errno.ENXIO:
                raise
        await asyncio.sleep(0.03)

    try:
        remaining = memoryview(data)
        while remaining:
            try:
                remaining = remaining[os.write(fd, remaining):]
            except BlockingIOError:
                await asyncio.sleep(0.03)
    finally:
        os.close(fd)


async def _call_sender(command: str, request: dict) -> None:
    sender = application_path("DOT_MESSAGES_SENDER_APP", runtime_directory() / "Dot Messages Sender.app")
    # Launch Services attributes Apple Events to the authorized app bundle.
    # The FIFO passes the private request without putting it in argv or a file.
    with tempfile.TemporaryDirectory(prefix="dot-sender-", dir="/private/tmp") as directory:
        pipe = Path(directory) / "request"
        response = Path(directory) / "response"
        os.mkfifo(pipe, 0o600)
        response.touch(mode=0o600)
        launch = await asyncio.create_subprocess_exec(
            "/usr/bin/open", "-n", "-g", "-j", "-a", str(sender),
            "--stdout", str(response), "--args", command, str(pipe),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(12):
                await _write_request(pipe, json.dumps(request).encode())
                if await launch.wait():
                    raise RuntimeError("Launch Services could not start the native sender")
                while True:
                    result = response.read_text()
                    if result.endswith("\n"):
                        result = result.strip()
                        if result != SENDER_SUCCESS[command]:
                            failure = re.fullmatch(r"Messages rejected the enrolled conversation operation \((-?\d+)\)\.", result)
                            if failure:
                                raise RuntimeError(f"Messages rejected the enrolled Dot route ({failure[1]})")
                            raise RuntimeError("The native sender did not confirm the enrolled Dot route")
                        return
                    await asyncio.sleep(0.05)
        finally:
            if launch.returncode is None:
                launch.kill()
                await launch.wait()


async def verify_sender(chat_id: str) -> None:
    await _call_sender("--verify-chat", {"chatID": chat_id})


async def send_message(chat_id: str, text: str) -> None:
    if not chat_id or not text or not chat_id.isprintable() or not text.isprintable():
        raise ValueError("Expected a pinned chat and one line of text")
    await _call_sender("--send", {"chatID": chat_id, "message": text})


@asynccontextmanager
async def connect_reply_reader(credential: str):
    if not credential:
        raise ValueError("The local iMCP client is not enrolled")
    binary = application_path("DOT_IMCP_SERVER", Path("/Applications/iMCP.app/Contents/MacOS/imcp-server"))
    server = StdioServerParameters(command=str(binary), env={"IMCP_CLIENT_CREDENTIAL": credential})
    with open(os.devnull, "w") as null:
        async with stdio_client(server, errlog=null) as (read, write):
            async with ClientSession(
                read, write, client_info=Implementation(name="Dot Voice Relay", version="0.1")
            ) as session:
                await session.initialize()
                available = await session.list_tools()
                tool = next((tool for tool in available.tools if tool.name == "messages_fetch"), None)
                if tool is None:
                    raise RuntimeError("iMCP Messages permission is unavailable")
                if "threadRootId" not in tool.inputSchema.get("properties", {}):
                    raise ReplyLookupError("Use an iMCP build with native thread lookup")

                async def fetch(args):
                    if not args.get("chatId") or not args.get("participants") or args.get("attachments"):
                        raise ValueError("The reply request must be scoped to the enrolled chat")
                    result = await session.call_tool("messages_fetch", args)
                    if result.isError:
                        raise ReplyLookupError("The bounded reply lookup failed")
                    body = result.structuredContent
                    if body is None and len(result.content) == 1 and result.content[0].type == "text":
                        body = json.loads(result.content[0].text)
                    if not isinstance(body, dict) or not isinstance(body.get("hasPart"), list):
                        raise RuntimeError("Unexpected reply result")
                    return body["hasPart"]

                yield fetch
