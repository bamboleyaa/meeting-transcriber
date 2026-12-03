#!/usr/bin/env python3
"""Drain a launchd QueueDirectories spool without idle polling.

Only pending bundles live in the watched directory. Complete bundles, their
delivery journals and the worker lock live outside it. No CLI calls occur
when the queue is empty, and no resident Python process is required.
"""

import fcntl
import json
from pathlib import Path
import uuid

from multica_transcript_bridge import CLI, HandoffError, atomic_json, deliver, verify


def pending_bundles(spool):
    result = []
    for path in sorted(Path(spool).iterdir()):
        if path.is_symlink() or not path.is_dir() or path.name.startswith("."):
            continue
        try:
            uuid.UUID(path.name)
        except ValueError:
            continue
        result.append(path)
    return result


def completed(state, stage_only):
    return state.get("phase") == "dispatched" or (stage_only and state.get("phase") == "verified")


def drain_queue(spool, archive, executable, project, agent, brief, stage_only=False, cli_factory=CLI):
    spool, archive = Path(spool).resolve(), Path(archive).resolve()
    if spool == archive or spool in archive.parents or archive in spool.parents:
        raise HandoffError("Queue and archive must be separate directories")
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    # This file MUST NOT be in QueueDirectories: even an empty lock file
    # there would keep launchd restarting the worker indefinitely.
    lock_path = archive / ".worker.lock"
    reports = []
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise HandoffError("Another worker owns this queue") from error
        # Drain arrivals made while another bundle was being uploaded too.
        while jobs := pending_bundles(spool):
            for directory in jobs:
                previous = archive / directory.name
                duplicate = previous.exists()
                if duplicate:
                    # The app can republish a job after its original bundle
                    # moved out of the queue. Restore the durable journal
                    # before delivery, so that this does not dispatch twice.
                    original = json.loads((previous / "event.json").read_bytes())
                    current = json.loads((directory / "event.json").read_bytes())
                    state = json.loads((previous / "delivery.json").read_bytes())
                    for manifest in (original, current):
                        if (str(uuid.UUID(manifest["job_id"])) != str(uuid.UUID(directory.name))
                                or manifest.get("event") != "transcript.ready" or manifest.get("version") != 2):
                            raise HandoffError("Archived job identity does not match the queue")
                    if original["artifact"] != current["artifact"] or not completed(state, stage_only):
                        raise HandoffError("Conflicting archived job; human review required")
                    verify((previous / "transcript.txt").read_bytes(), original["artifact"])
                    verify((directory / "transcript.txt").read_bytes(), current["artifact"])
                    # Stage-only duplicates also avoid CLI reads. They are
                    # already verified, with no intention to dispatch here.
                    expected = {"project": project, "agent": agent, "sha256": current["artifact"]["sha256"]}
                    if state.get("target") != expected:
                        raise HandoffError("Archived delivery target changed")
                    atomic_json(directory / "delivery.json", state)
                else:
                    state = deliver(directory, cli_factory(executable, directory), project, agent, brief,
                                    dispatch=not stage_only)
                if not completed(state, stage_only):
                    raise HandoffError("Delivery is incomplete; bundle retained for retry")
                destination = previous
                if duplicate:
                    # Keep every submitted file without leaving a nonempty
                    # pending queue or overwriting the original journal.
                    duplicates = archive / "duplicates"
                    duplicates.mkdir(mode=0o700, exist_ok=True)
                    destination = duplicates / f"{directory.name}-{uuid.uuid4()}"
                directory.rename(destination)
                reports.append({"job_id": directory.name, "issue_id": state["issue_id"],
                                "phase": state["phase"], "duplicate": duplicate})
    return reports
