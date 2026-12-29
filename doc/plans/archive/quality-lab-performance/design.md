# Quality Lab transfer size and history performance

Quality Lab runs on Python's standard library. Use the official Python 3.12 Alpine
image with the existing UID 10001 and a dedicated group. Check the SQLite, TLS and time
zone requirements in the built image and run the service against a copy of a
database created with the previous image. Use the bound address for the HTTP
server name so reverse DNS timeouts cannot delay startup on isolated networks.

Allow browsers to revalidate the fixed UI assets with content ETags and negotiate
gzip for assets and large JSON reads. Keep API responses private with no-store.
Reuse one overview snapshot while the database file, SQLite data version, active
source, time zone and local calendar day match. Store the gzip representation on
first use if both versions fit within 8 MiB. Serialize concurrent rebuilds and
check the data version on the same dedicated connection. Keep one additional idle
read-only connection for history and detail requests. Concurrent requests use
independent transactions. Check the device and inode before reusing a connection
and reopen it after file replacement. Release both connections at shutdown.

Bound rolling diagnostics to the existing 100-shot recipe window. Keep equal-time
shots separate from their history, preserve missing-value handling and compare
the resulting flags and single-shot reports with the previous implementation.
Index active shots with UTC timestamps on startup in new and existing stores.
Limit UTC baseline queries to the most recent strictly earlier rows, using the
shot ID to break ties. Parse local timestamps without offsets separately.
Measure response bytes and latency on the same synthetic history in both images.
