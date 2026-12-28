# Quality Lab incremental shot sync

The Decaid plugin event shotStored follows storage. The public WebSocket snapshot can end before
storage completes. Quality Lab should work with the installed Decaid version using its history API.

An opt-in worker checks the most recent five persisted summaries with If-None-Match. A changed
page, startup, recovery or a five-minute deadline calls for comparing the unordered ID list to the
active rows for this source. Fetch full records only for missing or returning IDs and changed recent
summaries. This also covers annotations edited after a shot. Manual and scheduled full reconciliation
remain available for older edits and removals. Only a full reconciliation can hide a source shot.

Use the existing sync lock, staged revision and review machinery. Advance the conditional validator
only on success. Errors retry with a fresh page. Discovery must recover after an outage and keep
credentials scoped to explicit URLs. Keep the last full sync and its deletion confirmation separate
from the background status. Refresh an open history list on publication without discarding drafts.

Verify conditional reads, a burst of shots, retries, reconnects, soft deletion safeguards, concurrent
manual sync, reviews and source isolation with a test server. Exercise the worker with the live
read-only history and verify the authenticated Unraid service and its idle request behavior.
