import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import uuid

import test_multica_transcript_bridge as transport_tests

SPEC = importlib.util.spec_from_file_location("queue_worker", Path(__file__).with_name("multica_transcript_queue.py"))
queue_worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(queue_worker)


class QueueTests(unittest.TestCase):
    # Reuse the synthetic fixture. No real transcript or credentials are used.
    def setUp(self):
        transport_tests.BridgeTests.setUp(self)
        self.spool = self.directory.parent
        self.archive_temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.archive_temp.cleanup)
        self.archive = Path(self.archive_temp.name) / "archive"

    def drain(self, **kwargs):
        return queue_worker.drain_queue(self.spool, self.archive, "unused-cli", "project-1", "agent-1", "brief",
                                        cli_factory=lambda *args: self.cli, **kwargs)

    def test_delivery_archives_bundle_and_leaves_completely_empty_queue(self):
        self.drain()
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertTrue((self.archive / self.directory.name / "delivery.json").exists())
        self.assertTrue((self.archive / ".worker.lock").exists())
        self.assertEqual(self.cli.dispatches, 1)

    def test_empty_queue_does_not_construct_cli(self):
        shutil.move(self.directory, self.archive_temp.name + "/synthetic-source")
        def unexpected(*args):
            self.fail("An empty queue must not call the CLI")
        self.assertEqual(queue_worker.drain_queue(self.spool, self.archive, "unused", "project", "agent", "brief",
                                                  cli_factory=unexpected), [])
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_failed_upload_stays_pending_and_retries_same_issue(self):
        self.cli.fail_upload = True
        with self.assertRaises(queue_worker.HandoffError):
            self.drain()
        self.assertTrue(self.directory.exists())
        self.cli.fail_upload = False
        self.drain()
        self.assertEqual((self.cli.creates, self.cli.dispatches), (1, 1))
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_republished_job_uses_archived_journal_without_second_dispatch(self):
        self.drain()
        shutil.copytree(self.archive / self.directory.name, self.directory)
        (self.directory / "delivery.json").unlink()
        result = self.drain()
        self.assertTrue(result[0]["duplicate"])
        self.assertEqual((self.cli.creates, self.cli.uploads, self.cli.dispatches), (1, 1, 1))
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual(len(list((self.archive / "duplicates").iterdir())), 1)

    def test_changed_republished_source_is_retained_and_refused(self):
        self.drain()
        shutil.copytree(self.archive / self.directory.name, self.directory)
        (self.directory / "transcript.txt").write_bytes(b"corrupt")
        with self.assertRaises(queue_worker.HandoffError):
            self.drain()
        self.assertTrue(self.directory.exists())
        self.assertEqual(self.cli.dispatches, 1)

    def test_stage_only_archive_does_not_dispatch(self):
        self.drain(stage_only=True)
        self.assertEqual(self.cli.dispatches, 0)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_arrival_during_delivery_is_drained_without_a_second_event(self):
        original_deliver = queue_worker.deliver
        second = self.spool / str(uuid.uuid4()).upper()
        def deliver_and_publish(*args, **kwargs):
            state = original_deliver(*args, **kwargs)
            if not second.exists() and args[0].resolve() == self.directory.resolve():
                shutil.copytree(self.directory, second)
                (second / "delivery.json").unlink()
                event = json.loads((second / "event.json").read_bytes())
                event["job_id"] = second.name
                (second / "event.json").write_text(json.dumps(event))
            return state
        def cli_factory(executable, directory):
            self.cli.directory = directory
            return self.cli
        with patch.object(queue_worker, "deliver", side_effect=deliver_and_publish):
            result = queue_worker.drain_queue(self.spool, self.archive, "unused", "project-1", "agent-1", "brief",
                                               cli_factory=cli_factory)
        self.assertEqual(len(result), 2)
        self.assertEqual(self.cli.creates, 2)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_republished_manifest_cannot_impersonate_another_job(self):
        self.drain()
        shutil.copytree(self.archive / self.directory.name, self.directory)
        event = json.loads((self.directory / "event.json").read_bytes())
        event["job_id"] = str(uuid.uuid4())
        (self.directory / "event.json").write_text(json.dumps(event))
        with self.assertRaises(queue_worker.HandoffError):
            self.drain()
        self.assertTrue(self.directory.exists())


if __name__ == "__main__":
    unittest.main()
