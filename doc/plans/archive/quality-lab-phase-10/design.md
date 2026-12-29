# Quality Lab Phase 10 — API coffee coach

Quality Lab computes measurements, eligibility, historical comparisons and rating estimates
from telemetry. An optional remote model explains this evidence in Chinese. The standalone
Python service uses OpenAI-compatible Chat Completions over HTTPS. The browser retains the
local question matcher so the workspace can also run offline.

## 10.1 Connection and consent

Keep the API key and base URL in server configuration. The browser shows the provider host
and source and saves the model ID, daily limit and separate opt-ins for cloud and automatic
analysis. Both start off. Bind consent to the endpoint and check the settings version on every
request. A connection test sends only a synthetic question. Use timeouts and a 128 KiB
response limit. Reject redirects. Expose fixed error messages and HTTP status codes to keep
credentials and provider response bodies out of error logs and browser messages.

Schema 7 adds settings, usage, reports and queued jobs to the standalone SQLite database.
The shared credential has a database-wide daily counter in the configured time zone. Reserve
one request atomically against the active source's limit before each provider call, including
tests, failed attempts and tool continuations. Count tokens when the provider reports them.

## 10.2 Shot analysis

Send selected measurements, historical summaries, ratings, diagnostic states and anomaly
intervals for an eligible shot. Include the previous eligible shot in the same brew session
when available. Keep source and shot identifiers, raw traces, names and free text from the
record local. Link each returned section to one to three supplied facts. Fill numerical
placeholders locally and reject unknown references, malformed sections and literal numerical
readings. The user can inspect the charts and comparisons to judge the model's interpretation.

Keep one report per revision with a digest covering the endpoint, model, prompt, review
version and evidence. A two-minute reservation prevents duplicate generation for the same
inputs. Release SQLite write locks during the network request. Recheck the saved evidence,
settings version and reservation before storing the observation, hypothesis, next step
and tasting question. Opening the report reads the local cache.

Use the existing first-sync baseline. After opt-in, enqueue first sightings of shots extracted
since consent, allowing up to 30 minutes of sync delay and one minute of clock skew. Updates
and restores skip the queue. A single worker checks eligibility and consent outside sync.
Discard expired jobs after 30 minutes and clear pending jobs on settings changes. Use manual
retry after a failed or interrupted call to bound spend.

## 10.3 Conversation

Require an explicit cloud choice for questions. Disclose that the current question and the
last four successful cloud exchanges go to the provider. Hold this context in tab memory
for the selected shot. Clear it on reset or changes to source, shot, scope, review or settings.
If a request fails, switch back to the browser's local answer for the same question.

Up to three provider requests per question can invoke four distinct, parameterless tools.
The server fixes the source and shot, enables SQLite query-only mode for evidence reads
and rechecks the evidence before returning an answer. Tools cover the session predecessor,
baseline, drift, bean history, golden shot, similar shots, preferences and trials. Preferences
keep satisfaction and numeric ratings distinct and require a current predecessor for relative
feedback. These fixed queries use the existing analysis modules and expose only selected
facts. The model has no machine controls or review actions.

## Acceptance

Exercise v6 migration with saved history, disabled operation, API failure and redaction,
concurrent quota enforcement, cache invalidation, automatic sync boundaries, malformed
evidence, read-only tools and tool limits. Verify Chinese reports, evidence navigation and
offline fallback using synthetic shots and a controlled HTTPS provider.
