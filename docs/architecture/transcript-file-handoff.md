# Complete transcript handoff

An HTTP 200 confirms webhook admission, not that every transcript character
reached the agent. A receiver can shorten inline JSON while constructing an
issue or model context. Increasing the sender's 200 KiB text limit cannot fix
that downstream loss. The legacy transport still has that limit.

## Opt-in file transport

For `transcript.ready`, set `MEETINGTRANSCRIBER_FILE_HANDOFF_DIR` to an absolute
private directory in the **application process environment**. The production
entry point then writes a complete `transcript.txt` and `event.json` in an
immutable, atomically published job directory. This happens before the legacy
webhook-URL check, so a Keychain webhook is not needed for this transport.
File mode replaces inline transcript delivery; it never falls back to inline
text when a write fails. The application reports a job warning on failure and
the original transcript remains in the output directory. Empty/relative
configured paths fail explicitly. This setting does not affect protocol.ready;
use it for installations generating notes on the receiving side.

Manifest version 2 has `event`, `job_id`, meeting metadata, and `artifact`
containing `filename`, UTF-8 `bytes`, and lowercase `sha256`. No transcript text
is embedded in the event. Directories are created with mode 0700 and files with
0600. A job ID cannot be replaced with different text; that condition requires
human review. Identical repeat submissions reuse the published job. Files are
not automatically expired or deleted. Monitor spool failures, disk usage, and
the age of undelivered jobs; keep this directory on a private local volume.

## Multica CLI bridge

The documented generic autopilot webhook does not expose a credential-free
file upload/commit operation. Do not invent a multipart webhook contract or
put a personal API token into the app. `scripts/multica_transcript_bridge.py`
is an explicit alternative that uses the authenticated Multica CLI:

1. Verify the source size and SHA-256 against the manifest.
2. Create an unassigned backlog issue containing a stable handoff marker.
3. Upload the full file using `issue update --attachment --no-start` and add
   the expected hash, size, metadata and configured processing brief.
4. Download the uploaded attachment through `attachment download` and compare
   every byte's size and SHA-256 before assigning any work.
5. Assign the issue to the configured agent with status todo only after that
   verification. The issue's input contract requires the agent to download,
   independently verify, and read every part to EOF before generating notes.

The bridge invokes the absolute executable from `MULTICA_CLI_PATH`, with argv
arrays and without a shell. The CLI owns authentication and authorization.
There is no HTTP client, credential export, or cross-host token copying here.
Run the bridge as an OS account already authorized for the chosen workspace,
project, and agent. Do not persist a task-scoped Multica token for this service.
Always select a CLI profile/workspace authorized for the intended recipient.

Run a single pass (Python 3, Unix/macOS):

```sh
python3 scripts/multica_transcript_bridge.py \
  --spool /private/path/to/spool --project PROJECT_UUID --agent AGENT_UUID \
  --brief-file /private/path/to/processing-brief.md --stage-only
```

`--stage-only` uploads and verifies without starting an agent. Omit it only
after reviewing the target, processing brief and staged result. Invoke the
bridge on demand for automatic delivery and retries; the scripts do not
install a service. Set the environment variable in the application's
actual launch configuration, not just an unrelated terminal. Configure only
one transport and one bridge for the spool. Do not re-send staged file jobs
through the old autopilot webhook.

The local delivery journal records the issue ID before uploading. Upload and
download failures retain the job and leave the issue unassigned. A later pass
reuses that issue; an already uploaded file is verified rather than uploaded
again. A process lock serializes bridge invocations on this spool. If an issue
creation response was lost, recovery searches the stable marker including
closed issues. With zero or multiple matches it stops for human reconciliation
rather than risking another issue. Do not erase delivery journals to retry a
failure. After a lost dispatch response, a started issue is not started again.
Do not share one spool across machines or restore old delivery journals over
live ones: the lock and journal are local, not a distributed transaction.

## No idle polling on macOS

`scripts/multica_transcript_queue.py` provides `pending_bundles` and
`drain_queue` for a short-lived launchd worker. Configure **QueueDirectories**
with the pending spool path and **ThrottleInterval=60**, with no
StartInterval, StartCalendarInterval, RunAtLoad, WatchPaths, or unconditional
KeepAlive. launchd starts the worker when the queue is nonempty and restarts
it while pending work remains. The throttle limits failure retries; it is
not a timer that starts an empty queue. A new job arriving during exit is
still a nonempty queue, so delivery does not depend on observing every file
modification event. The native producer publishes each complete directory
atomically; transient hidden staging directories may cause a worker to wake
before publication finishes.

The worker moves successful bundles into a separate archive with their text,
manifest and delivery journal. Its lock is in that archive, outside the queue.
Only pending bundles and the native producer's temporary staging directories
belong in QueueDirectories: an old `.bridge.lock`, archived job, or unrelated
file there would keep the worker eligible to run. Move legacy lock files out
while the worker is stopped. Recover stale unpublished staging directories
explicitly rather than discarding their files.

The deployment wrapper must check `pending_bundles` **before** fetching any
remote brief or invoking a CLI. The queue helper makes no CLI calls when empty.
It also drains jobs arriving during a pass. A republished completed job is
verified against its archived artifact and journal and archived as a duplicate
without another issue or agent dispatch. A conflicting duplicate stays pending
with an error. Queue and archive must be separate, on the same filesystem for
the final atomic rename. Do not mix the direct bridge runner and queue worker
on one spool: they use different lock locations.

With an empty queue there is no resident Python worker and no scheduled CLI
or network request. This describes the process lifecycle, not a measured
battery or thermal result. Uploading and verifying a completed transcript
still requires work. This file/API transport does not turn the generic
autopilot webhook into an attachment upload endpoint.

This gives a verified attachment at the analysis entrance, not a promise that
an LLM obeyed the reading instructions. The processing brief must require
bounded reads of **all** parts, recorded coverage and a blocked result on any
missing part or mismatch. Tool output truncation is a failed read, not EOF.

## Deployment and rollback

The transport is off by default. Reviewing the PR does not install an app,
change an autopilot or provision credentials. Deployment requires an explicit
application update, an approved launch environment, an authorized bridge
worker, and a reviewed processing brief. Stage a synthetic long transcript
first and independently verify the attachment before enabling dispatch.
Retain the existing processing rules, but supersede inline-payload extraction
and any permission to produce partial notes. Pause the old automation only if
the approved deployment needs it; file-mode transcript events already bypass
its webhook. Drain or explicitly reconcile legacy webhook-outbox entries so
an old queued event cannot create a duplicate of a file-delivered meeting.

To roll back, stop the bridge scheduler and remove the environment setting at
the next safe application restart. Retain the spool and journals for recovery;
legacy queued webhook events and file jobs must be reconciled by job ID before
re-enabling delivery. Do not interrupt an active recording to change transport.

## Verification

```sh
python3 -m unittest discover -s scripts -p 'test_multica_transcript*.py' -v
```

`TranscriptFileHandoffTests` exercises native file publication, a transcript
larger than the old limit, permissions, duplicate/conflicting submissions,
invalid configuration, and the production transport selection. Bridge tests
cover source and download corruption, upload failure/retry, lost create and
dispatch responses, duplicate delivery, target changes, and staging without
dispatch. Use synthetic data only in fixtures and public development artifacts.
