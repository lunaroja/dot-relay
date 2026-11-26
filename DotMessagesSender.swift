import AppKit
import Carbon
import Foundation

private enum SenderError: Error {
    case invalidRequest
    case automationDenied(OSStatus)
    case messagesRejected
    case appleScriptRejected(Int)
}

private struct Request: Decodable {
    let chatID: String
    let message: String?
}

private let maxRequestBytes = 12_288
private let library = """
on enrolledChat(expectedID)
    tell application id "com.apple.MobileSMS"
        set matches to every chat whose id is expectedID
        if (count matches) is not 1 then error "Missing enrolled iMessage conversation"
        set theChat to item 1 of matches
        if service type of account of theChat is not iMessage then error "Unexpected message service"
        return theChat
    end tell
end enrolledChat

on verifyRoute(expectedID)
    my enrolledChat(expectedID)
    return true
end verifyRoute

on sendReplyRequest(expectedID, requestText)
    set destination to my enrolledChat(expectedID)
    tell application id "com.apple.MobileSMS" to send requestText to destination
    return true
end sendReplyRequest
"""

private func runHandler(_ name: String, arguments: [String]) throws {
    let parameters = NSAppleEventDescriptor.list()
    for (index, argument) in arguments.enumerated() {
        parameters.insert(NSAppleEventDescriptor(string: argument), at: index + 1)
    }
    let event = NSAppleEventDescriptor(
        eventClass: AEEventClass(kASAppleScriptSuite),
        eventID: AEEventID(kASSubroutineEvent),
        targetDescriptor: nil,
        returnID: AEReturnID(kAutoGenerateReturnID),
        transactionID: AETransactionID(kAnyTransactionID)
    )
    event.setParam(NSAppleEventDescriptor(string: name), forKeyword: AEKeyword(keyASSubroutineName))
    event.setParam(parameters, forKeyword: AEKeyword(keyDirectObject))
    guard let script = NSAppleScript(source: library) else { throw SenderError.messagesRejected }
    var error: NSDictionary?
    let result = script.executeAppleEvent(event, error: &error)
    if let code = error?[NSAppleScript.errorNumber] as? Int {
        throw SenderError.appleScriptRejected(code)
    }
    guard error == nil, result.booleanValue else { throw SenderError.messagesRejected }
}

private func openRequestInput() throws -> FileHandle {
    let arguments = CommandLine.arguments
    guard arguments.count == 3 else {
        if arguments.count == 2 { return .standardInput }
        throw SenderError.invalidRequest
    }

    let path = arguments[2]
    let descriptor = Darwin.open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    guard descriptor >= 0 else { throw SenderError.invalidRequest }
    let input = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
    var metadata = stat()
    guard fstat(descriptor, &metadata) == 0,
          metadata.st_mode & S_IFMT == S_IFIFO,
          metadata.st_mode & 0o077 == 0,
          metadata.st_uid == getuid(),
          fcntl(descriptor, F_SETFL, 0) == 0 else {
        throw SenderError.invalidRequest
    }
    // Wait for the relay's writer to send a request before reading the FIFO.
    var ready = pollfd(fd: descriptor, events: Int16(POLLIN), revents: 0)
    guard poll(&ready, 1, 8_000) == 1 && ready.revents & Int16(POLLIN) != 0 else {
        throw SenderError.invalidRequest
    }
    return input
}

