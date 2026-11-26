#!/usr/bin/env python3
"""Build and sign a sender bound to the conversation in private enrollment."""

import argparse
from pathlib import Path
import plistlib
import subprocess
from tempfile import TemporaryDirectory

from relay_paths import application_path, private_runtime, read_enrollment


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", required=True, help="A macOS code-signing identity")
    parser.add_argument("--bundle-id", default="org.dotrelay.MessagesSender")
    args = parser.parse_args()
    runtime = private_runtime()
    destination = application_path("DOT_MESSAGES_SENDER_APP", runtime / "Dot Messages Sender.app")
    chat = read_enrollment(runtime)["chat_id"]
    if (not isinstance(chat, str) or not chat.startswith(("iMessage;-;", "any;-;"))
            or not chat.isprintable() or len(chat.encode()) > 240):
        parser.error("Expected a direct iMessage chat ID in enrollment.json")

    with TemporaryDirectory(prefix="sender-build-", dir=destination.parent) as tmp:
        stage = Path(tmp)
        bundle = stage / "Dot Messages Sender.app"
        contents = bundle / "Contents"
        executable = contents / "MacOS" / "DotMessagesSender"
        executable.parent.mkdir(parents=True)
        with (contents / "Info.plist").open("wb") as stream:
            plistlib.dump({
                "CFBundleExecutable": executable.name,
                "CFBundleIdentifier": args.bundle_id,
                "CFBundleName": "Dot Messages Sender",
                "CFBundleVersion": "1",
                "CFBundlePackageType": "APPL",
                "DotRelayConversationID": chat,
                "NSAppleEventsUsageDescription": "Send voice requests to the enrolled iMessage conversation.",
            }, stream)
        entitlements = stage / "entitlements.plist"
        with entitlements.open("wb") as stream:
            plistlib.dump({"com.apple.security.automation.apple-events": True}, stream)
        subprocess.run(["/usr/bin/swiftc", str(Path(__file__).with_name("DotMessagesSender.swift")),
                        "-o", str(executable)], check=True)
        subprocess.run(["/usr/bin/codesign", "--sign", args.identity, "--timestamp=none",
                        "--options", "runtime", "--entitlements", str(entitlements), str(bundle)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)], check=True)
        if destination.exists() or destination.is_symlink():
            parser.error("Sender app already exists. Choose a new destination to preserve it.")
        bundle.rename(destination)

    print("Built the sender. Open it from the signed-in Mac desktop to authorize Messages.")


if __name__ == "__main__":
    main()
