# Quality Lab provider settings and model selection

The first launch needs a usable AI form even when the container has no key. This extends
the server-only configuration from [Phase 10](../quality-lab-phase-10/design.md). A source can
override the server defaults by saving an HTTPS API base and key together. The server keeps
web-entered keys in private files next to the database. The settings transaction selects the
file and updates consent, model, limit and automatic analysis together. A blank key can reuse
the existing credential only for the same endpoint. Changing endpoints requires a fresh opt-in.

Schema 8 adds provider references and a bounded model catalog cache. Fetching a list can use
draft credentials before saving. SQLite stores model IDs, display names and timestamps per
source and SHA-256 fingerprint of the endpoint and credential. A source retains at most eight
lists, including earlier credentials, until eviction or reset. Opening settings reads local data. Explicit refresh
contacts the provider. An unavailable catalog must leave manual entry and cached choices usable.

Verify an upgrade from schema 7, key replacement and removal, old-client writes, provider
changes, cache isolation, failed and out-of-order requests, live filtering, keyboard selection,
mobile layout, and an end-to-end connection test with a controlled HTTPS provider.
