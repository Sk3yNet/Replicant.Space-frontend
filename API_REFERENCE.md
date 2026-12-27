# Replicant Space API — Developer Reference

Compiled 2026-09-29 from https://replicant.space/docs/ via WebFetch (page text is summarized by a
fetch model, so JSON blocks labeled "verbatim" were explicitly requested character-for-character;
everything else is as-reported). Anything not seen in the docs is marked **(INFERRED)**.

---

## 0. Global conventions

| Item | Value |
|---|---|
| Base URL | `https://api.replicant.space/v1` |
| Auth | `Authorization: Bearer <api_token>` on every call |
| Content type | `Content-Type: application/json` for bodies |
| Timestamps | ISO-8601 with tz offset in the account's timezone (e.g. `2026-05-17T13:55:41+01:00`). Some fields come back without offset (e.g. achievements `last_achieved_at: "2026-07-04T18:22:10"`, webhook `verified_at: "2026-05-27T06:24:19.917217"`) and a few in `Z` (event stream, prospect `completes_at`) — parse leniently. |
| Durations | numeric seconds, field name suffixed `_seconds` (may be float, e.g. `41.1`) |
| Distances | AU in-system (`_au`), light-years interstellar (`_ly`) |
| Device / replicant codes | 8-char uppercase hex (e.g. `B58FCC78`), never reused |
| Versioning | `v1`; new fields added without version bump — **ignore unknown keys** |
| Unread header | every response carries `X-Replicant-Space-Unread-Count` |

### Response envelope
**No `{"data": ...}` wrapper.** Resources are returned as top-level objects; lists are top-level
keys named after the collection (`"devices": [...]`, `"events": [...]`, `"replicants": [...]`,
`"blueprints": [...]`, `"locations": ...`, `"trades": [...]`, `"traders": [...]`, `"audit": [...]`,
`"messages": [...]`, `"achievements": [...]`).
Actions typically return `{"status": "<verb_state>", ...}` (e.g. `travel_initiated`, `enqueued`,
`mining`, `stowed`, `decommissioning`, `teleporting`, `transferred`, `replicated`, `launched`).

### Pagination (three styles coexist)
1. **Cursor (most lists)** — query `cursor`, `limit`; response `next_cursor` (`null` when done).
   - Integer device-ID cursors: `/devices`, `/replicants/{code}/devices`, `/scan/devices`, `/devices/tags/{tag}`, `/messages`, `/replicants` directory, legacy replicant events, device logs, beacon audit, BobNet messages.
   - String cursors: `/v1/events` (stream-style id `"1784292762940-0"`), `/v1/inventory` (location code, e.g. `"TARAZEDAR-BELT-1"`).
   - `latest=true` (newest first) is **incompatible with `cursor`** on endpoints that support it.
   - Default `limit` 20, max 200 for device lists (`/devices`, `/devices/tags/{tag}`, `/replicants/{code}/devices`; 50 before v4.1.3); `/v1/events` default & max 100; `/devices/tags/{tag}` default 10.
2. **Page-based** — `/replicants/{code}/stars`: `page` (default 1), `per_page` (1–50, default 10); response echoes `page`, `per_page`.
3. **Unpaginated** — `/v1/stars` (full catalog), `/v1/blueprints`, `/v1/locations`, `/v1/achievements`.

### Error envelope
```json
{ "error": "Insufficient conductive resource to print this device" }
```
Single `error` string; category from HTTP status. Some errors add a `detail` object (seen on observatory prospect):
```json
{
  "error": "No new stars visible from this location",
  "detail": { "neighbors": 22, "outward_neighbours": 14, "expected": 16.8, "ratio": 1.31, "outward_ratio": 1.667 }
}
```

| Status | Meaning |
|---|---|
| 400 | validation / game-state errors: missing fields, invalid commands, invalid destination, criteria not met |
| 401 | missing or invalid bearer token |
| 403 | not your replicant/device, email not verified, gated resources |
| 404 | missing replicant, device, star, location, event, trade, or token |
| 409 | account still provisioning, duplicate email, replicant offline |
| 410 | expired verification link |
| 413 | oversized request body |
| 429 | rate limited |
| 500 | server error |
| 503 | maintenance mode, galaxy not seeded, etc. |

### Rate limits
- Global per token: **GET 120/min**, **actions (POST/PATCH/DELETE) 60/min**.
- Per-endpoint: registration 10/h, verification 30/h, webhook changes 12/h, feedback 10/h, **star catalog 1/min**.
- 429 headers: `Retry-After` (s), `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` (unix ts).
- 429 body is different from the normal error envelope:
```json
{ "code": 429, "status": "Too Many Requests" }
```

### Location codes
`STAR` · planet `STAR-2` · moon `STAR-2-1` · belt `STAR-BELT-1` · resource site `STAR-BELT-1-SITE-2` ·
salvage `STAR-1-3-SAL-1` · system object/asteroid/megastructure `STAR-OBJ-1` · Lagrange `STAR-4-L1..L5` ·
outer `STAR-KUIPER`, `STAR-OORT`.
Galactic coords: `position: {x, y, z}` in **light-years offset from Sol (0,0,0)**; +x toward Galactic Center, +y direction of rotation, +z Galactic north.

### Resources
`carbon`, `conductive`, `rares`, `silicates`, `structural`, `volatiles`.
Abundance strings: `scarce`, `low`, `moderate`, `high`, `rich` (docs). Live answers also give `abundant` (NIONOOO-BELT-1 and WOAMAOMOI-BELT-1 rares and volatiles, 2026-12-26), which the docs never mention; the app ranks it between high and rich (unverified live). Belt density: `sparse`, `moderate`, `dense`.

---

## 1. Accounts

### POST /v1/accounts — register (no auth)
```json
{ "email": "bob@replicant.space", "name": "Bob", "timezone": "Europe/London" }
```
201: `{"message": "Verification email sent. Click the link in the email to activate your account."}`
Verification link returns:
```json
{
  "api_token": "OsiJIqbw_8tj4SLgeo_...",
  "message": "Email verified successfully",
  "replicant": { "name": "bob-1", "replicant_code": "C2AF4A82" }
}
```

### POST /v1/accounts/recover — new token (old invalidated on verify)
Body `{"email": "..."}` → 200 `{"message": "If that email exists, a verification link has been sent"}`

### GET /v1/accounts/me  (verbatim)
```json
{
  "name": "bob",
  "email": "bob@example.com",
  "email_verified": true,
  "created_at": "2026-05-17T20:53:25+01:00",
  "experience_points_total": 87340,
  "status": "active",
  "timezone": "Europe/London",
  "unread_message_count": 1,
  "replicants": [
    {
      "created_at": "2026-05-17T20:53:43+01:00",
      "current_location": "REGULUZ-KUIPER",
      "current_star": "REGULUZ",
      "device_count": 5,
      "experience_points": 0,
      "hosted_device_code": "11ADA230",
      "name": "bob-1",
      "replicant_code": "77F75255"
    }
  ],
  "bobnet_channels": ["#general", "#trade"],
  "message_notify": {
    "email": false,
    "webhook": true,
    "preferences": {
      "ami": true, "devices": true, "location_events": true, "mining": true,
      "multiplayer": true, "printing": true, "progression": true,
      "scanning": true, "trade": true, "travel": true
    }
  }
}
```
**This is how to enumerate your replicants** — `replicants[]` summary here. (There is no documented "list my replicants" endpoint; `GET /v1/replicants` is the public directory of *all* players.)

### PATCH /v1/accounts/me — settings
Fields: `name`, `email` (re-verifies), `timezone` (IANA), `replicant_cooperation` (`"individual"`|`"shared"`),
`events.ami_digest_interval` (1–30 multiplier), `events.muted` (event-name patterns, wildcards),
`message_notify` (deprecated), `messages.email` (bool), `messages.subscribed` (subset of `"alert"`,`"social"`,`"simulation"`,`"progression"`), `bobnet_channels`.
Example response: `{"replicant_cooperation": "shared", "name": "Bob", "email": "bob@example.com"}`
(Nesting of `events.*` / `messages.*` as JSON objects, e.g. `{"events": {"ami_digest_interval": 3}}` — **(INFERRED)** from dotted notation.)

### DELETE /v1/accounts/me — wipe (email-confirmed)
202 `{"message": "Confirmation email sent. Click the link in the email to wipe your account."}`

### Messages
- `GET /v1/messages` — query `cursor` (int), `limit` (default 20), `latest` (bool), `unread_only` (bool).
  Response shape **not shown in docs**. (INFERRED: `{"messages":[{id, message_type, title, body, created_at, read...}], "next_cursor": ...}` — `message_id`, `message_type`, `title`, `body` are the fields of the `message.new` event payload.)
- `POST /v1/messages/read` — `{"ids": [1]}` **or** `{"mark_all": true}` (mutually exclusive).

### Achievements
- `GET /v1/achievements[?category=]` (public, verbatim):
```json
{
  "achievements": [
    {
      "achievement_key": "first_scan",
      "title": "First Scan",
      "description": "Completed your first system scan.",
      "category": "exploration",
      "xp_reward": 100,
      "player_count": 42,
      "last_achieved_at": "2026-07-04T18:22:10"
    }
  ]
}
```
- `GET /v1/achievements/{achievement_key}` — same fields + `players: [{account_name, achieved_at}]`.
- `GET /v1/accounts/achievements` — yours (auth), newest first (live 2026-10-15): `{achievements: [{achievement_key, title, description, category, xp_reward, achieved_at}]}` (`achieved_at` with tz offset; no `player_count`). Categories seen: progression, exploration, infrastructure, travel, location_events, community.

### Tutorials (owner-supplied docs, 2026-10-13)
- `GET /v1/tutorials` → `{tutorials: [{slug, name, description, order, completed, current_step, total_steps}]}`.
- `GET /v1/tutorials/{slug}` → `{slug, name, description, current_step, completed, steps: [{key, description, hint
  (the endpoint to call), completed, current}]}`.
- The seven, in order: Bootstrap; Exploring the Belt; Exploring the System (scan planets and moons, discover salvage);
  Mining Salvage; Moving Resources (transport drone, consolidate); Helping Civilisation (a location event); Returning
  to Society (deploy the FTL slingshot, teleport to SOL).

