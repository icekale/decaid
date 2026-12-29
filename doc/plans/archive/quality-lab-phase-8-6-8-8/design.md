# Quality Lab 0.16.0 · Learning centre and phone notifications

Scope: Phase 8.6 (learning centre) and Phase 8.8 (outbound notifications with a phone deep link).
Base: `main` at be2e262e, schema v4, Quality Lab 0.15.0. Result: schema v5, Quality Lab 0.16.0.

## 8.6 Learning centre

`GET /api/v1/learning` is read-only. It reuses the prediction eligibility query and the validation gate. No
new model.

- **Shared query.** `prediction.history_samples(db, source, title, before)` is the former `_history`. `predict`
  and the learning view both call it. `prediction.progress(samples)` returns `collecting`, `uniform`,
  `validating`, `weak` or `ready` without a target. `_estimate` keeps `validation` for `distant` results.
- **Next basis.** All eligible rated shots of a profile earlier than now.
- **Reference basis.** The latest eligible shot of the profile with an offset timestamp. Its status, samples and
  validation come from `store.prediction_for`, which is the same call the review endpoint makes. This includes
  `distant` and `incomplete`. A consistency test removes neighbours for the full history so the reference is `distant`, and checks that the estimator agrees.
- **Rules.** 35 is the minimum, not a guarantee. A valid 0 counts. Uniform ratings stay uniform. Reverse
  backfilling leaves no earlier training for each held-out shot, so validation count is 0 and status is
  `validating`. Save time is not treated as invalid by itself.
- **Time types.** Offset-bearing ratings are compared. Local-time-only ratings are gaps.
- **Tuning.** Descriptive counts of batch, grinder and dial groups with at least five ratings. The constants
  are 5, median gain 1 and α 0.05.
- **Gaps.** Over eligible shots:
  - unrated, batch, grinder, dial, missing offset;
  - measured dose missing when there is no manual dose and the outcome dose is not positive, or equals the target;
  - measured yield missing when there is no manual yield and the outcome yield is not positive;
  - source enjoyment that is normalized to `0 < score ≤ 10`, eligible and without a local rating (matches the
    **将 Decaid 喜好分 … 填入草稿** condition in `app.js`);
  - stale count.
- **Next steps.** The browser builds gap lists from the overview items it already loads. The learning response
  supplies `source_enjoyment_ids` for exactly the ratings available to confirm. The browser uses `priorities`
  for tasting candidates and the existing record dialog for each gap. Buttons open trials and batch
  organisation. The server adds no second ranking.

## 8.8 Notifications and phone deep link

### Trust and configuration

- All channels are off by default. A channel is on when its URL or key is set. An empty value is unset, which
  matches Compose defaults. A blank value (only whitespace) is rejected.
- `QUALITY_LAB_UI_BASE_URL` is an operator setting for the reverse-proxied HTTPS workspace. It is never derived
  from a request. HTTPS is required, except loopback HTTP for tests. Spaces, control characters, `#`, `?`,
  credentials, empty ports and ports outside 1–65535 are rejected.
- Links use the URL fragment. `source` is the hashed `source_instance` and not a device address. A fragment
  is not sent to the server or proxy.
- Host, Origin, bind and permission rules are unchanged. Notifications are outbound only.

### Channels

| Channel | Request |
| --- | --- |
| Generic webhook | `POST` JSON. Optional HMAC-SHA256 of `timestamp.body`. A secret must be 16+ characters with no surrounding spaces. |
| Home Assistant | `POST` JSON to a webhook URL. The ID is the only secret. Plain HTTP is accepted for local-network hosts. |
| Bark | `GET {server}/{key}/{title}/{message}` with `group`, `level=active` and `url`. Path segments are quoted. Non-200 JSON `code` is a failure. |

Plain HTTP is accepted for loopback, private IP, `.local`, `.lan`, `.home.arpa` and single-label names. The
trade-off is that the webhook ID or Bark key travels in clear text on the LAN. The README records it.
Destinations are not stored. A truncated SHA-256 fingerprint of `kind + URL` is stored. Telegram and Web Push
are deferred.

### Content

The payload carries event ID, type, timestamp, source instance and a shot summary: ID, local time, profile,
measured dose and duration. Batch, grinder, dial, coffee and roaster are added only when
`QUALITY_LAB_NOTIFY_INCLUDE_BEAN=true`, and they are read from `lab_shots` at send time. Ratings and notes are
never sent. The body has `links.taste` and `links.report` when a base URL exists. Bark uses the taste link.

### Queueing

Queueing happens after the sync loop, from the list of genuinely new shot rows in that run.

1. A baseline must exist for the source. The baseline is written only when the run ends with status `ok`.
   Partial runs and held deletions do not write it. A first empty incremental poll writes it too.
2. Only shots whose current review is `pending`, version 0, eligible, not deleted, without a rating, and whose
   profile is neither blank nor maintenance are candidates.
3. The timestamp needs an offset and lies from now minus 30 minutes to now plus 60 seconds.
4. The candidates of one sync are ordered newest first. At most three become individual `shot.created` rows
   per destination. The rest become one `shots.digest` row whose anchor is the newest overflow shot and whose
   `item_count` is the overflow count. Nothing is held back for later ticks.
5. Restores cancel pending rows with `restored`. Annotation-only edits keep rows pending. Changes to the
   timestamp or the feature input hash cancel them with `revised` at dispatch.

The outbox stores only IDs, kind, destination fingerprint, count, timestamp, feature input hash, creation time,
status, attempts, next attempt, and an error code. It has no profile, bean or link data. The event ID is
computed from source, shot, kind and fingerprint, so it is stable across retries and restarts. Unique key
`(source, shot, kind, fingerprint)` prevents duplicates.

### Dispatch

- A background thread drains the active source's outbox every five seconds. Disabling all channels runs one
  cleanup pass. Removing a channel cancels pending retries even before their next scheduled attempt. Health
  includes the active source's baseline flag and counts. Sync performs no notification HTTP requests.
- Each row is rechecked before sending. Destination removed or changed gives `superseded`. Ineligible, rated,
  maintenance or missing gives `ineligible`. Deleted gives `deleted`. A changed timestamp or hash gives `revised`.
  Created more than two hours ago gives `expired`. Restored gives `restored`.
- Redirects are disabled and the proxy is bypassed. Timeout is five seconds. Responses are read up to 4 KiB and
  discarded.
- Attempts: the first attempt plus three retries, after 1, 5 and 15 minutes. Timeout, network, internal error,
  408, 429 and 5xx are retryable. Other 4xx codes, Bark rejection and config errors are final.
- `http.client.HTTPException` and unexpected exceptions become `network` or `internal` and are retryable. One
  failing row cannot stop the loop.
- Errors are stored as codes only.
- Retries can cause duplicate deliveries. Both JSON receivers can deduplicate with the event ID.

### Phone navigation

The browser validates the source and shot before changing the selection. An open dialog defers navigation
until it closes. A rated shot opens the report, including a shot rated zero. A missing shot leaves the current
selection intact. The browser clears the fragment after the requested view opens.

### Schema v5

- `notification_baseline(source_instance PK, established_at)`. The migration inserts a baseline for every existing
  source, so an upgraded history is never notified.
- `notification_outbox(...)` as described above.

`init_db` runs the schema update in one transaction. The v3 and v4 upgrade tests exercise existing records
with both notification tables absent, and verify that migration establishes a baseline and preserves history.
