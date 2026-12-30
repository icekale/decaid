# Quality Lab default grinder

Quality Lab stores a time-ordered choice for each Decaid source. Selecting a model also
pins it. Clearing the choice keeps the favorite. Removing the active favorite ends its
selection. Repeated requests for the same state have no effect.

During the first import of a shot, capture the selection in effect at its timestamp
in the same SQLite transaction as the revision and automatic bean link. This covers
late arrivals after a switch, keeps previous imports stable and works with the browser
closed. Skip ambiguous timestamps and maintenance profiles. A manual grinder, Decaid
model or ID, and the linked bean grinder take precedence in that order. The default
supplies only the grinder name. Review state and raw telemetry belong to their existing
writers.

Use the grinder picker across the existing forms. Changing a default is independent of
selecting a model for a draft. Show the applied default in review and quick tasting,
and let users override it for a single cup. Test migration, source isolation, delayed
sync, corrections, repeated requests and mobile use.
