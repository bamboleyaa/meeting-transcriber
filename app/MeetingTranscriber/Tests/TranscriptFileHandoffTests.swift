import CryptoKit
import Foundation
@testable import MeetingTranscriber
import XCTest

final class TranscriptFileHandoffTests: XCTestCase {
    private func job() -> ProtocolWebhook.JobInfo {
        ProtocolWebhook.JobInfo(
            jobID: UUID(),
            title: "Synthetic meeting",
            appName: "Test",
            meetingStartTime: nil,
            participants: ["Speaker A"],
        )
    }

    private func directory() throws -> URL {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: url) }
        return url
    }

    func testLongTranscriptKeepsEveryByteAndPublishesHash() throws {
        let root = try directory()
        let info = job()
        let text = String(repeating: "[00:00] Speaker A: Synthetic Ж 🧪 \"line\"\n", count: 12000) + "END-OF-MEETING\n"
        XCTAssertGreaterThan(text.utf8.count, ProtocolWebhook.maxTranscriptBytes)
        try TranscriptFileHandoff.enqueue(job: info, transcript: text, filename: "meeting.txt", directory: root)
        let bundle = root.appendingPathComponent(info.jobID.uuidString)
        let manifest = try JSONDecoder().decode(
            TranscriptFileHandoff.Manifest.self,
            from: Data(contentsOf: bundle.appendingPathComponent("event.json")),
        )
        let data = try Data(contentsOf: bundle.appendingPathComponent(manifest.artifact.filename))
        XCTAssertEqual(data, Data(text.utf8))
        XCTAssertEqual(manifest.artifact.bytes, data.count)
        XCTAssertEqual(manifest.artifact.sha256, SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined())
        XCTAssertEqual(manifest.version, 2)
        XCTAssertEqual(manifest.event, "transcript.ready")
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: root.path).count, 1)
        let mode = try FileManager.default.attributesOfItem(atPath: bundle.appendingPathComponent("transcript.txt").path)
        XCTAssertEqual(mode[.posixPermissions] as? Int, 0o600)
    }

    func testDuplicateIsIdempotentAndChangedTranscriptIsRejected() throws {
        let root = try directory()
        let info = job()
        try TranscriptFileHandoff.enqueue(job: info, transcript: "original", filename: "test.txt", directory: root)
        try TranscriptFileHandoff.enqueue(job: info, transcript: "original", filename: "renamed.txt", directory: root)
        XCTAssertThrowsError(try TranscriptFileHandoff.enqueue(
            job: info,
            transcript: "changed",
            filename: "test.txt",
            directory: root,
        ))
        let saved = try String(
            contentsOf: root.appendingPathComponent(info.jobID.uuidString)
                .appendingPathComponent("transcript.txt"),
            encoding: .utf8,
        )
        XCTAssertEqual(saved, "original")
    }

    func testInvalidDirectoryDoesNotSelectLegacyDelivery() {
        XCTAssertThrowsError(try TranscriptFileHandoff.configuredDirectory(environment: [
            TranscriptFileHandoff.directoryVariable: "relative/path",
        ]))
        XCTAssertThrowsError(try TranscriptFileHandoff.configuredDirectory(environment: [
            TranscriptFileHandoff.directoryVariable: "",
        ]))
        XCTAssertNil(try TranscriptFileHandoff.configuredDirectory(environment: [:]))
    }

    @MainActor
    func testProductionEntryPointChoosesFileDeliveryWithoutWebhookURL() async throws {
        let root = try directory()
        let info = job()
        ProtocolWebhook.deliverTranscriptIfConfigured(
            job: info, transcriptFilename: "test.txt", transcript: "FULL END", url: nil,
            environment: [TranscriptFileHandoff.directoryVariable: root.path],
        ) { _ in XCTFail("File handoff unexpectedly failed") }
        let event = root.appendingPathComponent(info.jobID.uuidString).appendingPathComponent("event.json")
        let published = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            FileManager.default.fileExists(atPath: event.path)
        }, object: nil)
        await fulfillment(of: [published], timeout: 5)
        let text = try String(
            contentsOf: event.deletingLastPathComponent().appendingPathComponent("transcript.txt"),
            encoding: .utf8,
        )
        XCTAssertEqual(text, "FULL END")
    }

    @MainActor
    func testProductionEntryPointReportsFileFailure() async throws {
        let root = try directory()
        let file = root.appendingPathComponent("not-a-directory")
        try Data().write(to: file)
        let failure = expectation(description: "File delivery failure")
        ProtocolWebhook.deliverTranscriptIfConfigured(
            job: job(), transcriptFilename: "test.txt", transcript: "text", url: nil,
            environment: [TranscriptFileHandoff.directoryVariable: file.path],
        ) { _ in failure.fulfill() }
        await fulfillment(of: [failure], timeout: 5)
    }
}
