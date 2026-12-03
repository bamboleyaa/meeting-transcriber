import CryptoKit
import Foundation

/// A durable, opt-in alternative to embedding transcript text in a webhook.
/// A CLI bridge uploads the file and verifies its bytes before assigning work.
enum TranscriptFileHandoff {
    static let directoryVariable = "MEETINGTRANSCRIBER_FILE_HANDOFF_DIR"

    struct Artifact: Codable, Equatable {
        let filename: String
        let bytes: Int
        let sha256: String
    }

    struct Manifest: Codable, Equatable {
        let event: String
        let version: Int
        let jobID: String
        let title: String
        let app: String
        let meetingStart: String?
        let participants: [String]
        let participantEmails: [String]
        let originalFilename: String
        let artifact: Artifact

        enum CodingKeys: String, CodingKey {
            case event, version, title, app, participants, artifact
            case jobID = "job_id"
            case meetingStart = "meeting_start"
            case participantEmails = "participant_emails"
            case originalFilename = "original_filename"
        }
    }

    enum Failure: Error {
        case invalidDirectory, changedTranscript
    }

    /// nil disables this transport. An invalid configured path fails closed;
    /// it must never silently fall back to a possibly truncated webhook.
    static func configuredDirectory(environment: [String: String] = ProcessInfo.processInfo.environment) throws -> URL? {
        guard let path = environment[directoryVariable] else { return nil }
        guard path.hasPrefix("/"), !path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw Failure.invalidDirectory
        }
        return URL(fileURLWithPath: path, isDirectory: true)
    }

    /// Publish the directory atomically, after both files have been written.
    /// Published jobs are immutable: late renaming cannot replace a file a
    /// bridge is already uploading. Repeated identical submissions are a no-op.
    static func enqueue(job: ProtocolWebhook.JobInfo, transcript: String, filename: String, directory: URL) throws {
        let manager = FileManager.default
        let data = Data(transcript.utf8)
        let manifest = Manifest(
            event: transcriptEventName, version: 2, jobID: job.jobID.uuidString,
            title: job.title, app: job.appName, meetingStart: ProtocolWebhook.isoString(job.meetingStartTime),
            participants: job.participants, participantEmails: job.participantEmails, originalFilename: filename,
            artifact: Artifact(
                filename: "transcript.txt",
                bytes: data.count,
                sha256: SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined(),
            ),
        )
        try manager.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700],
        )
        let destination = directory.appendingPathComponent(job.jobID.uuidString, isDirectory: true)
        let staging = directory.appendingPathComponent(".\(UUID().uuidString)", isDirectory: true)
        try manager.createDirectory(
            at: staging,
            withIntermediateDirectories: false,
            attributes: [.posixPermissions: 0o700],
        )
        defer { try? manager.removeItem(at: staging) }
        let textURL = staging.appendingPathComponent(manifest.artifact.filename)
        try data.write(to: textURL, options: .atomic)
        try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: textURL.path)
        let eventURL = staging.appendingPathComponent("event.json")
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        try encoder.encode(manifest).write(to: eventURL, options: .atomic)
        try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: eventURL.path)
        do {
            try manager.moveItem(at: staging, to: destination)
        } catch {
            // A concurrent producer may have won the rename.
            guard let existing = try? Data(contentsOf: destination.appendingPathComponent("event.json")),
                  let previous = try? JSONDecoder().decode(Manifest.self, from: existing),
                  previous.artifact == manifest.artifact,
                  let saved = try? Data(contentsOf: destination.appendingPathComponent(manifest.artifact.filename)),
                  saved == data
            else { throw Failure.changedTranscript }
        }
    }
}
