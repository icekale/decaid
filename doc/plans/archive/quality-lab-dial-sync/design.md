# Trace Pro dial-in names in Quality Lab

Trace Pro stores dial-in memory in the browser where it was entered. A user can enable
sharing on that browser. Share only distinct bag and grinder names over the existing
Decaid key-value API. The switch belongs to the browser and stays out of backups.
Each browser owns a separate key in `trace-pro-quality-lab-v1`. Save, import and
reconnect publish the latest snapshot. Disabling queues deletion of that key even
when Decaid is offline. Clients with access to Decaid's store can read shared names.

Quality Lab reads the namespace on full sync and on incremental polls, using a separate
ETag so changes arrive between shots. Validate both lists together and cache names
per source in the existing catalog. On failure retain the last valid snapshot. An
empty namespace removes the shared suggestions. Display names in the existing pickers
and prefer matching Decaid or saved records. A name provides no shot identity, batch
ID or measured dial setting. The user still chooses defaults and batch links.

The two lists form one snapshot. A failed read retains both lists. A successful empty
read clears the shared suggestions for this source. A 304 reuses the last validated pair
and compares it to SQLite because a separate full sync can also refresh that source.
