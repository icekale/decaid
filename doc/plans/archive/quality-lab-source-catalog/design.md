# Quality Lab source catalogs

Decaid stores beans, roast batches and grinders separately from historical workflow
snapshots. Read the three active lists on full sync, at incremental startup, on new
or updated shots and at the periodic ID check. Cache only fields used by Quality Lab
in SQLite schema 11, keyed by source, list and Decaid ID. Keep each last good list
through unsupported endpoints or a failed fetch. Fetch outside write transactions.

Show unbatched beans as templates and real batches by ID. Resolve missing labels on
explicit references. Preserve recorded names, local edits, favorites and defaults.
Creating a catalog entry alone supplies no evidence about a past shot. Saving a batch
in Quality Lab creates a local record and the operator chooses whether to activate it.

Trace Pro also keeps private dial memory in the skin. Allow explicit selection of
bag and grinder names from its version 1 export in the browser. Only names chosen
and saved through the existing forms reach Quality Lab.

On offline startup the server can recover a unique source from either its history or
its cached catalog. A database with several sources requires an explicit or discovered source.
