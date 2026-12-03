import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import uuid

SPEC = importlib.util.spec_from_file_location("bridge", Path(__file__).with_name("multica_transcript_bridge.py"))
bridge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge)


class FakeCLI:
    def __init__(self, directory):
        self.directory = directory
        self.issue = None
        self.uploaded = None
        self.creates = self.dispatches = self.uploads = 0
        self.fail_upload = self.corrupt_download = self.lose_create = self.lose_dispatch = False
        self.lose_upload = False

    def run(self, *args, json_output=True):
        def flag(name):
            return args[args.index(name) + 1]

        if args[:2] == ("issue", "create"):
            self.creates += 1
            self.issue = dict(id="issue-1", project_id=flag("--project"), description=flag("--description"),
                              description_revision=0, status="backlog", assignee_id=None, attachments=[])
            if self.lose_create:
                self.lose_create = False
                raise bridge.HandoffError("Lost create response")
        elif args[:2] == ("issue", "search"):
            return [copy.deepcopy(self.issue)] if self.issue else []
        elif args[:2] == ("issue", "get"):
            return copy.deepcopy(self.issue)
        elif args[:2] == ("issue", "update"):
            if "--attachment" in args:
                self.uploads += 1
                if self.fail_upload:
                    raise bridge.HandoffError("Upload failed")
                work = next(self.directory.glob(".upload-*"))
                self.uploaded = (work / "transcript.txt").read_bytes()
                self.issue["description"] = (work / "description.md").read_text(encoding="utf-8")
                self.issue["description_revision"] += 1
                self.issue["attachments"] = [dict(id="attachment-1", filename="transcript.txt",
                                                   size_bytes=len(self.uploaded))]
                if self.lose_upload:
                    self.lose_upload = False
                    raise bridge.HandoffError("Lost upload response")
            if "--assignee-id" in args:
                self.dispatches += 1
                self.issue.update(assignee_id=flag("--assignee-id"), status=flag("--status"))
                if self.lose_dispatch:
                    self.lose_dispatch = False
                    raise bridge.HandoffError("Lost dispatch response")
        elif args[:2] == ("attachment", "download"):
            content = self.uploaded[:-1] if self.corrupt_download else self.uploaded
            (Path(flag("--output-dir")) / "transcript.txt").write_bytes(content)
            return None
        else:
            raise AssertionError(args)
        return copy.deepcopy(self.issue)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / str(uuid.uuid4()).upper()
        self.directory.mkdir()
        self.data = ("[00:00] Speaker A: Synthetic Ж 🧪 \"line\"\n" * 12000 + "END-OF-MEETING\n").encode()
        self.assertGreater(len(self.data), 200 * 1024)
        self.event = dict(event="transcript.ready", version=2, job_id=self.directory.name,
                          title="Synthetic test", app="Test", participants=["Speaker A"],
                          artifact=dict(filename="transcript.txt", bytes=len(self.data),
                                        sha256=hashlib.sha256(self.data).hexdigest()))
        (self.directory / "event.json").write_text(json.dumps(self.event))
        (self.directory / "transcript.txt").write_bytes(self.data)
        self.cli = FakeCLI(self.directory)

    def deliver(self, **kwargs):
        return bridge.deliver(self.directory, self.cli, "project-1", "agent-1", "Build notes from the full file.", **kwargs)

    def test_long_file_reaches_analysis_gate_intact_and_retries_do_not_duplicate(self):
        state = self.deliver()
        self.assertEqual(state["phase"], "dispatched")
        self.assertEqual(self.cli.uploaded, self.data)
        self.assertEqual(self.cli.dispatches, 1)
        self.assertIn(self.event["artifact"]["sha256"], self.cli.issue["description"])
        self.assertNotIn(self.data[:50].decode(), self.cli.issue["description"])
        self.deliver()
        self.assertEqual((self.cli.creates, self.cli.uploads, self.cli.dispatches), (1, 1, 1))

    def test_failed_upload_stays_unassigned_then_retries_on_same_issue(self):
        self.cli.fail_upload = True
        with self.assertRaises(bridge.HandoffError):
            self.deliver()
        self.assertIsNone(self.cli.issue["assignee_id"])
        self.assertEqual(self.cli.dispatches, 0)
        self.cli.fail_upload = False
        self.deliver()
        self.assertEqual((self.cli.creates, self.cli.dispatches), (1, 1))

    def test_incomplete_download_never_starts_analysis_and_can_be_retried(self):
        self.cli.corrupt_download = True
        with self.assertRaisesRegex(bridge.HandoffError, "mismatch"):
            self.deliver()
        self.assertEqual(self.cli.dispatches, 0)
        self.cli.corrupt_download = False
        self.deliver()
        self.assertEqual((self.cli.creates, self.cli.uploads, self.cli.dispatches), (1, 1, 1))

    def test_lost_create_response_recovers_marker_instead_of_creating_duplicate(self):
        self.cli.lose_create = True
        with self.assertRaises(bridge.HandoffError):
            self.deliver()
        self.deliver()
        self.assertEqual((self.cli.creates, self.cli.dispatches), (1, 1))

    def test_lost_upload_response_reuses_verified_attachment(self):
        self.cli.lose_upload = True
        with self.assertRaises(bridge.HandoffError):
            self.deliver()
        self.deliver()
        self.assertEqual((self.cli.creates, self.cli.uploads, self.cli.dispatches), (1, 1, 1))

    def test_ambiguous_create_without_search_match_stops_instead_of_duplicating(self):
        self.cli.lose_create = True
        with self.assertRaises(bridge.HandoffError):
            self.deliver()
        self.cli.issue = None
        with self.assertRaisesRegex(bridge.HandoffError, "unknown"):
            self.deliver()
        self.assertEqual(self.cli.creates, 1)

    def test_lost_dispatch_response_does_not_start_second_agent(self):
        self.cli.lose_dispatch = True
        with self.assertRaises(bridge.HandoffError):
            self.deliver()
        self.deliver()
        self.assertEqual(self.cli.dispatches, 1)

    def test_corrupt_source_stops_before_creating_issue(self):
        (self.directory / "transcript.txt").write_bytes(self.data[:-1])
        with self.assertRaisesRegex(bridge.HandoffError, "mismatch"):
            self.deliver()
        self.assertEqual(self.cli.creates, 0)

    def test_stage_only_does_not_assign_or_start_agent(self):
        self.assertEqual(self.deliver(dispatch=False)["phase"], "verified")
        self.assertEqual(self.cli.dispatches, 0)
        self.deliver(dispatch=False)
        self.assertEqual((self.cli.creates, self.cli.uploads), (1, 1))

    def test_retargeting_a_job_is_refused(self):
        self.deliver(dispatch=False)
        with self.assertRaisesRegex(bridge.HandoffError, "Target"):
            bridge.deliver(self.directory, self.cli, "project-2", "agent-1", "brief")


if __name__ == "__main__":
    unittest.main()
