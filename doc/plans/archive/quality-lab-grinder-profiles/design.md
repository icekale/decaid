# Quality Lab grinder profiles

Use the grinder name already stored in reviews and bean batches as the reusable value. Keep
a per-source list of favorites in the Quality Lab SQLite database so an operator can register
a grinder before its first shot and use it across browsers. Schema 9 adds a table keyed by
source and name. Adding and removing a favorite are idempotent operations on that pair.

Load the picker on demand. Allow pinning a manually typed name directly from the draft.
Combine favorites with distinct names in saved bean batches and
current shots, including shots with no batch. Count uses per grinder and show favorites first.
Keep the history when a favorite is removed. Only the originating form's grinder field changes
on selection. The dial stays independently editable, and the form retains its own save step.

Verify the upgrade from schema 8 with real SQLite records, source isolation, repeated writes,
validation, and ordering. Exercise the picker in review, quick tasting, batch fill and bean
registration on desktop and narrow layouts, including cancel, manual entry and reload.
