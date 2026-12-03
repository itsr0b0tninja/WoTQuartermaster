# A-v0.3.0 — Garage 0.1.0

The independently updateable official Garage module supplies Overview and Modules only. Crew, Depot and Research pages/tabs arrive in later approved milestones. Desktop 0.3.0 adds shared read services; Connector 0.1.9 adds bounded actual-vehicle parameter samples, preserving the ten required account sections, schema 1 and the reference exchange protocol.

## Authoritative inputs

- Ownership and installed configuration come from the validated account-scoped player database, not the user's currently selected vehicle type or a separate hand-entered garage.
- Reference identity, stock parameters and exact contextual component descriptions use the active reconciled reference read service. Historical/partial/unknown data are labelled; no private QMPACK or game assets are shipped.
- The native configured parameter provider is sampled for at most one owned vehicle per Connector tick, selected vehicle alternating with other owned vehicles, paused outside the guarded garage. A sample includes exact inventory/vehicle identity, installed setup, sample time, parameters, physics and gun metadata. Never present a sample from a mismatched setup as current. Samples older than 120 seconds, stale setup or offline are labelled saved/stale. A sample is a dated observation, not a real-time claim about every crew or conditional bonus.
- Reuse unchanged samples for up to 60 seconds, keeping previous verified information when partial or unavailable. Optional sample failures do not invalidate the ten required account sections or battle history.
- Local vehicle pictures use exact native resource naming (including the unique normal icon), loose game resources or GUI packages, bounded PNG validation and build-keyed local cache. No internet download or writes to the game directory. Missing images have a placeholder.

## Module API

Core services `core_data_garage_snapshot(account=None, inventory_id=None)` and `core_data_garage_detail(inventory_id, account)` expose ownership, setup, reference/current performance, stock/mounted modules, combat XP, buy/sell/discount data, account identity, revision and quality. The supported worker entry is `ctx.data_task(key, service, *args)`; UI code must not perform heavy reference reads on the main thread. Do not make another copy of player data or a competing stats engine. Advisors must require verified relevant ownership/configuration/price observations for consequential decisions, distinguish offline/stale/partial, and never infer that missing/unknown equals zero or sold. Retention, usefulness, configuration optimisation and sale recommendations are deferred to their advisor milestones.

Live account identity always takes precedence. Offline uses the last authenticated account in the process or the sole saved account after restart; if several are saved and no live identity is known, require explicit local selection. Results are fenced by account and inspected inventory identity. No game writes, purchases, sales or actual XP spending.

## Acceptance

Update desktop and Garage together via Updates > Update All; close the game and install Connector 0.1.9 via Data Manager > Connector. No catalogue reimport/reset. Check vehicle list/filter/manual/follow, stock versus actual current data, component names, local images, changed configuration, offline restart and existing data/history. Live image/parameter accuracy requires the actual installed game; synthetic fixtures cannot establish this.
