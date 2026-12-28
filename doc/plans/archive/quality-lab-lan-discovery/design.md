# Quality Lab LAN discovery and history sync

## Scope

Add bounded, read-only Decaid LAN discovery to the standalone Quality Lab service. When no explicit
DECAID_BASE_URL is configured, the service probes configured private subnets on Decaid's documented
HTTP port, validates candidates through /api/v1/manifest and /api/v1/info, and synchronizes history
only when exactly one candidate is found. Explicit URLs retain the existing path.

## Acceptance

- Discovery probes only configured CIDR hosts and configured Decaid ports with bounded concurrency,
timeouts, response sizes, and no redirects.
- Candidates are accepted only after both identity endpoints validate as Decaid. Discovery never
sends an API token to an unselected candidate.
- Zero candidates and multiple candidates produce inspectable local state and do not write source
history. A single candidate uses a stable URL-derived source instance and existing transactional sync.
- /health reports discovery configuration and the last discovery result. A local discovery endpoint
can refresh the result. The UI labels the action when it is discovering.
- Docker documents and configures the Unraid LAN subnet. Unit tests cover identity validation,
zero/multiple candidates, token isolation, and auto-sync. Existing Quality Lab tests remain green.

## Verification

Run pytest for quality_lab. Deploy the updated image on Unraid with the existing data volume,
confirm health, discovery state, and read-only sync behavior. No physical coffee-machine control
or writes are performed.