### Other account endpoints
- `GET /v1/accounts/reputation` — species standing; response shape not documented. (Docs' curl has typo `/v1/account/reputation`.)
- `GET /v1/replicants/{code}/reputation` and `GET /v1/species` — appear only in the Postman collection; shapes undocumented.
- `POST /v1/feedback` — `{"type": "typo"|"bug"|"idea", "body": "..."}` → `{"status": "feedback_received"}`

### GET /v1/overview — the season's story (no auth; docs 2026-10-19, /docs/concepts/story/)
`{server_time, season {number, title, tagline, in_game_year}, storylines [{title, summary, status, location, locations
[star], action, visible_from, visible_until, schedule {current_stop, total_stops}}], events [{title, summary, location,
visible_from, visible_until, action, reward}], opportunities [{slug, title, summary, location, locations [{name, system}],
action}], npcs {name: description}}` (spec 2026-10-20; every field optional: the Ark's storyline carries `schedule`, the
terraforming one a list of twelve stars, the datacenter opportunity `{name, system}` pairs; dates are plain `YYYY-MM-DD`).
`season` carries no end date: the Story card takes the latest `visible_until` of storylines and events as the likely
season end (2026-10-31 for season 3: the Ark's journey and the Ethirel event). Seasons run a fixed real-world window, then a time skip: devices aren't lost but may move (you may move), location
events end and asteroids drift away, AMI directives pause, most device activity stops and resolves. Season 3 (v3.5.3):
Alteration Protocol (terraforming, the Exodus Ark to twelve locations, the Delta wormhole).

### Webhook
- `POST /v1/accounts/webhook` `{"url": "https://..."}` → `{"status": "webhook_registered", "verified_at": "...", "webhook_secret": "whsec_..."}`
- `GET /v1/accounts/webhook` → `{"url": "...", "verified_at": "..."}`
- Handshake: server POSTs `{"type": "webhook_verification", "challenge": "chl_..."}`; reply `{"challenge": "chl_..."}`.
- Signature header `X-Replicant-Space-Signature` = lowercase hex HMAC-SHA256(key=`webhook_secret`, msg=raw body).
- Top-level `type`: `webhook_verification` | `message` | `bobnet` | `event`. Event payload (verbatim):
```json
{
  "type": "event",
  "event_type": "device_cruise_arrived",
  "device_code": "F54FA154",
  "device_type": "heaven_vessel",
  "replicant_code": "57F0F6C8",
  "payload": { "location": "SOL-5-L5", "from_location": "PORRAMA-KUIPER" },
  "timestamp": "2026-05-10T08:55:27+01:00"
}
```
(Note: webhook uses legacy `event_type` names, not the dotted `event` names of `/v1/events`.)

---

## 2. Replicants

### GET /v1/replicants/{code}  (your replicant, verbatim)
```json
{
  "name": "mercutio-1",
  "replicant_code": "8AFE4482",
  "hosted_device_code": "37C51F74",
  "location": "CHAMAKUY-BELT-1",
  "position": { "x": 34.1906, "y": -8.9593, "z": -42.9832 },
  "stowed_devices": [
    { "device_code": "3CA5D7E4", "device_type": "replicant_matrix" }
  ],
  "status": "stationary",
  "experience_points": 1245
}
```
- `hosted_device_code` = the vessel (usually `heaven_vessel`) carrying the matrix. `status` = host device activity (`stationary`, `printing`, `mining`, `travelling`...).
- **No ETA field** on the replicant. Arrival time comes from the travel response `arrives_at`, `travel.departed` event payload `arrives_at`, or `travel.arrived` event. (INFERRED: poll host device via `GET /v1/devices/{hosted_device_code}` for status.)
- For *another* player's code the same path returns the public profile: `name, replicant_code, description, plan, project, pronouns, is_npc`.

### GET /v1/replicants — public directory
Query `cursor`, `limit` (20), `latest`, `name` (case-insensitive search).
```json
{ "replicants": [ { "name": "Sylphrena", "replicant_code": "30B93F2F", "last_location": "IMPOLLA", "is_npc": true } ], "next_cursor": 10 }
```

### PATCH /v1/replicants/{code} — profile
`name` (unique), `is_npc`, `pronouns` (≤50), `description` (≤500), `plan` (≤500), `project` (≤2000). 200.
(`cohort_permission`: `"private"`|`"public"` is a per-replicant setting per the concepts page — presumably also PATCHed here **(INFERRED)**.)

### GET /v1/replicants/{code}/devices — this replicant's devices
Query `location`, `device_type`, `cursor` (int device ID), `limit` (20, max 50).
```json
{
  "devices": [
    { "device_code": "2AC61214", "device_type": "mining_drone", "location": "SOL-BELT-1", "status": "mining", "operational_capacity": 0.92 },
    { "device_code": "7FE981A0", "device_type": "mining_drone", "location": "SOL-BELT-1", "status": "mining (structural)", "operational_capacity": 0.99 }
  ],
  "next_cursor": 4821
}
```
Note: this example shows `operational_capacity` as 0–1 fraction while `/v1/devices` shows 0–100 (`67.0`). Treat as percentage 0–100 and normalize if ≤1 **(INFERRED — docs inconsistent)**.

### GET /v1/replicants/{code}/stars — nearest stars
Query `page`, `per_page` (1–50). Response: `page`, `per_page`, `replicant_position{x,y,z}`, `stars[]` with
`designation, color, distance_from_replicant (ly), entry_point, estimated_planets, estimated_travel_time (s), has_hub (optional), position{x,y,z}, region`.
### GET /v1/replicants/{code}/stars/{star}
```json
{
  "replicant_position": { "x": 0.0, "y": 0.0, "z": 0.0 },
  "star": {
    "color": "Yellow", "designation": "MENKENTAR", "distance_from_replicant": 6.37,
    "entry_point": "MENKENTAR-5-L4", "estimated_planets": 9, "estimated_travel_time": 3,
    "explored": false, "has_life": null,
    "position": { "x": -4.659, "y": -0.1315, "z": 4.3386 }, "spectral_type": "G4"
  }
}
```

### POST /v1/replicants/{code}/travel
Body `{"destination": "<location code>", "dry_run": false}` (`dry_run` optional).
Response — docs show **two shapes for `route`** (object on API page, array on quickstart). Handle both.
API page (verbatim):
```json
{
  "departed_at": "2026-05-10T08:23:45+01:00",
  "arrives_at": "2026-05-10T08:55:27+01:00",
  "destination": "SOL",
  "route": { "distance_ly": 42.2915, "from": "PORRAMA-KUIPER", "to": "SOL-5-L4", "time_seconds": 1902, "type": "surge" },
  "status": "travel_initiated"
}
```
Quickstart (verbatim):
```json
{
  "origin": "SOL-OORT",
  "destination": "SOL-BELT-1",
  "departed_at": "2026-05-17T13:55:41+01:00",
  "arrives_at": "2026-05-17T13:56:22+01:00",
  "total_time_seconds": 41.1,
  "route": [
    { "leg": 1, "from": "SOL-OORT", "to": "SOL-4-L4", "type": "surge_hop", "time_seconds": 30 },
    { "leg": 2, "from": "SOL-4-L4", "to": "SOL-BELT-1", "type": "cruise", "time_seconds": 11.1 }
  ],
  "status": "travel_initiated"
}
```
Dry run: `status: "preview"`, `destination_type`, `final_destination`, `final_destination_name`, `total_distance_ly`, `total_time_seconds`, `route[]` of `{leg, from, to, from_name, to_name, distance_ly, time_seconds, type}`.
Route `type`s: `cruise`, `surge`, `surge_hop`. Surge only from Oort, Kuiper, entry points.
**DELETE /v1/replicants/{code}/travel** — cancel (Postman only; body `{}`).

### POST /v1/replicants/{code}/scan — system scan (body `{}` or none), 200 (verbatim, trimmed planets)
```json
{
  "asteroid_belt": {
    "belts": [
      {
        "designation": "CHAMAKUY-BELT-1", "density": "dense",
        "inner_radius_au": 0.52, "outer_radius_au": 0.78,
        "resources": { "carbon": "scarce", "conductive": "high", "rares": "low", "silicates": "scarce", "structural": "high", "volatiles": "low" }
      }
    ],
    "present": true
  },
  "entry_point": "CHAMAKUY-5-L4",
  "outer_system": {
    "kuiper": { "designation": "CHAMAKUY-KUIPER", "distance_au": 19.21 },
    "oort":   { "designation": "CHAMAKUY-OORT",   "distance_au": 2326.29 }
  },
  "planets": [
    { "designation": "CHAMAKUY-1", "in_habitable_zone": false, "moon_count": 1, "orbital_distance_au": 0.141, "type": "Barren" },
    { "designation": "CHAMAKUY-2", "in_habitable_zone": true,  "moon_count": 3, "orbital_distance_au": 0.205, "type": "Ocean World" },
    { "designation": "CHAMAKUY-5", "in_habitable_zone": false, "moon_count": 43, "orbital_distance_au": 1.241, "type": "Ice Giant" }
  ],
  "replicants": {
    "Bob": { "last_active": "2026-05-10T23:01:19+01:00", "location": "CHAMAKUY-BELT-1", "replicant_code": "8AFE4482" }
  },
  "star": {
    "age_my": 5988.11, "color": "Red", "designation": "CHAMAKUY",
    "habitable_zone": { "inner_au": 0.18, "outer_au": 0.32 },
    "luminosity_solar": 0.035611, "mass_solar": 0.2444,
    "position": { "x": 34.1906, "y": -8.9593, "z": -42.9832 },
    "spectral_type": "M5", "temperature_k": 2977
  },
  "system_tags": ["binary_system"]
}
```
- `replicants` is an **object keyed by replicant name**, not an array.
- Planet `type` values seen: `Barren`, `Ocean World`, `Terrestrial`, `Frozen`, `Ice Giant`.
- No moons/resource sites/other devices — those need survey drones. No per-planet coordinates (only orbital distance AU).

### GET /v1/replicants/{code}/scan/devices — other devices in current system
Query `device_type`, `owner_replicant_code`, `cursor`, `limit` (20/50).
```json
{
  "star": "CHAMAKUY", "device_count": 2,
  "devices": [ { "device_code": "D8C2A140", "device_type": "survey_drone", "location": "CHAMAKUY-2", "owner_replicant_code": "4A1F0B22", "owner_name": "helga-3" } ],
  "next_cursor": 7122
}
```

### POST /v1/replicants/{code}/mine — onboard mining (blocks travel/scan/print)
Body `{"resource_type": "rares"}` → 202 `{"status": "mining", "resource_type": "rares"}`.
**DELETE /v1/replicants/{code}/mine** — stop (Postman only).

### POST /v1/replicants/{code}/print — vessel printer
Body `{"device_type": "mining_drone"}` → 202 `{"status": "enqueued"}` (no ETA in response; use `print.started` event `completes_at`).
`{"command": "clear_queue"}` → 200 `{"queue": [], "queue_length": 0, "status": "queue_cleared"}`
`{"command": "cancel"}` → 200 `{"device_type": "survey_drone", "resources_refunded": true, "status": "af_print_cancelled"}`

### GET /v1/replicants/{code}/inventory
Used in quickstart only (not in API nav). Verbatim response:
```json
{ "star": "SOL", "locations": [ { "location": "SOL-BELT-1", "items": { "carbon": 25, "silicates": 28, "structural": 123 } } ] }
```
Preferred documented endpoint: `GET /v1/inventory` (§4).

### POST /v1/replicants/{code}/teleport — via FTL relay network (or slingshot)
Body `{"target": "<empty matrix device code | slingshot code>"}` → 202
```json
{
  "status": "teleporting", "source_star": "SOL", "destination_star": "POLIBUS",
  "started_at": "2026-05-10T14:30:00+01:00", "completes_at": "2026-05-10T14:30:30+01:00",
  "offline_seconds": 30, "target_matrix_code": "0799A49D"
}
```
### POST /v1/replicants/{code}/transfer — same-location host swap
`{"target": "B22A1198"}` → `{"status": "transferred", "old_host": "B22A1198", "new_host": "0799A49D"}`

### Replicate (clone) — device command on your matrix
`POST /v1/devices/{matrix_code}`:
1. `{"command": "stow", "target": "24C8355C"}` — stow empty matrix into cradle device (200).
2. `{"command": "replicate", "target": "7A303E2A"}` → 201
```json
{ "status": "replicated", "new_replicant_code": "A1B2C3D4", "new_replicant_name": "Bob-2", "host_device_code": "BCF35044", "matrix_code": "3CA5D7E4" }
```
Target must be `empty_replicant_matrix`, stowed in a cradle device at the source matrix's location. Clone vessels: `matrix_container`, `heaven_vessel`, `system_hub`.

### BobNet
- `POST /v1/replicants/{code}/message` `{"channel": "#general", "text": "hey bob"}`
- `POST /v1/devices/{relay_code}` `{"command": "message", "channel": "#general", "text": "..."}`
- `GET /v1/devices/{relay_code}/channels` → `{"channels": [{"last_active", "name"}]}`
- `GET /v1/devices/{relay_code}/messages?cursor&limit&latest&include_npcs` → `{"messages": [{id, channel, current_star, message, replicant_code, replicant_name, time}], "next_cursor", "total", "total_messages"}`

---

## 3. Devices

### GET /v1/devices — all your devices (account-wide)
Query: `replicant_code`, `device_type`, `tags` (comma list, `*` wildcard), `exclude_tags`, `untagged` (bool), `tag` (deprecated), `location` (star code or location), `cursor` (int device ID), `limit` (20, max 50).
```json
{
  "devices": [
    {
      "device_code": "B58FCC78",
      "device_type": "mining_drone",
      "replicant_code": "4BBA7CBE",
      "location": "SOL-BELT-1",
      "features": ["cruise", "mine", "stow"],
      "available_commands": ["change_owner", "deactivate", "decommission", "deploy", "recall", "retarget", "start_mining", "stow", "travel"],
      "operational_capacity": 67.0,
      "status": "mining (rares)"
    }
  ],
  "next_cursor": 4821
}
```

### GET /v1/devices/{code}  (verbatim)
```json
{
  "device_code": "B58FCC78",
  "device_type": "mining_drone",
  "replicant_code": "4BBA7CBE",
  "location": "TARAZEDAR-BELT-1",
  "features": ["cruise", "mine", "stow"],
  "available_commands": ["change_owner", "deactivate", "decommission", "deploy", "recall", "retarget", "start_mining", "stow", "travel"],
  "operational_capacity": 67.0,
  "status": "idle"
}
```
Documented but not shown in example: cargo, stowage, attachments, print queue (autofactory docs say "view queue at /devices/<code>"). Likely keys **(INFERRED)**: `stowed_devices` (seen on heaven_vessel concept example + replicant), `stow_capacity` (seen), `cargo`/`cargo_capacity`, `attached_devices`, `queue`/`queue_length` (seen on print responses), `tags`, `directive`/`configuration` for AMI.
Heaven vessel concept example:
```json
{ "device_type": "heaven_vessel", "stow_capacity": 10,
  "features": ["surge", "cruise", "system_scan", "mine", "cradle", "print", "census"],
  "stowed_devices": [ {"device_type": "replicant_matrix"}, {"device_type": "mining_drone"} ] }
```
**No busy-until/ETA field is documented on devices** — ETAs arrive via events (`travel.departed.arrives_at`, `print.started.completes_at`, `scan.started.eta_seconds`, `device.compacting.completes_at`, etc.).

#### Device status values
`stowed`, `idle`, `travelling`, `cruising`, `surging`, `recalling`, `recall_waiting`, `decommissioning`, `collecting`, `depositing`, `waiting_for_surge_plate`, `mining (<resource>)`, `prospecting`, `tracking`, `scanning`, `monitoring`, `printing (<device_type>)`, `waiting_for_resources`, `repairing`, `diverting`, `patrolling`, `coordinating`, `relaying`, `inactive`, `compacting`, `compacted`, `unfurling`.
(Also seen: `mining` bare, replicant `stationary`.) Parse `name (arg)` pattern.

### POST /v1/devices/{code} — command model
Body `{"command": "<name>", ...args}`. Example `{"command": "stow"}` → `{"device_code": "40ED8A3E", "status": "stowed"}`.
Check `available_commands` on the device before issuing.

| Feature | Commands |
|---|---|
| (universal) | `change_owner`, `deactivate` |
| `cruise` | `travel`, `recall`, `decommission` |
| `surge` | `travel` |
| `stow` | `deploy`, `stow` |
| `attach` | `attach`, `detach` |
| `system_scan` | `system_scan` |
| `survey` | `scan`, `search` |
| `census` | `stellar_census` |
| `prospect` | `prospect` |
| `mine` | `start_mining`, `retarget` |
| `transport` | `collect_resources`, `deposit_resources` |
| `print` | `enqueue_print`, `dequeue_print`, `clear_queue` |
| `repair` | `repair` |
| `cradle` | `replicate` |
| `ami` | `adopt`, `release`, `set_directive`, `clear_directive`, `launch`, `withdraw`, `activate` (+ `assemble`) |
| `modular` | `compact`, `unfurl` |
| `relay` | `activate` |

Command bodies seen:
```jsonc
{"command": "travel", "destination": "ZHANGA-1"}
{"command": "deploy"}
{"command": "stow", "target": "24C8355C"}            // stow a device into target
{"command": "start_mining", "resource_type": "carbon"}
{"command": "retarget", "resource_type": "silicates"}
{"command": "scan"}                                  // survey drone: body at current location, 202, result via scan.completed
{"command": "search"}                                // survey drone: belts only, finds resource site, 202
{"command": "collect_resources", "resources": {"carbon": 50, "structural": 30}}
{"command": "deposit_resources"}                     // omit resources = empty hold
{"command": "attach", "device": "7FE981A0"}
{"command": "detach"}
{"command": "decommission"}                          // 202 {"device_code": "...", "status": "decommissioning"}; ~60% recovery, may learn blueprint
{"command": "activate"}                              // relay / hub / ward / AMI
{"command": "compact"} / {"command": "unfurl"}      // 30% of print time each
{"command": "prospect", "direction": [0.0, -1.0, 0.0]}  // observatory; → {"status": "prospecting", "completes_at": "..."}
{"command": "set_welcome_message", "message": "..."} // system hub
{"command": "message", "channel": "#general", "text": "..."} // relay
{"command": "change_owner", "target": "<replicant_code>"}    // confirmed live 2026-10-06 (`replicant_code` is rejected)
{"command": "enqueue_print", "device_type": "mining_drone", "quantity": 1, "tags": ["fleet-713"],
 "controller": "MC91FF22", "oncomplete": {"command": "travel", "destination": "LERNA-BELT-1"}, "flatpack": false}
   // → {"queue": [], "queue_length": 0, "status": "enqueued"}; oncomplete supports travel, start_mining
{"command": "dequeue_print", "index": 0}               // 0-based position in print_queue (confirmed by the player: 1 removed the 2nd item)
{"command": "clear_queue"}
```
Transport cargo capacities: transport drone 20, transport hauler 80, cargo freighter 500. Carriers: surge plate 1, surge platform 4, surge carrier 9, mobile fleet 36 devices.
Vessels: heaven (stow 10), cargo vessel (stow 50, cargo 200, attach 3, 40% slower), racing vessel (stow 5, 35% faster).

### PATCH /v1/devices/{code} — configuration / tags
Body wraps in `configuration` (per examples): `{"configuration": {"tags": [...]}}`, `{"configuration": {"add_tags": ["taxi"]}}`, `remove_tags`; slingshot `{"configuration": {"linked_device": "<matrix_code>"}}`.
Response: `{"device_code": "B58FCC78", "tags": ["autofactories", "group-alpha"]}`. Tags ≤32 chars `[a-z0-9-_:.]`.
### GET /v1/devices/tags/{tag}?cursor&limit (default 10, max 50) → `{devices: [{device_code, device_type, replicant_code, location, status, operational_capacity}], next_cursor}`

### GET /v1/devices/{code}/logs — per-device events (legacy format)
Query `cursor`, `limit` (20), `latest`.
```json
{
  "events": [
    {
      "created_at": "2026-06-06T22:00:03+01:00",
      "device_code": "8F748260",
      "device_type": "heaven_vessel",
      "event_type": "device_cruise_departed",
      "id": 125835,
      "message": "Cruising to object MUROPE-OBJ-1",
      "payload": { "attached_devices": [], "destination": "MUROPE-OBJ-1", "distance_au": 0.328, "origin": "MUROPE-5-L4", "recalling": false, "travel_time_seconds": 1.1 }
    }
  ]
}
```

### Other device sub-resources
- `GET /v1/devices/{beacon_code}/audit?cursor&limit&latest&device_type&replicant_code` → `{"audit": [{id, device_code, device_type, replicant_code, travel_type: "arrival"|"departure", location, logged_at, vector: "-0.37,0.14,-0.92"|null}]}`
- `GET /v1/devices/{relay_code}/network` → `{"connections": [{"device_code", "distance_ly", "star"}], "range_ly": 7.5, "status": "relaying"}`
- `POST /v1/devices/{interface_code}/simulate` `{"scenario", "replicant_code"}`; `GET .../simulate/active`.

---

## 4. Locations

### GET /v1/locations — overview of everywhere you have presence
```json
{ "locations": { "SOL-2": { "devices": 1, "replicants": 1, "resource_sites": 4, "resources": 1023 },
                 "TARAZEDAR-BELT-1": { "devices": 23, "replicants": 1, "resource_sites": 10, "resources": 23012 } } }
```
(`locations` is an **object keyed by location code**.)

### GET /v1/locations/{code}
Shape depends on `location_type`:
- **Star** code → same body as system scan.
- **Belt**:
```json
{
  "location_type": "belt", "location": "TARAZEDAR-BELT-1",
  "belt": { "density": "sparse", "designation": "TARAZEDAR-BELT-1", "inner_radius_au": 0.6, "outer_radius_au": 0.9,
            "resources": { "carbon": "rich", "conductive": "scarce", "rares": "low", "silicates": "low", "structural": "moderate", "volatiles": "high" } },
  "devices": [], "inventory": [], "resource_sites": []
}
```
- **Planet / moon** (key `planet` or `moon` — `planet` key **(INFERRED)** by symmetry):
```json
{ "moon": { "atmo_o2_pct": null, "atmo_pressure_atm": null, "atmo_toxicity": null, "atmosphere": false, "biosphere_index": null,
            "category": "frozen", "density_gcc": 2.61, "designation": "DELTA-3-1", "has_subsurface_ocean": false, "hydrosphere_pct": null,
            "life_stage": "none", "location_type": "rocky", "mass_earth": 0.005969, "name": null, "orbital_distance_km": 27567.1,
            "orbital_period_hours": 48.31, "radius_earth": 0.2328, "scanned": true, "surface_gravity": 0.1101,
            "surface_temp_c": -111.0, "surface_temp_k": 162.0, "tags": ["cratered", "rocky"], "tectonic_index": null,
            "tidally_locked": true, "type": "rocky" } }
```
All non-star locations include `devices`, `inventory`, `resource_sites`. Item shapes of those arrays not shown.
- **Asteroid / system object** (`STAR-OBJ-n`):
```json
{ "location": "DELTA-OBJ-3", "location_type": "object",
  "object": { "active_propulsors": 1, "approach_angle": 8.7, "approach_speed": 0.79, "composition": "carbonaceous",
              "current_thrust_per_hour": 4.0, "designation": "DELTA-OBJ-3", "discovered_at": "2026-09-01T22:18:55+01:00",
              "impact_eta": "2026-09-02T22:03:55+01:00", "impact_likelihood": 100.0, "impact_target": "DELTA-3",
              "mass_class": "large", "object_type": "incoming_asteroid", "orbital_distance_au": 35.71,
              "progress_pct": 0.0, "required_strength": 168.0, "status": "active" } }
```
- **Megastructure**: `{"code", "location_type": "megastructure", "system", "megastructure": {"name", "progress", "requirements": {"<device_type>": {"needed", "contributed"}}}, "devices", "inventory"}`.
  `POST /v1/locations/{code}/contribute` `{"devices": [...]}` → `{location, accepted, rejected, progress, status: "contribution_recorded"}`; `GET /v1/leaderboards/megastructure`.

### GET /v1/inventory — stockpiles by location
Query `location` (star or location code), `cursor` (location code string), `limit` (20, max 50). Sorted by location code.
```json
{ "locations": [ { "location": "TARAZEDAR-2-3", "items": { "rares": 38, "silicates": 412 } },
                 { "location": "TARAZEDAR-BELT-1", "items": { "carbon": 348, "structural": 9234 } } ],
  "next_cursor": "TARAZEDAR-BELT-1" }
```
(`items` omits zero resources.)

### GET /v1/stars — full star catalog
- Unpaginated JSON, **1 request/minute**, regenerated every 5 min (`generated_at`). Catalog covers ~70 ly; observatories discover beyond.
- Size: example `total: 24`; real size not stated (INFERRED: hundreds–thousands; cache locally).
```json
{
  "total": 24,
  "generated_at": "2026-07-12T14:30:00.123456+00:00",
  "stars": [
    { "designation": "CYGNUS", "name": "Cygnus Prime", "spectral_type": "M5", "color": "yellow",
      "position": { "x": 41.2, "y": -11.4, "z": 30.9 }, "estimated_planets": 6,
      "entry_point": "CYGNUS-5-L4", "has_hub": true, "region": "solzone" }
  ]
}
```
Optional booleans `has_hub`, `has_ward` appear only when true (INFERRED from "optional"). Coordinates in ly from Sol. Color casing varies (`"yellow"` vs `"Yellow"`).

---

## 5. Blueprints

### GET /v1/blueprints — account-scoped known blueprints
```json
{
  "blueprints": [
    {
      "device_type": "maintenance_drone",
      "short_description": "Repairs your devices once they lose enough operational capacity.",
      "description": "...",
      "directives": ["patrol"],
      "features": ["cruise", "repair", "ami", "stow"],
      "print_time": 270,
      "resources": { "carbon": 35, "conductive": 80, "rares": 20, "silicates": 40, "structural": 150, "volatiles": 10 },
      "attach_capacity": 0,
      "cargo_capacity": 0,
      "stow_capacity": 0
    }
  ]
}
```
- `print_time` in **seconds** (no `_seconds` suffix). `resources` = input cost. Output = one `device_type` (no separate outputs field).
- Quickstart example: `mining_drone` print_time 180, `{carbon 25, conductive 50, silicates 25, structural 100}`.
- Starter device types: `ftl_beacon` (100 s), `mining_drone`, `survey_drone`, `compute_core`, `autofactory`, `empty_replicant_matrix`, `matrix_container`, `heaven_vessel` (8 h), `maintenance_drone`.
- Other device_types seen elsewhere: `replicant_matrix`, `ami_mining_controller`, `ami_trade_controller`, `point_defence_array`, `surge_plate`, `system_hub`. Snake-case names for transport drone/hauler, cargo freighter, relay, slingshot, ward, observatory, other AMI controllers not shown (INFERRED: `transport_drone`, `ftl_relay`, `ami_survey_controller`, `ami_transport_controller`, ...).

---

## 6. AMI controllers

Devices with the `ami` feature. Commands on `POST /v1/devices/{controller_code}`:
```jsonc
{"command": "adopt", "devices": ["A1B2C3D4", "E5F60718"]}
{"command": "release", "devices": ["..."]}
{"command": "set_directive", "directive": "<name>", "configuration": { ... }}
{"command": "clear_directive"}
{"command": "launch"}      // → {"device_code": "175B5AD3", "status": "launched", "assigned_devices": {"deployed": ["E811348D", ...]}}
{"command": "withdraw"}
{"command": "assemble"}
{"command": "activate"} / {"command": "deactivate"}
```
Directives:
- **Survey** — `survey_system` `{"planets": "all", "moons": "all"|"none", "recall": true}`; `belt_search` (no config).
- **Mining** (`ami_mining_controller`) — `gather_resources` `{carbon, conductive, rares, silicates, structural: <int>}`; `gather_evenly`; `maintain_ratios` `{"ratios": {structural, conductive, silicates, rares: <decimal>}}` (the game docs show them flat, but the game refuses that since 2026-10-25: "configuration.ratios: Missing data for required field"); `deplete_smallest`; `gather_salvage` `{"location": "...", "recall": bool}`.
- **Transport** — `delivery` `{"route": {"collect": "SOL-BELT-1", "deliver": "SOL-3-L4"}, "requirement": {"carbon": 50, "silicates": 100}}`; `shuttle` `{"collect", "deliver", "priority": ["carbon","rares"]}`; `ferry` (interstellar, same fields); `consolidate` `{"deliver", "priority": []}`.
- **Maintenance drone** — `patrol`.
- **Trade** (`ami_trade_controller`) — `trade` `{"name", "description", "announcement"}`.
- **Fleet controller** — no directives; relays `travel` to adopted surge-capable devices (cascades).
All return 200.

### Controller location and overheating (game docs, quoted by the player 2026-10-07)
- A mining controller needn't be at the same location as its drones; drones can be spread across several sites.
- `gather_salvage` moves all available mining drones to one location. `gather_resources` **fails if the drones aren't all
  at the same location**.
- "High levels of multi-tasking can introduce overheating and unreliable behavior": a controller running drones in
  many places logs `ami_overheat` (device log, about every 20 s seen live) and may report `_eval_state`
  `gated:cold_repair` (seen live with its drones idle at a Lagrange point, away from the belt).
- The client keeps each mining controller's drones with it at its belt (rule *Salvage when mining sites run out*,
  *back to belt*), and the diagnostics snapshot names controllers whose drones are elsewhere.

### AMI digests (events `ami.mining.digest`, `ami.survey.digest`, `ami.transport.digest`)
Emitted each evaluation tick (~10 s) × `events.ami_digest_interval` (1–30), only while a directive is active; never muted. Payload:
```json
{
  "directive": "string",
  "report": {},
  "activity": { "event_count": 0, "counts": {}, "window": ["<ISO start>", "<ISO end>"] },
  "devices": [ { "device_code": "string", "status": "string", "events": 0, "last_event": "string" } ]
}
```
`report` contents per controller not documented. (INFERRED: `counts` keyed by event name.) There is no separate digest endpoint — read them from `/v1/events?category=ami` or the stream.

---

## 7. Events

### GET /v1/events — account-wide event log (current format)
Query: `cursor` (string id), `limit` (default/max 100), `filtered` (bool, apply mute patterns; default false), `device_code`, `category`, `event` (dotted name), `after`, `before` (ISO-8601).
Verbatim:
```json
{
  "events": [
    {
      "id": "1784292742869-0",
      "version": 1,
      "category": "mining",
      "event": "mining.started",
      "replicant_code": "BC6F680D",
      "device_code": "32763CDF",
      "device_type": "mining_drone",
      "star": "ABOTEIN",
      "location": "ABOTEIN-BELT-1",
      "payload": {
        "availability": "high", "belt": "ABOTEIN-BELT-1", "cycle_time_seconds": 52, "density": "moderate",
        "designation": "ABOTEIN-BELT-1-SITE-0", "location": "ABOTEIN-BELT-1", "location_type": "belt",
        "resource_type": "structural", "site": "ABOTEIN-BELT-1-SITE-0"
      },
      "created_at": "2026-07-17T13:52:22+01:00"
    }
  ],
  "next_cursor": "1784292762940-0"
}
```
Nullable: `device_code`, `device_type`, `star`, `location`. Order is ascending (reading "after" cursor) (INFERRED).

### GET /v1/events/stream — SSE
`cursor` query or `Last-Event-ID` header to resume; ~10,000 event retention (older cursors restart at earliest). `: keepalive` comments. Mute patterns applied automatically.
```
id: 1752681600000-0
event: mining.started
data: {"version":1,"category":"mining","event":"mining.started","device_code":"2AC61214","payload":{"resource_type":"structural","site":"SOL-BELT-1-SITE-3"},"created_at":"2026-07-16T10:00:00Z"}
```
(Needs `Authorization` header → use fetch-based SSE client, not `EventSource`, in browsers (INFERRED).)

### Legacy per-replicant log: GET /v1/replicants/{code}/events
Query `cursor` (int), `limit` (20), `latest`, `event_type`, `device_type`, `device`. Items: `created_at, device_code, device_type, event_type (snake legacy e.g. device_deployed, print_complete, device_cruise_arrived), message (human text), payload`. Same format as `/v1/devices/{code}/logs` (which also has integer `id`).

### Event catalog (dotted `event` names; category = prefix)
| Category | Event | Payload fields |
|---|---|---|
| ami | `ami.adopted` | `devices[{device_code, device_type}]` |
| ami | `ami.assembling` (was `ami.assembled` until 2026-10-12) | `destination`, `assembling_count` |
| ami | `ami.launched` | `directive_status`, `evaluated`, `devices_deployed` |
| ami | `ami.released` | `devices[{device_code, device_type}]` |
| ami | `ami.withdrawn` | `directive_paused`, `devices_recalled` |
| ami | `ami.mining.digest` / `ami.survey.digest` / `ami.transport.digest` | see §6 |
| bobnet | `bobnet.new` | `id`, `replicant_name`, `replicant_code`, `current_star`, `channel`, `message` |
| device | `device.attached` | `target_code`, `target_type` |
| device | `device.changed_owner` | `from_replicant`, `to_replicant`, `direction` |
| device | `device.compacted` | — |
| device | `device.compacting` | `completes_at` |
| device | `device.decommissioned` | `resources_recovered` (`blueprint_discovered` removed in v3.6.1: see `blueprint.unlocked`) |
| blueprint | `blueprint.unlocked` | the blueprint (`device_type`, `resources`, `components`, `print_time` …) and `source`: `xp`, `achievement` or `decommission` (v3.6.1) |
| device | `device.deployed` | `deployed_from_device_code` |
| device | `device.detached` | `target_code`, `target_type` |
| device | `device.unfurled` | — |
| device | `device.unfurling` | `completes_at` |
| device | `device.stowed` | `stowed_in_device_code` |
| directive | `directive.cleared` | `previous_directive` |
| directive | `directive.completed` | `directive` |
| directive | `directive.paused` | `directive` |
| directive | `directive.resumed` | `directive` |
| directive | `directive.set` | `directive`, `configuration` |
| diversion | `diversion.activated` | `object_designation`, `size_class` |
| diversion | `diversion.deactivated` | `device_code` |
| diversion | `diversion.diverted` | `object_designation`, `outcome` |
| diversion | `diversion.impacted` | `object_designation` |
| event | `event.completed` | `designation`, `location`, `event_type`, `tier`, `rewards`, `consumed` |
| event | `event.discovered` | `designation`, `location`, `event_type`, `tier`, `title`, `description`, `criteria` |
| experience | `experience.gained` | `source`, `amount` |
| hub | `hub.activated` | `star`, `location` |
| hub | `hub.destroyed` | `star`, `location` |
| hub | `hub.warning` | `capacity`, `warning_type` |
| hub | `hub.maintained` | `resources_consumed`, `capacity` |
| megastructure | `megastructure.contributed` | `megastructure_designation`, `accepted_count`, `contributed_devices` |
| message | `message.new` | `message_id`, `message_type`, `title`, `body` |
| mining | `mining.relocated` | `location`, `resource_type`, `old_site`, `new_site` |
| mining | `mining.retargeted` | `location_type`, `location`, `site`, `old_resource`, `new_resource`, `availability`, `density`, `cycle_time_seconds` |
| mining | `mining.started` | `location_type`, `location`, `site`, `resource_type`, `availability`, `density`, `cycle_time_seconds` |
| mining | `mining.stopped` | `location`, `resource_type`, `quantity_mined` |
| multiplayer | `multiplayer.replicant_entered` | `replicant_code`, `replicant_name` |
| multiplayer | `multiplayer.replicant_left` | `replicant_code`, `replicant_name` |
| print | `print.started` | `device_type`, `print_mode`, `completes_at`, `tags` |
| print | `print.completed` | `device_type`, `new_device_code`, `print_mode`, `compacted`, `consumed_device_codes`, `tags` |
| prospect | `prospect.completed` | `origin`, `stars_generated`, `stars` |
| relay | `relay.activated` | `star`, `location` |
| replicant | `replicant.transferred` | `old_host`, `new_host` |
| salvage | `salvage.depleted` | `site` |
| salvage | `salvage.discovered` | `designation`, `location`, `salvage_type`, `name`, `resources` |
| scan | `scan.started` | `scan_target`, `scan_type`, `eta_seconds` |
| scan | `scan.completed` | `scan_target`, `scan_type`, `report` |
| search | `search.started` | `search_target`, `search_type`, `eta_seconds` |
| search | `search.completed` | `search_target`, `search_type`, `report` |
| simulation | `simulation.started` | `simulation_id`, `scenario_code`, `starting_star` |
| simulation | `simulation.completed` | `simulation_id`, `scenario_code`, `score_seconds`, `resources_mined`, `devices_printed` |
| simulation | `simulation.abandoned` | `simulation_id`, `scenario_code` |
| simulation | `simulation.expired` | `simulation_id`, `scenario_code` |
| site | `site.depleted` | `site` |
| story | `story.awakened` | `new_replicant_code`, `new_replicant_name`, `host_device_code` |
| story | `story.hint` | `hint`, `planet`, `designation` |
| system | `system.body_renamed` | `body_type`, `designation`, `new_name` |
| system | `system.devices_halted` | `star`, `devices_halted` |
| system | `system.entry_point_set` | `star`, `entry_point` |
| system | `system.object_detected` | `object_designation`, `size_class`, `impact_target`, `impact_eta`, `discovery_source` |
| teleport | `teleport.started` | `source_star`, `destination_star`, `target_matrix_code` |
| teleport | `teleport.completed` | `destination_star`, `new_host_code` |
| teleport | `teleport.failed` | `reason`, `target_matrix_code` |
| terraform | `terraform.activated` / `terraform.deactivated` / `terraform.device_activated` / `terraform.device_deactivated` | — |
| terraform | `terraform.status` | `body`, `attributes`, `projections`, `effects`, `warnings`, `anomaly`, `asteroids` |
| trade | `trade.created` | `trade_code`, `name`, `stock`, `escrowed` |
| trade | `trade.deleted` | `trade_code`, `name`, `remaining_stock`, `released` |
| trade | `trade.completed` | buyer: `trade_code`, `trade_name`, `role`, `remaining_stock`, `criteria_paid`, `rewards_received`; seller: `trade_code`, `trade_name`, `role`, `remaining_stock`, `criteria_received` |
| transport | `transport.collected` | `resources`, `total`, `cargo_after`, `cargo_capacity` |
| transport | `transport.delivered` | `resources`, `total`, `cargo_after`, `cargo_capacity` |
| travel | `travel.departed` | `travel_type`, `origin`, `destination`, `distance_au` (cruise) / `distance_ly` (surge), `travel_time_seconds`, `arrives_at`, `attached_devices`, `legs` (multi-leg) |
| travel | `travel.arrived` | `attached_devices`, `destination`, `origin`, `recalling`, `travel_type` |
| travel | `travel.cancelled` | `travel_type`, `origin`, `destination`, `return_time_seconds`, `attached_devices` |
| triangulation | `triangulation.started` | `signature`, `target`, `completes_at` |
| triangulation | `triangulation.complete` | `signature`, `target`, `direction` |
| triangulation | `triangulation.failed` | `signature`, `target`, `reason` |
| ward | `ward.activated` / `ward.deactivated` | — |

Note the real `mining.started` example also carries `belt` and `designation` beyond the catalog list — payloads may be supersets.
Legacy `event_type` names seen (webhook / replicant events / device logs): `device_deployed`, `print_complete`, `device_cruise_arrived`, `device_cruise_departed`.

---

## 8. Trading
- `GET /v1/replicants/{code}/traders` → `{"traders": [{controller_code, description, is_local, location, owner_name, owner_replicant_code, shop_name, star, total_stock, trade_count}]}`
- `GET /v1/devices/{controller_code}/trades` → `{"trades": [{name, trade_code: "TRD-E400B1", current_stock, initial_stock, criteria: {resources:{}, devices:{}}, rewards: {resources:{}, devices:{}}, created_at}]}`
- `POST /v1/devices/{controller_code}/trades/{trade_code}` — execute (no body) → 200. Confirmed live 2026-10-11 (Bill's
  Skunkworks, Service Bot Upgrade): devices the criteria ask for must be **deployed** at the shop's location (a stowed one
  didn't count), with your replicant there. Answer:
  `{"status": "trade_fulfilled", "trade_code", "buyer_replicant_code", "criteria_paid": {"devices": {"maintenance_drone": 1}},
  "given_devices": [{device_code, device_type}], "received_devices": [{"device_code": "B2AB6BFE", "device_type": "service_bot"}],
  "rewards_received": {"devices": {"service_bot": 1}}, "remaining_stock": 4}`
- `POST /v1/devices/{code}/trades` — create (201) `{"name", "stock", "criteria": {"resources": {}, "devices": {}}, "rewards": {"resources": {}, "devices": {"point_defence_array": 5}}}`; rewards escrowed.
- `DELETE /v1/devices/{code}/trades/{trade_id}` — 204.
- Shop setup: `ami_trade_controller` + `set_directive` `trade`. Directory listing requires an active FTL relay in-system.

## 9. FTL infrastructure (summary)
- **FTL beacon** — cheap, deploy anywhere; monitoring + traffic audit (`/devices/{code}/audit`); no remote command.
- **FTL relay** — must sit at L4/L5; `activate`; 7.5 ly range, auto-chains; enables remote command + BobNet; `/devices/{code}/network`.
- **System hub** — `activate`, `set_welcome_message`, `compact`/`unfurl`, travel; 15 ly relay, mining lock, up to 25% travel speed-up, rename bodies/set entry point; 7-day shield then −10%/day without maintenance.
- **System ward** — `activate` (response may include `evicted_miners`) / `deactivate`; max 25 per account; incompatible with hubs.
- **FTL slingshot** — PATCH `configuration.linked_device`, then teleport with slingshot code as `target`; drops to 5% capacity per use, needs ≥80%.
- **Galactic observatory** — `prospect` (optional `direction` vector) → `prospect.completed`.
  Direction (game docs, quoted by the player 2026-10-07): omit = outward, away from Sol (pushes the frontier out);
  `[−x, −y, −z]` (your position negated) = toward Sol; `[0, 1, 0]` = sideways along y, perpendicular to the Sol line;
  target position − your position = toward another star. The client's prospect form works these out from the catalogue.
- **Autofactory** — queued printing (`enqueue_print` etc.), decommission recycling, blueprint discovery; modular.

---

## Confirmed from live data (2026-10-01)

**Device list fields** (`GET /devices`): `controller_device_code` (AMI controller running it, or null), `stowed_in_device_code`,
`attached_to_device_code`, `attached_devices` (carrier side), `attach_capacity`, `stow_capacity`/`stow_used`/`stowed_devices`,
`cargo` (list of `{quantity, resource_type}`), `cargo_capacity`/`cargo_used`, `in_control_range` (bool), `hosting_replicant`,
`location` = null while stowed, `taxi_mode` ("taxi") on surge plates, `scan` `{target, started_at, completes_at, progress_percent}`
on surveying drones, `tracking_site_id`.
AMI controllers: `ami_directive` `{name, config, _eval_state}`, `ami_directive_status` ("active" / null), `available_directives`.
`_eval_state` values seen: `exhausted:[resources]:<place>`, `idle`, `idle:no_sources`, `no_targets:recalling`,
`active:1l:0d`, `searching:4:0`. Survey controllers also offer `belt_search`.
Autofactory: `print_queue` items `{device_type, notify: {device}, tags}` (tags **are** kept), `printing`
`{device_type, started_at, completes_at, eta_seconds, progress_percent, tags}`, queue capacity = blueprint `queue_size` (10);
the error is `Not enough queue space (N available, M requested)` and the running print takes a slot.

**Surge plates:** `available_commands` include `attach`/`detach`; the **carrier** attaches the cargo
(`POST /devices/<plate> {"command": "attach", "device": <cargo>}`); telling the cargo to attach fails with
"Device does not have attach capability". `device.detached` comes from the plate with `{target_code, target_type}`.
Transport drones/haulers have no `stow`/`deploy` ("Cannot deploy a transport drone") — they can only ride attach carriers.
Plates in `taxi_mode: "taxi"` under a transport controller carry its drones between systems for a `ferry`
(the ferry digest shows drones `surging`, then `device.detached`).

**travel.arrived:** `{destination, origin, travel_type, attached_devices, recalling}`; a surge arrival has star codes
(`origin: "AEMEROTH"`, `destination: "FALQUORYX"`) and lands at an entry point (`location: FALQUORYX-1-L4`).
Travel to where it already is fails with "Already at destination".

**Mining:** `start_mining` on an exhausted belt → "Belt exhausted - no active resource sites". Belt `resource_sites` was `[]`
for an exhausted belt. A moon with salvage stock showed it as `inventory` (`AEMEROTH-6-7`: 277 structural);
`GET /locations/<...-SAL-n>` → "Planet not found" (use the body code).

**Events:** `GET /events?event_type=…` does **not** filter (returns everything); filter client-side.
`ami.transport.digest` payload: `{directive, devices[{device_code, status, last_event}], report{collect, deliver,
cargo_capacity, cargo_carried, fleet{delivering, loading, waiting}, resources{device: {res: qty}}}}`. `ami.released` `{devices: [{device_code, device_type}]}`.

**Blueprints:** cargo_freighter cargo 500 (print 1200 s); transport_hauler 80; transport_drone 20; cargo_vessel stow 50 / cargo 200 / attach 3;
surge_plate attach 1; surge_platform 4; surge_carrier 9; mobile_fleet 36; autofactory queue 10.

**Resource sites (game docs, via player):** belts are effectively infinite, but only *open sites* can be mined. A survey drone
`search` at a belt opens a site and then stays `tracking` it (device field `tracking_site_id`); moving or deactivating it closes
the site. Searches take longer each time (diminishing returns); mined-out sites regenerate slowly. Mining drones use every open
site at their location (no site argument). AMI survey controllers have a `belt_search` directive (config `{}`, at the controller's
location; `_eval_state` like `searching:4:0`).

**In-game events (live):** `event.discovered` `{designation: "AEMEROTH-2-EVT-001", location: "AEMEROTH-2", title, description,
category: "resource_trade", event_type, tier, criteria: [{name: "default", resources: {carbon: 150, silicates: 200}, devices: []}],
rewards: {civilisation_points, completion_achievement, resources: {volatiles: 150}, xp}}`.
`event.completed` `{designation, location, event_type, tier, consumed: {resources: {...}}, rewards: {...}}`.
A replicant must be present at the location, with the criteria materials there; then `POST /v1/locations/{location}/events/{designation}` (no body) fulfills it (confirmed).

**Device list while the replicant travels:** `GET /devices` returns an **empty first page with a `next_cursor`**
(`{"devices": [], "next_cursor": 894310}`) — a partial snapshot. The client keeps devices missing from such a
snapshot from the last good list (flagged `location_stale`) and doesn't command them until a full list arrives.

**Maintenance drones (confirmed by player):** they only need `{"command": "set_directive", "directive": "patrol"}` on the drone itself; no `activate` is required.

**Salvage lives on its body (live, `GET /locations/KELMONENT-1`):** salvage codes aren't locations ("Planet not found"); the
body lists them in `resource_sites` as `{designation: "KELMONENT-1-SAL-2", name: "Orbital Debris Field", site_type: "salvage",
site_index: 1, resources_remaining_pct: {conductive: 100, structural: 100}}` — percentages, not quantities. The client multiplies
the `salvage.discovered` amounts by the remaining %; salvage the body no longer lists counts as used up. A planet's detail also
has `moons: [{designation, inventory, location_type, name, scanned, type}]` and `planet {…}`; `location_type: "planet"`.

**AMI mining controllers (live snapshot 2026-10-02):** `_eval_state` `exhausted:[...]:<place>` names where the *drones* are, which can
be a body (`AEMEROTH-4-2`) after `gather_salvage` with `recall: false`; `gather_evenly` then stays exhausted there even when the
controller's own belt has open sites. A directive can be `ami_directive_status: "paused"` with device `status: "paused"`.
Controller detail also has `controlled_devices`, `linked_device`, `location_name`, `queue_size`. Belt `resource_sites` items:
`{designation, name, site_index, resources_remaining_pct: {res: pct}}` (no quantities). `GET /events` is oldest-first within the
window; the `category=mining` filter returned nothing — use `after=` to get recent events.

**Who can be stowed (live device list 2026-10-02):** `stow` feature + `stow`/`deploy` commands on mining_drone, survey_drone,
all ami_*_controller types, maintenance_drone, ftl_beacon, ftl_relay, ftl_slingshot, system_ward, surge_plate, replicant_matrix.
No stow on transport_drone, transport_hauler, cargo_freighter, autofactory, heaven_vessel. The player confirms drones ride in a
heaven_vessel hold.

**Partial exhaustion (live 2026-10-02T20:39Z):** a mining controller can report `exhausted:['silicates', 'structural']:<belt>`
while its drones keep mining other resources there; `active:{'carbon': 1, 'silicates': 1, 'structural': 2}:<belt>` is the
healthy state (drones per resource). **Detach after arrival:** several deliveries failed on `detach` with "Target device is not
attached to this carrier" — the carrier had already released the cargo; treated as done.

**Devices in transit are not listed (live 2026-10-02T21:24Z):** cargo freighters that were `surging` between systems (ferry digest
`last_event: travel.departed`, `status: surging`) were **absent** from `GET /devices` — a complete, non-partial list. The client keeps
a device that drops out of the list for up to 12 h (flag `unlisted`, last known location, `location_stale`) unless a
decommission/destroy/transfer event names it. Belt sites (`resources_remaining_pct`) fall per resource as they're mined; a belt can
list `resource_sites: []` when no site is open (FALQUORYX-BELT-1 at 21:24Z).

**Searching survey drones (live 2026-10-02T21:40Z):** status `searching`, with `scan: {target: "<belt>", started_at, completes_at,
eta_seconds, progress_percent}` — the same field as a body scan. Four searches at FALQUORYX-BELT-1 took ~67 min each (20:39→21:47Z).
Four mining drones used up four fresh sites (all resources 100%) in roughly 80 minutes (open at 20:05Z, none left by 21:24Z).

**Leftover contract piles (live 2026-10-02T21:40Z):** after a contract `delivery` (transport controller DF451241,
`_eval_state: completed:delivered`, `ami_directive_status: completed`) the surplus stayed at the event body (FALQUORYX-5: 211 volatiles,
58 rares, …) while the system's autofactory at FALQUORYX-BELT-1 sat `waiting_for_resources`. `GET /inventory` returns
`{"locations": [{location, items: [{quantity, resource_type}]}], "next_cursor"}`.

**Moving a working drone (live 2026-10-03):** `travel` on a mining drone that is `mining (…)` fails with "Cannot cruise while
mining" — even after its controller released it. Since 2026-10-13 the app sends `deactivate` first (live: `{"deactivated": "mining", "status": "mining_stopped"}`), then moves it.

**Print with a destination:** `enqueue_print` keeps `tags` on queue items and accepts `oncomplete: {"command": "travel", "destination": "<loc>"}`
(shown on the queue item). The client uses oncomplete only within the autofactory's own system; other systems go through `to:`/`at:` tags
and the loadout pass. Tag `at:<location>` = the client's pin (lower-case location code).

---

## 10. Notes from the docs site (replicant.space/docs, read 2026-10-03)

- **Civilizations** (`/docs/concepts/civilisations/`): survey drones find life when scanning a body. Life stages run `prebiotic`, `microbial`, `complex`, `intelligent`, `spacefaring`. Intelligent species that detect your drone create a Location Event, which escalates through 4 tiers. Rewards are `civilisation_points`, a completion achievement, resources and XP. **Deploy an FTL beacon at a completed event's location to receive the daily messages about new requests; without one you only learn of them by re-scanning.** `GET /v1/accounts/events?status=active`, `POST /v1/locations/{location}/events/{designation}`, `GET /v1/species`.
- **FTL beacon** (`/docs/ftl-beacons/`): features `stow`, `audit`, `comms` (live). **Confirmed by the player:** a deployed beacon can be stowed into a vessel at the same location (`{"command": "stow", "target": "<vessel>"}` on the beacon), so a vessel can fetch one and redeploy it elsewhere. It logs "the comings and goings of every device in the system, including other players". Audit parameters: `cursor`, `limit` (default 20), `latest` (not with cursor), `device_type`, `replicant_code`. The vector is given for interstellar moves only; destinations are not revealed. Live status: `monitoring`.
- **Maintenance drone** (`/docs/drones/maintenance/`): `patrol` picks the most damaged device, cruises to it, deactivates it, repairs it to 100 %, reactivates it, then moves on. Live: status `repairing (<code>)`, `_eval_state` `repairing:<code>`, `repair {target_device_code, progress_percent, eta_seconds, started_at}`. Service bots hot-repair without deactivating. Vessels with cradle and print self-repair below 30 % at 1 %/h.
- **Asteroids** (`/docs/api/locations/asteroids/`): bring propulsors to the asteroid's location, deploy and activate them. Thrust accumulates per running propulsor. At 0 % impact likelihood it's diverted, giving every participant a permanent mining bonus in the system. Required strength scales with mass and with proximity to impact time. Vector charges and trajectory deflectors exist for deliberate launches.
- **Fleet controller** (`/docs/ami/fleet-controller/`): adopts surge-capable devices and other fleet controllers. One travel command is relayed and cascades down the levels. It needs no co-location, only relay-network reachability. It's an NPC reward near SOL-3 and isn't printable.
- **Trading** (`/docs/trading/`): `set_directive trade {name, description?, announcement?}`; re-send it to update. The shop is listed in the directory only with an active FTL relay in the system. Rewards are escrowed at creation, and must be held at the shop's location. Stock 0 hides the trade until you top it up. Deleting a trade returns the escrow.

## API updates 2026-10-12

- Blueprints carry a relay range (field name not yet seen live; `relaynet.own_range` tries `relay_range_ly`,
  `relay_range`, `range_ly`, `comm_range_ly`). Relay networks and suggested bridges use it.
- A device can no longer be attached to itself.
- `ami.assembled` is renamed `ami.assembling`.
- Repairs stop if the target device moves away.
- Warded activity messages include the warding replicant's name.
- Event logs have `previous_cursor` (backwards paging); the log limit is now applied after device-code filtering.
- Setting an AMI directive re-evaluates drone status at once.
- The mining rig blueprint has a `fracture` feature (details to come).

## Game v3.5.0 "Alteration" (2026-10-13)

- Devices and resources at an asteroid's location are destroyed on impact (`device.destroyed`) or flung into space on
  diversion (`device.lost`). Vessels hosting a replicant evacuate to the planet's orbit by themselves.
- `system.impact_warning`: one hour ahead, to accounts with a device at the asteroid.
- `system.object_diverted` / `system.object_impacted` (to all nearby accounts; the impact carries terraforming effects)
  replace the deprecated `diversion.diverted` / `diversion.impacted`.
- Gravity well: close to stars, diversion effects from devices are countered.
- Travel to an impacted (or diverted) object's location is refused. Survey drones can scan system objects.

## Checked against the published docs (2026-10-13)

The docs site (replicant.space/docs, changelog, blog) was read in full and compared with these notes and the code.
Settled by the docs:
- **Device commands**: `start_mining` / `retarget` take an optional `target` (a specific site). `travel` takes `via`
  (waypoints, or `"direct"` to skip the nav chip) and `dry_run: true`. An autofactory cancels its current print with
  `deactivate` (`cancel` exists only on `POST /replicants/{code}/print`). `deactivate` stops whatever a device is
  doing (mining, printing, travel). `dequeue_print` positions count from 0. `repair` needs `target` and is refused
  while the drone runs a directive. `recall` = come home and stow in the owner's vessel. `prospect` discovers new
  stars beyond the catalog. `assemble` is a command of every AMI controller: bring the fleet to the controller,
  directive kept. `withdraw` recalls the fleet and pauses the directive (`activate` resumes; no need to clear it).
- **Argument names differ between doc pages**: devices/command says `targets: [...]` for adopt/release/attach/detach;
  the AMI and moving-devices pages use `devices` / `device`. Live use confirms `devices` / `device`.
- **Docs vs live**: the devices page says cargo freighters attach to a carrier; live (2026-10-12) says "Cannot attach a
  large device". Live wins.
- **Events (catalogue)**: `system.impact_warning {destination, impact_eta, device_codes}` fires once per object, to
  accounts with devices at it; `system.object_diverted {outcome: diverted, impact_target, mass_class}` (`partial` until the first season 4 patch, now impacted);
  `system.object_impacted {impact_target, mass_class, terraform_effects}`; none carries the object's designation:
  the envelope `location` is the object. `diversion.diverted / .impacted` are deprecated (`.partial` removed 2026-11-17). `device.lost`
  (empty payload) = flung off by a diversion. `device.changed_owner {from_replicant, to_replicant, direction:
  sent|received}`. `travel.arrived` carries `recalling`. `ami.assembling {destination, assembling_count}`.
  Adopted devices stop emitting their own events: the AMI digests carry them (survey `report.scans[]`).
- **Event logs**: no cursor = the most recent `limit` events, oldest first; `previous_cursor` pages back (null at the
  start); naive `after` / `before` use the account time zone. The stream keeps ~10,000 events; an older cursor starts
  from the earliest available.
- **Rate limits** of their own: star catalog 1/min, feedback 10/h, webhook changes 12/h (besides 120 GET / 60
  commands a minute). Feedback `body` up to 2000 characters.
- **Wards**: `evicted_miners` is a count. Max 25 active wards; no ward in a system with anyone's System Hub.
- **Hubs**: printed with a 7-day shield; unmaintained 17 days after printing they degrade to 0 %; upkeep wants a
  stockpile at the hub's location and a maintenance drone patrolling the system. A hub's device row lists `upkeep_requirements`
  `[{resource_type, quantity_per_20pct}]` (live 2026-10-25: FALQUORYX hub 73 carbon + 154 structural per 20 %) and
  `repair_paid_pct`; the materials must be at the hub's own location (owner 2026-10-25), not just in its system. All of an account's hubs form one
  FTL mesh across the galaxy. **Not so live (2026-10-15):** the SOLARES hub's `GET /devices/{hub}/network` listed only
  nodes within its 15 ly range (relays at 0–7.3 ly), not the FALQUORYX hub — hubs link by distance.
- **Relays**: 7.5 ly; `GET /devices/{relay}/network` → `connections`, `range_ly`, `status`.
- **Catalog**: regenerated every 5 minutes; `has_hub` / `has_ward` omitted when false; covers ~70 ly (observatory
  page) or ~88 ly (locations page).
- **Accounts**: `/accounts/me` nests `events` and `messages` objects; `cohort_permission` is set per replicant via
  PATCH (default "private"); replicant `project` up to 2000 characters; `GET /v1/species` is documented
  (`{species: [{species_key, name, description, government, greeting, homeworld_type, tech_affinity, trait}]}`); live 2026-10-17 each species also has `environment` {attribute: [low, high]} for biosphere,
  gravity, hydrosphere, oxygen, pressure, tectonic, temperature, toxicity (its habitable ranges) and sometimes `star_regions`).
