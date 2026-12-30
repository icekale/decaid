# Quality Lab previous grinder settings

When a review opens, look up the most recent recorded setting before the extraction for each
grinder in the same Decaid source. Order by UTC extraction time so delayed syncs and late
annotations work. Require an eligible shot and an unambiguous setting. Use explicit manual
settings or compatible Decaid readings, preserving local zero and dial markings. Keep bean
defaults and past suggestions out of this lookup.

Return these values alongside the review only when the current shot lacks a dial. Quick
tasting and local review can then prefill the selected grinder, including after a picker
change. Preserve edits and identify the automatic value. A user can accept it in one tap
or edit it. Saving feedback alone keeps the value out of measurements, history and model
inputs. Reading from the existing history also lets corrections reach subsequent drafts
without a schema migration or changes to synchronization.

Changing the grinder refreshes the suggestion and clears any confirmation for the previous
grinder. A manually entered setting remains editable across picker changes.
