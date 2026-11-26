import AVFoundation
import Foundation
import Speech

@main
struct TranscribePCM {
    static func main() async throws {
        let bytes = FileHandle.standardInput.readData(ofLength: 16_000 * 2 * 13 + 1)
        guard !bytes.isEmpty, bytes.count <= 16_000 * 2 * 13, bytes.count.isMultiple(of: 2),
              let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000,
                                         channels: 1, interleaved: false),
              let samples = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: UInt32(bytes.count / 2)),
              let destination = samples.int16ChannelData?[0] else {
            throw CocoaError(.fileReadCorruptFile)
        }
        samples.frameLength = UInt32(bytes.count / 2)
        bytes.withUnsafeBytes { input in
            UnsafeMutableRawBufferPointer(start: destination, count: bytes.count).copyMemory(from: input)
        }

        let transcriber = SpeechTranscriber(locale: Locale(identifier: "en-US"), preset: .transcription)
        if await AssetInventory.status(forModules: [transcriber]) != .installed,
           let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            try await request.downloadAndInstall()
        }
        guard await AssetInventory.status(forModules: [transcriber]) == .installed else {
            throw CocoaError(.featureUnsupported)
        }
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        let input = AsyncStream<AnalyzerInput> { continuation in
            continuation.yield(AnalyzerInput(buffer: samples))
            continuation.finish()
        }
        async let transcript = collect(from: transcriber)
        try await analyzer.start(inputSequence: input)
        try await analyzer.finalizeAndFinishThroughEndOfInput()
        print(try await transcript)
    }

    static func collect(from transcriber: SpeechTranscriber) async throws -> String {
        var text: [String] = []
        for try await result in transcriber.results where result.isFinal {
            text.append(String(result.text.characters))
        }
        return text.joined(separator: " ")
    }
}