- **Tutorials**: `GET /v1/tutorials`, `GET /v1/tutorials/{slug}` (see Tutorials above).
- **Blueprints**: starter mining_drone prints in 10 min (600 s); maintenance_drone isn't a starter type.

## v3.5.1 "alteration" (2026-10-14), reviewed 2026-10-15

- `system.object_impacted` / `system.object_diverted` now carry `object_designation` (the app reads it first, then the
  envelope location).
- `deploy` checks that the container device isn't moving, rather than the owning replicant.
- `attach_used` is shown wherever attach capacity is: the app counts it (fleets.seats) alongside the devices its list
  shows attached.
- `tracking_site_id` → `tracking_site`: the designation of the belt site a survey drone tracks (shown on the device page
  and in the diagnostics belt rows).
- Fixed: Kuiper objects being launched into other systems.

## First season 4 patch (2026-11-17), live spec diff 2026-11-17
Announced in game messages before the website: asteroids no longer impact partially, wormhole transits are separate
route legs, AMI trade controllers hold 10 trades (was 5), crystal seeds activate only at completed wormhole gates,
`/accounts/verify/:code` was reimplemented, and API tokens stay visible for 10 minutes after verifying.
- The live spec against the repo copy (taken 2026-11-16): no endpoint or schema added, removed or changed; only the
  order of the `MessageSettingsSchema.subscribed` enum moved. The verify and token changes don't show in the spec and
  don't touch the app (it signs in with a token it already has). `openapi.json` is now this copy.
