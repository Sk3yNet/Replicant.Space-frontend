# Feature guide

Every page and automation of the web client in detail. The [README](../README.md) has the overview, the map legend and
setup; [screens](screens/README.md) has a screenshot of every page. Per-release detail is in the app's version history
(Account › Server, or `app/rsweb/version.py`).

**Contents:** [Dashboard](#dashboard) · [Devices](#devices) · [Map](#map) · [Fleets](#fleets) ·
[Logistics](#logistics) · [Economy](#economy) · [Activity and tools](#activity-and-tools) ·
[How automation works](#how-automation-works)

> **Where settings live:** each rule's settings are on the page it works on, in a collapsed *Rules* panel at the top.
> The Automations page lists every rule with an on/off switch, plus the jobs (each says what its carriers carry or will pick up: devices and materials) and the log.

---

## Dashboard

<img src="screens/dashboard.jpg" width="340" align="right" alt="Dashboard">

Cards can be dragged (⠿) or moved (▲ ▼) and folded (▾); the layout is remembered per browser.

| Card | What it shows |
|---|---|
| While you were away | since your last visit (a 30 min gap starts a new visit): what needs you (unread errors, repeats folded), notable results, new blueprints, prints, XP and the biggest stockpile changes; `/digest?hours=N` shows everything for any window |
| Alerts, replicants, countdowns | open alerts, your replicants, live countdowns, fleet summary |
| Prints that can't finish | queued prints (game queues first, then the app's kept prints by priority) the stock of every pile can't pay for, by type and by what they're for (contracts, fleets, megastructures: expected), and what the account is short of. A banner on every page says the same and hides until the number grows; ordering prints by hand, with Print what's missing or with a megastructure delivery says when the order can't finish or pushes queued prints out |
| Tutorial | the current tutorial's steps and the next step's hint |
| Achievements | earned ones (with XP and when) and the ones still to earn |
| Game news | the official changelog and blog, read every 6 hours; new versions and posts ring the bell |
| Story | `/overview`, every 30 minutes (see below) |
| Logistics backlog | is logistics keeping up? (see below) |
| Logistics capacity | is logistics short of carriers? Requests waiting for a carrier by the kind they need (cargo, device seats, a replicant aboard, repair) against that kind's carriers on jobs, free and elsewhere; when none is free, about how many more of its most common type would clear the wait in a day at the pace each carrier kept over the last 24 h (`capacity.py`). Requests waiting on something else are counted apart, by reason |
| Trends | devices by fleet role, mining output per hour, systems you can command and those your relay network covers |
| Print queues | prints queued over time per shared queue: a location's factories together, its epitaxy printers together (app queue + game queues, sampled every 10 minutes) |
| Stockpiles | every resource on one chart with a shared scale (2d / 7d / 30d, each its own color), with "+ N in transit" |
| Stations & megastructures | links to every system with a colony station (named from the game's station list) or another megastructure (type from system scans), like the MIRFAKA datacenter, each with its nearest printing hub and the light years to it; *Travel order* lists the stations in the shortest path through all of them, from the end nearer SOLARES, with light years per leg |
| Hub stockpiles | a chart per printing hub: each resource in the stockpiles where its autofactories work, over time (2d / 7d / 30d) |
| Stockpiles by location | what each stockpile holds now, per location and resource, with its sector and total; sorted by sector, then largest total |
| Game API health | API, database, Redis, checked every 5 minutes |
| Live events | the event feed |

**Story** (`/overview`): the season and its likely end, storylines, time-limited events (location, end date, reward), the
stars or datacenters involved, the Ark's stop, opportunities, NPCs. *Pause for the season change* is here too.

**Logistics backlog** (sampled every 10 minutes by the logistics pass, kept 30 days, 2d / 7d / 30d):
- resources in stockpiles other than a receiving stockpile (a stationed or materials-taking fleet home's drop point),
  set aside at a contract's or trade's location (up to what the open deals there still pay; a trade's payout and
  leftovers count as waiting to move), and aboard logistics devices;
- devices waiting to be moved: fleet strays, `to:` / `at:` devices not there yet, rescues; and of those, the ones only a replicant can move (rescues, and devices in or bound for a system out of command range);
- open and unmet logistics requests, request age and lead time;
- carrier use and hold fill;
- stalled and auto-retrying missions, expired orders.

**Trends**: mining output per hour is estimated from pile gains where something mines.

<br clear="right">

---

## Devices

<img src="screens/tree.jpg" width="320" align="right" alt="Device tree">

### Tree
System → device type → device, with stowed devices nested in their carrier; each device opens its command panel.

### Device list (`/fleet`)
- Every device, filterable by type, status, system, owning replicant, tag or text. The filters work in the browser
  (hidden rows are unticked), so switching one needs no server round trip; the URL keeps the filter.
- The tag filter has one entry per kind for pins (`at:`), trips (`to:`), contracts, home and bootstrap tags, matching
  every tag of that kind; fleets have their own group. Type a single pin (`at:sol-3`) in the search box.
- Tick devices (or all listed) to send them **one command**, or to **add tags** / **remove tags**.
- **Deliver** tags the ticked devices for logistics: a star (another system: `to:<star>`, a carrier takes it there) or a
  spot (`SOL-3`: `at:<spot>` too, it goes on to that spot). Earlier to:/at:/lift tags, spare and gather go, and its
  fleet tag unless the spot is in the fleet's home. Devices holding a replicant (an empty matrix is fine), or reserved for
  a print component or a contract, are skipped; one with no drive is told to fly the vessel it rides in instead. **Cancel delivery** takes the to:/at:/lift tags off. The tags go on arrival.
- Devices that can't take it are listed and skipped: command not available, in use by an automation, a deploy/detach
  while the carrier is between systems.

### Device page
- **Deliver** (devices that don't surge themselves): the same delivery tagging for this one device, with Cancel delivery while it has to:/at: tags.
- **What it's doing**: its fleet's status for a fleet member; the current task and step for a logistics vessel or any
  device an automation job is working.
- Live detail, every available command with its fields (destructive ones ask first), tags, history and game log,
  cancel travel, the game's event log.
- A *compacted* pill beside the status of any large (modular) device that is folded up while its status doesn't say so
  (here and on the Devices list, system and tree pages).
- **Running**: every command in progress with its finish time (printing, scans, prospecting, repairs, the current
  leg of a multi-leg trip, compacting, unfurling, triangulation), with a live countdown and progress bar.
- **Permissions**: other accounts allowed to use the device, with grant and revoke.
- **Print queue** (autofactories): add (with an optional *deliver to*), remove, clear, and move a waiting print to the
  front, up or down. The game can't reorder a queue, so the waiting prints from that place down are taken off and
  queued again in the new order, tags and destinations kept. The print running now can't be moved.
- **Epitaxy printers** (printers with the `epitaxy` feature, such as the crystal synthesis lab): the game lets them
  print only epitaxy-class devices, that is blueprints with the `exotic` feature, and resonance barges (grown by epitaxial deposition). Fleet loadouts send exotic prints
  there first and nothing else; the app's queue drops other prints kept for them and refuses a hand print of a
  non-exotic blueprint before it reaches the game; logistics supplies their queued prints. Blueprints › *Epitaxy
  printers* is their own card (queues and an exotic-only *Add to queue*); the Plan and Queue a print forms leave them
  out. If a general printer ever refuses an exotic print, exotic prints go to epitaxy printers only from then on.
- **Virtual print queue**: every print the app queues waits in the app's own queue, and each factory gets only its
  current print and the best one after it in the game's queue (two waiting before 1.499.0): prints you queue by hand (or untagged ones found in the game's queue) first,
  then relays, relay stations, beacons and wards, then loadouts (fleets) and everything else, then megastructure
  deliveries, then contract and trade prints (2.13.0; megastructures ranked with contracts before), then stock, and the relay rollout's relays last (tagged `rollout`, 1.444.0). A component ranks just ahead of
  the print it goes into (its `prio:` tag, 1.469.0), so a rig's drones still come before the rig but a stock print's
  components wait behind fleet prints. All general factories at one spot (autofactories, orbital foundries, structural fabricators;
  1.517.0) share the app's queue, and the epitaxy printers there share another, so each is fed the best of all their waiting
  prints and their game queues stay even. When one kind of printer refuses a print type, a notification says so, that kind
  isn't offered it again (kv `printer_refusals`) and its kept prints of that type go to another kind at the spot. Blueprints › Print queues shows them as one card: each
  factory's current print and game queue, the shared app queue once, and the time until all of them have printed it. A better one takes a worse one's place, which goes back to the app's queue. The print
  queue panel marks the waiting ones *app queue*; Remove takes them off it (also on the shared app queue), each group card's *Clear app queue* empties the shared app queue and *Clear game queues too* also clears the game's waiting prints (the running one carries on); the loadout, relay, ward and beacon orders behind cleared prints are dropped and the relay rollout skips those systems, so they aren't printed straight back (1.465.0), and the move arrows reorder the game and app queues as one (a moved print keeps its place: it takes the priority of the print it now stands before). A spot's pile pays for its prints in that order too (2.13.0, Joe: fleets, then megastructures, then contracts, for
  resource reservations as well as print order): every print still to be paid for at the location (each printer's game
  queue and the app's kept prints) takes what it costs in priority order, and one the pile can't pay for in full keeps
  all that's left of what it needs. A lower print that can't start because a better one is short of the same resource
  stays in the app's queue (or goes back to it from the game's), so it can't take that resource the moment it arrives;
  prints short only of what nothing better needs go on as before, and hand prints are never held. Logistics also
  supplies print spots in that order within a tier (the best print waiting at each spot). Turn it off with `RS_VIRTUAL_QUEUE=0`. While a factory's current
  print waits for resources or components, a waiting print that fits goes ahead (at most every 10 minutes per factory):
  the best one with no components of its own whose cost the stockpile covers with the waiting print's cost set aside
  (a component the waiting print needs may use that reserve). A waiting print stays first in the game's queue, so the
  queue is sent again with the one that fits first and the waiting one right behind it. Every queued print's
  components are ordered up front (printed at the factories there, before the prints that use them). On a waiting
  factory, Cancel current print takes the waiting print off the queue.
- **Carrier** card (every carrier): launch / stow / recall for a hold, detach / attach for attach points. Devices too
  far to cruise over are picked up by the carrier, nearest first.
- Stow, deploy, attach and detach work **from either side**: the carrier's page lists its hold / attachments, the
  cargo's page lists carriers here (only the side the device fits).
- *Decommission at an autofactory* takes a device there so the autofactory learns its blueprint.
- `enqueue_print` on a replicant's vessel is sent as the replicant's own print (one at a time).
- Automations never print on a vessel (since 1.353.0): only the prints you order yourself do. A bootstrap with no
  autofactory in its system asks you to print its next device on the vessel by hand.

### Replicant page
- Route preview and travel (planned like automated trips: surge hops, a hub on the way, the off-ramp; the preview shows the time saved; device travel commands too) (with *then, on arrival…* follow-ups), nearest stars, scan, mining, vessel printing, profile
  editing, FTL slingshot, and the game's event log for that replicant (filter by event type).
- **Moving a replicant**: empty replicant matrices are listed with *Transfer* (same location, instant) or *Teleport*
  (another system, over the FTL network), each with a confirmation.

### AMI
Controllers with their latest digest, a directive picker with targets from the controller's system, adopt / release /
launch / withdraw, and **AMI schedules** that re-issue directives to idle controllers.

### Cockpit
- Fly the *swoop* debris run by hand. The picker lists devices with the swoop command first, then every replicant's
  vessel; a vessel that lists swoop links here from its device page and its command form.
- The run (live 2026-10-29): *Start swoop*, a 20 s warmup where moves are practice, then 5 rounds. Each round names a
  debris status (flanking, incoming, clear) with a description and a time limit; only the first move of a round is
  graded, later ones are ignored. The end gives passed and failed rounds, score and vessel damage.
- Full screen: the viewport draws the round's debris with a countdown bar; a throttle (boost, brake), a stick (dodge,
  dive, roll) and Start. Keys: W/↑ boost, S/↓ brake, Q/A/← dodge, E/D/→ roll, Space dive, Enter start. A game
  controller works too: stick or d-pad, A dive, right trigger boost, left trigger brake, Start.
- *What works*: every graded move tallied by its round's debris status (from the actions log and the round events), so
  the move that beat a status before lights up and failed ones dim. Buttons lock once a round is answered.
- Gauges: run time, round, passed, failed, score, damage and the round trip of the last command.
- Automations: a pass can stall the server for many seconds, so during a run (Start to swoop.complete, 3 min at
  most) no pass starts and a running one stops at its next step; the map serves its last data. The cockpit shows the
  engine (busy with time left, held, idle with the next pass), *Hold 5 min* / *Release*, and Start during a pass waits
  for it to stop (Start again goes at once).

### Lost
- Devices out of sight, with their last known location and where they're heading, until they're seen again (then
  listed under *Seen again*): surging, left out of the device list, out of relay range with no replicant in their
  system, or aboard a carrier that is.
- *Write off* stops tracking one.
- *Gone, with the reason*: destroyed by an asteroid, lost to a diversion, decommissioned, sent to another replicant,
  paid in a trade or to a contract, consumed by a print, contributed to a megastructure, held in a trade's escrow.

<br clear="right">

---

## Map

### Galaxy

<img src="screens/galaxy-map.jpg" width="420" align="right" alt="Galaxy map">

A live 3D map of the star catalog, plus stars from censuses and your observatories (your systems load first, the rest
of the catalog after). What each marker and line means is in the [map legend](../README.md#map-legend). What the map
shows from your surveys (explored, star size, scan tags and hazards) is refreshed every 30 minutes, so a new survey can
take that long to appear.
*Only systems with* filters the map down to systems with chosen features (stations, megastructures, scan tags, hubs,
your relays / wards / beacons / devices, fleet homes, trade posts); the rest drop off.
*contracts* and *trades* (Icons) badge each system with an open contract (a sheet, upper right above the star) or an
approved shop trade (two arrows, upper left), colored by the worst state there: red held (the shop said it's closed),
amber waiting (the last logistics pass couldn't serve it, with its reason), blue on its way, green approved, gray not
approved. The star's info lists each one. *Only systems with › contract or trade* keeps just those systems.
**Bookmarks**: the map's panel (a window called Bookmarks on the desk) lists bookmarked systems and pages. Press ☆
bookmark in a picked star's info, or ☆ in any page's title bar (the classic header has one too); hover a bookmark to
move it up, rename it or remove it. A system bookmark flies to its star and shows its info; clicking empty space goes
back to the bookmarks. They're kept on the server, so every browser sees the same list.

*markers* marks a pasted list of systems: for now (green rings, gone on reload) or saved on the server with a shape,
color and note; either kind shows at any distance and wins the hover.

- **Carrier loads**: ships in transit that carry resources or devices are colored by load (green full, amber
  part-loaded, gray empty) and their label says what's aboard; idle logistics carriers get a teal pallet badge (lower
  right) and the star's info counts them by type.
- **Wormhole gate legs**: a ship's route or a fleet's mission line through a gate (DELTA ⇄ TWAFFY) ends in a magenta
  aperture a few ly out at each end instead of crossing the galaxy, and its label says "via gate"; the system view draws
  the gate leg solid magenta and the travel route preview marks the wormhole leg.
- **Live**: ships in transit, fleets (dashed routes run toward the destination, still under reduced motion), supply
  lines, mining sparkles and prospecting cones (each observatory scan: a wave running out to its reach) redraw as
  events arrive.
- **Tools**: relay/hub range, search, distances, route preview; right-click (on touch: long-press) a star for its actions
  and to measure ("measure from here", then right-click a second star).
- **Star actions** (right-click): manual tasks and overrides of what automations would pick. *Survey next*: a survey
  fleet on a run goes there after the system it's in, an idle auto-scout fleet takes it on its next run (before its
  own pick), an idle fleet without auto-scout leaves now if its loadout is complete. *Next home when dry* (mining fleets
  with auto relocate): when its home runs dry it moves here instead of its own pick (if nobody holds it by then);
  a move already planned switches here. *Make home now*: as Fleets › Make home. *Connect with relays*: adds a relay
  target. *Send … here*: the replicant picked in the toolbar travels there (after a Confirm).
- **Layers**: every layer and each kind of marker has its own checkbox, grouped by how it draws (view, clouds and
  glows, rings and waves, lines, icons). Your choices are remembered in this browser.
- **Panels**: *layers*, *legend* and *info* fold away to leave room for the map; selecting a star opens *info* again.
- **Fading**: markers, mining sparkles and names shrink and fade with distance from the view's center, gone by 30 ly.
  Where names crowd, replicants, hubs and your systems keep theirs and the others fade out. A fleet or traffic label
  that would cover another fades rather than moving.
- **Region colors**: each galactic region is tinted its own color, and systems with no region a gray-blue; the region
  at the view's center has none and the others fade in with distance.
- **Star sizes**: the Galaxy and System maps draw each star by its radius (the scan's `radius_solar`, else the typical
  radius of its spectral class, giants ten times that); the star's details say which.
- **Kuiper and Oort objects** (STAR-KUIPER-n) show on the System map only while the game tracks them: 24 h after a
  detect run last reported one, unless devices of yours are there or it is an open rock on the Defense page.
- **Other players** (coral): their fixed devices from the latest device scans, a shield where someone else's ward or
  hub is, and an arrow for each arrival or departure your beacons logged in the last hour (with the likely other end of
  the trip), all fading with distance from the point the view is centered on. A replicant's vessel scans the devices
  of each system it arrives in (*Device scan on arrival*), which also adds any trade controller found to the shops list, any equipment
  locker to Lockers and any replicant interface to Simulations. Snapshots from before the last season reset are dropped,
  and a replicant that has sat in a system since then rescans it once.
- **Trail**: the replicant you follow is drawn in gold.
- **Simulations**: on a run's galaxy map the star markers shrink to fit its tighter star spacing.

<br clear="right">

### Relays

<img src="screens/relays.jpg" width="320" align="right" alt="Relays">

- **Networks**: working relays (7.5 ly, or the range a relay reports), deep space relay stations (10 ly) and active hubs
  (15 ly, by distance like relays, checked live 2026-10-15) that reach each other, each in its own color. Either end's
  reach links them (a relay 12 ly from a hub links to it).
  - **Active** when one of your replicants is within reach: only then can what it covers be commanded.
  - Range only links relays: a relay or hub delivers commands to its own system alone, so a network commands the
    systems it has nodes in, while a replicant is in one of them.
  - The range sphere per system is its working relay or hub that reaches furthest.
  - A relay out of range but on is a network of its own. Whether it's on: the last activate/deactivate,
    `relay.activated`, or the last time it was seen relaying or inactive.
  - A delivered relay is switched on before its carrier leaves.
  - A switched-off relay gets a red ring unless its system has a working relay or hub.
- **Suggested bridges**: the fewest new relays (at most 10) joining two networks, with *Add route* to order them. Networks that relays on order or a relay target's chain will already join get no bridge, and only the cheapest bridge between two such planned groups is listed.
  With *long-range stations* on, a deep space relay station goes where it saves five relays or more (one of your systems may get
  one beside its relay); the page shows the station blueprint's cost.
- **Relay targets**: name a system you visit often and the app orders a relay in every system on the shortest chain
  (fewest new relays) linking it to one of your relay networks with a hub, so commands reach it without a replicant
  there. Systems on order count as up, so targets share chains; a target is rechecked every few minutes, and dropped
  orders or a link that breaks later are ordered again until you remove it. Only relays and, with *long-range
  stations* ticked, a deep space relay station where it saves five relays or more (never a hub).
  - Their prints rank just ahead of the rollout's (*relay target* in print queues). A system both want gets one
    order; a rollout order a chain uses moves up to the target's priority.
  - A chain may need 25 new relays at most. A target past that shows *no route* with the nearest system in a hub
    network and about how many relays it would take; *Allow up to* raises that target's limit (up to 150, 0 for the
    default), and every relay on the longer chain is ordered.
- **Relay rollout**: a relay in every system within a radius of seed systems you name, nearest first.
  - Each seed has its own radius (a box per seed, or `STAR:ly` in the seeds list); unset ones use the default.
  - As many orders open as your logistics vessels with a replicant aboard have free hold slots (each as *add* on the
    Systems list; at most 25 new ones a pass, 2.10.7); a carrier fills its hold with relays (and ordered beacons) for several systems and drops them
    nearest first. Beacons also ride surge plates, platforms and mobile fleets (attached, detached at the drop); a
    matrix container's slot is its cradle, so cargo for it rides on the platform it hangs on, and that platform counts
    as a replicant vessel.
  - *Chained* (default) only goes to a system within 7.5 ly of a relay or hub of yours, one on order, or a seed, so the
    network grows outward in one piece.
  - *Long-range stations*: once no system is left that a relay chain reaches, one within a station's 10 ly gets a
    deep space relay station. The Systems list has a *Station* column to order one by hand.
  - Once a plain relay would link a station's system just as well (the networks keep the same systems with the
    station cut to 7.5 ly), a relay is ordered there; when it works, the station is switched off and marked spare,
    one at a time.
  - A system that can't get one is skipped until *Retry skipped*; five failures in a row pause the rollout.
  - *Pause* cancels every relay print not started yet (print jobs, queued prints for a system, orders waiting on a
    print) and no order prints a relay until *Resume*; spares are still sent. *Pause prints* does the same while the
    rollout is stopped.
  - Prints only go to an autofactory with a free queue slot. A print order that never shows up in a queue (20 min)
    sends a spare instead or prints again, and its 3 days start over; with every queue full it waits (and doesn't
    expire) for a free slot. A spare sent for an order that isn't on its way any more (its `to:` tag gone, working in
    another system, or inside a vessel held in a trade's escrow) is replaced the same way after 20 minutes.
  - A system with no L4/L5 point (a carrier's scan found no planet there) can't host a relay: a relay run skips its
    drops there and flies on to its next stop, relay orders there are refused (an open one is dropped and its relays
    made spare), and relay targets chain around it (kv `no_lagrange`).
- **On the galaxy map** (*relay network* layer, off by default): links are curves with no ring at each relay, solid for
  active networks and dashed for ones without a replicant; a hub's links are a darker shade of the network's color, and
  two relays both linked to the same hub don't show their own link. Relays on order are white rings, suggested bridges
  dashed gray.

<br clear="right">

### Stars
Unexplored stars nearest a system, with ETA and route; stellar census per vessel.

### Systems list
- Nearest first, by **distance** from the system picked under *distances from* (the same choices as Mining prospects;
  default: where most of your devices are).
- The **Region** of each system (the star catalog's galactic region), with a Region filter and a *Sort* by region,
  then distance (remembered per browser, 1.358.0). The system page shows it next to the star type.
- Per system, the **Fleets** homed there (⌂) or on a mission there (→).
- Your ward, FTL relay and FTL beacon, each with a checkbox (ticked: one works
  there or is on order) that saves at once without reloading the page, so several can be ticked in a row:
  - ticking: activate an idle one there, else send a spare, else print one in range (a relay is placed at an L4/L5 point: game v4.0.0 switches one on only there, so a relay run flies to one before each drop, and relays left dark out of reach are woken by a logistics vessel with a replicant);
    a printing hub's own keep-in-stock spares are sent last, after any other spare in range (1.297.0);
  - unticking: deactivate it and tag it spare (drops its `home:` / `at:` / `to:` tags; asks first), or cancel its order.
- Filters (remembered in the browser): relay / beacon / ward checked or unchecked, and civilization (has one, missing
  a beacon, all have beacons, none).
- ✦ marks a local civilization (green: your beacon is at its body). A beacon requested for such a system goes on to the
  civilization's body, pinned there (`at:`) so its carrier drops it at the body; a beacon already elsewhere in the
  system is carried there by a vessel in the system, or, with none there, pinned so the loadout pass sends a carrier.
  With several civilizations, each body gets its own beacon (*add* stays offered until all have one).
- **System tags** (at the bottom): every tag in your cached system scans with the systems carrying it (hazardous ones in
  red).

### System page

<img src="screens/system.jpg" width="320" align="right" alt="System page">

- A top-down map with your devices, stockpiles, sites and salvage. Working drones circle the site they work (a survey
  drone's tracking site, a miner's last mining event; else their location): miners and other workers clockwise; survey
  drones farther out, counterclockwise, with a light blue scanning beam aimed at the site.
- **Resources** card, per resource: richness, open sites, % left, ≈ units left (learned from what past sites gave),
  salvage, stockpiled.
- **Belts** card: richness, a viability line, open sites. **Bodies** card: planets, moons, L-points with their salvage
  and stock.
- Under Bodies, each system object of the scan (a megastructure such as a space station) folds out with its stage,
  status, progress, description, requirements (have / required) and contributors; **Full system scan** folds out the
  whole stored scan as JSON.
- Also: its lockers, the location events you've discovered there, the game's own stockpile figures, and the
  stars nearby (new ones join the map, like a census).
- *Other players here*: their fixed devices (beacons, relays, wards, hubs, factories, observatories, controllers) from
  the latest scan, also drawn on the map. A replicant arriving in a system scans it, or use *Scan for other devices*.
  Snapshots older than 7 days are dropped.
- An asteroid shows only while it's open; past ones are listed under Concluded on the Defense page.
- **Megastructures**: a megastructure's location page shows its progress and what it still needs, with a Contribute
  button for your devices there, and *Schedule a delivery*: tick the device types and an amount each (blank: all it
  still needs), optionally *print what no spare covers*. Logistics tags spares nearest first (within the sector range)
  for it and carries them to the exact location, where they are contributed on arrival (engine stage
  `mega_order_pass`, every minute; a device owned by a replicant elsewhere is first handed to one of yours at the
  structure, since only the owner there can give it); the order finishes once the amount is given or the structure needs no more.
  *Pause* keeps devices on their way tagged; *Remove* makes them spare again. `/megastructures` lists every scheduled
  delivery with what was given and what is on the way, above the leaderboard.
- **Space stations**: megastructures of type `space_station`; the galaxy map gives them a silver wheel (lower right)
  instead of the hexagon. They come from system scans, plus the colony worlds the story overview names (kept in kv
  `colony_stations` after the storyline ends), so unscanned colony systems show one too.

<br clear="right">

### Prospects
- Scores every scanned system out of 100: each resource's yield (scarce 1 to rich 10) × belt density, weighted by
  rarity (rares 3, volatiles 2.5 … structural 1). These scores don't change with your stock. When a mining fleet picks
  its next home, a resource that waiting prints lack weighs up to 4× more (a low or falling stockpile counts too).
  Bootstraps score at full potential, unweighted. AMI mining schedules set to *gather evenly* run *maintain ratios*
  leaning toward what waiting prints lack (when the belt has it), and *Restart idle miners* picks that resource, first
  what the factories the drone feeds wait for, and only among what the belt's open sites still hold.
- **Hub-anchored homes** (2.12.0, card at the top of the page): every system in a populated relay network scored for
  its nearest hub, with what that hub's own prints and stockpile lack weighing more and the distance to that hub as
  the access part (the haul). The card lists each mining fleet's home score, its best free system and whether it would
  move, and the best systems per hub. Off by default (a preview). Switched on: a dry home's next home comes from these
  scores, with no heading cone or stay-within radius, and a fleet home 24 h or more moves when a free system scores
  1.5× its home (the margin pays for the trip), one such move at a time: fleets claim systems in turn, biggest gain first (the card's #, with trip length), and a claimed system is no one else's; a pick's score drops 1 point per hour of the trip there (72 ly an hour); the usual 30-minute grace lets you cancel.
  Its *Mine one site at a time* option (off by default; drones without a controller only) sends each restarted drone to
  the open site with the least of its resource left, so sites run out in turn and their survey drones search again
  while the other sites keep the drones busy.
- A stationed fleet's home is scored for review only, marked *home*, when that fleet has miners (loadout or members); a hub home without miners is scored and open to mining missions; ⚑ marks systems where a fleet of yours is homed.
- **Ward** column, ⛨ yours / ⛨ theirs:
  - *add ward*: activates an idle ward of yours there, else sends a spare, else prints one in range on the autofactory
    with the shortest queue, then switches it on once deployed. A queued print gives way to a spare that turns up.
    25-ward cap.
  - *remove*: deactivates yours, marks it spare, and drops a print not yet started.
- Surveyed checkboxes per body.

### Traffic
Civilization contact (a beacon must sit at the body of the civilization's event), visitors, each beacon's audit log,
redundant beacons (each civilization body keeps one; extras in its system and at the same spot are marked spare,
40 per pass; a beacon has no off switch, and a beacon order takes the nearest spare one before printing). With *Also civilizations with no event yet* on (the default), the civilization beacon rule also
puts one at every inhabited body (intelligent or spacefaring) in a system your relay network covers. A system your relay network covers where you have no beacon, vessel or autofactory gets a beacon order (2.10.5): the nearest spare beacon is sent there, or one is printed, and the loadout pass carries it to the body. How often beacons are read is a setting (default 10 minutes).

### Contacts
Activity › Contacts lists other players' replicants you've come across: seen in a beacon's traffic log, owning devices in
a system you scanned, or posting on BobNet (your own are left out). Each one's game profile (`GET /replicants/{code}`:
description, plan, project, pronouns, XP, location) is read when it first turns up and again daily, a few per beacon
read; *Update now* reads up to 20. Filters: search (names, profile text, notes, systems), hide NPCs, profile text only.
Each contact keeps a note of your own (app only) and can be hidden. *Add by name* looks a name up in the game directory.
Unverified live whether the game shows another player's profile text; an error it gives is shown on the card.

### Info beacons
Activity › Info beacons (game v4.1.0) covers information beacons: devices that broadcast up to 2,000 characters to anyone
who scans their system. Get one at Bill's Skunkworks for an FTL beacon; decommission one at an autofactory to learn the
blueprint. Each of yours has a card (also on its device page): the description with a character and request-size count
(1.586.0: the game refused a 1,986-character log as a 2,091-byte request, so the app learns the smallest refused size
and stops a text that big before sending it), *allow comments*,
*Start broadcasting* (it must be deployed), its comments with *Delete*, and a comment box. Other players' beacons come
from device scans (*Scan for beacons* from any replicant, or any arrival or traffic scan) and can be read and commented on
from a replicant at the beacon; a device scan reads the ones it finds right away (description and comments, up to 8 per
scan, again after a day). Each of yours takes a *Deploy at* location (a star or a spot) with *start broadcasting there*:
logistics carries it there with hand-delivery tags, then the engine deploys it and starts the broadcast (resent after 10
minutes, reported after 3 tries); *Cancel* drops the location and the tags. *Bulk import* takes a JSON list of `{dest, text[, title, code]}` (or `{activate, beacons: [...]}`): *Preview* shows the beacon each entry gets (the one named, else the nearest free one: no deploy location, no text, not broadcasting), *Import* sets them all; the engine writes each text once its beacon is deployed, before the broadcast. A free beacon beyond the sector range of an entry doesn't count: an entry no free beacon covers gets a print order, printed on the autofactory nearest its destination (a stocked one first) and tagged for logistics; the new beacon then takes the entry. Carriers take info beacons on multi-drop runs like relays (several per trip, nearest drop first). At each drop the carrier waits while the beacon is deployed, given its text and switched on. *Print orders* under Bulk import lists them (*Forget* drops one; a queued print stays queued). Entries already set are kept, so a second import fills only what's missing. *Comments on yours* lists `device.commented` events, which also raise an info
notification. The System page shows a Broadcasts card with the scan's info section and the beacons known there.
Unverified live: the scan's field name for broadcasts and the `device.commented` payload's field names (read loosely).

### Trail
- Follows a replicant through the audit logs of public FTL beacons: candidate systems with travel time and a travel
  button.
- *Follow to the end* keeps going until the target stops moving (for Bill, until it finds his AMI trade controller).
- *Reset trail* clears the beacons and logs when the target relocates.
- **Bill** (A8F48B26) always passes through SOL: with nothing to follow, or a cold trail, the follow picks him up there,
  and *restart from SOL* clears the trail and starts over. Leaving his shop he can't be followed (he resets to SOL), so a
  departure from his shop's system sends the follow to SOL. His BobNet posts about moving ("NOSOXA is in the rear-view
  mirror") clear the beacon logs, restart the follow at SOL and close his shop until it's seen again.
- Following starts only by hand here.

### Wards & hubs
Your wards (against the 25 cap), hub shield and upkeep with warnings, the `evicted_miners` log. Other players' warded
systems are left alone by every mining rule and mission. No ward goes to a system with a hub (anyone's) or a space
station, since the game won't switch one on there: an open order is dropped and its ward marked spare, and a refusal from
the game is remembered for that system. One ward per system works: every 10 minutes the one warding there loses a
spare tag, and a second ward working in the same system is switched off and made spare (1.548.0).

- **Stand down hub** (1.584.0, Fleet details, fleets with a system hub in their loadout): the fleet goes off station and
  its hub is switched off and compacted to save upkeep; no automation switches it on again until **Return to station**,
  which unfurls it and switches it on. Hubs are never switched off automatically.

### Defense

<img src="screens/defense.jpg" width="320" align="right" alt="Defense">

Incoming asteroids with a propulsor estimate and **Defend now**.

**Evacuation** (game v3.5.0: what's left at an asteroid is destroyed on impact or lost on diversion)
- Within the hour before impact, or at the game's `system.impact_warning`, your devices there leave for the system's
  entry point. One that can't fly boards a carrier there. Their `at:` pin to the asteroid is dropped, and a stockpile
  there is logistics' top priority.
- Propulsors still pushing stay, and leave 45 minutes before the impact (the rule's *leave* setting, at least 30). They
  are recalled as soon as the asteroid is diverted enough: impact likelihood at or below the Asteroid defense rule's
  setting (default 1 %, as it never reaches 0).
- An asteroid with propulsors on it is read every 5 minutes (also a setting).
- Once an asteroid is diverted enough or off target, only the propulsors leave early; everything else (mining rigs)
  stays until the hour before the ETA.
- Game v3.6.0: an asteroid the game reports `off_target` (it will miss) counts as diverted, since it's flung out of the
  system at the ETA; the card lists the resources left on the rock (mining rigs only).
- Nothing more is sent or printed for an asteroid due within the hour.
- A terraform monitor's report names the asteroids heading for its world: each is tracked from it (when no hub or
  beacon saw it detected), and the world is evacuated with it. Up to 12 hours before impact, devices there with no
  fleet that can't fly are pinned to the system's safe spot so logistics carries them off in time; an AMI device flying
  out (a patrolling service bot) drops its directive first.
- A mined-out (`depleted`) asteroid still strikes and is evacuated like any other.
- An asteroid past its impact time is **overdue**, not over (since 1.355.0: SOLARES-OBJ-6 struck 18.5 h after its ETA).
  It is still read; whatever is at it leaves, its pile is left (no carrier or AMI drone collects it) and no propulsors
  are sent, until the game reports it struck or diverted, its location is gone, or 48 h pass. Then it moves to the
  Concluded list. The card title shows the warning's destination.
- **Naming**: an asteroid is named by its location designation (STAR-OBJ-n). The game's impact warning names none and
  comes from where your devices are, so it's filed under the asteroid tracked in that system (else the system's scan
  names it at the next read), and the warned place is evacuated too. An asteroid whose designation a former rock used
  is tracked anew: the old rock's impact event doesn't close it.

**Asteroid mining** (rule, off by default, on this page)
- Devices with the `fracture` feature (mining rigs) at an asteroid mine one resource at a time, in the order of the
  rule's priority list (the first is the most likely to be finished, as yields taper), then the rest until it's dust.
- Idle rigs that can fly go to an asteroid in their system with a free slot (small 1, medium 2, large 5, shared with
  other players) when, after the trip (the game's travel preview), at least an hour of mining is left before the
  one-hour cutoff (a setting).
- Rocks you launched only give up the resources chosen for them and keep 5 % of each, so the impact still has its
  terraform effect.
- Logistics never picks up at a rock (its carriers could arrive after the impact): the rule's piles left at a rock are lost at the impact.
- An idle belt surveyor or survey drone in the system (belt surveyors first; else the one whose belt search started
  last, never one tracking a site) goes to a rock being mined and stays, scanning it every 30 minutes (a setting) for exact amounts until the cutoff. The card
  shows the scan and your rigs.

<br clear="right">

### Upkeep
Wear per system and maintenance coverage. Hub upkeep: each active hub's price per 20 % of capacity, the target kept at the
hub's own location (back to 100 % plus one step; the game draws upkeep only from there, with a maintenance drone
patrolling the system), what is there now and the logistics delivery that tops it up.

### Terraforming

<img src="screens/terraforming.jpg" width="320" align="right" alt="Terraforming">

- Each place with a terraform monitor. While every monitor there is off, only the monitors and their switches show (with a count of the other terraform devices); once one runs, the whole world shows (a training run always shows everything): its latest `terraform.status` (attributes, change per tick, projections
  +6/+12/+24, what drives them, warnings, anomalies), coupling rules active or close, the planet's own drift per attribute with an estimated pull per tick (last 10 reports: the change minus what devices and couplings add), bio seeder preconditions.
- Your terraforming devices with strength (0–1), direction (reversible ones) and on/off.
- While the page is open (tab shown), each console redraws every 20 s and reads its world's devices from the game by location (one read per world, at most every 18 s), so device states are seconds old rather than waiting for the 3-minute device list.
- **Dropping rocks**: your launched rocks with target, impact time and state (in flight, struck, diverted; gone two days
  after impact), one row per system with charges ready at a Kuiper spot, propulsors, deflectors, Detect and Kuiper objects
  (launch one at a planet or moon), and direction settings for the tools at your rocks. Asteroid defense leaves them alone.

**Terraforming console** (this page, and a run's own with `?sim=`): each world is a live console that refreshes itself
every 15 s (not while you're using a control in it).
- A light per world, attribute and device group.
- A gauge per attribute with its value, change per tick, the target range and a graph of the last hour with the range
  shaded.
- A switch per device, a strength slider and direction for those that take one (shown as set), and all on / all off per
  kind.
- Every control updates the console at once. A switch or setting shows what you commanded (dashed while pending) until
  the game reports it, for up to 2 minutes; a world's controls are sent one after another.

<br clear="right">

### Terraforming candidates
- Surveyed planets and moons rated as terraforming targets for a species you pick, quickest first.
- For each: the gap per attribute and the time to close it with n devices of each kind (stacking 1 + ln n, side effects
  left out; bio seeders start once their preconditions hold), the devices it takes, the distance to your nearest
  autofactory and whether you can command there (both filters).
- Gravity outside the range, gas giants and intelligent natives are listed apart.
- *Read surveyed bodies* fetches their details (`GET /locations/<body>`), 25 a click, again after a week.

---

## Fleets

<img src="screens/fleets.jpg" width="320" align="right" alt="Fleets">

A fleet is a named group of devices tagged `fleet:<id>`, with a role (mining / explore / logistics / prospector /
rock chaser / trade post / terraformer / bootstrap), a home and a loadout (its own lines or a template).

### Pages
- **Fleets** (the landing page): each fleet's status against its loadout (loaded just after the page), the templates and
  loadout settings, and the **Strays** card.
- **Production** (`/fleets/production`, 1.512.0): units mined per mining and rock chaser fleet over 24 h / 7 / 30 days,
  per hour, drones and rigs mining now, and per resource, location and day. Measured as the pile gains where each fleet's
  devices mine (AMI-run devices report no amounts), split by devices mining there; the game's `mining.stopped` totals beside it.
- **Fleet details** (the slower parts): an index of the fleets, each fleet's card (members, loadout, missions), what the
  next loadout pass would do, the tags & controllers check (kept an hour, Refresh rechecks; stale tags are dropped by the plan, rows waiting on a job, comms range or a position show as waiting), and what's spare or on the
  way. Each card loads as it scrolls into view; a name in the index (`?fleet=<id>`) opens that fleet alone, `?all=1`
  every card at once. A card's Add / remove devices list loads when opened. On a logistics fleet each member can be
  released after its run: it leaves the fleet at once (no new run picks it), finishes the run it's on, and as a spare
  gathers at the nearest hub; the fleet wants one fewer of its type. Spare (fleetless) carriers move devices only with
  the Fleets setting *Borrow spare carriers* (off by default since 1.496.0).
- Both keep the loadout plan, prospects and destination lists for an hour (the engine still plans for itself every
  pass); any fleet or loadout edit and the **Recompute** button refresh them.
- **Reset & reform** for messy tags.

### Stationed fleets and the loadout pass
- The **loadout pass** keeps a stationed fleet at its loadout in its home system: extras become `spare`, spares are sent
  where they're short (within the supply range, default 1728 ly: the sector range), and what's still missing is printed and carried there
  (large devices are compacted first; a trip with a device still compacting waits for it, except an evacuation, where a large device that can fly cruises out as it is). A spare at home that's busy right now is waited for rather than printed again,
  and a spare at home takes the place of a loadout print still in a queue: the print comes off the queue (1.375.0). A
  print ordered beyond what the fleet still lacks comes off its queue too, as long as it hasn't started (1.387.2).
- Placed beacons and relays are never made spare or moved.
- **Fleets sort themselves out** (1.284.0): a device of one fleet run by another fleet's controller is released, so its
  own fleet's controller adopts it again (idle miners are only handed to their own fleet's controller, or a fleetless one).
  A fleetless device run by an unstationed fleet's controller joins that fleet while it has room for the type, else it
  is released (1.291.0).
  Members on their way home that haven't left yet are let go as spares where they wait once the fleet has its count.
  An unstationed fleet (survey, logistics, prospector) drops members beyond its loadout as spares the next time they're
  idle in a system with one of your hubs (home for repairs, say); *Fill from spares* (rule *Sort out unstationed fleets*)
  does it, taking spares only within the supply range (never past the sector range, 1.335.0; a star the catalog has no
  position for, like Delta's, counts as out of range from a charted one). A type left blank in the loadout is "don't care" and never dropped; set it to 0 to drop it. Never dropped:
  replicants' vessels, matrices, matrix containers, anything with a matrix or other devices aboard, a fleet's relays,
  beacons and wards, and reserved devices (`contract:`, `to:`, `at:`, ignored tags).
- **Belt surveyors** (said to search belts about 4x faster) are adopted by survey controllers (or search on their own without one), ahead of survey drones, wherever belts
  get searched or rocks scanned. In loadouts they are their own item, counted apart from survey drones. Survey drone
  variants (v4.2.0: the signal loom) count as survey drones wherever drones are put to work: a device with the survey
  and stow features that isn't modular (1.623.0).
- **Carriers**: a borrowed carrier only comes from within the supply range of the pick-up (the trip itself can be any
  length, e.g. a new home across the gap); a fleet's own carriers go anywhere. Deliveries use logistics-fleet carriers
  (or spare carriers in no fleet); any other fleet's carrier only picks up its own fleet's members and is never
  borrowed.
- Spares are only gathered to a depot within range.
- **Needs an active replicant aboard** (1.370.0, renamed 1.371.0; a checkbox per template under *Templates*, or on a
  custom loadout's fleet card): the *Overview* and the fleet card show whether each such fleet has one. A fleet with it
  on and no replicant aboard, at home between missions, sends its idle vessel (heaven,
  cargo or racing vessel with room in its hold) for the nearest spare filled `replicant_matrix` within the supply range
  (never beyond the sector range), every 15 minutes with the loadouts rule. Only a matrix you tagged `spare` is taken (1.370.2), and only when it has no
  fleet tag, it and its host are not reserved / ignored / `contract:` / `to:` / `at:`, and neither is in a job or in motion. The matrix gets the fleet's tag, is deployed out of its host, stows into
  the vessel, and the vessel flies back. The card shows the latest result (e.g. "no spare replicant matrix available").
  On the logistics fleet it works per carrier (1.495.0): each idle carrier with an empty cradle fetches one, and since
  1.527.0 that's checked at the start of every carrier assignment (every 110 s), so an empty carrier picks up a matrix
  before it gets other work and can't be stranded out of relay range without one.
- **Keep in stock** (a *Stock* column beside *Want* in a fleet's loadout editor, and a second box (+) per type in the
  Templates grid, which the template's fleets follow): that many more of a type are kept as spares at the fleet's home.
  Spare gathering leaves those stock prints at the hub (1.284.1), so they aren't shipped away and printed again.
  A hub short of stock first takes another printing hub's extra spares of that type (beyond that hub's own stock, within
  the sector range): they're tagged `gather`, `stock` and `to:<home>` and a carrier brings them over as spares (1.287.0).
  Only what's still missing is printed.
- **Spare gathering**: idle spares go to the nearest receiving fleet's home within the supply range (1.286.0), or all to
  the spare depot when one is set on the Fleets page.
  - Spares in that system (and stock prints under way) count; what's missing is printed one at a time on an autofactory
    there that has nothing printing or queued, tagged `spare` and `stock`. When the home stockpile can't cover it, an idle
    autofactory at another printing hub within the sector range whose stockpile can prints it, tagged `to:<home>`, and
    a carrier brings it over (1.274.0).
- **Printing hubs share autofactories** (1.274.0): stationed fleets that take materials in (FALQUORYX, SOLARES) print
  for each other within the sector range (1728 ly). A fleet print goes to the other hub when its own stockpile can't
  cover it, and ward / relay / beacon orders prefer an autofactory whose stockpile covers the print. A hub further away
  (Delta at ISOLITHOR) keeps its autofactories to itself.
  - **Print where the materials are** (rule on Economy › Blueprints, 1.421.0, on by default): every 10 minutes, a print already queued that its
    stockpile can't pay for moves to another hub's autofactory that can, when flying the device costs less than hauling
    what's missing (one freighter load per 500 units, flown from that hub; a tie stays). Only prints that name where they
    go (fleet:, to:, at:) move, contract prints too (2.8.0; never components), and only within the sector range of the
    device's destination. The prints the stockpile would reach last move first, and an order of several kept in the
    app's queue moves as many as the other hub can pay for (the rest stays). A hub short of something else takes it too
    (2.10.2) when it can pay what the waiting factory lacks, someone can send what it lacks itself, and hauling that plus
    the device's longer flight costs less (NIO's emitters lacked 3,500 conductive each; ISOLITHOR lacked 1,500 rares,
    which NIO holds plenty of). The new print is queued first, then the old
    one taken off; a contract's order follows it. The log says what moved and why.
  - Any fleet or ward / relay order can take it (wards are only printed, never activated); once taken for a fleet or a
    system it loses both tags.
  - Stock prints are low priority: logistics supplies them last, and a waiting stock print is moved behind any other.
- **Hub fleets receive** (1.455.0): a stationed fleet with a system hub in its loadout (the printing hubs), or a
  bootstrap's hub, takes materials in automatically, marked *hub* on the Fleets overview; no other fleet does. There is
  no Materials column any more. A fleet already set to supply the nearest receiver keeps doing it: its materials go to
  the hub fleet nearest its home. A mission that ferries while mining delivers to the hub nearest the belt it mines.
- Also: owner hand-over (`change_owner`), *send to* / *takes materials in*, *fill from spares*, *print what's missing* (takes idle spares first, prints the rest), carrying budget (seats and the budget show only when the loadout or the members have a carrier).

### Nothing leaves short
- A fleet only sets off with its whole loadout in its home system (aboard, there, or arriving).
- A launch with gaps is refused (tick *Launch anyway* to send it short). A mission whose devices didn't all make it
  waits at gather, refilling from spares, until complete or *Launch anyway*. Auto-scout and auto-deals wait.
  A member with no room on the fleet's carriers stalls the mission (alert, auto retry); the note names any
  non-fleet cargo filling the hold, and *Launch anyway* leaves without that member.

### Moving to a new home
- A new home doesn't wait for the loadout: the loadout pass fills the fleet there.
- Surge-capable members don't hold a move up unless the fleet needs them as carriers: each flies straight to the new
  home from wherever it is, once it has finished its current task.
- A new home outside an active relay network stays *pending* (unless a replicant rides with the fleet) until a relay
  there joins one: nothing could be commanded there on arrival.
- **Mining and survey fleets** first collect every member (from other systems too), then move together in one
  relocation mission when their carriers seat everyone.
- An idle stationed mining or survey fleet whose members sit away from home (after a stopped mission, or a new home
  set while they were elsewhere) gathers where they are and travels home together: checked by auto-scout (at most
  hourly) and by *Back to station*. A stopped mission no longer keeps a new home from starting a move.
- Otherwise (and always for bootstraps) the move is piecemeal: the fleet's own carriers and the logistics fleets' each
  load as many members as they hold and leave as they fill. When no carrier in the system seats the whole batch but a
  free pool carrier within 150 ly does (a mobile fleet seats 36), that one comes for them all instead (2.7.0). Auto-relocate picks no new home while a move together runs, and never a home any fleet left as dry in the last 24 h.
- A move stays open until every member is there: reported when complete, and once if members are still missing after
  two hours.
- Belt size (Joe 2026-12-27): a belt gives 5 searches about every 4–4.5 h, so about 4 rigs keep up with one (a 3-rig
  trial kept about 75 % of an 8-rig fleet's output). Set the rig count in your Mining template.

<br clear="right">

### Missions
- Run phase by phase (assemble → gather → travel → deploy → work → … → return → unload) with a log, *Retry*, *Stop*
  and *End mission & board*.
- **Recall** (every fleet card, every role): *Recall now* cancels what the fleet is doing (its mission and any job a
  member is on), boards everyone and flies back; *Recall after task* lets the current task finish first (a mission's
  work at its current target, or the job a member is on), then does the same. Back means its station (a stationed
  fleet's home), else the nearest hub fleet's home (never a mining fleet's home, 1.455.0), else its
  home; cargo is unloaded there. Logistics, prospector, rock chaser and bootstrap fleets are then held (their own work
  pauses) until *Resume*. *Cancel recall* calls it off. A fleet with no carrier to board (only freighters or drones)
  is recalled all the same (1.537.0): members already there stay, the rest are delivered by logistics (pinned
  `to:<hub>` unless it is the fleet's own station) or fly there themselves.
- **Auto-retry**: a stalled mission retries the stalled phase by itself after 15 min, doubling the wait each time up to
  6 h, eight tries in all (then it waits for *Retry*). One stalled out of comms range resumes once back in range
  instead. Only the first stall at a spot notifies.
- **Mining** works the richest belt (or salvage); its mining controller runs the mining drones and mining rigs alike. **Explore** surveys each target; it no longer leaves relays or beacons
  (ask for those on the Systems list), skips an already-surveyed target, and the crew stays aboard at home.
- **Trade fleets** are retired: the logistics service does their work, and each one becomes a logistics fleet (same
  members and loadout) once its last run ends.
- A recall withdraws a launched AMI controller (its drones come back) before it boards.
- **Max cruise** (Fleets › settings): no automation sends a drone or AMI controller on a longer in-system cruise; a
  manual Travel that long asks first (surge-capable devices excepted). A survey member that far from its work spot rides
  the fleet's carrier there.
- Survey crews are never dropped at the Kuiper belt or Oort cloud (with the system still unknown they stay aboard until
  the work phase).
- Every automated trip logs its expected arrival; a step refused while something is still on its way waits for that ETA.

### Fleet roles and behaviors

| Behavior | Who | What it does |
|---|---|---|
| **Path forward** | stationed mining fleets | A heading; when the home runs dry the fleet picks the best system ahead and moves. Only systems it can command count (an active relay network there, or a replicant): no automatic assignment goes outside the network. Salvage counts like a belt (25,000 salvage, about a day of work, ranks like a middling belt), and a salvage-only system counts as short-lived, so it is picked only when nothing better is in reach. *Staying within N ly of its station* (the home last set by hand; auto relocate never changes it) keeps every pick inside that radius; a home outside it is left on the next pass, and recalls go to the station. A fleet whose mining controllers or half its miners are non-operational (20 % or below) keeps its home until repaired. A fleet keeps a new home for 12 h after arriving (a ward or the stay-within radius still moves it at once), and leaves a dry home only for one scoring at least 20 % higher. A home isn't dry while half or more of the fleet's miners are mining, nor on belt history before a search has run there since the fleet arrived; a system with no belt and no salvage is never picked. A belt counts as dry only once its searches have slowed to twice its first ones (and slower than searches on other belts lately): rigs clearing a site long before the next search ends is normal on every belt and is no reason to move (2.10.3). |
| **Observatories** | any fleet | Galactic observatories and parallax arrays (an upgraded observatory) prospect wherever they're deployed: the heading (else outward from Sol), then 13 other directions. Compact when every direction is used up or the fleet is leaving. |
| **Auto-scout** | explore fleets | Surveys the nearest unsurveyed systems within the home hub's scout radius (100 ly unless set on the auto-scout row; one radius per home, shared by its survey fleets), ring by ring, inside relay coverage, or beyond it when a replicant is aboard. Sets out at 85 % capacity, comes home for repairs at 50 %, and deploys its worn members so they can be repaired. After 12 h of waiting it tells a repair device in that system to repair them, then puts it back on patrol. A system counts as taken only while another fleet is there or heading there. A free fleet's card says why it has not launched. |
| **Repairs** | mining and survey fleets | A member at or below 50 % while it works is sent home (it recalls, returns and unloads as usual); back home, members below 85 % are deployed from their vessel to be repaired. |
| **Prospector** | a galactic observatory (or parallax array) and a carrier with an attach point | A tour of the stars within the home's prospecting radius (30 ly unless set on the fleet card; one value per home, shared by every prospector fleet based there). Each star is prospected from once (the game allows one prospect per star), aimed at the emptiest hemisphere; then the observatory compacts and the carrier takes it to the next star: commandable, not prospected from yet and not another prospector's, filling the sphere around home from the inside out. Stars in open ground (over 5 ly from every star prospected from or taken) come before covered ones, the innermost 10 ly shell first, and in a shell the biggest unprospected gap first, so coverage grows as a dense sphere instead of chasing the frontier. A tour that hasn't moved on or prospected for 12 hours, or has no star left in range, raises a warning. |
| **Rock chaser** | mining rigs (fracture), a carrier, and best a hauler, a survey drone or belt surveyor, a sensor array and vector charges | Mines asteroids in its home system only (each chaser is assigned its own system); rocks another fleet launched are left to that fleet. Target criteria on Fleet details: smallest mass class, resource priority, hours of mining left after the trip (2), when to leave (80 min before the ETA, at least 60), ship-at amount (50), drop spot, what to keep on rocks you launched. It picks the best rock (own system first, then the wanted resource, then the most hours; never another chaser's target), checks the trip with the game's preview, carries the rigs there, deploys them and mines one resource at a time (the asteroid mining rules; its own rigs are left out of that rule). The survey drone stays and scans. While the rigs mine, and after they leave while a pile is left there and more than an hour remains before the impact, the fleet's AMI transport controller adopts every fleet freighter in the system and shuttles the rock's pile to the drop (a rock it left behind first, so its pile is cleared before the new rock's) (else the permanent spot with the shortest trip, never the impact target); once the pile is gone or the impact is within the hour the shuttle is cleared, freighters at the rock fly to the drop, and the supply ferry (with a logistics fleet: logistics) takes the drop's pile to the nearest hub until the next rock. A rock is never a logistics pick-up or drop, and a controller still working at a rock due within the hour has its directive cleared so evacuation can move its freighters. Without a controller there, a fleet hauler takes the rock's pile to the drop as soon as it reaches the ship-at amount,. At the leave time, or once the rock is mined down, the rigs stop, everyone boards at once and the carrier flies straight to the next target (deploying and mining there) or the safe spot, with the last load shipped beside it; the defense evacuation at the hour stays the backstop. A sensor array in the fleet sweeps the Kuiper belt again as soon as the last sweep's results are in (search every 0 h, the default; set hours on the card for a pause between sweeps) and marks objects of at least the mark-from size for launch: launch one at a planet or moon from the card, or turn on auto launch at the launch-at body (left empty: the lowest-numbered planet of the home system with no life on it; a body the game refuses is skipped next time). A fleet vector charge flies to the Kuiper belt (or rides the carrier while the fleet has no target) and detonates the object from there. With no target, members left in other systems come home: the fleet's carriers fetch them from wherever they are within the sector range (1728 ly), and self-flying members fly back on their own. With *follow the stockpile* (on by default) the fleet mines and launches for the nearest printing hub's stockpile: rigs take the resource it holds least of first, then everything else down to the keep amount (only while no other rock in reach holds one of the hub's three lowest), and auto launch picks the marked object whose composition holds one of the hub's three lowest resources (game docs: ice volatiles, carbon, silicates; rock silicates, structural, rares; carbonaceous carbon, volatiles, silicates, rares; metallic structural, conductive, rares; mixed rocks hold three random ones and rank after the matches), the bigger first between equals since larger rocks hold more. The next rock is launched only once the last one is cleared (the rigs are done with it and its pile is all shipped) or its evacuation hour has come; a mined-out rock (the game reads it `depleted`) still counts until it strikes, so its pile is shipped first (1.617.0). Only as many rigs get off at a rock as it has free slots (small 1, medium 2, large 5, less the fleet's rigs already mining there); the rest stay aboard the carrier, and self-flying spares mine the home belt meanwhile with *mine the belt between rocks*. Auto launch also waits while none of the fleet's rigs can mine (non-operational at 20 % capacity or below): each launch spends a vector charge (about 2,560 volatiles with its impulse charges), so it holds until a rig is repaired; a launch from the card still goes. Anything the fleet is short of, such as the vector charge a launch used up, comes from the nearest spare by logistics to where the carrier waits at home and joins on arrival. What no spare covers is printed on the autofactories nearest home, tagged with the fleet, and brought the same way (2.5.0; vector charges stay spares-only). With *mine the belt between rocks* (on) the idle rigs mine the home system's richest belt while there is no rock to work, what the stockpile is lowest on first, and leave for the next rock as soon as one comes in; the belt's pile goes the way of any other (supply ferry, logistics). Between rocks the fleet waits at its home system's Kuiper belt (haulers and AMI controllers at the drop), so the sensor array sweeps it and the vector charge is ready; for home-system rocks those two stay at the belt. With *slow launched rocks* (on) the fleet's propulsors push on a rock it launched for more mining time (decrease first, switching to increase if the ETA moves earlier, never diversion); trajectory deflectors only change the approach angle, so the chaser leaves them alone. An idle member left at a rock the fleet isn't working flies to the drop spot at once, loading the rock's pile first. The card shows where the process stands: search, marked, launch, inbound rock and ETA, mine, ship, resupply. |
| **Terraformer** | a terraform monitor, the terraform devices (a new fleet starts with a kit: regulator, mirrors, shades, lance, cryo disperser, atmo processors, gas separators, filtration arrays, aquifer taps, bio seeders), a cargo vessel and an active replicant aboard | Assigned one planet or moon and a species on its card. Leaves only with its whole loadout (or Depart now) and a replicant aboard, flies there with everyone and deploys its terraform devices. Switches the monitor on; you steer on the Terraforming console (steering is off by default). With *let the fleet steer* ticked it steers them from the monitor's reports: each value outside its band (the species' range, a margin inside each edge) gets the devices that move it, at a strength that grows with the gap, until its 6-tick projection reaches the middle; thermal lance and cryo disperser only for gaps over 25 K; harmonic dampeners (v4.2.0) bring a too-high tectonic down; bio seeders once their preconditions hold; never further into an active disaster. The atmospheric regulator locks temperature, pressure and hydrosphere once they are in range while oxygen, toxicity and biosphere are finished. It stays and shows as terraforming while assigned, holding the world, until it gets another planet or is recalled (Recall now / Recall after task is its Return home: devices switch off, modular ones compact, everyone boards and the carriers fly home, 1.510.0). A disaster or anomaly notifies once (an error while you steer, a warning while the fleet does). Stragglers in the planet's system are fetched; members it gets after leaving (spares for a type added to the loadout, members left in other systems) are tagged for delivery to the planet and come by logistics, joining on arrival. What no spare within the supply range covers is printed on the autofactories nearest the planet, tagged for the fleet, and brought the same way (1.457.0; off with *Print what spares can't cover*). Service bots come off at the planet and patrol there (the game repairs the most damaged device); a device that was on goes back on after its repair, and one the game calls non-operational isn't ordered again until it is repaired (an error if no service bot is there). Given a new planet while away, it takes everyone from the old one straight there (what it lacks follows by logistics); nothing else sends its carrier off while it is out of its home system. An inbound asteroid at the planet keeps it away until that is over; once the monitor has left the planet's system (evacuated before an impact) the fleet flies back with everyone, every carrier holding members leaving together, while devices parked at the planet's L-points wait to be picked up there (1.472.0). |
| **Trade post** | an AMI trade controller and an active FTL relay in its system (a new trade post asks for both, stationed at its home: a printing hub's system or one of its own) | Sells devices. Set its **shop spot** (an exact location in the home system, an L4/L5 point of its own is best): the controller is pinned there and Loadouts carries it, stock is delivered there, and listing starts once it is there; blank uses wherever the controller is. The card links to its trades on the Shop page (marked there as run by the trade post) and **List now** creates, restocks and reprices them at once. Its card on Fleet details lists every device you have a blueprint for except system hubs: materials and print time (each counting every component, all the way down), the formula price, an override, and how many to keep on hand. The formula is shared by every trade post: per resource, materials x factor (2) + materials x % per print hour (10) x hours, rounded up; the buyer pays in the resources the device costs. An override (e.g. `200 structural, 50 conductive`) replaces it for one device. Every 5 minutes the trade post reads its listing (the game needs a replicant in the system for that), opens the shop if it is not, and supplies what is missing like a contract (spares first, else prints on an autofactory in range, tagged `contract:tp:<fleet>`; Loadouts delivers them to the shop). The game escrows a listing's whole stock at the shop, so a device type is listed once its stock is all there, and re-listed at full stock (delete, then create) once sales are made up again, or when its price changes. A type is never listed while another working or fleet device of it sits at the shop (the game could escrow that one; an idle spare goes into the escrow with the stock), nor anything with a replicant or a matrix aboard, nor a vessel with other devices aboard (they are deployed at the shop first; a listing that escrowed one is taken down), and the post's own controller and relay types are never listed or supplied. A listing holding more than the number to keep on hand (its **overage**) stays for sale, but counts as a spare for fleets: a fleet short of that type claims it before anything is printed, the trade post takes the listing down, hands the claimed devices to the fleet (Loadouts delivers them) and lists the rest again once they have left. The game caps a trade controller at 10 listings (5 before the first season 4 patch, 2026-11-17), so every controller in the fleet is a shop of its own: a listed type stays on its shop, the others fill free slots priciest first, and the trade post raises its wanted AMI trade controllers to one per 10 stocked types (Loadouts brings or prints them to the shop spot); types without a slot wait, and the card shows each shop and how full it is. **Consolidate shops** on the card packs the listings into the fewest shops (one per 10 stocked types): the lowest-numbered shops stay, each listing on another shop is taken down and listed again on one of them at once (12 per pass, every 5 minutes, until done; **Stop consolidating** leaves them where they are), the fleet then wants only the shops it needs, and each emptied controller closes its shop and leaves the fleet as a spare. Each controller opens as the fleet name plus a number of its own (`Post 1`, `Post 2` …; a new one takes the lowest free number, and a shop open under another name is renamed while it lists nothing). On the Shop page all of a trade post's shops share one card and one Shop details form: the first shop carries the description and the BobNet announcement, the others a generic description. BobNet names only the posting replicant's star, so the shop spot goes into the texts (`{spot}`, else added where it fits), and shops open only once they are at the spot. Setting a type to 0 takes its listing down and returns its stock to spare. The resources buyers pay pile up at the shop; a trade post's home is no home stockpile, so logistics returns bring them to the nearest printing hub. |
| **Logistics** | logistics fleets | No missions: see [Logistics](#logistics). |
| **Bootstrap** | a replicant's vessel | See [Bootstrap fleets](#bootstrap-fleets). |

### Strays
Every tick the app lists members of stationed fleets that aren't in their home system (spares, placed relays and
beacons, replicants and matrices left out), with where they are and why.
- One riding another fleet's idle carrier is let off there so the loadout pass can bring it home (logistics carriers
  bring them home themselves).
- One away an hour with nothing bringing it is reported once.
- The card shows one row per fleet and system (1.585.0). When the loadout pass can't bring them home, *Why* gives its
  own reason (for example a home outside the relay network that needs a vessel with a replicant), and *Make STAR home*
  makes the system they're in the fleet's home (with a Confirm).
- Before any carrier leaves on a trip, members of another fleet riding it that the trip would take away from their fleet
  (not going to their fleet's home, not named in the job, not the job's or the carrier's fleet, not a replicant or a
  matrix) are let off where it is first; the loadout pass then brings them home.

### Bootstrap fleets
From a bare heaven vessel (three mining drones and a replicant aboard) to an autofactory hub with three mining outposts.

1. **Home**: the drones mine the best belt, the vessel mines onboard what they get little of (usually rares and
   volatiles), and the replicant prints survey drones and miners until the hold-sized kit is built. A home another
   player has warded, like Sol, is skipped.
2. **Survey** every system within the radius (10 ly), then **your OK on the hub**.
3. **The move** there, compounding to an autofactory printed on site, and the hub becomes a stationed fleet that takes
   materials in.
4. **Outposts** (**your OK on each**) must keep the relay chain (each within 7.5 ly of the hub or an outpost; else a
   relay waypoint, also your OK), and send their materials to the hub by cargo freighter. The hub's autofactory prints
   their kits and the heaven vessel ferries them in its hold (10 seats); the hub keeps only a surge plate (1 seat) for
   short single trips, no surge carrier.

- **A dry hub**: when the hub's autofactory waits 3 hours for a resource no open site at the hub belt holds (and the belt
  yields it low or worse), the card offers a **supply system** within 7.5 ly whose belt has it (your OK). Part of the
  hub's miners (*supply miners*, default 4) and survey drones (one per two miners) move there. The vessel prints a relay
  for each system, a surge plate and a transport hauler at the hub, ferries the drones and the relay over, and goes home
  once both relays are on. The hauler rides the plate and brings what the hub waits for whenever the supply belt has all
  of it it can give, or a full hold.
- The hub and every outpost get an AMI mining controller (`maintain_ratios`: the mix the bootstrap's missing devices
  cost) and an AMI survey controller (`belt_search`). While the salvage rule has one on salvage or resting at a dry belt,
  the bootstrap leaves it alone.
- **Start** with *New bootstrap* (a replicant's vessel and what's aboard), or pick the *bootstrap* role on an existing
  fleet that has a replicant's vessel and Save. Set its Home on the card to start somewhere else (a system with a belt);
  choosing the hub moves the home there.
- *Back to a normal fleet* (with the role you pick) makes it a stationed fleet again, homed where most of its devices
  are; a running mission stops, and a deployed matrix of its replicant boards the vessel first.
- The Fleets overview shows a bootstrap's stage.
- Hub and outpost candidates skip systems with an incoming object, and past asteroids or hazard tags lower their rank;
  the autofactory waits while a rock heads for the hub.
- Its devices are never rescued home when out of range (it leaves drones mining behind on purpose), its home piles are
  never returned, and the home kit leaves hold room for what else rides aboard (a matrix, a slingshot).
- A ward goes up where it costs under 6 hours of the system's output, or at once when another player's drones mine there.
- Everything it prints is tagged `boot:<id>`: the loadout pass never lends it others' spares, factories or carriers, nor
  lends its own.

### Hand tags

| Tag | Effect |
|---|---|
| `to:<system>` | sends a device there (its carrier is found for it) |
| `at:<location>` | pins it to a spot |
| `to:<location>` | e.g. `to:sol-3`, is rewritten as `to:sol` + `at:sol-3` |

---

## Logistics

<img src="screens/logistics.jpg" width="320" align="right" alt="Logistics">

Logistics fleets (Fleets › Logistics) have no missions: their devices deliver materials and devices on demand.

### Task categories
- Each request has a category: station jobs, queued prints, trades & contracts, rescues, shop listings, repair patrols, hub upkeep,
  stockpile returns.
- **Two-day hub reserve** (1.617.0): each printing hub's busiest printing spot is kept at two days of what the hub used over
  the last two days (every drop counts: prints, charges, hand-offs; capped at 60,000 per resource; resources used under 200 a
  day keep none). A request (its own *hub reserves* category since 2.10.1) is made once the hub holds less than 1.5 days of a resource, tier 1 below
  half a day; reserves never come before an existing need (Joe): they have no carriers of their own and take only those
  every other category but stockpile returns left free (2.10.1: a reserve asks for tens of thousands, so in the hub upkeep
  category it kept ~40 carriers and starved hub upkeep 10-14 h);
  a hub's own upkeep is always tier 1. A reserve holds back no stock and asks only for what the existing needs
  (prints, contracts, trades, hub upkeep) leave over account-wide, so it never takes what a waiting print lacks; its
  pile is a source for those needs but never for another hub's reserve (2.10.2, `hubreserve.py`). Every free carrier is given one category that has work and keeps it until that category runs dry, so a small
  category isn't starved by a big one (a category with work and no carrier takes one from the biggest).
- **One carrier assignment** (1.410.0): devices bound for another place (tagged `to:`/`at:`, fleet members going home,
  relays and beacons going out) are requests in the same list as the materials: *device moves*, one per pick-up,
  destination and owner, a task category of their own with the priority of queued prints. Every couple of minutes one
  pass gives each free carrier its work, materials and devices together; you can bump or skip a device move like any
  request. Carriers outside the logistics fleets (spare ones, a fleet's own) only ever carry devices. The rest of the
  loadout plan (tags, prints, own flights, pins, arrivals, ferries) still runs every 15 minutes.
- Urgent requests (priority 0) go first with every carrier: evacuations, then device moves of components a factory is
  waiting for and of devices paying a Sol trade (their jobs are marked *(priority)*), then trades at Sol (its shops
  cycle and sell out), then prints a factory is stalled on. A carrier takes the part of a batch it can board (stowable devices, and fly-capable ones on attach points); a device that neither stows nor flies is listed as one no carrier can take. Carriers left over after each category's turn help any
  category; stockpile returns (reallocations) only get leftovers, last. The Devices card shows each carrier's category.
- **Station jobs** (1.540.0) are a category of their own: the resources and devices of the job the runner works. Two
  logistics carriers belong to it, a heaven vessel hosting a replicant and a cargo freighter (1.549.2; a cargo
  vessel before), picked once (a replicant who has worked for a station first) and changeable under Economy › Jobs › Runner.
  They take station work first, before the urgent requests, and other categories when there is none; what they can't
  take goes to any free carrier, since a job has a deadline.

### Where they wait
- Idle logistics devices inside the relay network gather at the nearest printing hub (a fleet that takes materials in):
  they fly there, or a free logistics carrier tows them. A stationed logistics fleet stays at its own home.
- Afterwards everyone waits inside the network.
- **Carriers per hub**: carriers still take any job, nearest first, and stay where it ended. With several logistics
  fleets (Logistics, Delta Logistics) each balances its own carriers over the hubs nearest its home. Each hub within the
  sector range of a logistics fleet's home gets a share of every carrier class (big attach
  carriers, replicant vessels, surge plates, cargo vessels, cargo freighters), weighted by what needed a carrier near it
  over the last 3 days (logistics requests, loadout pick-ups), at least one each. A carrier idle for 30 minutes at a hub
  more than the leeway over its share flies to the hub furthest under it (more than the leeway under, or with none), one
  per class per pass, and never back the way another of its class is still flying. The leeway (default 25 % of the share,
  at least one carrier; 0 = strict) is set on the card. A carrier on a job counts where the job takes it, even out of comms
  range in flight. The Logistics page shows have / share per hub.
- The page's **In transit** card lists every hold with materials in it (what, where, heading for, which run), with
  totals.

### Requests, in priority order
0. **Urgent**: stockpiles at an asteroid due to hit or be diverted; trades at Sol (*Sol trade*); prints a factory
   is waiting on (*stalled print*). A bump on the page still sets another priority.
1. **Queued prints**: their cost minus what's stocked.
2. **Local delivery** and 3. **long-range transfer**:
   - contracts you approved, whose location you pre-approved, or (with auto-approve by beacon on) at a location where your beacon is deployed (Contracts);
   - trades you approved (Shop: *Logistics buys* n, 0 = not approved: one delivery pays n prices and the trade runs n times, at most
     the stock; plain shop listings are never fulfilled);
   - a home system's piles consolidated at its drop point (the spot with the most autofactories, spare printers not counted, else its biggest pile; systems the
     Consolidate rule covers with an AMI transport controller are left to it). All of a system's piles go on one trip (1.611.0).
4. **Stockpile returns**: stray stockpiles brought back to a gather point (a fleet that takes materials in), or, where
   such a fleet moved away, to its new home. With a logistics fleet, a fleet that sends its materials to another fleet
   (mining fleets, rock chasers) runs no AMI ferry (2.15.0): its home's piles are returned to that fleet's gather point
   instead, a running ferry is stopped once its freighters are empty (cargo aboard is delivered first), and a mining
   fleet's empty freighters join the logistics fleet (its loadout then wants none; a rock chaser keeps its freighters
   and its rock shuttle). Not from a system an AMI ferry still empties; a return load that finds
   less than planned takes what is left. A system's piles go on one trip: the first return from a system loads every
   other pile there bound for the same gather point, body by body (skipped piles stay), and ships that fly themselves
   top up at piles in systems within a relay hop. Scarce resources come first: what the gather hub's system already
   holds 20,000 of (and no print there lacks) only fills room left on those trips, or goes on carriers nothing else
   needs. With no gather point, the page says so. A delivery outside a hub's system
   also brings a stray pile near its drop-off (same system or one relay hop) back to the nearest printing hub on the
   way back, instead of flying home empty (*on the way back …* in the job row). A delivery from one hub's system to
   another's brings back, on ships that started from the first, what that hub's prints lack and the second can spare
   (2.10.2; it counts as on its way).
5. **Rescues**, 6. **shop listings** (*Get listing*), 7. **repair patrols**.

The ships of a convoy all leave for their stockpile at once and load as they arrive. A print delivery from another
system fills its hold with more of what it was sent for (*holds filled* in the job row), only from stock that no
request, home reserve or ship under way has claimed. A cargo device left attached to an idle logistics carrier (a
run that broke off) is let off at a printing hub, so it takes runs again and unloads what it still holds.

Bump or skip a request on the Logistics page. Every logistics job still going has *Cancel job* there, on its request row and under Recent trips.

### How a delivery is planned
- A print delivery to another system leaves with its hold at least a quarter full (or carrying all that's wanted); a
  smaller load waits for more to be spared, also when a print is stalled if the trip is longer than 15 ly.
- **Hub reserves**: home systems keep what their own prints need, but hubs share that reserve so each one's print queue
  is paid for about as many hours ahead (print time over its autofactories). The one with the fewest hours gets what
  its next print lacks from the one with the most, while the giver still has at least as many hours left.
- Inside one system a free AMI transport controller (drones / haulers) gets the delivery as a `delivery` directive;
  logistics covers what it can't.
- **Reach**: logistics reaches every logistics device however far (the supply range doesn't limit it), so one logistics
  fleet serves everywhere, but carriers only serve stars within the **sector range** (1728 ly): a far sector needs a
  logistics fleet of its own. Deliveries beyond it aren't considered at all (1.323.0): a request whose destination is
  more than 1728 ly from every logistics carrier and the logistics fleet's home, or a return whose pile is that far from
  where it would go, is left off the request list (a muted line names them), and no delivery loads at a pile that far
  from its destination. Stars missing from the catalog are left to the trip check, which measures them with the game's preview.
- **Piles**: the destination's own system first, then a system that can spare all of it, then (2.10.2) systems that
  spare at least a full load (500, or all that's asked) before slivers, nearest first. A system no free carrier can load
  at is passed over for the next one that pass (NIO's 131k conductive went to piles of 7 and 168 nearby, and gave up
  whenever no carrier reached the 7-unit one, while ISOLITHOR held 91k).
- **Ships** are matched to the load: one with room for at least half of it goes before a smaller one, however near
  (a hauler doesn't take 80 units of a 500-unit pile a freighter carries in one go); among those, nearest first (by
  relay hop), then the smallest that takes the rest in one go (else the biggest). When only small ones are free and a
  big enough one is busy (on a job, or on another task), the request waits for it, unless it is urgent (stalled prints,
  evacuations, Sol trades), which takes any carrier at once. As many ships as the load needs go at once, as one convoy. Freighters and cargo vessels fly themselves (a
  freighter is too large to attach); haulers and drones stay in their system unless they ride (attached) on a free
  logistics carrier (plate, platform, carrier, fleet carrier). A hauler or drone in another system than the
  stockpile is fetched by that carrier first: it flies over, the hauler attaches, and it is towed to the pile to load.
- A ship still holding what's needed (say, from a trip that failed) is used first, and delivers without picking up again.
- Device deliveries (and fleet moves done piecemeal) take logistics carriers first.
- **Batched deals**: contracts and trades at the same location share one delivery. What's there pays the first ones,
  one trip brings what all the others lack (as far as the carriers hold) and its replicant fulfills them all.
- A deal's own pile is kept for it: no other delivery loads there. Devices a deal asks for count as there when they
  sit out of command range in its system pinned (at:) to its location, since the game then names only the star.
- Every vessel in a logistics fleet is available to automation, replicant vessels included (moves of stationed mining
  fleets, deliveries, beacons). While an approved shop trade waits, device runs leave those with a replicant free for
  it. Another fleet's replicant vessel is only used as the escort a trip beyond the network needs.
- Relays go first: where relays or beacons wait for an escort beyond the network, the nearest free logistics vessel
  hosting a replicant (within the supply range) is left to the loadout pass (Logistics page: *Kept free to escort*).

### Beyond the network
- Deliveries draw on stockpiles beyond the network too while a replicant is free to go along.
- Outside an active relay network, one device hosting a replicant goes with the whole convoy, or nothing goes. A carrier
  with a replicant's matrix aboard (a fleet carrier holding a matrix container) counts.
- When a delivery completes a contract or trade, that replicant fulfills it, and the convoy loads the payout there and
  brings it to the nearest gather point (devices paid out are sent there as deliveries).
- A trip planned without an escort checks again before it leaves and stays put if its destination has gone out of
  comms range.

### Rescues
- A device out of command range is brought home: its fleet's home; a fleetless device (or one whose home is dark)
  goes to the nearest covered printing hub, else the nearest covered home (1.531.2).
- Excepted: placed relays and beacons, wards, hubs, fleets on a mission, and devices tagged `at:` the spot where they are
  (stocked there on purpose). Devices reserved for a contract (`contract:`) or tagged `to:` another system wait a day
  for their own trip (listed as reserved), then are rescued like the rest (1.522.0).
- A rescue still waiting after a day goes first (priority 0, any free carrier), ahead of routine deliveries (1.522.0).
- A device out of range for under 15 minutes waits for the next device list (one that just arrived still shows its
  in-flight comms), and none is rescued to the spot where it already is (1.611.0).
- One that can surge is reached by a replicant in its system or anywhere its dark relay network covers, and commanded
  home. One that can't is picked up from its last known location by a carrier with a free seat, a replicant along.
  The seats every device stranded in that system (for the same home) needs pick the carrier: the smallest that seats
  them all, else the one that seats the most and the rest get another; seats to spare pick up rescues within 15 ly. Out of range the game names only the star, so once the replicant is in the system the carrier goes to
  each device's own spot. A device pinned (`at:`) in the system it's stranded in counts as stocked there.
- A rescue whose trips add up to more than the **sector range** (a day at the game's 50 s/ly) is never sent (1.418.0);
  one to a star whose position isn't known goes to the trip check.
- **Pause rescues** (Logistics page): all of them, or one fleet's devices, for 6 h to a week or until resumed. Paused
  requests stay listed but nothing is sent; a rescue already under way goes on.

### Repair patrols
- Repair devices in a logistics fleet (only those) go where the wear is. A system wants one repair device per six
  devices below the Maintenance rule's worn level, counting any already there or on their way.
- The systems missing the most capacity go first (then the lowest device). Worn devices in flight, and cargo ships
  away from their fleet's home, count only where they stay (1.611.0).
- A free logistics carrier picks one up from a system that has enough without it (one mid-repair finishes first), drops
  it at the worst device and sets it to `patrol`; one that can surge flies itself.
- Only to systems the relay network covers or a fleet's home (not one lit only by a passing replicant), never one with
  an asteroid due. Trips over a day are never sent, like rescues.
- A logistics repair device in a system that needs it is set to patrol there, and none of them gathers at a hub: the
  logistics fleet's recruiting tours never fetch its repair devices home.

### Drop-offs
- An idle logistics carrier drops off what isn't its work at the nearest receiving point inside the network (a fleet
  that takes materials in, or one of your system hubs): leftover cargo is deposited, and riding devices are deployed or
  detached there.
- Never dropped: logistics devices, a replicant, a matrix, a matrix container or anything with a matrix inside, devices
  on their way somewhere (`to:` / `at:` tags), and members of another fleet (the carrier takes them to their fleet's
  home, one home per trip, the nearest, and lets them off).

<br clear="right">

---

## Economy

### Component prints
Some blueprints use up component devices (e.g. a biosphere cultivator: 2 hydroponic bays, a nutrient synthesizer, an
orbital farm), deployed at the factory. Every print the app queues (manual ones included):
1. counts the components already at the factory (deployed there or queued there, less what earlier prints in its queue
   use up);
2. pins spare ones from elsewhere to the factory;
3. puts the rest ahead of it on the same factory, with the item's tags (its location pins swapped for the factory's).
   One the game won't print (a locked blueprint) is logged and the item queued anyway, unless none is on hand
   anywhere (no spare, none pinned, none at the factory): then the item isn't queued at all, since it would wait at the
   head of the queue for good and nothing behind it would print. Loadouts and trade posts skip such types, and a
   factory already stuck on one drops that print (the component pass, every 5 minutes) with a warning naming what
   unlocks it.

Components are tagged `component` and pinned to the factory (`to:`/`at:`); the item's spare, stock and fleet tags
don't pass on, so no fleet counts them, the loadout pass never makes them spare, and no other factory takes them. The
in-system rules (patrol, wake-ups, adoption) leave them alone, and one found on an AMI directive is taken off it so it
reaches its factory (1.404.0).

A factory already waiting for components first claims the ones of that type already at its location (tags them
`component`), then gets free spares pinned to it, or the rest printed at another autofactory (every 5 minutes).
Loadouts carries components a factory is waiting for before any other delivery, so a lone device far out isn't left
behind bigger batches.
Spares beat prints: the components for every queued print pin free spares first and print only the rest, and when
more is pinned or queued for a spot than its queues need, prints not started yet come off the queue; pins stay as
they are (a print already started isn't counted; what it turns out stays a spare there).
A component no queued or printing print at its pinned spot needs any more (its print done or dropped) is released
after 30 minutes (1.547.0): `component`, its `prio:` rank, its factory pins and the `contract:` tag it inherited go,
and a fleetless one that isn't deployed at work becomes a spare (up to 40 a pass). Fleets never recruit a spare that
is still a component.

### Blueprints

<img src="screens/blueprints.jpg" width="320" align="right" alt="Blueprints">

- How each device travels between systems (flies itself, stowed, attached, or compacted then attached) and what it
  carries (hold and attach slots, cargo).
- Every other field the game sends that has a value (relay range, print queue slots, strength, current hubs, and any new
  one), the full description, costs (component devices included, with an all-in material total) and print times.
- What each printer can afford (a *hide vessels* checkbox leaves replicant vessels out, and *one per location* shows printers at the same spot as one entry; both remembered in the browser).
- A production planner that queues prints (spread over several autofactories) and can mine or deliver the shortfall.

<br clear="right">

### Missing blueprints
- A running list of device types you have no blueprint for: priority targets for trade and research.
- Filled from blueprints that need a type as a component (with how many blueprints it blocks), prints the game refused as
  locked, other players' devices in scans and beacon traffic, devices at locations read, what any known shop sells (directory, scans, BobNet posts),
  simulations, and types added by hand. Sightings are kept after their source forgets them; a type drops off when its
  blueprint unlocks.
- A route per type: *decommission* (you own one), *decommission a holder* (you own a device built with it), *buy* (a
  shop lists it), *trade* (another player has one) or *research*. *Hide* takes a type off the list.
- *Autobuy* (tick per type): while any type is ticked, the app reads Riker's shop (SOL) listing hourly and approves one
  unit of a listing that holds a ticked type, so logistics pays and fetches it. Skipped while you own one (decommission it)
  or once one was bought; the tick drops off when the blueprint unlocks. No other shop is used. Nothing else acts on its own.

### Contracts
- In-game events with criteria (any one option completes it), rewards and progress.
- Open contracts sit in three foldable sections, in this order: approved ones asking for devices, other approved ones,
  and the ones not approved. Each section remembers in this browser whether it's folded.
- Changes save in place: a contract's buttons and option picker redraw only its card, never the whole page.
- Options that ask for devices show how many of each type are tagged spare and the option's total cost in resources
  (what it asks for plus the devices' blueprint costs).
- A beacon mark per civilization: yours at its body, only in its system, or none.
- *Send replicant*, *deliver materials*, *fulfill*.
- Approved and pre-approved contracts get their devices on their own: spare devices in range are sent to the
  location and what no spare covers is printed on the nearest autofactory in range. **Stop delivering devices** holds
  one back; **Deliver devices** does the same for a contract you haven't approved.
- With several options, an approved contract you haven't picked an option for uses the one that draws least on what
  you're low on (marked *picked*, with the reason): what's already at the location first, then options you can pay
  at all, then the smallest share of your account-wide stock of any one resource (resources it asks for that aren't
  there yet, plus the blueprint cost of devices no spare covers), then the fewest prints. The pick stays once devices
  were sent or printed for it.
- **Restart prints** forgets prints no autofactory still holds (dropped from a queue, a factory gone) and prints what's
  short again.
- A Trades section (as on Shop).

### Reputation
Account and per-replicant reputation, known species. **Bulk profile import**: paste JSON `{code or current name: {name, description, plan, project, pronouns}}`, preview the changes and problems per replicant, then apply (one profile edit each, changed fields only). **New replicant** (1.586.0): copy a replicant into an empty matrix at the same spot in one form: the matrix is stowed into the cradle you pick, replicated, the cradle's carrier joins a fleet (losing its spare tag) and the new replicant gets its name, description, plan, project and NPC flag; the first command that fails stops the rest. **Clan tag**: a tag typed there (letters and digits) is previewed in front of every name as TAG-name and applied the same way; tagged names and a replicant named the tag are skipped (the game has no clan field and allows only letters, digits, hyphens and underscores in names).

### Shop
- *BobNet roll call* (top card): one replicant posts every shop of yours with stock in a single message, grouped by
  location, each trade controller's code ("SOLARES-4-L4: 5A77D6B8, 1C2D3E4F"). Post now (the text can be edited
  first) or every N hours. The active relay at the trade post posts it (`message` command on the relay: no location
  shown) unless you pick another relay or a replicant (BobNet shows a replicant's star). A shop's own Announcement
  goes out from a replicant's location, so leave it empty.
- *Stockpile at Riker's shop* (above Other traders, 1.598.0): resources kept at his shop's location (SOL-3-1) so that
  buying only takes a replicant sent there. Each resource's target is its floor (editable, 500 of each by default, rares
  0) or what N of each of today's listings cost (default 3), whichever is more. Logistics tops the pile up like hub
  upkeep (upkeep lane): it is reserved, never returned or consolidated, and approved trades there pay from it.
- *Sold* (below the roll call): how many of each device your trade AMIs sold, with the last sale and the resources
  received, counted from every saved seller-side `trade.completed` event (so sales from before 1.550.0 count too).
- A trade post keeps one listing per device type: a second listing of a type (left over from the 1.529.0 consolidation)
  is taken down and its devices restock the one kept.
- Your trade controllers, trades, other traders: every replicant's trader directory plus every shop a system scan lists,
  the newest sighting of each winning (shops can move).
- A shop stays listed until you remove it (*Remove*, once you checked it's gone): scans can miss shops, and a failed
  trade only stalls the run.
- An owner's BobNet post that the shop "is open for shoppers" (with "Find me in the Oort") moves it to the poster's
  system and spot, or lists it until its controller is seen.
- *Refresh traders* says how many replicants it asked and how many traders the game listed. The game's directory has the
  shops in each replicant's own system, and others only where the owner has an FTL relay and you have one there.
- *Get listing* reads a shop's trades (the game shows them only to a replicant in the shop's system): at once if one of
  yours is there, else logistics brings one at the lowest priority (tier 6). Bill's too, once his shop is seen again
  after a move; his trail is followed only when you start it on the Trail page.
- Bill is the exception: his BobNet post that he moved closes his shop until it's seen again.
- A trade run paid in devices gets spare ones (within the sector range) delivered and deployed at the shop. When no spare covers
  it, the approval (or the trade fleet's run) is the OK to print the rest on the nearest autofactory in range.
- Each trade has a quantity: *Buy* buys that many one after another (the game sells one unit per call) and stops at
  the first refusal; *Logistics buys* n (0 = not approved) has logistics deliver n prices and execute it n times. The number
  is the outstanding balance: it counts down as units are bought, so units a trip couldn't buy are delivered and bought later.

### Jobs
Station jobs (Season 4, game v4.0.0): the twelve colony stations post jobs for their crew, leaders and traders.
- **Boards** lists the open jobs of every station board read so far, with filters by
  station, faction and kind, and why you can't take one (you hold a job, a cooldown, too little reputation for tier 2).
  **Accept**, or **Accept and run** to hand it to the runner. The game shows a board only to a replicant at the
  station, so a board is read (every 15 minutes) only while one of yours is there; elsewhere the last board read stays,
  marked with its age. Stations, their factions and details read from anywhere; your jobs every 5 minutes
  (**Refresh now** reads them at once).
- **Your job**: the objective and how far along it is, the deadline, which replicant is there, **Complete**,
  **Abandon** (costs reputation), stats and the cooldown. A scan job offers **Scan and return**: the replicant you pick
  flies to the body, scans, flies back to the station and completes the job.
- **Stations**: each station's factions with their influence and your reputation; opening one reads its contributors.
- **Runner**: for a job handed to it, logistics brings the resources to the station's pile (gather) or the destination
  (deliver) like a contract, spare devices are sent or printed to the location (deploy), and a courier device is pinned to
  its destination. All of it is the *station jobs* logistics category with its own two carriers (see Task categories),
  and any free carrier helps, since a job must be done within its deadline. A delivery's resources are picked up
  where the station hands them over (its pile at the station), which is never returned as a stray stockpile; its prints (tag `stationjob`) go ahead of every print but those you queue by
  hand. Once the objective is met and a replicant of yours is where the job completes, it completes it
  (otherwise it sends the station jobs heaven vessel, or tells you to send one). It warns an hour before a deadline.
  **Auto accept** (off by default) takes the best open job at the stations, factions and kinds you tick whenever you
  hold none and no cooldown runs, and only one whose station and destination are in systems you can command.
  With Auto accept on, the station jobs heaven vessel tours the stations (1.555.0): a board is shown only to a replicant
  at the station, so it stays where it is while that board has a job it would take (or you hold one) and flies on to
  the next chosen station you can command once none is left (the longest unvisited first, then the nearest). It's the
  runner's alone then: no other logistics takes it.

### Lockers
Equipment lockers are NPC devices that hand out a set loadout once per account (e.g. SOL-OORT, TWAFFY-OORT).
- Once its price is all there, a locker's row offers **Retrieve** (it scans from your replicant at the locker and
  retrieves). Or scan where a replicant is and retrieve from the result.
- **Deliver** sends a locker's price there: spare devices pinned to its location (which drops their spare tag), the
  rest printed, spread over the autofactories at one stockpile. Carriers drop them right at the locker, and fetch any
  left elsewhere in its system.
- Device scans on arrival record every locker they see (code and location), new ones included, and Retrieve uses that
  code. Each system's page lists its lockers.

### Simulations

<img src="screens/simulations.jpg" width="320" align="right" alt="Simulations">

**Available simulations** lists every replicant interface known (the datacenter's, your own, and any a device scan saw)
with the scenarios each offers (GET `/devices/{code}/simulate`, read every 6 h or with *Scan interfaces now*):
objective, time limit, entry cost and details.

- **Approve** one, like a contract, and its entry cost (a free scenario has none) and a replicant go to that interface.
  Approving or queuing asks the interface at once whether it still offers the scenario and at what cost (refused
  otherwise, naming what it offers) and starts preparing right away, not on the next tick.
- **Queue a run** at the datacenter's replicant interface (MIRFAKA-OBJ-1): spare compute cores are pinned there (else
  printed at an autofactory, logistics bringing the materials, the loadout pass the cores), then a free replicant is
  sent. When cores, replicant and interface are all there, the bell nags (every 2 h) until you press *Start*.
- Interfaces are found by a device scan in every system where a replicant of yours is (*Scan interfaces now*, and
  every 6 h), so a second datacenter (such as Delta's) shows up once a replicant is in its system.
- Also on the page: the **research** topics of every interface found, per datacenter (each unlocks blueprints, once per
  account; a replicant must be there), **data uploads** (a device with the data feature, such as a guidance chip, deployed at the interface is
  broken down for analysis; it consumes the device, so only by hand, and uploaded devices leave the list for a count by
  type), the all-player **leaderboards** (per scenario: top 10), and the game's view of a run in progress.

**Playing a run**
- The bootstrap's compounding logic plays the run on the simulation's own devices (no other automation touches them),
  recording when each build-order step was reached.
- Everything from the virtual galaxy (the VIRT… systems) is kept apart: its devices, stockpiles, stars, surveys and
  events never reach your real numbers, map or alerts; the page shows them in a Virtual galaxy card.
- A run's clock runs faster than real time, so when one of its jobs finishes the next step starts at once rather than
  on the next engine tick.
- When it ends, everything from inside it (devices, events, scans, jobs) is purged. The report stays (score, resources
  mined, devices printed, the step times).
- **Runs in the game** lists every run the game has going: *End early* on any of yours, and devices / galaxy links that
  open the normal Devices page and Galaxy map on that run's own data (`?sim=<run>`: its devices, stock and the virtual
  stars around its replicant, read live through it and cached for a minute).

**Build orders**: the next run follows the build order you choose. A Build orders card holds named orders, one step per
line; the run card crosses steps off as they're done and the timeline records when. Every system mined counts toward a
yield quota. The built-in *Mining Rush: spread out* order uses them.

| Step | Meaning |
|---|---|
| `scan system`, `deploy all` | as named |
| `mine: structural 4, conductive 2, carbon 1, silicates 1` | a number weights a resource; saving refuses an order whose print needs a resource no earlier step mines |
| `print 2 mining_drone` | print devices |
| `wait: 500 structural` | wait for a stock level |
| `mine until objective` | mine until the scenario's objective is met |
| `survey` | belt surveyors and survey drones at the belt search it |
| `controller: gather_evenly` | a mining controller at the belt adopts the drones there, takes the directive and is launched, so they keep mining after the vessel leaves |
| `next system` | the vessel flies to the nearest unvisited system with whatever it printed aboard |
| `each system:` … `repeat` | loop back to it; a system with no belt is skipped |

**Terraforming training** (a simulation played by hand; the engine plays no build order in it)
- Its run card links to *Terraforming controls*: the Terraforming page on the run's own world
  (`/terraforming?sim=<run>`, that run's reports and graphs only; cleared when it ends).
- The monitor's values against a target species' ranges (GET `/species` `environment`; Humans by default, the choice is
  remembered), ✓ / ✗, and where each is heading at its current Δ (in range in N ticks, leaves the range, moving away; a
  tick is 30 s).
- Each device's strength / direction and on/off, and *all on* / *all off* per kind of device.
- The monitor and the regulator share one *Control* card, first. The other kinds keep a fixed order by what they
  primarily do (temperature, pressure, oxygen, toxicity, hydrosphere, biosphere); those that bring an out-of-range value
  back are marked *fixes …*.
- A card is not redrawn while one of its controls is held, and a commanded switch or setting shows dashed until the game
  reports it (up to 2 min).
- Each world says whether it's *all habitable* or which values are out of range, and since when the atmospheric
  regulator has been regulating (it holds temperature, pressure and hydrosphere still and can be switched off again);
  switching it on asks first.

<br clear="right">

---

## Activity and tools

| Page | What it has |
|---|---|
| **Automations** | every rule, jobs step by step with Cancel, and the log |
| **Events** | full local history with filters |
| **Messages** | game messages (a search box (1.624.0) searches every saved game message by title, text and type, including older ones the app reads back once from the game (the last two days first, 1.625.0; salvage notices are kept 30 days, 1.627.0); unread first and highlighted, read ones dimmed; *unread only* box; checkboxes mark salvage site discoveries, civilizations' requests for help, or (1.586.0) everything else that doesn't name one of your replicants read as they arrive) and BobNet channels (each post shows the system its poster is in; new lines are listed under *Highlights* on top, each with an *in context* link to the same line in the full feed below, which keeps every message in time order with new lines in blue and lines that repeat an earlier one with other stars, locations, codes or numbers grayed (another planet or space station makes a line new), and *hide repeats* drops them; the feed searches every saved message and pages back with *Older*; *recent* history includes NPCs and pages back through the relay with *Older*) |
| **Chatter** | Write a message (pick the replicant and the channel, or type a channel). NPC chatter: your NPC replicants post canned BobNet lines about events they took part in (survey done, belt or site mined out, arrival, salvage, contract), answer each other in conversations and answer other NPCs (Bill, Riker, Dash …); placeholders {from} (the system a post names, such as the one Bill left), {star}, {region}, {poster}, {arrival} (who a post says just arrived), {pilot} (who an announcer's post is about), {score}; a message posted before comes up less often the more it has been posted, and never twice in a row; imported names also match a clan prefixed name. Bulk import with a tick per message, library with Post now / Remove, settings (on/off, general and bots channels, one limiter per channel, how often one of the NPCs may start a post there (24 h by default for the general and bots channels, blank = never); a refused reply is tried by another NPC; chances, daily cap; Own voice only: NPCs that never say a message meant for any NPC), queue and posted log. Only replicants marked NPC post |
| **Notifications** | alerts and accomplishments, with toasts and a badge; only errors (things no automation will fix, that need you) count on the badge, everything the engine sorts out itself is a warning; routine (info) notices mark themselves read after 6 hours, set on the page (0 = never), 1.586.0; an automated job's "finished" notice arrives already read (jobs you start yourself stay unread), 1.595.0, and so does an automated job stopped by the game's own fault (Internal server error), 1.596.0 |
| **Leaderboards** | every board the game keeps (XP, fleet, trades, distance, reputation, colonies …), top 10 each, your replicants in bold |
| **Blog** | read and search the game's blog, write a post as one of your replicants, edit or delete your own |
| **Diagnostics** (menu) | a live snapshot (read-only GETs plus the app's state) with a mining diagnosis, downloadable as JSON; checkboxes pick its sections (request sections share the budget); Performance panel; feedback to the game's developers |
| **Console** (menu) | call any API endpoint through the server-side client |
| **Help** (menu, and the ? on every page) | each page's explainer (what it is for, how to use it, its words) and a glossary of game and app terms, for a new player; text in `pagehelp.py` (a new page adds its entry there; a test checks every menu page has one). On a touchscreen a long press on a button shows its tooltip, a tap on a dotted word or ? mark its definition |

**Sector range**: any automated trip longer than a day at the game's surge pace (or of unknown length: the game's
preview measures stars the catalog lacks) is never sent (Joe 2026-11-14; it waited for a Confirm before). Its job stops
with a warning and the leg is remembered for a week (6 h when its length was unknown), so no planner starts that trip
again. Trips you start yourself go as they are. A trip between the Delta sector and the rest is measured through the
wormhole gate (DELTA-OBJ-2 to TWAFFY since 2026-11-17, and TWAFFY-OBJ-1 back to DELTA since 2026-12-03): the job runner
and the travel previews put the gate in `via` when the game's preview says it's faster, for automated trips too. Every
planner (logistics reach and carrier choice, hub balance, supply range, print sharing) counts a gate route as its length
plus 300 ly, so carriers in a request's own region come first. A fleet's card can **Merge** it into another fleet of
the same role: members move over, the loadouts add up, and the merged fleet is deleted.

**Performance** (Diagnostics): pages slowest on average, the slowest requests with their queries, game API calls,
engine lock waits and saved values decoded; engine stage timings and lock holds; **Saved values written** (MB per key
over the last hour, to trace disk writes); table sizes and the largest saved values (also in the snapshot). The
large values (`surveyed`, `others`, `stars`, `census_stars`, `locations`, jobs, the automation log, fleets, devices)
are stored one row per entry, so a change writes only what changed. Every page answer carries a Server-Timing header, and requests over 1 s are logged.

**Console presets**: every player endpoint of the live API (including equipment-locker retrieve), grouped and each with
a one-line description, with fill-in blanks (replicant, device, location … with suggestions) that build the path and
body, which stay editable before sending.

**Repeating commands**: *Repeat* under the console form sends its POST, PATCH or PUT request now and every N minutes
until stopped (e.g. a belt scan for debris or devices). Each row counts finds in the command's system (a discovered
device, which also notifies, or salvage) and can stop at the first one, which notifies; three failed sends in a row stop it.
The Devices page does the same for ticked devices (*Repeat on ticked*, one repeat per device), and a device page's
Command card has a *Repeat* button and lists its repeats. A repeat waits while its device doesn't offer the command.

### Desktop wallpaper (optional)
The Galaxy and System maps as a live Windows wallpaper with [Octos](https://github.com/underpig1/octos) and
[sk3ynet/replicant-space-octos](https://github.com/sk3ynet/replicant-space-octos). *Account › Desktop wallpaper* creates
a read-only link (`/wallpaper/<id>/#key=…`). Options:

| Option | Values |
|---|---|
| `view` | `galaxy`, `system` or `cycle` |
| `cover`, `fleets`, `supply`, `production` | `0` hides that layer |
| `hud` | `right`, `left` or `off` |
| `layers` | the galaxy layers that are on, by the Galaxy page's checkbox ids without `opt-` (e.g. `labels,regions,mark-hub`); every other layer is off |
| `follow` | a replicant name or code: the galaxy stays centered on it, gliding along while it travels; the system view shows the system it's in |

### Claude connector (optional diagnostics, edits opt-in)
*Account › Claude connector* lets a Claude chat read this server's live state over MCP instead of an uploaded snapshot:
devices (filter by code, type, status, star, tag or fleet), jobs, the automation log, notifications, fleets (one in full
with its members), the last logistics pass, saved game events, the last commands sent, performance and the game read
budget, any stored value (secrets and key stores excepted; a big one can be read by `keys`, filtered by `match` or just
counted), and survey coverage (`survey_status`: the unsurveyed systems around a home by auto-scout's own test, in 5-ly
bands, with the nearest one and how many observatories found in the last day and week, or the state of given stars).
Reading costs nothing of the game read budget: everything comes from the app's own store.

It is read-only until you press *Allow edits* on the card (off by default, and off again after *Turn off*). Then one more
tool, `fleet_settings`, changes a fleet the way the Fleets page does: home (a stationed fleet then moves there),
template, stationed, auto-relocate, auto-prospect, cone and stay-near distance, survey advance, auto-scout with its count
and radius, and the prospecting radius. It posts the page's own forms inside the server, so the same checks and side
effects apply, sends the fleet's current values for everything it doesn't change, and logs each change in the
automation log as "Claude connector". Two more edit tools do what buttons do: `fleet_recall` (Recall now, Recall after
task, Cancel recall) and `confirm_trip` (a trip held at the sector range goes out). No other commands or settings are
reachable. *Make read-only* takes it back. Claude loads the tool list when it connects, so reconnect the connector in
Claude after allowing edits.

claude.ai signs in to connectors with OAuth, so the app serves a small OAuth server for one client. Turn it on to get a
client secret, shown once and stored as a hash. In claude.ai: *Settings › Connectors › Add custom connector*, the
connector URL from the card (`https://<your host>/mcp/<id>`), then *Advanced settings*: client ID `replicant-diagnostics`
and the secret. The secret also works as a plain bearer token (Claude Code:
`claude mcp add --transport http replicant <url> --header "Authorization: Bearer <secret>"`). A new secret or *Turn off*
ends every sign-in. nginx passes `/mcp/` and the `/.well-known/oauth-*/mcp/` discovery paths without Google sign-in.

---

## How automation works

- **Rules** run in the app container, so they keep going with the browser closed. Each rule creates **jobs**: ordered
  game commands, some waiting for an event (e.g. `travel.arrived`) before the next.
- A failing step is logged and skipped; a failing *critical* step stops the job with an alert. Jobs are stored in
  SQLite and survive redeploys.
- All commands share the rate limiter (background budget) and appear in the Account audit log as user `automation`.
- **Dry run** makes rules log what they would do without sending anything. Watch-and-alert rules start on; every other
  rule starts off.
- **Engine watchdog**: if the engine lock is held for more than 10 minutes, the log and Diagnostics say
  **automations stalled**.
- Events that arrive more than 30 min late (a replay after downtime) go into the history only; they trigger no rules.

### Life rescans
A game release can reveal life on planets we already surveyed (v4.2.0, 2026-12-23: the Waiolani's communities across
Gamma). `liferescan.py` keeps one campaign (kv `life_rescan`): the region's planets (not moons; 1.628.0 took only
habitable-zone terrestrial and super earth ones, and a campaign under an older filter starts over with a new trial)
whose survey mark predates the release count as not surveyed, so the survey fleets' auto-scout picks their
systems, the deploy phase unloads there, and the work phase sends the fleet's deployed drones (released by any
controller) to each planet to `scan` it; the watch phase ends once that job does. A planet is done once a scan of it
lands after the release. A trial of up to 3 systems (6 planets) nearest the region's survey fleets runs first: a new
find of the species there opens the whole region, none stops the campaign (with a notice). **Systems › Life rescan**
(`/rescan`) shows the phase, the planets left and the finds, with Pause / Resume and Rescan the whole region now.
The game does let a drone scan a planet twice (live 2026-12-23, WII-3); a trial stuck 24 h is reported.

### Season changes
A season ends in a time skip (devices may move, events end, AMI directives pause).
- When `/overview` reports a new season number, automations pause: no engine passes, no new automated jobs, and
  running jobs wait (ones you start yourself still run). A banner says so; only **Resume automations** lifts it.
- **Pause for the season change** (Dashboard › Story) does the same by hand.
- **Scheduled game outages** (Dashboard › Story): paste the game's announcement (e.g. "Monday, 9th November 2026 Start
  Time: 20:00 UTC Expected duration: Up to 1 hour") or enter a UTC date, time and length. Automations pause 30 minutes
  before (a fresh copy of the galaxy is kept) and resume by themselves 15 minutes after the end (both settings). Times
  are shown in UTC and in your time zone. A text naming another zone than UTC is refused rather than guessed. A pause
  you set yourself is left alone, and a new season found during the window keeps automations paused until you resume.
- Asteroid evacuations run through any pause.
- Once a day (every 6 hours in the season's last week, by its likely end) a copy of device places and states, fleets, loadouts, ward / relay / beacon orders, contract
  deliveries, replicant places and which stars exist is kept; it's frozen while paused.
- **What changed** (`/season/report`, linked from the pause banner and the Story card) compares that copy with the galaxy
  now: devices that moved, vanished or changed status or AMI directive, new devices, replicants that moved, and stars
  added to or gone from the catalog.
- **Season reset.** A new season number also marks the galaxy as reset (Season 4 made every system unexplored and
  regenerated every belt). Once you resume, the app works through it by itself:
  - scans, censuses, salvage, life and contract finds from before the reset count as stale, and the galaxy map shows
    those systems unscanned;
  - once per reset it clears last season's contracts (approvals, choices, supply), body survey marks, wanted beacons
    and colony stations the overview named, system tags of stale scans, and what it learned about belts: viability,
    worked-out marks, "no site for this resource", "salvage gone" and "nothing to mine" marks;
  - systems with a replicant whose host can scan are rescanned (hub systems first, 3 a pass), and fleet homes with
    nobody there get a scout trip by a free logistics vessel within the sector range;
  - survey controllers the game paused are launched again, miners away from their belt come back, and the history
    clean-up drops events from before the reset.

### Long trips
E.g. ~500 ly from the home sector to the Sol zone.
- A wait for an arrival lasts until the game's own ETA (+30 min) and is extended while the device is still moving (up to
  48 h).
- A command the game refuses because something is still travelling is retried every 5 min (up to 3 h) while it's still
  heading where the job sent it.
- A canceled trip, an arrival somewhere else, or a carrier that turned back stops the job (a fleet mission stalls;
  *Retry* flies again), so nothing is deployed or unloaded anywhere but the destination.
- **Wedged trips** (1.579.0): a device still on its way more than an hour past the game's ETA gets no automated job
  until it lands (jobs you start by hand still go). New ones raise one Needs-you notice listing them by system, to report
  to the game's developers; a second notice says when they have all landed. The list is kept in `wedged`.
- **Broken devices** (1.585.0): a device the game refuses as "non-operational ... Requires repair" gets no automated
  job until its capacity rises (jobs you start by hand still go), with one notice; its system's repair patrol goes at
  priority 0 instead of 7. The list is kept in `broken`.
- **Ghost attachments** (1.588.0): a device that names its own location while hanging on a carrier that is itself
  stowed elsewhere, or one its carrier doesn't list, gets no automated job once that has lasted 10 minutes (one notice;
  kv `ghosts`). Diagnostics › Ghost attachments lists them with *Detach* and *Read again*.
- **Wasted commands** (1.587.0): before a job's first stow into a carrier the carrier is read once, and stows for
  devices already in its hold are done without sending. A command the game refuses the same way three times in a day is
  held from automated jobs for 6 h (doubling, at most a day; refusals that can clear on their own never count);
  Diagnostics › Refusals lists them with *Release*. Occupied replicant matrices are never handed to a fleet's owner.
  Since 1.589.0 a run of detaches reads the carrier once and skips devices it already let go of, a trip retried after
  "already in motion" whose device stands idle at the destination isn't sent again, refusals while travelling or
  scanning are retried every 5 minutes, and information beacons out of comms range wait for coverage.
  Since 1.590.0 attaches and detaches go on the cached device list as they happen (job answers and the game's
  device.attached / device.detached events), so the next pass never plans from riders a carrier already let go.
  Since 1.591.0 the answers to automated stows, deploys and directives, and the game's stowed, deployed, departed,
  mining, compacted, unfurled and adopted/released events, go on the list too; each full read records what it still
  changed in kv `device_sync_drift`.
- **Tag changes for lost devices** (1.586.0): a tag change the game answers "Device not found" (a device a contract used
  up) is skipped quietly and doesn't stop the job; contract leftovers the game no longer lists aren't released at all.
- **Attach on a stale location** (1.585.0): an attach or stow the game refuses "not at the same location" reads both
  devices from the game, then waits for one still on its way, sends the carrier to the other device once when it's
  elsewhere in the same system, or keeps a device found riding another carrier out of automated jobs for an hour.

### Via hubs
Arriving in a system with a hub is 25 % faster, whoever owns it, and the game never routes through one by itself.
- Before an automated device trip of 15 ly or more to another system, up to two hubs (yours, or any star the catalog
  flags *hub*) that could shorten it are previewed as a waypoint (`via`, dry runs).
- The fastest is taken when it saves at least 10 min and 5 %. The step then reads *(via hub X)* and the log gives both
  times; if the game refuses the waypoint the trip goes direct.
- A trip to a body in another system gets that system's star as the last waypoint (the game requires it), for a `via`
  you type yourself too.

### Surge hops
- A system has three surge spots (game docs): the Oort cloud, the Kuiper belt and the entry point (usually a planet's L5
  next to the belt). The system page lists them under Bodies.
- Inside a system, a surge-capable device standing at one of them hops first to whichever of those is nearest its destination (when that saves at least 30 AU and a quarter of
  the cruise), then cruises the rest.
- From a belt or a body it first goes to the nearest of those spots when that is much shorter than the game's own
  route (leaving a system, the game cruises to the entry point first).
- The spots go in the trip's `via`, ahead of any hub waypoints.
- **Off-ramp**: arriving in another system, the trip ends with that system's spot nearest the destination when the game
  would arrive much further off; the step reads *(surge hop via …)*. Where surges land at the entry point (a system
  we scanned, or one with a hub) the trip goes there first, then on in one trip via the spot (a hop as a trip of its own was still routed from the
  entry point by the game); a hand-sent trip there leaves the off-ramp out.
- If the game refuses them, the trip takes its own route (a server error or a device still in flight keeps them for
  the retry). A spot refused as a loop (from the entry point to the belt)
  becomes a hop of its own first, then the trip cruises the rest; trips sent by hand from the travel forms do the same.
- Trips sent through a replicant's travel order (a vessel hosting a replicant) are planned the same way.
