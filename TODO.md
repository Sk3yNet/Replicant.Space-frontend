# To do

Ideas and requests not built yet, newest first.

## Split the database into history and live state (Joe 2026-11-23)

Move history (events, actions, notifications: most of the 1.3 GB) into its own SQLite file, keeping live state (kv,
kv_rows, device_rows, timers, systems) in the main one. Gains: small live file (fast warm-up, checkpoints, VACUUM),
own write-ahead logs and connections, so history scans never hold up live reads. Costs: one-time move of the history
tables at startup, rewiring queries that join the two, snapshots/backups cover two files. Doesn't cut write volume.
Decide after a day of Diagnostics › Performance "Saved values written" (1.534.0): build it if events and the command
log dominate what's left.

2026-12-02 decision: not now. The write meter shows saved values (viability, traffic, contacts, objects, jobs) are
what's written, not events or the command log, and the split doesn't cut those. The isolation gain is mostly covered by
the read pool (1.580.0) and side_fetchall. Revisit if history scans slow pages again or the live tables need VACUUM.