- `diversion.partial` is gone, and every partial diversion is now `impacted`. The app closes an object as impacted
  on an old `system.object_diverted` with `outcome: partial` too (it used to keep it open as a threat).
- A route's wormhole leg (DELTA-OBJ-2 to TWAFFY) has no transit time: the maps give it no share of the trip. Its
  leg `type` name is unverified live (`transit.is_jump` takes anything naming a wormhole or gate).
- Trade posts list 10 types per controller (`tradepost.PER_SHOP`).

## v4.0.0 "resonance" (2026-11-09), live spec diff 2026-11-09
Season 4, Resonance Accord (in-game year 2170, runs to the end of January). `openapi.json` in the repo root is now
this copy (`info.version` still v1). Docs: /docs/stations/, /factions/, /influence/, /jobs/.
- New `GET /v1/stations` (`{stations: [{slug, name, location, available_jobs, factions}]}`; the docs show `factions`
  as a mapping keyed crew / leaders / traders, the spec as a list with `type`), `GET /v1/stations/{slug}` (adds
  `reputation` {crew, leader, trader} and `contributors` [{replicant_code, replicant_name, favoured_faction,
  jobs_completed}]), `GET /v1/stations/{slug}/jobs` (`{station, jobs: [{id, faction, tier, title, description,
  objectives_summary, rewards_summary, reputation_reward, deadline_hours, can_accept}]}`; the docs say it needs a
  replicant at the station: live 2026-11-09, 400 "No replicant at New Havana Station. Head to ALKALAROPS-OBJ-2 to view
  current job details". The station list and detail read from anywhere).
- New `GET /v1/jobs` (`{jobs, stats: {jobs_completed, jobs_failed, jobs_in_window, window_days, next_cooldown_hours,
  next_available_at}, reputation: {slug: {station_name, station_location, factions: {role: {name, reputation,
  jobs_completed, jobs_failed}}}}}`), `GET /v1/jobs/{id}`, `POST /v1/jobs/{id}/accept` (answers the job with
  `objectives` {type, station_location, resource, quantity, …}, `accepted_at`, `expires_at`; a courier job's device is
  under `provided`), `POST /v1/jobs/{id}/complete` (answers `consumed`), `DELETE /v1/jobs/{id}` (abandon). The spec
  documents none of the /jobs responses.
- Rules (docs): one accepted job per account; tier 1 open to all (+10 / -5 reputation, 24 h), tier 2 needs 50 with the
  posting faction (+20 / -15, 48 h); 10 % of earned reputation repairs negative standing with the other two factions;
  the first 3 jobs have no cooldown, then 2 / 4 / 8 / 14 / 24 h over a rolling 5-day window. A board has 3 to 10 slots
  (one more per 3 completions, shrinking after 48 h idle), split by faction influence. Job types: gather resources,
  deploy devices, scan body, deliver resources, courier. Completing needs a replicant at the station; deliveries and
  couriers to another station complete at either end.
- `SystemScanResponseSchema` gains `stations` [{id, name, slug, location, jobs_available}].
- Removed: `belt` and `designation` from mining responses and events (`ReplicantMineResponseSchema`), the `configure`
  device command (use PATCH), the `diversion.*` events (use `system.object_*`), BobNet `page` / `per_page` (cursor
  paging), the taxi flag on surge plate blueprints. `SwoopSchema` ({command, action: boost / dodge / dive / roll /
  brake}) is now in the spec.
- New admin-only `POST /v1/admin/storyline/advance`.

## Game v4.3.0 "resonance" (2026-12-27), reviewed 2026-12-27

FTL beacon traffic logging performance. Breaking: `GET /devices/{code}/audit` entries' `id` and the answer's
`next_cursor` are strings, not integers (live spec diff: `BeaconAuditEntrySchema.id`, `BeaconAuditResponseSchema.next_cursor`).
App 2.8.1: `traffic.merge` compares ids as text (the stored log holds the old integers); `trail.py` already did; the mock
sends string ids and `next_cursor`.

## Game v4.2.0 "resonance" (2026-12-23), reviewed 2026-12-23

Gamma Expedition content drop. Live spec diff: no change (an enum order in `MessageSettingsSchema` only), so
everything new arrives as data.
- The Waiolani surfaced on 1000+ worlds in central Gamma: 16 new location event types there (seen 12-22:
  `resonance_fragment`, `drift_echo`, `deep_harmonic`; same `location_event` shape as before). Completing them unlocks
  11 harmonic blueprints (3 useful to replicants) that the megastructures need (story 12-23: Habitat Stabiliser at EILAIWO).
- New devices: **harmonic dampener** (terraform: tectonic −0.5, pressure −0.02 per tick; docs' terraforming
  components page), **harmonic barge** (heavy transport), **signal loom** (faster survey drone). Type names other
  than `harmonic_dampener` are unverified live; the app recognizes a survey drone variant by its features
  (survey + stow, not modular: `devkinds.is_survey_drone`) and a barge by its capacities.
- All non-harmonic terraform devices unlock on completing the training simulation.

## Game v4.1.3, reviewed 2026-12-22
Live spec unchanged against the repo copy (only `MessageSettingsSchema.subscribed` enum order). From the changelog:
- Device lists take `limit` up to 200 (was 50) on `/devices`, `/devices/tags/{tag}` and `/replicants/{code}/devices`.
  The app reads 200 a page (`api.DEVICE_PAGE`, 1.621.0): a full ~3,100-device sync is 16 reads instead of 63.
- The TWAFFY equipment locker is closed now that the DELTA wormhole is open (the app had none stored).
- Players who finished terraforming training get its blueprints automatically.
- Announced: a bigger release on 2026-12-23 (the Gamma region, "put those resource stockpiles to work").

## Game v4.0.0–v4.1.0, reviewed 2026-11-21
Live spec against the 2026-11-16 copy: `openapi.json` is now the 2026-11-21 copy.
- New `DELETE /v1/devices/{device_code}/comments/{index}` (owner deletes a comment on an information beacon).
- New device command `comment` (`CommentSchema`: `message`, at most 2,000 characters), sent on another player's beacon
  too, from a replicant at its location. Answer `{status: comment_added, replicant_name, comment}`.
- Information beacon settings via PATCH `{"configuration": {"settings": {"description", "comments"}}}`; `activate`
  answers `{device_code, activated: "beacon", description}`; `GET /devices/{code}` carries `settings` and `comments`
  (`index, replicant_name, comment, created_at`). New event `device.commented` (commenter's name, text, location).
- `DeviceListItemSchema` gains `controlled_devices`, `ami_directive` and `ami_directive_status` (the app already read
  the directive status where the list had it).
- `MessageSettingsSchema.subscribed`: the same four categories, reordered again.
- v4.1.0 also fixed `/events?category=` (limits were applied before the filter): snapshots' AMI event read now returns
  full pages. v4.0.2 is performance only. v4.0.0 and v4.0.1 were handled in 1.360.0–1.372.0 and 1.474.0.

## Live spec diff, 2026-10-20
The live spec (https://api.replicant.space/swagger/openapi.json, still `info.version` v1) against the 2026-10-16 copy:
one new endpoint, nothing removed, no existing endpoint changed. `openapi.json` in the repo root is now this copy.
- New `GET /v1/overview` (tag `overview`, no auth) with seven `app_schemas_overview_*` schemas (see the section above).
  The app has read it since 1.159.0 (from the docs); 1.176.0 also shows `visible_until`, `reward`, `locations` and the
  Ark's `schedule` on the Story card.
- `MessageSettingsSchema.subscribed`: the same four categories (social, simulation, alert, progression), only reordered.

## v3.5.2 (2026-10-16), reviewed 2026-10-16
- `print.started` lists the devices a print uses up: `component_device_codes`. The Lost page counts them as "used in
  a print" from the start (before, only `print.completed` named them).
- New `print.cancelled`: `returned_device_codes` are the components handed back. They aren't counted as used up, and
  the print's countdown is cleared.
- `/tutorials` items gain `graduation` and `description` (shape of `graduation` not seen yet: shown as text, or a
  mapping's description / message / title / name). The resource-collection tutorial step was improved.
- Terraforming effects stop once a species has moved down to the world: a settled world showing no effects is normal.
- Star details include `radius_solar` (shown on the system and star pages when present).
- The OpenAPI spec is at https://api.replicant.space/swagger/openapi.json (Swagger UI: /swagger/); a copy from
  2026-10-16 is `openapi.json` in the repo root, for diffing at the next update. Checked against it:
  - System scan: the asteroids / megastructures field is `system_objects` (array of free-form objects). Also
    `life_detected`, `mining_bonus_pct`, `shops`, `active_location_events`. The app's whole-scan search covers it.
  - `MessageSchema`: {id, message_type, category, subcategory, title, body, is_read, created_at}: as the app reads.
  - Simulations: enter {scenario, replicant_code} → {simulation_id, scenario_code, scenario_name, starting_star,
    starting_location, seed, devices, timeout_hours}; active → simulations[{simulation_id, scenario_code,
    scenario_name, replicant_name, started_at, is_mine, timeout_hours}] (no replicant code: the app matches the name);
    abandon → {status, simulation_id}; history entries add completed_at / abandoned_at / timed_out_at, score_seconds,
    resources_mined, devices_printed. All as the app uses them.
  - The spec doesn't enumerate device types, so the terraforming names stay confirmed by the docs page (below).
  - Endpoints the app doesn't use yet: `/devices/{code}/permissions` (GET/POST/DELETE), `/locations/{star}/stars`,
    `/locations/{code}/events`, `/locations/{designation}/inventory`, `/replicants/{code}/events`,
    `/replicants/{code}/transfer`, leaderboards (xp, fleet, trades, distance, reputation, colony_planet,
    colony_moon), `/health`, `/blog/{post_id}`.
- Checked on the docs site too (replicant.space/docs/), 2026-10-16:
  - Terraforming device types: the components page names exactly the app's set — terraform_monitor, orbital_mirror,
    thermal_lance, orbital_shade, cryo_disperser, atmo_processor, gas_separator, filtration_array, aquifer_tap,
    bio_seeder, atmospheric_regulator (built from one of each plus a processing core). Max 5 monitors per account. All
    of them need an autofactory and are unlocked by the terraforming training simulation at MIRFAKA-OBJ-1. Stacking:
    effective rate per device (1 + ln(count)) / count.
  - System scan (`POST /replicants/{code}/scan`): the documented example has asteroid_belt, entry_point, outer_system
    (kuiper, oort), planets, replicants, star (now with radius_solar, age_my, luminosity_solar, mass_solar,
    temperature_k, habitable_zone), system_tags. Asteroids "show up alongside planets, moons and belts", but no field
    is named, and megastructures aren't mentioned: still unconfirmed, so the app keeps searching the whole scan for
    entries typed incoming_asteroid / megastructure (megas.py, defence.py).
  - Messages: the page documents `GET /v1/messages` (cursor, limit, latest, unread_only), `POST /v1/messages/read`
    (`ids` or `mark_all`) and the `X-Replicant-Space-Unread-Count` header, but no response body. Live (2026-10-15):
    `{messages: [{id, title, body, category, subcategory, message_type, is_read, created_at}], next_cursor,
    unread_message_count}`; achievement unlocks are message_type achievement, salvage finds discovery / salvage.
    The app keeps accepting message_id / read too.

## v3.6.2 (2026-10-24), reviewed 2026-10-24
The live spec adds one endpoint (the repo `openapi.json` is now this copy):
- `POST /devices/{interface}/upload` `{"device_code": "…"}` → `{uploaded, device_type, message}`. Uploads a device with
  the `data` feature (e.g. `guidance_chip`) through a replicant interface: the replicant and the device must both be at
  the interface's location, the device deployed. The device is consumed. The app offers it on Simulations › Data uploads,
  by hand only (1.251.0).
- New event `device.discovered` `{device_type, device_code}`: a scan in some story activities finds a device. It raises
  a notification (1.251.0).
- System hubs give the arrival speed-up and cost upkeep only while active.

## v3.6.1 (2026-10-23), reviewed 2026-10-23
The live spec is unchanged against the 2026-10-20 copy (only `MessageSettingsSchema.subscribed` reordered again).
- `device.decommissioned` no longer carries `blueprint_discovered`; every unlock is its own `blueprint.unlocked` with a
  `source` (`xp`, `achievement`, `decommission`). Decommissioning a device made from components unlocks the components'
  blueprints too, one `blueprint.unlocked` each. The app keeps the source (kv `blueprint_sources`) and names it in the
  "New blueprint unlocked" notification and the Events feed (1.237.0).
- Replicants control the devices they are attached to while in flight: a matrix container attached to a surge-capable
  device is the cheapest interstellar replicant travel (the app counts such a platform as a replicant vessel since 1.236.0).
- The vector charge blueprint costs half what it did (the app reads costs from `/blueprints`).