private func run() throws {
    let command = CommandLine.arguments.dropFirst().first ?? "--send"
    if ["--authorize", "--check-permission"].contains(command) {
        let target = NSAppleEventDescriptor(bundleIdentifier: "com.apple.MobileSMS")
        let status = AEDeterminePermissionToAutomateTarget(
            target.aeDesc, 0x69636874, 0x73656E64, command == "--authorize"
        )
        guard status == noErr else { throw SenderError.automationDenied(status) }
        print("Messages Automation available.")
        return
    }

    let requestInput = try openRequestInput()
    defer {
        if requestInput !== FileHandle.standardInput {
            try? requestInput.close()
        }
    }
    let input = requestInput.readData(ofLength: maxRequestBytes + 1)
    guard !input.isEmpty, input.count <= maxRequestBytes,
          let request = try? JSONDecoder().decode(Request.self, from: input),
          let enrolled = Bundle.main.object(forInfoDictionaryKey: "DotRelayConversationID") as? String,
          request.chatID == enrolled,
          enrolled.hasPrefix("iMessage;-;") || enrolled.hasPrefix("any;-;"),
          request.chatID.utf8.count <= 240,
          !request.chatID.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
    else { throw SenderError.invalidRequest }

    if command == "--verify-chat" {
        try runHandler("verifyRoute", arguments: [request.chatID])
        print("Verified one enrolled iMessage conversation.")
        return
    }

    guard command == "--send", let text = request.message, !text.isEmpty, text.count <= 3_500,
          !text.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains)
    else { throw SenderError.invalidRequest }
    try runHandler("sendReplyRequest", arguments: [request.chatID, text])
    print("Messages accepted one request.")
}


private final class PermissionWindow: NSObject, NSApplicationDelegate {
    private var window: NSWindow?
    private let statusLabel = NSTextField(wrappingLabelWithString:
        "Allow this relay to send requests to your enrolled Dot conversation through Messages.")

    func applicationDidFinishLaunching(_ notification: Notification) {
        let panel = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 440, height: 180),
            styleMask: [.titled, .closable], backing: .buffered, defer: false
        )
        panel.title = "Dot Messages Sender"
        let allow = NSButton(title: "Authorize Messages", target: self, action: #selector(authorize(_:)))
        let layout = NSStackView(views: [statusLabel, allow])
        layout.orientation = .vertical
        layout.alignment = .leading
        layout.spacing = 16
        layout.translatesAutoresizingMaskIntoConstraints = false
        guard let content = panel.contentView else { return }
        content.addSubview(layout)
        NSLayoutConstraint.activate([
            layout.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            layout.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
            layout.topAnchor.constraint(equalTo: content.topAnchor, constant: 24),
        ])
        self.window = panel
        panel.center()
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func authorize(_ button: NSButton) {
        guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.MobileSMS").isEmpty else {
            statusLabel.stringValue = "Open Messages first, then click Authorize Messages."
            return
        }

        button.isEnabled = false
        statusLabel.stringValue = "Waiting for macOS. If a permission dialog appears, click Allow."
        DispatchQueue.global(qos: .userInitiated).async {
            let target = NSAppleEventDescriptor(bundleIdentifier: "com.apple.MobileSMS")
            let result = AEDeterminePermissionToAutomateTarget(target.aeDesc, 0x69636874, 0x73656E64, true)
            DispatchQueue.main.async {
                button.isEnabled = true
                switch result {
                case noErr:
                    self.statusLabel.stringValue = "Messages Automation is enabled for this relay."
                case OSStatus(errAEEventNotPermitted):
                    self.statusLabel.stringValue = "In System Settings → Privacy & Security → Automation, expand Dot Messages Sender and enable Messages."
                case OSStatus(procNotFound):
                    self.statusLabel.stringValue = "Open Messages first, then click Authorize Messages."
                default:
                    self.statusLabel.stringValue = "macOS could not complete the permission request (\(result))."
                }
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

private func showPermissionWindow() {
    let app = NSApplication.shared
    let delegate = PermissionWindow()
    app.delegate = delegate
    app.setActivationPolicy(.regular)
    withExtendedLifetime(delegate) { app.run() }
}

if CommandLine.arguments.count == 1 {
    showPermissionWindow()
    exit(0)
}

do {
    try run()
} catch SenderError.automationDenied(let status) {
    print("Messages Automation unavailable (\(status)).")
    exit(1)
} catch SenderError.appleScriptRejected(let code) {
    print("Messages rejected the enrolled conversation operation (\(code)).")
    exit(1)
} catch SenderError.invalidRequest {
    print("Invalid relay request.")
    exit(1)
} catch {
    print("Messages rejected the enrolled conversation operation.")
    exit(1)
}
