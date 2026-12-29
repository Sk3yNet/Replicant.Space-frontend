"""App version, change history and server-run tracking.

Every automation log entry and job is stamped with the version and the server run that wrote it, so anything from
an older version or an earlier run can be told apart. Each start appends a run record ({run, version, fingerprint,
started_at, last_seen, stopped_at}) and logs a "server started" note, including what changed since the previous
version and whether the previous run stopped cleanly (no stopped_at = it was killed / crashed / redeployed hard).

`fingerprint` is a short hash of the app's code, so a code change shows up even if VERSION wasn't bumped.
Bump VERSION and add a CHANGES entry with every release.
"""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

VERSION = "2.10.4"

# newest first: (version, date, summary). Entries before 1.4.0 were reconstructed when versioning was added,
# so their dates are approximate and they group several drops each.
CHANGES: list[tuple[str, str, str]] = [
    ("2.10.4", "2026-12-29", "Rock chaser rigs no longer get two trips at once (Joe: how is the rig attached without the app knowing?). The fleet's own leave job boarded idle rigs on the fleet carrier bound for the next rock, but jobs made earlier in a chaser pass did not claim their devices, so the same pass's off-rock check saw the rigs still idle at the old rock and sent each its own trip; the game refused it seconds later (\"Cannot travel while attached to a carrier\" or \"already in motion\": 3133C3A9, 15C9DF44, 92D1E487, 6E780DE4). Every chaser job now claims all its devices for the rest of the pass. The carrier itself had been getting a stray off-rock trip too."),
    ("2.10.3", "2026-12-29", "When a belt counts as dry (Joe: re-evaluate what makes a belt dry, mine the most materials). Twelve mining fleets left healthy belts as dry in two days, Delta Miner 2 from AELTHERAL to ALKALAROPS and back. A belt was 'consider moving' once a search took 2.5x a site's life, but rigs clear a site in 10-40 min while every search takes a flat 133 min (live on every belt, sites 65-90 and 201-217 alike), so every belt failed that test during each normal search wait, and each move cost hours of mining and left strays behind. That ratio now only describes staffing; the verdict goes by whether a belt's searches have slowed: 'watch' at 1.5x and 'consider moving' at 2x its first searches (and never faster than what searches take on other belts lately). The Belt viability alert threshold is now a % of the belt's first searches (200). Viability counts mining rigs as miners and asks for at most the 5 survey devices a belt holds."),
    ("2.10.2", "2026-12-28", "Conductive for the NIO emitter prints (Joe: where is all that conductive?). 91k of the account's 111k sat at ISOLITHOR-BELT-1 while the 38 EILAIWO emitters at NIO lacked 131k: no system could cover the whole need, so the nearest slivers came first (7 units at FENPARUM-BELT-1, 168 at CORHIRUM), and when no carrier could load the first one the request gave up for the pass. Now systems that spare a full load go before slivers, and a system no carrier reaches is passed over for the next. Print where the materials are also moves a print to a hub that is short of something else, when hauling that plus the longer flight costs less: ISOLITHOR pays the emitters' conductive and NIO sends the rares (about 3,600 instead of 6,300 ly flown per emitter). A delivery between two hubs' systems brings back what the first hub's prints lack on ships that started there. Two-day reserves hold back no stock and ask only for what existing needs leave over account-wide (Joe: they should not have priority over an existing need): 26 carriers had hauled ISOLITHOR's conductive to FALQUORYX's reserve; a reserve never takes another hub's reserve pile."),
    ("2.10.1", "2026-12-28", "Hub upkeep comes before the two-day hub reserves (Joe). FALQUORYX, ISOLITHOR and PLELLALL hubs waited 10 to 14 h for 130 to 310 carbon or structural from their own system while the reserves, which shared their task category, kept about 40 carriers busy hauling conductive. A hub's own upkeep is now always tier 1 and goes first, and the reserves never come before an existing need (Joe): no carrier is set aside for them, and they take only the carriers every print, deal, device move, rescue, repair and upkeep request left free."),
    ("2.10.0", "2026-12-28", "Claude connector (Joe): survey_status counts the unsurveyed systems around a home by auto-scout's own test (5-ly bands, nearest, recent finds) or reports given stars; kv_get picks entries by keys, filters by match or only counts, so big stored values no longer have to be read whole; with edits allowed, fleet_recall (now / after task / cancel) and confirm_trip (a trip held at the sector range). The card says to reconnect in Claude after allowing edits."),
    ("2.9.0", "2026-12-28", "The Claude connector can change fleet settings, if you allow it (Joe). Account › Claude connector has Allow edits (off by default): Claude can then set a fleet's home, template, stationed, relocate, scouting and prospecting settings through the Fleets page's own forms, and every change is logged. Also removed: the one-time mining plan changes for Joe's account (Miner_8's trial, the 4-rig template, 6 new belt fleets), which had already run here and would have changed other players' fleets on their first start."),
    ("2.8.3", "2026-12-27", "Mining fleets take 4 rigs instead of 8 (Joe, after the 3-rig trial kept about 75 % of the output); Miner_8 follows the template again, and the freed rigs open 6 new belt fleets on the best free belts, conductive first."),
    ("2.8.2", "2026-12-27", "A survey fleet rescanning planets for new life takes a drone to planets too far to cruise to on its own carrier (Joe; Surveyor 9 stalled 20 h at WEAOWEA, its drones' trips refused and the scans sent from WEAOWEA-10-L4). Other rescans are unchanged; the stale lift pins from the refused trips come off."),
    ("2.8.1", "2026-12-27", "Game v4.3.0: beacon audit ids are compared as text, so the traffic log no longer takes every beacon's last rows in again as new. Rigs at a rock no longer ask every pass for a resource the game said is gone there (\"No rares remaining at any active site\", Chaser_4): it rests 6 h at that rock. A rock chaser's auto launch now waits until at least half its rigs can mine (Chaser_2 launched with 3 of 5 at 12-17 %)."),
    ("2.8.0", "2026-12-27", "Contract prints move to where the materials are (Joe). 76 harmonic emitters for EILAIWO-OBJ-1 waited at NIO-3-L4 for conductive hauled 500 at a time while the ISOLITHOR factories, which hold the materials, sat idle: Print where the materials are skipped contract prints, and moved a queued order only whole (the app's queue held 54 as one). Now contract prints move too, the back of a queue first, and part of an order moves when the other hub can pay for only part (ISOLITHOR's rares cover about 24). The contract's order follows the print. Also fixed: an order older than 3 days stopped counting even with its prints still queued, so the 76 emitters would have been ordered again on 12-28."),
    ("2.7.0", "2026-12-27", "Fleet moves ride one pool carrier (Joe). When no carrier in the system can seat a whole batch of devices but a free one within 150 ly can (a logistics mobile fleet seats 36), that one comes for them all. Before, a one-seat plate on the spot took one device and the rest waited for whatever turned up: Miner_3's 8 rigs went MEKBEDA to DINGULAY on 3 carriers, arriving 1 to 4.5 h apart. The logistics pool already has 10 mobile fleets, so nothing new is printed."),
    ("2.6.2", "2026-12-26", "Paced print runs round up their loads. A carrier taking the scarce material to a print queue the account can't pay for in full fills its spare room with the queue's other materials at the piles it stops at anyway, up to what the whole queue needs. Holds are no longer filled past that (Joe 2026-12-26)."),
    ("2.6.1", "2026-12-26", "The mobile fleet 2.6.0 added to the Mining template (and to Miner_8's trial loadout) is taken back before any print starts. Joe: a fleet's own carrier would sit idle between moves, and that is why the logistics fleet exists. Miner_8's 3-rig trial carries on."),
    ("2.6.0", "2026-12-26", "Mining plan (Joe: apply all). Belts are limited by searches, not rigs: at ARAULOR 5 searches took about 2 h 15 min and found ~2,900, which 8 rigs mined in about 20 min, so rigs sat idle 85-90 % of the time. The Mining template now takes a mobile fleet (36 seats), so a fleet moves in one trip instead of piecemeal through logistics; a surge carrier's 9 seats are too few. Miner_8 runs a 24 h trial on its own loadout with 3 rigs before the template is cut. The game's \"abundant\" belt rating now scores between high and rich (it scored nothing; its place is unverified live). Includes 2.4.2."),
    ("2.5.0", "2026-12-26", "Logistics, chasers and fleet moves. A print queue the account can't pay for in full now asks first for the material it's short of, and asks for the rest only one print per factory ahead of it. Live 2026-12-26, 30 of 47 carriers hauled structural and silicates for the 79 NIO harmonic emitters while conductive held them up and every other request waited. Rock chasers print the members no spare covers, like terraformers. Vector charges stay spares-only. Chaser_4 had waited for 3 cargo freighters with no spare anywhere. Members waiting in a planned fleet move now show as waiting for a carrier, not \"nothing is bringing it home\" (Miner_3's rigs in MEKBEDA)."),
    ("2.4.2", "2026-12-26", "Logistics no longer sends carriers to a pile an AMI controller is already hauling away (Joe: build the fixes). Live 2026-12-25 to 26 about 14 supply runs for the EILAIWO harmonic emitters at NIO flew to NIONOOO-BELT-1, WOAMAOMOI-BELT-1 and WOWNOA-BELT-1 and stopped on \"Insufficient conductive at location ... have 0\": each belt's mining-fleet ferry (Miner_9's DCA72E67: NIONOOO-BELT-1 to NIO-3-L4) had taken it first. A pile an active AMI directive collects is no longer spare to logistics; what the ferry delivers is. A rock chaser drops a rock the game says has expired: Chaser_1 tried to launch RENGRELOR-KUIPER-604 every 90 s for half an hour (\"Kuiper object has expired\") because the refused rock stayed on its marked list."),
    ("2.4.1", "2026-12-25", "Evacuations no longer lose devices to a stuck lookup or another job. Live 2026-12-25 7:56 AM UTC three Chaser_4 cargo freighters (06CB29AA, CB8FF62A, BDCB8C4A) were destroyed with XANDUNYR-OBJ-115 although the game warned 55 minutes ahead. The evacuation pass had waited 10 minutes on one controller's latest transport digest: SQLite walked the event-name index over every digest ever stored. Since 2.0.0 that lookup reads the latest-event table directly, so it no longer waits (the extra index 1.638.0 had planned isn't needed). And the evacuation skipped the three freighters because Chaser_4 jobs held them, jobs that load the rock's pile before leaving and had not run a step when it struck. Now, from 45 minutes before an impact, the evacuation calls off any other job holding a device that is still at the doomed spot (replicant vessels excepted: the game evacuates those) and moves it, and a rock chaser member leaving a rock inside the impact hour flies without loading first. The Systems page reads mining sites by star and location range instead of a LIKE scan. The prospecting range on a prospector's fleet card saves at once (Joe: the change didn't stick). The save waited for the engine to finish its whole pass, often over 100 seconds, and the phone gave up first: live 2026-12-25 2:17 PM UTC the request waited 98 s and was dropped. It now writes only the range, without waiting, and a tour that ran out of stars looks again on its next pass. Every fleet card edit now sticks, even when the engine is busy. The station, stand-down, auto-scout, path, auto-deals and new-fleet forms save at once: a page edit and an engine pass that cross both keep their changes (fleetmerge.py). Edits that start jobs or passes (loadout lines, missions, recall, owner, print, trade post) still wait for the engine, but they finish even if the phone gives up, and after 8 seconds the page says the change is on its way."),
    ("2.4.0", "2026-12-25", "The share of the game's request limit kept free for your clicks (30 reads and 20 commands a minute) is kept only while you have the app open, or clicked in the last 2 minutes. With nobody there the automations may use all but 5 of each, so they wait on the limit far less."),
    ("2.3.5", "2026-12-25", "Fix: clearing old rows of the two-process change log counted as deleting kept history, so every few minutes the engine dropped what it had worked out from the kept events and read them all again (the AMI controller list read every AMI event since the start, holding a pass 15+ minutes). The clean-up no longer touches those counters."),
    ("2.3.4", "2026-12-25", "Worn fleet members aboard a vessel at home get deployed for repairs again until they are (Joe: Surveyor 9 sat at NIO from 2026-11-30, its 5 worn drones stowed in its vessel where NIO's maintenance drone could not reach them). Each member was tried once for good, a refused deploy too, so one refusal left the fleet waiting for ever. Now a member still aboard is tried again every 6 hours, and a refused deploy is a warning in the log."),
    ("2.3.3", "2026-12-25", "The Waiolani rescan trial can finish (Joe asked how it turned out): a survey fleet on a long scouting run never went back to a system it had already passed in that run, and Surveyor 10 had passed NIO and WII the day before the widened trial began, so 6 of its 7 planets sat unscanned for a day. A system with planets left to rescan is now visited once more in the same run."),
    ("2.3.2", "2026-12-25", "Fix: 2.3.1 failed to start the engine process on the server (its SQLite refuses a database-qualified table name inside a trigger), so the app was down from 18:50 UTC. The change-log triggers name their table plainly."),
    ("2.3.1", "2026-12-25", "The two-process server is on by default (RS_SPLIT=0 turns it off): pages run apart from the engine. Both processes now stop together within the account manager's 10 s, so a restart never leaves one behind holding its port."),
    ("2.3.0", "2026-12-25", "Engine redesign step 4: an account's server can run as two processes, the engine (with the event stream, the game polls and every command or change) and the pages (read-only, each in its own CPU core and event loop), so a long engine pass no longer holds up a page and drawing a page no longer slows a pass. The page process passes changes, live updates, diagnostics and the Claude connector to the engine process, and each process learns what the other changed through a change log the database keeps. Off until switched on with RS_SPLIT=1 on the account manager; both processes start, stop and restart together."),
    ("2.2.9", "2026-12-25", "More engine CPU trimmed: the list of inhabited worlds is worked out once per change of the surveys it comes from (several passes rebuilt it each time), contract checks count the devices they need through a by-type, by-system index instead of scanning every device twice per type, and the tracked asteroids are rebuilt only when what they come from changes or an impact time or overdue window ends, not every 15 seconds. Diagnostics: each stage also lists the saved values it spent the most time decoding."),
    ("2.2.8", "2026-12-25", "Warm passes measured: jobs take 0.2 s and incoming events no longer wait; a whole pass took 90 to 130 s, mostly the app's own work. Three of the biggest pieces are gone: the shared device list is refrozen only for the devices that changed (the live stream rewrites the list every few seconds, and refreezing all 3,650 was a tenth of the server's time), saving the device list no longer walks all of it first looking for shared parts, and the check for long-range relay stations a plain relay could replace works from the links already found instead of searching the whole relay network again for each station (17 s, the longest single freeze of the server)."),
    ("2.2.7", "2026-12-25", "The one-time fill of the mining and salvage totals carries on after a restart from where it stopped, instead of starting over (each deploy restarts the app)."),
    ("2.2.6", "2026-12-25", "The one-time fill of the mining and salvage totals (2.2.4) ran on the engine's own database reader, because it was started from inside an engine pass, so every engine read queued behind it (the rock chase spent 113 s waiting on the database). Background work started from the engine now runs on the shared readers. Diagnostics: each stage also names its slowest database statements and the time it waited for a shared reader another task was filling."),
    ("2.2.5", "2026-12-25", "Beacon placement and carrier seat counts use lookups built once per device list: planning a beacon for each civilization body rebuilt maps of all 3,650 devices and sorted them every time (the civ beacon pass took 2 minutes live), and every free-seat check on a carrier counted through every device."),
    ("2.2.4", "2026-12-25", "Each system's mining and salvage history (sites seen, depleted sites, salvage found) is kept as a saved running total that takes in each new event as it arrives, instead of being read back from the event log for every scanned system. After each restart the planner did that for thousands of systems on a cold database and held the engine for minutes (live 2026-12-25, 155 s). The total is built once in the background and saved, so later restarts read one small table. Saved location details are also found by key range: the old pattern match read the whole saved-values table once per system."),
    ("2.2.3", "2026-12-25", "Engine redesign, step 3 continued: the tracked asteroids and the stored system surveys are shared, read-only views like the device list. The asteroid list (2.4 MB saved, plus every kept detection and warning) was rebuilt at each of its nine callers, and every evacuation check, rock chase, planner run and boot report decoded all stored surveys again. Both are now rebuilt only when what they come from changes (the asteroid list also every 15 seconds, so overdue rocks still follow the clock)."),
    ("2.2.2", "2026-12-25", "The asteroid poller reads the game first and takes the engine lock only to apply what it read: live it held the lock 171 s while it read one location per tracked object, so no event, job or pass could run. Engine rules that ask whether a device carries a replicant's matrix look it up in an index built once per device list instead of scanning all 3,650 devices for each device asked about (the rock chase spent most of its own time there)."),
    ("2.2.1", "2026-12-25", "Diagnostics: each engine stage now reports how its time splits between database reads, game requests and waiting for the game's request budget, so a slow stage shows whether the game or the app held it (live, a rock chase took 266 s with only 14 s of its own work). The sampling profiler also stops counting the idle event loop as busy (it waits in C under uvloop)."),
    ("2.2.0", "2026-12-25", "Engine redesign, step 3 begins: the engine reads one shared, read-only device list instead of decoding a fresh copy of all 3,650 devices (about 30 ms each) every time a rule asks for it, which was well over a hundred times a pass. The shared list is decoded once per change and refuses edits, so no rule can change it by accident; the few passes that note a command's effect on their own list as they go (pinning spares, stock tags) work on a copy. If a pass is ever caught changing the shared list, it is logged once and that pass uses copies from then on, so automation carries on."),
    ("2.1.0", "2026-12-25", "Engine redesign, step 2 of 4: jobs get a fast lane. The engine lock is now taken stage by stage instead of for the whole pass, so incoming game events (an arrival, a finished stow), page actions and jobs get their turn between stages instead of waiting out a pass that averaged 110 s. A job loop also advances due jobs every 10 seconds (rate-limit retries, timed-out steps), so a job no longer waits for the next pass to take its next step: three freighters were lost to a rock on 2026-12-25 before their first step ran. Also: a system's mining and salvage history is read through the indexes that hold both the place and the kind, so the planner's look at every scanned system no longer reads each system's thousands of scans (after the 2.0.0 restart that held the first pass over 10 minutes). Next: one live world in memory."),
    ("2.0.0", "2026-12-25", "Engine redesign, step 1 of 4 (Joe: a 2.0 release): automations no longer dig through the event history. Live 2026-12-25 a pass averaged 110 s (worst 23 min), and the stall dumps showed the engine waiting up to 20 minutes on single history lookups in the 2.3 GB database, such as a controller's newest transport report, read through an index walk over 42,000 old rows. The game's request limit was not the cause: 26 of 120 reads a minute were in use. Every \"newest event of these kinds for this device\" read (directives, transport reports, prints, mining, departures, trades, devices gone for good) now takes one row of the latest-event table and one direct read. Time-bounded reads (depleted sites, mining yields, hub loading) start at the first event of their window, folds over a family of events read only the new rows, and the stored-survey checks key on a counter instead of counting every survey. Each database connection keeps a 32 MB cache. Next: jobs get a fast lane."),
    ("1.637.0", "2026-12-25", "Automations no longer stall behind slow page reads. Live 2026-12-25 2:21 AM UTC the engine sat 10 minutes in the asteroid sync, waiting for a database read: two Dashboard digest cards were each scanning the whole events table (the 2 GB file, 7 to 12 minutes apiece) and a diagnostics search another 22, so all three read connections were taken. The digest now reads only the events since its start through the arrival index, and the connector's event search uses the event and arrival indexes and its own connection. The engine also gets a read connection of its own that pages never use (four in all now), and the shared event memos refresh on it, so a slow page delays only pages. The Events page filter, the snapshot's asteroid events and a system's belt list read through indexes too."),
    ("1.636.0", "2026-12-24", "The first engine pass after a restart no longer takes about 25 minutes (Joe: make it faster). It was working out which AMI controller runs which device by reading every AMI event from the start, a week of digests plus every adoption ever, in one statement that ran over 6 minutes on its own. The app now saves that result and, after a restart, reads only the events since the last save. If saved AMI events are ever deleted, it starts over from the events as before."),
    ("1.635.0", "2026-12-24", "Saved values no longer go back to an old copy after a read and a write cross. Live 2026-12-24 4:14 AM UTC: the EILAIWO-OBJ-1 delivery queued 50 fusion barges in the app's print queue, and the read right after it already came back without them. A read on a read connection had seen the old row while the write was on its way and kept it in memory, so every later read got the old queue until the next writer saved it back, barges gone. Any saved value could lose a write this way since reads moved to their own connections (pages in 1.596, the engine in 1.617). A write now drops whatever was kept while it was on its way. Contract and megastructure deliveries also stop counting an order as printing once none of its prints shows in any print queue or printer for 30 minutes after a full device read: they log a warning and order those prints again (the barges had counted as printing for the 3-day order window)."),
    ("1.634.0", "2026-12-24", "The Waiolani life rescan covers every Gamma planet, not only habitable-zone rocky ones (Joe: widen it). The first trial rescanned 5 such planets near NIO (the game does allow a second scan) and found none, while 4 of the 5 Waiolani worlds found since the release were outside the habitable zone, one an ice giant. Moons stay out. The stopped campaign starts over with a new trial near the Gamma survey fleets."),
    ("1.633.0", "2026-12-24", "The full device read no longer freezes for an hour behind a slow database read. Live 2026-12-23 5:13 to 6:27 PM ET (and again 12-24 3:35 to 4:39 AM ET), the stall dumps show why: each page of the read looks up the print queue in the database, and with all three read connections busy the lookup went to the first one, which was ten minutes into a scan of the asteroid events; the read's own check of why devices left the list scanned two days of deal events for nine minutes more. A read now passes over a connection stuck in a long statement, and those two-day checks are kept in memory and topped up with new events only. A device read that comes back incomplete (the last list kept) is no longer marked fresh, so the keep-in-stock guard doesn't trust the old list. Each read in device_sync_drift now records the game's share (pages_s)."),
    ("1.632.0", "2026-12-24", "Keep-in-stock prints no longer pile up when the device list falls behind. Live 2026-12-23: the device read hung for an hour, and the stock pass ordered another vector charge for SOLARES every two minutes on another idle factory (17 in 48 minutes for a stock of 2, about 46k volatiles). A hub's stock of a type is now ordered again only after a full device read has finished since its last order (kv stock_hub_orders)."),
    ("1.631.0", "2026-12-24", "Help for a new player (Joe: another player may join). Every page has a ? at its top right (in the window bar on the command screen and the desk, in the tool bar on the galaxy map) that explains what the page is for, how to use it and the words it uses; Help in the header and menus opens /help with every explainer and a glossary of game and app terms. Buttons and settings that only had a terse label now explain themselves on hover (fleet cards, fleet settings, logistics, relay rollout, device and replicant pages, map tools). On a touchscreen, where hover does not exist, pressing and holding a button shows its tooltip without pressing it, and tapping text with a tooltip shows it."),
    ("1.629.1", "2026-12-24", "Code review fixes: the one-off that stationed Miner_9 and Miner_10 at NIO (done on 11-28) is gone, so another player's server never moves its own miner-9 or miner-10 there; the delayed star-catalog re-read after a prospect result is held so it can't be dropped mid-wait; the Tree's \"?\" group (devices with no known system) no longer links to a system page that doesn't exist."),
    ("1.629.0", "2026-12-23", "Idle printers and duplicate component prints (Joe: many prints queued at FALQUORYX while printers stood idle). Factories at one spot now share a neighbor's kept prints whenever that neighbor can't hold them itself (its next print and one waiting); before, they shared only once its game queue was full, so ~600 prints kept for one FALQUORYX autofactory left 7 of 10 idle between feeds. Components printed for a contract or megastructure delivery (they keep its tag) now count as there at their factory: 175 compute cores for the EILAIWO-OBJ-1 delivery were invisible, so another ~20 were ordered every few minutes. Queued component prints beyond what the prints there need are dropped when the spares are already there, not only when they're on their way."),
    ("1.628.0", "2026-12-23", "Life rescan for the Waiolani (Joe: game v4.2.0 revealed over a thousand of their communities across Gamma). Habitable-zone terrestrial and super earth planets in Gamma surveyed before the release count as not surveyed again: the survey fleets based in Gamma pick those systems, and their drones fly to each planet and scan it (an AMI survey would skip planets the game says are scanned). A trial of a few systems nearest the fleets comes first: a new Waiolani find opens the whole region, none stops it and says so. Systems › Life rescan shows the progress and the planets left, with Pause and Rescan the whole region now. Unverified live: whether the game lets a drone scan a planet twice."),
    ("1.627.0", "2026-12-23", "Saved game messages take about half the space (Joe: both). Each message was also stored as an unused raw copy; that copy is gone (old rows are cleared at the next daily clean-up). Salvage discovery notices, most of the volume, are removed from the search once they are 30 days old; every other message is kept."),
    ("1.626.0", "2026-12-23", "Bookmarks for systems and pages (Joe). The galaxy map's panel (the Galaxy info window on the desk, now called Bookmarks) opens on your bookmarks instead of the catalog summary and in-transit list; a picked star still shows its info there, and clicking empty space goes back to the bookmarks. Bookmark a system with ☆ bookmark in its info and a page with ☆ in its window bar (or the classic header); hover a bookmark to move, rename or remove it. Saved on the server (kv bookmarks)."),
    ("1.625.0", "2026-12-23", "Messages search finds today's older messages within minutes (Joe couldn't find one from this morning). The game lists messages oldest first only, and its latest 50 cover about an hour of salvage news, so the read-back started at the very first message and would have taken many hours to reach today. It now reads the last two days before the app's first saved message first, then carries on with the rest from the start, 2,000 messages a poll (was 500)."),
    ("1.624.1", "2026-12-23", "Deploys no longer miss a new version (Joe: 1.624.0 wasn't deployed). Portainer polled main 8 seconds before the new image finished building, redeployed the old image, and saw nothing new after that. The build now moves a deploy branch once the images are published, and Portainer follows that branch instead of main."),
    ("1.624.0", "2026-12-23", "Messages: a search box over the game messages (Joe asked). Every game message the app reads is now saved, and the whole older message list is read in once from the game, 500 a poll (every 5 minutes) until it reaches the first one. The search matches title, text and type; every word must match, newest first, up to 100 shown. Unverified live that the game's message list pages oldest first by cursor."),
    ("1.623.0", "2026-12-23", "Game v4.2.0 (Gamma Expedition) and fewer engine stalls (Joe: build both). Survey drone variants such as the new signal loom work wherever survey drones do (belt searches, survey fleets, belt counts, outposts): the app knows them by their features, not only the type name. The terraformer steers the new harmonic dampener on worlds whose tectonic is too high (tectonic −0.5, pressure −0.02), and the Terraforming console lists it. Just-printed devices that are not on the device list yet are now read by their code instead of re-reading the whole device list (about 3,100 devices) under the engine lock, which was behind most of the 10-minute stalls. The last 6 stall dumps are kept in memory for the Claude connector's performance tool."),
    ("1.622.0", "2026-12-22", "A restart no longer holds every pass behind the life tables (Joe: do that). After a restart the disk is cold, and the first tick after 1.619.0 waited 15+ minutes on one read of the scanned life worlds. Those tables now load in the background; until they are in, contracts, contract supply and civilization beacons sit out and dispatch plans no contract trips, while mining, logistics and evacuations run at once. A pass never works from a half-read table, and no beacon is taken for other jobs until the civilization places are known."),
    ("1.621.1", "2026-12-22", "BobNet feed (Messages): new lines are listed under Highlights at the top and also stay in place in the full feed below, which now keeps every message in time order (new ones marked blue, repeats grayed). Each highlight has an in context link that scrolls to the original among the messages around it (Joe asked)."),
    ("1.621.0", "2026-12-22", "Game v4.1.3: device lists are read 200 a page (the game's new limit, was 50), so a full device list takes 16 game reads instead of 63 and the snapshot's device section covers up to 4,000 devices. The mock server caps pages at 200 like the game."),
    ("1.620.0", "2026-12-22", "Logistics: every trip on its way to a pile counts again. A later trip to the same pile replaced what the others were bringing with its own load, so an idle carrier gathering at a hub with nothing aboard wiped the lot (live: ISOLITHOR's 2-day reserve asked for 6,697 volatiles with about 17,000 on their way and kept sending, tying up most of the 47 carriers). This also hit prints, contracts and upkeep at busy hubs. The 2-day reserve no longer counts what carriers load at a hub as the hub's own use (SOLARES's target had grown to 46k volatiles)."),
    ("1.619.0", "2026-12-21", "The rest of the root-cause review (Joe: build them all). Event-log replays: the asteroid tracker (8 callers), the depletion yields, megastructure contributions and shop sales read their kept events once and then only new ones. The AMI managed-by list no longer counts every AMI event on each call, and no longer replays them all after each daily clean-up of week-old digests. The deal check on each device sync keeps the last day of deal events in memory and reads only what's new (one read took 133 s today). Star catalog: 31 places that only read it now share it instead of copying all 13.8 MB, and a scan's entry point copies it only when it changes something. Notices at the source, errors only when you must act: a worn system that logistics' repair patrols can reach no longer raises an alert (58 in two days). An evacuation under way is logged, not announced (45 in two days); a device that can't be evacuated is still an error. An asteroid alerts once per kind of verdict, not each time its shortfall changes, and never for on track or propulsors on the way. Tags: checked where they are written; fleets, deliveries and prints already drop them, and the clean-ups only catch commands the game refused (no component orphans waiting)."),
    ("1.618.0", "2026-12-21", "Contracts and inhabited worlds no longer re-read the event log (Joe picked this root-cause fix from the review). The contracts pass rebuilt both from every stored event: the list of contracts read and sorted every contract event ever kept, about 20 times per engine pass, and the inhabited-worlds check read every stored survey scan (about 470,000 payloads across the 2 GB file) after each restart and after each chunk of the daily clean-up, which never deletes scans. The likely cause of today's 20-minute stall in contract_supply_pass. Each planet or moon's latest life stage is now kept in a small table as scans arrive, and the contract records are kept in memory and take only the events stored since the last read. A delete marks kept records stale only when it can take events of the kinds kept for ever, so the daily clean-up leaves them alone. The table is filled once from the stored scans on the first start of this version (one long read, then never again). Background tasks started without waiting (the simulation prep started by Queue a run, the asteroid sync on a detection) are now held until they finish: the event loop keeps only a weak reference to them. The simulation test that failed about 1 run in 6 was racing that prep pass and now waits for it."),
    ("1.617.1", "2026-12-21", "Engine stalls can now be traced to their cause (Joe: fix root causes, not symptoms). The 1.617.0 engine sat in contract_supply_pass for 20+ minutes with the CPU idle, and the stall dump only said \"automations.py:178 _tick_loop\": it listed each task's outermost frame, never the await it was stuck in. The dump now follows every task down to the line it waits on, names the statement each database thread is running and how long ago it began, and repeats every 10 minutes while a stall lasts. The Claude connector's performance view shows the same live while the engine has been busy over 2 minutes."),
    ("1.617.0", "2026-12-21", "Fixes from the daily health check (Joe). A mined-out asteroid (the game reads it \"depleted\") was treated as gone though it still flies to its impact with its pile on it: Chaser_1 launched RENGRELOR-OBJ-39 at 5:34 AM while OBJ-38 still held 4,874 volatiles, 2,127 carbon and 1,789 silicates five hours before impact, and its freighters left that pile for the new rock, so it was lost at 10:30 AM. Such a rock now holds the next launch until its pile is shipped or its evacuation hour comes, its pile is shuttled first, and no one drops there; it is never mined. Rigs get off at a rock only as far as it has free slots (medium rocks have 2; five rigs got off and the three refusals stopped the chase six times in a day, and the fleet then dropped the rock it was mining); the rest stay aboard, self-flying spares mine the home belt meanwhile, and a slot refusal no longer drops the target. Devices without a hold are no longer told to load a rock's pile on the way off (ten refused commands per departure). Each printing hub keeps a two-day reserve of what it used over the last two days, topped up by logistics like hub upkeep once it falls below 1.5 days (SOLARES had 11,900 volatiles left after using 11,000 in a day while FALQUORYX held 328,000). Engine: the game request log lines are off, so the stall watchdog's dump of where everything waits stays in the container log (today's three stalls rolled out of it in minutes), and the beacon check every contract approval runs reads the device list once per pass instead of once per contract."),
    ("1.616.0", "2026-12-21", "Engine stall fixed at its cause (Joe). After the 10:39 PM restart the engine sat in dispatch_pass for 20+ minutes with the CPU idle: every database write (the event stream, every sync, the tick) had stopped at about 10:50 PM, because the engine ran its reads on the one write connection, so a slow read held up every write behind it. The suspect read is the device sync's check for devices paid away in deals, which read every deal event ever kept through the event index across the 2 GB file while the host disk was busy. Engine reads now use the read connections, as pages already did, so a slow read only delays itself, and those deal checks read just the last day's events by arrival time. When the watchdog reports a stall, the container log now shows where every task and thread is waiting."),
    ("1.615.0", "2026-12-20", "Root causes behind 1.614.0 (Joe: prevent, not just repair). An engine stage that fails on every tick for 30 minutes is now raised once as an error (it needs a code fix): 1.613.0's chaser crash was announced once as a warning and lost among the unread for a day. Failing stages also show in the engine status. A new check reads every module and fails the tests when a module's own time helpers are mixed up (float seconds treated as datetimes or the reverse), the mistake behind that crash: modules disagree on what _now() and _ts() return."),
    ("1.614.0", "2026-12-20", "Fixes from the daily health check (Joe). The rock chasers run again: 1.613.0's \"rock full\" check crashed the chase pass every tick, idling all 5 chaser fleets; old full marks are dropped. A stationed mining fleet's survey controller standing at its home belt with no directive gets belt_search again (Miner_7 at NERZOREA lost it in the move). A home isn't judged dry while half or more of the fleet's miners are mining (Miner_1 at DALJORAX), nor on old belt history before a search has run there since the fleet arrived. Systems with no asteroid belt and no salvage are never picked as a next home (Miner_10 went to four in a row)."),
    ("1.613.0", "2026-12-19", "Fixes from the daily health check (Joe). Rigs at an asteroid are started only while it has a free slot: Chaser_2 brought 5 rigs to medium rocks (2 slots) and restarted the 3 idle ones every pass, about 180 refusals of \"Object mining capacity reached\" since 8:33 AM, because the full-rock note was only read when sending rigs to a rock. A rock the game calls full now gets no new start for 30 min. Logistics counts a system as emptied by an AMI ferry only while a controller there actually runs a ferry directive: the `ferry` tag stayed on Chaser_5's and Chaser_3's idle or shuttling controllers, so the SARKARUS-4-L4 pile (about 700,000 units) was never returned. Mining fleets keep a new home for 12 h after arriving (wards and the stay-within radius excepted) and leave a dry home only for one that scores at least 20 % higher (24 dry moves in a day between homes scoring 21 to 26)."),
    ("1.612.0", "2026-12-18", "Old events drop off without a search (Joe: can they drop off a less work intensive way). Each event now carries its lifetime when it arrives: kept with no time limit (scans, BobNet posts, deals and the other kinds read back for ever, and each device's newest event of each kind, which drops back to its kind's lifetime when a newer one comes), a week (AMI digests, experience, scan starts) or a month. The daily clean-up is a plain range delete on that, instead of walking past 467,000 kept scans and sorting 1.4 million events. The events stored before are stamped once, a few thousand at a time over the first half hour or so, ending with one index build (about a minute, once). The season-reset clean-up is skipped once it has finished for that reset."),
    ("1.611.0", "2026-12-18", "Six kinds of logistics waste found live (Joe). Haulers waiting together in another system are fetched in one stop, not one round trip each (four ISOLITHOR haulers were planned four 5-hour round trips to URURUS for 320 units), and a hauler is fetched only when the detour is no longer than the delivery. A device out of range for under 15 minutes isn't rescued yet: freighters that had just unloaded at NIO were sent home empty for 2.7 hours on the device list's in-flight comms flag. No rescue trip goes to where the device already is. A home system's piles are consolidated on one trip, like returns (five ARAVALA piles had five freighters). Worn devices in flight, and cargo ships away from their fleet's home, draw no repair patrol where they pass. The wait for a carrier coming back for the rest now weighs how much it carries, so an 80-unit tow no longer keeps a 500-unit freighter off a big pile."),
    ("1.610.0", "2026-12-18", "Rock chasers, relocation and repair patrols (Joe, after the daily health check). Rock chasers work their home system only: roaming and the mode / radius settings are gone (Chaser_3 had roamed into Chaser_2's KELMONENT without its freighters and taken the slots on Chaser_2's rocks), and a rock another fleet launched is left to that fleet. Salvage-only homes are worth much less as a next home: 25,000 salvage now ranks like a middling belt (was 5,000, which ran dry in 3 to 6 hours) and such a home counts as short-lived, so mining fleets stop moving every few hours. The logistics fleet's gather no longer fetches its repair devices home: on 12-18 C08B08C6 took three patrolling service bots off their patrols on a recruiting tour back to NIO."),
    ("1.609.0", "2026-12-17", "The daily database clean-up no longer freezes the app (Joe: check what caused that freeze). On 2026-12-17 from about 9:17 to 9:40 AM the event stream held the engine for 22 minutes and a tick ran 43 minutes, all waiting on the database: each clean-up step sorted all 1.39 million events and its deletes re-read every old kept event, on the connection every write shares. The rows to delete are now picked on a read connection of their own, walking forward from where the last step stopped, and deleted 500 at a time by their number; the list of each device's newest events is read once a day. The clean-up logs when it starts and how long each step took, and the engine-stall alert now runs on its own every 30 s (it had only run between ticks, so a stuck tick never raised it)."),
    ("1.608.0", "2026-12-17", "Galaxy map: systems with no region get their own gray-blue background haze (Joe), faded in with distance like a region's and listed in the legend."),
    ("1.607.0", "2026-12-17", "Broken fleets stay put and waiting surveyors get repaired (Joe: check for fleets not working the way they should). Worn mining fleets were judged dry every few hours and moved (Miner_7 9 homes in two days), and each move stranded the rigs and controllers the game won't move at 20 % or below (Miner_4's 8 rigs stayed at OTOENOS). A mining fleet whose mining controllers, or half its miners, are non-operational now keeps its home and calls off a planned move until repaired. Auto-scout fleets waiting over 12 h for repairs get a repair device in that system told to repair the worn member, then put back on patrol (Surveyor 4 had waited 13 days beside an idle patrolling maintenance drone). The \"waiting for the fleet to arrive\" note no longer stays after the fleet is home."),
    ("1.606.1", "2026-12-17", "Repair patrols get their repair devices back (Joe: is logistics keeping up with maintenance?). All 26 repair patrols waited on \"no spare logistics repair device\" while the logistics fleet's 15 service bots rode towed on other carriers for days (three on 01DAEB91 through FALQUORYX, NIO and ISOLITHOR) and its maintenance drones sat stowed. An idle logistics carrier now lets its repair devices off, as it already did cargo devices, so the patrols can send them."),
    ("1.606.0", "2026-12-17", "Rock chasers no longer auto-launch rocks their rigs can't mine (Joe: what is eating my resources?). Each launch spends a vector charge (about 2,560 volatiles, 1,000 carbon and 1,020 silicates with its impulse charges); Chaser_1 launched 6 rocks in two days with all 5 rigs non-operational, and stock printed about 13 charges a day. Auto launch now waits until at least one fleet rig is above 20 % capacity and not marked broken; the card says why. A launch from the card still goes."),
    ("1.605.2", "2026-12-15", "Wedged trips: one Needs-you notice per game fault. On 12-14 a 2.5 h wave of overdue trips raised 24 error notices, one each time another trip joined the list; trips joining an open incident are now only logged, with a reminder notice at most every 4 hours."),
    ("1.605.1", "2026-12-15", "Loadouts no longer order a second copy of a long print (Joe: two system hubs printing for Beta Hub at SOLARES-BELT-1). An order was forgotten after 48 hours even while its factory was still printing it, and a system hub takes about 66 hours, so a second hub was queued for the same slot. An unprinted order now stays as long as a factory at its spot still holds that print."),
    ("1.605.0", "2026-12-09", "Faster rock chase step: each pass it re-read every saved scan.completed event (kept forever, mostly planet and moon scans) to find asteroid scans, which on 2026-12-08 held the automation cycle for 33 minutes and slowed every page. Asteroid scans are now read once and then only new scans each pass (the first read after a start looks back 14 days). The ferry directive lookup also uses the device index instead of scanning all AMI digests."),
    ("1.604.0", "2026-12-08", "Dashboard › Logistics capacity (Joe): is logistics short of carriers, and by how much? From the last logistics pass, the requests waiting for a carrier are sorted by the kind they need (cargo, device seats, a replicant aboard, repair), beside that kind's carriers on jobs, free and elsewhere. A kind with requests waiting and none free gets a suggestion: about how many more of its most common type would clear the wait in a day at the pace each carrier kept over the last 24 h. Requests waiting on something more carriers won't fix are counted apart, with their main reasons."),
    ("1.603.0", "2026-12-08", "Lighter season copy (Joe): the copy kept for What changed was 7.8 MB, written every 6 hours (about 31 MB a day). It is now taken once a day, and every 6 hours only in the season's last week (by its likely end on the Story card); an entered outage or a pause by hand still takes a fresh one. It keeps which stars exist instead of all 42,000 star positions."),
    ("1.602.0", "2026-12-08", "System map (and the system's place lists) drop Kuiper and Oort objects (STAR-KUIPER-n) once the game stops tracking them, 24 h after a detect run last reported one (Joe: RENGRELOR had nearly a full ring of stale ones). One stays while devices of yours sit there or it is an open rock on the Defense page."),
    ("1.601.0", "2026-12-08", "Season update procedure reviewed (Joe): a new season reset now also clears last season's colony stations and the marks that kept miners and salvagers off a belt for good (no site for a resource, salvage gone, nothing to mine), since belts regenerate. tools/spec_diff.py compares the live game spec with the repo copy and lists removed names the app still uses; CLAUDE.md has a game update and season change checklist, and Features › Season changes describes the reset."),
    ("1.600.0", "2026-12-04", "Maps show wormhole gate legs (Joe: tell a gate trip from a long travel at a glance). On the galaxy map a ship's route or a fleet's mission line through a gate no longer crosses the galaxy: a short magenta stub runs from each end into a wormhole aperture, and the label adds \"via gate\". The system view draws the gate leg solid magenta, and the travel route preview marks the wormhole leg and says the trip goes through the gate."),
    ("1.599.0", "2026-12-04", "Logistics: freighters no longer fly empty to deliver piles they never loaded (Joe asked why new carriers didn't shrink the backlog). An automated deposit left the cached device list showing a full hold until the next full read, and the logistics pass in between counted that phantom load toward far stockpile returns: about a dozen of the 47 cargo devices were on 3–5 h empty trips. The hold now follows the deposit's answer and the game's transport.collected / transport.delivered events, and a return counts a hold only at the pile's own system."),
    ("1.598.1", "2026-12-04", "A trip retried after \"already in motion\" is planned again (route, wormhole gate, sector check) when its device has since moved to another system, and waits while the device is still flying (Joe: cargo vessel DB39148C, planned at FELIUMAR, was sent from ISOLITHOR to MOEN the long way, 29,200 ly). A logistics fleet's fill never sends a carrier that is busy in another job or flying on a recruiting tour."),
    ("1.598.0", "2026-12-03", "Shop: a stockpile kept at Riker's shop (SOL-3-1), so buying there only takes a replicant sent over. Each resource's target is its floor (editable, 500 of each by default, rares 0) or what 3 of each of today's listings cost, whichever is more; logistics tops it up like hub upkeep, keeps it reserved and never returns or consolidates it. Card above Other traders, with an on/off switch."),
    ("1.597.2", "2026-12-03", "Impact warning notices name the body the object strikes, not the game's envelope location (often another system: FALQUORYX-1-L4 for a strike on KELMONENT-1), say the warned devices are at risk, and show the impact time in the app's time zone (e.g. Dec 3, 2:33 PM EST) instead of raw ISO. Object detected notices show the ETA the same way."),
    ("1.597.1", "2026-12-03", "The fleet card's Merge box now shows when a single fleet is opened (Fleet details › one fleet listed only that fleet, so there was nothing to merge into). TWAFFY-OBJ-1 confirmed as the TWAFFY end of the gate (Joe)."),
    ("1.597.0", "2026-12-03", "The DELTA–TWAFFY wormhole goes both ways (Kepler, Dec 3): automated trips now take the gate in either direction, and every planner (logistics reach and carrier choice, hub balance, supply range, print sharing) measures distance through it, plus 300 ly so carriers in the request's own region come first. Delta work is no longer cut off by the sector range. Old sector-range refusals on gate legs are measured again. New Merge button on a fleet card moves its members into another fleet of the same role and adds up the loadouts (Joe: one logistics fleet)."),
    ("1.596.0", "2026-12-03", "Fewer needless notifications (Joe). An automated job stopped by the game's own fault (Internal server error, bad gateway) arrives already read: its rule plans it again, and these were 169 of 311 warnings in a day. The game's \"Event completed: …\" messages raise no notice of their own (the contract's event already has one). A fleet's \"move still missing\" warning comes only when a member has nothing bringing it, not while they're all in a job, moving or riding a logistics carrier. Devices that can't be evacuated from one place for one reason share one error instead of one each."),
    ("1.595.0", "2026-12-03", "Notification pile-up (Joe): an automated job's \"finished\" notice now arrives already read (listed under all, no toast); 469 of the last 500 unread notices were these, about 130 an hour. Jobs you start yourself (command chains) still arrive unread. Errors, warnings and failures are unchanged."),
    ("1.594.0", "2026-12-03", "Galaxy map: right-click (or long-press) a star for actions there (Joe: manual tasks and overrides of what automations pick). Survey next: a survey fleet on a run goes there after the system it's in, an idle auto-scout fleet takes it first on its next run, an idle fleet without auto-scout leaves now. Next home when dry: a mining fleet with auto relocate moves there instead of its own pick (a planned move switches there). Make home now, connect with relays (a relay target), and send the toolbar's replicant there (after a Confirm). Measuring: measure from here, then right-click a second star."),
    ("1.593.0", "2026-12-03", "Galaxy map: carrier loads (Joe). Ships in transit that carry resources or devices are colored by load (green full, amber part-loaded, gray empty) and their label says what's aboard (500/500 silicates, 2 aboard); Lines › carrier loads turns it off (all violet again). Idle logistics carriers get a teal pallet badge (lower right, below the star) and the star's info counts them by type."),
    ("1.592.0", "2026-12-03", "Galaxy map: contracts and approved shop trades (Joe). A sheet badge (upper right, above the star) marks open contracts and two arrows (upper left) approved trades, colored by the worst state there: red held (the shop said it's closed), amber waiting (the last logistics pass couldn't serve it), blue on its way, green approved, gray not approved. The star's info lists each with its reason and a link to Contracts. Layers: Icons › contracts / trades, and Only systems with › contract or trade."),
    ("1.591.0", "2026-12-03", "The device list stays current between full reads (Joe). Answers to automated commands go on it (a stow names the hold, a deploy the spot, a directive the directive), and so do the game's events: stowed, deployed, departed, mining started and stopped, compacted, unfurled, and drones adopted or released by a controller. Nothing extra is read from the game. Each full read now records how many devices it still changed, and in which fields (kv device_sync_drift), to judge whether the list can be read less often."),
    ("1.590.0", "2026-12-03", "Attaches and detaches go on the cached device list as they happen (the job's own answer, and the game's device.attached / device.detached events), not at the next device list three minutes later. Carrier 1654373C let its nine riders go at FOMARNON at 23:15 on 12-02; the list still showed them aboard, so the fleet pass planned the same detaches again at 23:17 and 23:19, and C3ED264F's nine went the same way. The refusals Joe asked about came from that stale list, not from the game letting cargo go by itself."),
    ("1.589.0", "2026-12-03", "More wasted commands from the 2026-12-02 log. Detaches: before a run of detaches the carrier is read once, and devices it already let go of on arrival are done without sending (eight \"not attached to this carrier\" refusals a drop, three carriers that night). Trips retried after \"already in motion\" whose device now stands idle at the destination are done without sending (seven \"Already at destination\" at XANDUNYR-3-L4). \"Cannot scan while travelling\", \"Cannot search while scanning\" and \"Cannot stow into a travelling host\" are retried every 5 minutes like other mid-trip refusals instead of being skipped. Information beacons the game lists out of comms range wait for coverage instead of trying to deploy (60AA162F was refused six times in two hours at TRYNLLYR)."),
    ("1.588.0", "2026-12-03", "Ghost attachments: a device that names its own location while hanging on a carrier that is itself stowed elsewhere, or one its carrier doesn't list, is kept from automated jobs after 10 minutes, with one notice; Diagnostics › Ghost attachments lists them with Detach and Read again. Relay station BB89F788 (on plate 25876BE0, stowed in 939E7168) had been told to travel every hour since 12-01, and a carrier flew in to attach it. No such state in the 2026-11-14 snapshot (1,722 devices)."),
    ("1.587.0", "2026-12-03", "Wasted commands: before a job's first stow into a carrier, the carrier is read once and stows for devices already in its hold are done without sending (about 30 \"already stowed\" refusals a survey pass, live 2026-12-02); a command the game refuses the same way three times in a day is held from automated jobs for 6 h, doubling to a day (Diagnostics › Refusals lists them, with Release); occupied replicant matrices are never handed to a fleet's owner (24FDD5CC was refused every 15 minutes)."),
    ("1.586.0", "2026-12-03", "Four more from the 2026-12-02 review. Notification triage: routine (info) notices mark themselves read after 6 hours (Notifications page, 0 = never), and Messages has an everything-else box that marks game messages read as they arrive unless they name one of your replicants (862 unread notices; Mark all twice a day). New replicant: Reputation › New replicant stows an empty matrix into a cradle, replicates, puts the carrier in a fleet and writes the profile in one form, by hand (Sk3y-47 and 48 took six commands). Contract leftovers: a tag change answered Device not found is skipped quietly, and leftovers the game no longer lists aren't released (four jobs stopped that day). Information beacons: the description shows the request size and a text as big as one the game refused (413, a 2,091-byte request for a 1,986-character log) is stopped before sending; the app learns the sizes from the game's answers."),
    ("1.585.0", "2026-12-02", "Three fixes from the 2026-12-02 live log. Broken devices: a device the game calls non-operational (\"Requires repair\") gets no automated job until its capacity rises, with one notice, and its system's repair patrol goes at priority 0 instead of 7 (D3421F90 at 20 % had failed the same trip six times in three hours). Attach on a stale location: an attach or stow refused \"not at the same location\" reads both devices from the game, then waits for one still on its way, sends the carrier to the other device once when it's elsewhere in the same system, or holds a device that rides another carrier from automated jobs for an hour (seven jobs stopped that day). Strays: Fleets › Strays shows one row per fleet and system with the loadout planner's own reason (Delta Miner 2 waited a week \"for a free carrier\" while ORPHERION had left the relay network) and a Make STAR home button."),
    ("1.584.0", "2026-12-02", "Hub stand-down (Joe): a fleet with a system hub in its loadout has Stand down hub on its card in Fleet details. It takes the fleet off station, switches its system hub off and compacts it (hubs cost upkeep only while active), and while it stands down no automation switches the hub on or unfurls it (jobs you start by hand still can). Return to station (or ticking stationed again) unfurls the hub and switches it back on. The Fleets overview marks a stood-down fleet. Nothing deactivates hubs by itself."),
    ("1.583.0", "2026-12-02", "The desk, phase 4 (Joe's to-do list), which completes the desk plan. Activity › Event stream shows the game's events as they arrive (the latest 150 first, up to 400 kept), filtered as you type (several words must all match, !word leaves rows out) and by kind (alerts, done, other), with Pause, which holds new events back and counts them until you resume; the filter is remembered in this browser. It works in every interface; on the desk it is a window like the pages. The desk bar has Layouts: name the open windows and save them, then bring that set back (each window's place and size) with one click, or forget it; layouts stay in this browser."),
    ("1.582.0", "2026-12-02", "The desk, phase 3 (Joe's to-do list): drag devices into a fleet. Pick up a device row or any link to a device page in one window and drop it on a fleet's card in Fleet details, or on a link to a fleet, in another (ticked rows of the Device list go together). A Confirm card names what moves where; there is no undo. It sends the same change as the card's Add: the device joins the fleet and drops its old fleet:, home:, to: and spare tags, and the open fleet and device windows reload. A short move still counts as a click, and Escape cancels a drag. Adding devices to a fleet that no longer exists is refused instead of tagging them for it."),
    ("1.581.0", "2026-12-02", "The desk, phase 2 (Joe's to-do list): every table in a desk window sorts by any column (click its heading for ascending, again for descending, a third time for the page's own order) and filters on any column (the ⌕ beside a heading opens a row of boxes under the headings, with a count of the rows shown). A box takes text (contains, any case), !text (doesn't contain), or >n, <n, =n for numbers; durations like 1.7h and 40m sort as times, ticked boxes before unticked. The choice stays while the page refreshes itself and for this browser tab. Detail rows move with the row above them."),
    ("1.580.0", "2026-12-02", "Pages read the database through three connections instead of one (Joe's to-do list): tabs, and windows on the desk, that load at the same time no longer wait their turn; each read goes to the least busy connection. The DB_READERS setting changes the number (1 to 8)."),
    ("1.579.0", "2026-12-02", "Wedged trips (Joe's to-do list): a device still on its way more than an hour past the game's arrival time, like the ~140 trips left hanging on 12-01/02 (Chaser_2 and Chaser_3 at KELMONENT-OBJ-27), gets no automated job until it lands, so no rule keeps commanding it. When new ones appear, one Needs-you notice lists them by system to report to the game's developers, and another says when they have all landed. Jobs you start by hand still go."),
    ("1.578.1", "2026-12-02", "Relay runs: a relay or relay station pinned to a spot that isn't an L4/L5 point (a contract's planet) is dropped there without being switched on; three DORBARAS-4 contract stations each stopped their run on \"can only be deployed at L4 or L5\", though the contract took them. A carrier whose loadouts run ended with relays still aboard for other systems is kept out of logistics' idle moves for half an hour (Logistics: Kept free), so the next loadout plan takes them on instead of flying them back to a hub (442BA858)."),
    ("1.578.0", "2026-12-02", "Relay runs (Joe: relays look like they go out one by one): relays still aboard a carrier keep their own seats, so after a run breaks off the carrier takes them all on one run again instead of 1, 2 and 4 at a time with a trip back between (08B41810 at PINGA). A relay aboard a free carrier in the system it is for is dropped and switched on right away, before the carrier is given other work (the PINGA relay rode along on three runs and then 530 ly home). An activate answered \"Relay is already active\" counts as done instead of stopping the run (442BA858 at DREGWEW flew four relays back to SOLARES)."),
    ("1.577.0", "2026-12-02", "Map › Relays and the galaxy map: suggested bridges count the plan (Joe: a relay deployed partway along a relay target's chain got many suggestions to link it to places the plan already reaches). Relays and stations on order and the chains of relay targets still planning or building count as up, so no bridge is suggested between networks they will join, and only the cheapest bridge is kept between two planned groups. Map › Relays says how many suggestions it left out."),
    ("1.576.1", "2026-12-02", "Game server errors: a step answered \"Internal server error\" is tried again every 2 min (up to 6 times) like a 503, instead of stopping its job at once; a device that still gets 500 after every try gets no automated job for an hour (doubling up to 12 h), so a device the game has wedged no longer makes a new failed job and warning every few minutes (Chaser_2 at KELMONENT-OBJ-27: 190 in 3 h). Rock chasers never switch off a propulsor that is already travelling: that cancelled its trip and sent it back to the rock."),
    ("1.576.0", "2026-12-01", "Map › Relays: relay targets can use longer chains (Joe: MAZARAR and TRYNLLYR had no route). The app limits a target's chain to 25 new relays; a target past that now says which hub network system is nearest and about how many relays it would take, and Allow up to raises the limit for that target (up to 150), ordering every relay on the chain."),
    ("1.575.0", "2026-12-01", "Chatter: Own voice only (Joe: Ordwin should sound like Ordwin in every message). NPCs named in the new Chatter setting say only the messages written for them: they never speak a line or an answer meant for any NPC, so Ordwin, who is sure the galaxy is a game, never says somebody else's ordinary line."),
    ("1.574.1", "2026-12-01", "A star without a Kuiper belt sends its pinned devices to the Oort cloud (Joe: the XANRANIS story beacon's trip failed with \"No kuiper belt at this location\"). When the game refuses a trip that way, devices pinned to that Kuiper spot are pinned to the star's Oort cloud, and an information beacon's deploy location follows, its log saying Oort cloud where it said Kuiper belt."),
    ("1.574.0", "2026-11-30", "Fleet check fixes. A mining fleet picking its next home no longer counts a system covered only by a passing survey or logistics vessel (Delta Miner 2 chose ORPHERION on 11-25 while Delta Surveyor was there; its three controllers landed out of range there once the surveyor left). A worn auto-scout fleet left away from home now goes home for repairs instead of waiting where it is (Surveyor 9 sat five days at LAOWAOI)."),
    ("1.573.5", "2026-11-30", "An information beacon the game calls \"already deployed\" gets its text and is switched on (Joe: the LOG 09 beacon at DELTA-OBJ-2). The game still offered deploy on it and refused each deploy, so the Info beacons pass gave up after three tries. Beacons stuck that way are tried once more."),
    ("1.573.4", "2026-11-30", "An information beacon that is already standing on its deploy spot gets deployed, written and switched on (Joe: the LOG 09 beacon at DELTA-OBJ-2 sat idle for days). No carrier ever moved it, so its at: tag was never cleared and the Info beacons pass kept waiting for logistics."),
    ("1.573.3", "2026-11-30", "Lost devices leave the fleet card (Joe: Chaser_4's 5 freighters, gone at XANDUNYR-OBJ-18, still showed as \"in transit\"). A device that drops out of the game's list while standing still is asked about once; when the game answers \"Device not found\" it leaves the device list at once and shows on the Lost devices page, instead of lingering 12 hours. A command answered \"Device not found\" does the same. Until then the fleet card marks such a device with a red ? (missing) instead of ⇢ (in transit), which stays for devices on their way."),
    ("1.573.2", "2026-11-30", "A rock chaser no longer orders members the game has lost (Joe: Chaser_4's 5 cargo freighters vanished at XANDUNYR-OBJ-18 and got a new \"off XANDUNYR-OBJ-18\" job each every few minutes, all failing with \"Device not found\"). A fleet member the game's device list leaves out, and that isn't travelling, gets no chaser orders, so the warnings stop and the fleet counts those freighters as missing."),
    ("1.573.1", "2026-11-28", "A print waiting for resources reads \"needs volatiles 39 of 100\" (Joe): the game names a missing resource one level deep, which the queue showed as \"needs have (volatiles) 39, need (volatiles) 100\"."),
    ("1.573.0", "2026-11-28", "The stay-within radius is around the fleet's station, with no star to type (Joe): the station is the home you last set by hand, and auto relocate never changes it. The fleet card reads \"staying within N ly of its station NIO\". Miner_9 and Miner_10 are set once to station NIO, 30 ly, so they head back toward the Gamma hub."),
    ("1.572.0", "2026-11-28", "A fleet that stays within a radius of a star has that star as its station (Joe): Recall now and Recall after task send it there, and the fleet card shows \"station NIO (homes within 30 ly)\"."),
    ("1.571.3", "2026-11-28", "Asteroids no longer show a destination in another system (Joe: FALQUORYX-OBJ-3 → FALQUORYX-1-2, destination SARKARUS-1): a game impact warning was matched to a rock by the system of its envelope location and by the nearest ETA, so an 11-26 warning about SARKARUS-1 was glued onto FALQUORYX-OBJ-3, detected a day later, with its ETA, devices and spot. A warning now matches only a rock in its destination's system due within 30 minutes of the warned ETA, never changes a read rock's ETA, and such old mix-ups are cleared."),
    ("1.571.2", "2026-11-28", "Devices waiting at a rock for a pick-up evacuate (Joe: service bot 666EAB02 was destroyed at XANDUNYR-OBJ-12): a repair patrol job had it wait there for a carrier due 35 minutes after the impact, and evacuation skipped it as busy. A device a job leaves waiting at a doomed spot for another device now leaves at the hour mark and that job is called off. Repair patrols never pick up a repair device at a rock and start at the worst worn device off the rocks. An impact warning filed under a spot in another system (ISOLITHOR-1-L4 for XANDUNYR-1) is matched by its destination's system."),
    ("1.571.1", "2026-11-28", "Info beacons bulk import takes your free beacons again (Joe: none were used): the game lists deactivate on idle, undeployed beacons too, and the app took that for broadcasting, so every beacon looked taken and every entry went to print. Free and broadcasting are now told by the beacon's status, and a beacon at its spot is switched on unless its status says it already broadcasts."),
    ("1.571.0", "2026-11-28", "Mining fleets can stay near a hub (Joe: Miner_9 and Miner_10, based at NIO for the Gamma hub, wandered off on auto relocate, Miner_9 now 315 ly away): the fleet card's path settings take \"staying within N ly of STAR\". Each new home is then picked inside that radius, and a home outside it is left on the next pass without waiting for it to run dry. Blank keeps the old behavior (anywhere in the sector range)."),
    ("1.570.0", "2026-11-28", "Info beacons are switched on before their carrier leaves (Joe): a carrier dropping one at its deploy location deploys it, writes its text and starts the broadcast at the drop; if the game refuses the broadcast, the job stops with the carrier still there. Out of reach a beacon can't be switched on later."),
    ("1.569.0", "2026-11-28", "Dashboard › Hub stockpiles draws a hub whose stockpile sat still (Joe: Gamma at NIO went blank): rows are saved only when a pile changes, so with nothing in the chosen window the chart was empty; each line now starts at its last value from before the window and runs on to now. Rock chasers no longer pick a spent vector charge: Chaser_2 sent detonate to EF797F8D (used on KELMONENT-KUIPER-76 the day before, kept 12 h as unlisted) every 2 minutes for 3.5 hours, \"Device not found\", while its other charge sat ready. A charge the game no longer lists is skipped, and a charge that detonates leaves the device list at once."),
    ("1.568.1", "2026-11-28", "Information beacons go on multi-drop runs like relays and FTL beacons (Joe): a carrier taking one fills its free hold with others waiting at the same pick-up point and drops them system by system, nearest first; beyond the network only a vessel hosting a replicant takes them."),
    ("1.568.0", "2026-11-28", "Info beacons bulk import prints what spares don't cover (Joe): an entry with no free beacon within the sector range gets a print order; the engine prints one on the autofactory nearest its destination (a stocked one first), tagged for logistics to carry there, and hands the new beacon the entry's text and deploy location. Print orders are listed under Bulk import, are reordered if they never show up (3 tries), and a free beacon beyond the sector range no longer takes an entry it could never reach."),
    ("1.567.0", "2026-11-28", "Claude connector: a read-only stars tool lists catalog stars by region, distance from a star or point, whether you have devices there, and a minimum spacing, for placing beacon stories away from your own systems."),
    ("1.566.0", "2026-11-26", "Info beacons bulk import (Joe): paste or load a JSON list of texts with destinations; Preview shows which beacon takes each (the one named, else the nearest free one), Import tags each for logistics like Deploy at, and once a beacon is deployed there the app writes its text, then starts the broadcast. Importing the same file again only fills entries still without a beacon."),
    ("1.565.0", "2026-11-26", "Trips from a place that isn't a surge spot to a surge spot close by now cruise straight there (`via: \"direct\"`): the game routed them by the entry point, so 5DD5C090 cruised 3780 AU from LAOWAOI-OBJ-2 to LAOWAOI-5-L4 to hop back out to LAOWAOI-OORT, next door (13 s straight). Travel forms, previews and automated trips alike."),
    ("1.564.2", "2026-11-26", "Desk: the galaxy map's info panel is a window like the pages (Joe): move it by its bar, resize it from the corner, collapse it to a tab, or make it full size; it unfolds and comes forward when you pick a star, and its place is remembered in this browser."),
    ("1.564.1", "2026-11-26", "System page Bodies card: stations and megastructures show their distance in AU from the stored location detail when the system scan leaves it out (LAOWAOI-OBJ-2)."),
    ("1.564.0", "2026-11-26", "Trips to stations and megastructures (STAR-OBJ-n) far out in a system now surge hop to the nearest surge spot and cruise only the rest: the planner took them for inner-system places, so 5DD5C090 surged to LAOWAOI-5-L4 and cruised 3780 AU (6 h) to LAOWAOI-OBJ-2. Their distance comes from scans and stored location details."),
    ("1.563.0", "2026-11-26", "Reputation: Known species shows one block per species with its habitable ranges as wrapping pills, so the card no longer runs behind the next one (every theme, phones too); reputation tables scroll inside their card."),
    ("1.562.0", "2026-11-26", "The desk, phase 1 (Joe): a third interface beside the classic tabs and the command screen (Account › Interface, or /desk). Every page opens as its own translucent window over the live galaxy map, as many as you like: drag a window by its bar, resize it from the corner, collapse it to a tab in the top bar, make it full size, close it, or line them all up with Tidy. A link inside a window opens there, except device, system and replicant pages, which open their own window (or bring forward the one already open), so several device pages sit side by side; each window's results and live cards stay in that window. The Open menu lists every page; the layout is remembered in this browser. Themes apply. Sorting and filtering every column, drag and drop between fleets and the event stream window come next."),
    ("1.561.0", "2026-11-26", "Themes (Joe): Account › Theme picks Standard, Nixie or Terminal for this browser, in the classic tabs, the command screen and the coming desk. Nixie: orange tube glow on black behind a faint wire mesh, with a nixie tube font for numbers, headings and countdowns. Terminal: green phosphor monospace text on black with line-box frames, states told apart by brightness, symbols and reverse video, and scanlines on panels (on by default, a box turns them off; off when your system asks for reduced motion). The galaxy map itself keeps its colors."),
    ("1.560.1", "2026-11-25", "Information beacons are no longer treated as FTL beacons: the civilization beacon pass pinned one (B9BA1A7B at RADYR-OORT) to the planet like a traffic beacon and could have moved it. Traffic audits, beacon carries and civilization placement now count only FTL beacons."),
    ("1.560.0", "2026-11-25", "Pages freeze less, part 2 (Joe: step A). Each scan (dozens per AMI survey digest) used to read and rewrite the whole 6 MB surveyed record; now it adds only its own entry. Arrivals, command answers, trips, tag changes and single-device refreshes change only their own devices instead of copying all 2,700. The contract supply pass found replicant carriers by checking every device against every other device (seconds each pass); now it takes one pass. Belt viability tracking runs beside the page server."),
    ("1.559.0", "2026-11-25", "Information beacons (Joe): other players' beacons a device scan finds (every arrival, and the traffic poll) are now read at once, description and comments, up to 8 per scan, and again after a day; the arrival log names them. Info beacons page: each of yours takes a deploy location (a star or a spot) with *start broadcasting there*; logistics carries it there, then the app deploys it and starts the broadcast, with its progress on the page."),
    ("1.558.0", "2026-11-25", "Pages freeze less while the engine works (Joe: step A). The loadout and carrier planners, beacon placement for civilizations and trade post planning now run beside the page server instead of on it, so a page answers while they think (they froze pages up to 20 s, 766 times an hour). AMI digests no longer replay every device they name through the engine: only devices a job is waiting on, or scans and prints, are replayed; before, each one read every job and waited for the engine lock, which held the event stream (and pages) up to a minute."),
    ("1.557.0", "2026-11-25", "Local network access (Joe): at home you can reach the server directly on port 7443 (e.g. http://docker.local:7443) without the tunnel or Google sign-in; only private network addresses get in, and everyone there counts as the owner. Set LAN_ACCESS=1 and LAN_URL on the stack to turn it on. Pages opened through the tunnel move to the local address, on the same page, when your public address matches the server's (looked up from Cloudflare every 30 minutes, IPv4 and IPv6). Account › Local network shows both addresses and lets a browser stay on the tunnel."),
    ("1.556.0", "2026-11-25", "The station swap pass no longer crashes when the game refuses a system lookup (Joe: NameError ApiError in ops_rules.py). The check that asks the game whether systems without a known L4/L5 point have planets (added in 1.552.0) lacked an import, so any error answer stopped the whole pass; now that system is skipped and the rest are checked."),
    ("1.555.0", "2026-11-25", "The station jobs heaven vessel tours the stations while Auto accept is on (Joe): it stays at a station while its board has a job Auto accept would take (or you hold one, which it completes), then flies on to the next chosen station you can command, the longest unvisited first, then the nearest. Boards are shown only to a replicant at the station, and none had been read since 11-19, so Auto accept had found nothing. While touring, no other pass takes the vessel."),
    ("1.554.0", "2026-11-25", "An impact clears an AMI controller's directive once (Joe: 9A046413 was cleared seven times for SARKARUS-OBJ-2 from 11:59 to 12:09). The cached device list, the last transport digest and the rock chaser's own record still named the old rock, so the clear and its alert were sent again every pass, and the rock chaser couldn't set the new shuttle at SARKARUS-OBJ-3 until 12:09. Now the same spots aren't cleared again for 6 hours unless a newer directive was set, and a digest older than the app's latest directive is ignored. Loadouts also skip devices aboard a carrier that's out of comms range: relay station BB89F788 hangs on stowed surge plate 25876BE0, and 07B7A647's run to fetch it failed every hour since 08:42."),
    ("1.553.0", "2026-11-25", "The Galaxy page map fills the window (Joe): full width and the whole height below the header, resizing with the window; the controls, info panel and legend float over it. It stays at least 480 px tall, so on a phone with a tall header the page scrolls a little. On a phone the info panel now floats at the bottom of the map (it used to fall below the map, out of sight). Stars and lines are unchanged."),
    ("1.552.0", "2026-11-25", "Systems where relay runs found no L4/L5 point get a sure answer (Joe: clear their survey status). The 26 systems where a run stopped since 11-20 lose their saved scan and AMI survey mark, so scouts scan them again; until then they count as having no planet. A fresh scan with a planet takes a system off the list (the app also asks the game for 5 of them each pass), one with none confirms it; a relay carrier's own scan is now saved too."),
    ("1.551.0", "2026-11-25", "Relay runs no longer stop at a system with no L4/L5 point (Joe: SOL's and ALGOLUM's relays still weren't there). ALGOLUM has no planet, so a relay can never switch on there: five relay runs since 11-23 stopped at its Kuiper belt, and the latest left heaven vessel CBFC5D06 idle there with the relays for SOL and SCHEANAR still aboard. Now a run skips such a stop and flies on; the system is remembered (a scan with no planet), relay orders there are refused or dropped with their relays made spare, and relay targets (ARUCALIS) chain around it. A Logistics fleet fill no longer holds every carrier of the fleet busy for its whole trip, only the ones it uses (it held CBFC5D06 for 10 hours)."),
    ("1.550.0", "2026-11-25", "Shop page Sold card (Joe): how many of each device your trade AMIs sold, with the last sale and the resources received, rebuilt from every saved seller trade.completed event. Trade posts take down a second listing of a type they already list (Joe asked why some devices were listed twice): mining drone, propulsor, system ward and FTL beacon each had an old listing left on a shop the 1.529.0 consolidation had let go while it still listed; its devices go back to restock the listing kept."),
    ("1.549.2", "2026-11-25", "The station jobs cargo carrier is a cargo freighter (Joe): 1.540.0 had picked a cargo vessel. A cargo vessel set before is swapped on the next dispatch pass for the logistics fleet's freighter with the biggest hold; Economy › Jobs offers freighters only."),
    ("1.549.1", "2026-11-24", "Repair patrols only consider repair devices within the sector range of the worn system (Joe asked why 8 home-sector patrols said \"about 405 h of travel\"). Delta Logistics' repair devices at ISOLITHOR were the nearest candidates with a free carrier beside them, so the patrol was planned from 29,000 ly away and refused. Now they are skipped and the patrol says what it really waits for (a free carrier or a spare repair device in range)."),
    ("1.549.0", "2026-11-24", "Each logistics fleet balances its own carriers over the hubs nearest its home (Joe asked whether NIO, the Gamma Printing Hub, gets carriers). NIO was already a hub, but the two logistics fleets were pooled: Delta Logistics' five plates at ISOLITHOR raised the home sector's shares, so FALQUORYX, SOLARES and NIO waited for plates that could never come and NIO got none. Carriers in flight on a job (out of comms range without a replicant aboard) now count where they're going instead of not at all."),
    ("1.548.0", "2026-11-24", "One ward per system stays on and isn't spare (Joe). Ten system wards were warding but tagged spare (AEMEROTH, LYRHYRAN, CORHIRUM, CELENEON, FRANZAN, KELELAEL, ALPHARDAN, ORLRENOR, KELCERUM, CORJETHAN). Every 10 minutes the ward working in a system loses a spare tag, and any second ward working in the same system is switched off and made spare."),
    ("1.547.0", "2026-11-24", "Leftover component tags are cleaned up (Joe: sensor array E7B258A4 kept component and prio:3.25 while working in Chaser_5). A device tagged as a print's component kept that tag, its prio: rank, its factory pins and the contract: tag it inherited after the print was done or dropped: 109 devices carried it with no print queued at the hubs. A component no queued or printing print at its pinned location needs is now released after 30 minutes: the print's tags go and a fleetless device that isn't deployed at work becomes a spare (up to 40 a pass). Fleets no longer recruit a spare that is still a component, and the loadout pass no longer makes a component spare."),
    ("1.546.0", "2026-11-24", "Rock chasers fetch members their own carriers can't seat (Joe asked about Chaser_5). Chaser_5's two vector charges had sat at FALQUORYX-1-L4, its old home, for days: a vector charge only rides in a hold and the fleet's surge carriers have attach points only, so the gather listed them as can't fetch and the auto launch of SARKARUS-KUIPER-5 waited with no seat while 12 rocks were marked. Such members now come by logistics to the home drop and join on arrival, and a charge already in the home system cruises to the Kuiper belt by itself (Chaser_1's two at RENGRELOR-3-L4)."),
    ("1.545.1", "2026-11-24", "Trade posts unload a vessel for sale correctly: devices attached to it are let go by the vessel (detach), stowed ones deployed, before it is listed."),
    ("1.545.0", "2026-11-24", "Relay orders whose relay never comes are sent again (Joe: SOL and ALGOLUM waited days with no tagged relay on the way). SOL's order named a relay that ended up relaying at ACHERNARON and ALGOLUM's one that sat spare at FALQUORYX without its to: tag; a send order only expired after 3 days. Now a send order whose device lost its tag, works in another system or is out of reach is sourced again after 20 minutes (a relay already bound for it, a spare, else a print). Trade posts never list a vessel with devices aboard: the cargo is deployed at the shop first, and a listing that escrowed one is taken down (relays for ULGRELIIL and CAELOARAX were locked in a racing vessel and a heaven vessel on sale since 11-22). Relays inside a vessel in escrow no longer count as on their way."),
    ("1.544.0", "2026-11-24", "Rock chasers notice a stuck Kuiper search (Joe: Chaser_1 stuck for two days). On 11-22 the sensor arrays of Chaser_1, Chaser_2 and Chaser_3 started a 30-minute sweep and never finished it: they stayed detecting, every hourly search was refused with Already detecting, nothing new was marked and no rock was launched. A sensor array still refused two hours after the first such answer is now switched off and searches again on the next pass."),
    ("1.543.0", "2026-11-24", "Dashboard no longer times out after a night away (Joe). The While you were away card read and decoded every game event since your last visit while the page waited, tens of thousands of scans and AMI digests after a night, on the server's main loop; it now loads on its own after the page, works the events out in the background and is kept 5 minutes. The diagnostics Performance view no longer waits over a minute for its table counts: they are worked out in the background and shown once ready."),
    ("1.542.0", "2026-11-24", "Smoother galaxy map (Joe). The map already drew on WebGL; what slowed it was one draw call per marker. Markers, mining sparkles, fleet, supply and relay rings and other players' marks are now drawn in batches, one draw per texture, relay/hub ranges in one draw per kind and relay network links in one draw per line style, with the same look: a heavy test galaxy went from about 790 draws a frame to 27, and the map's script time per frame from 8.8 ms to 3.5 ms. Labels no longer force a page relayout every frame, other players' marks are placed only when the camera moves, and a map rebuild frees the graphics memory of the last one. Relay ranges are drawn after the stars and links, so their faint lines no longer cut gaps into markers and relay links."),
    ("1.541.0", "2026-11-24", "The galaxy map's survey details (explored, star size, scan tags and hazards) come from a summary refreshed every 30 minutes instead of a full read of every stored survey on each map rebuild (Joe). Surveys now keep star radius, system tags, shop count and a megastructure flag in columns of their own, filled by the database on every write (older surveys once at startup): the map, the Systems page, the shop list and the megastructure lookups no longer decode every survey."),
    ("1.540.0", "2026-11-24", "Station jobs are a logistics category of their own (Joe), with two carriers of the logistics fleet: a heaven vessel hosting a replicant and a cargo ship, picked once and changeable on Economy › Jobs. They work station jobs first and other categories when there are none; what they can't take still goes to any free carrier. The vessel flies to wherever a ready job completes. Why job 96 (Silk Route: Novgorod Station) failed on 11-19: the 199 conductive Chandrasekhar handed over sat in its pile at ADHARA-OBJ-2, a freighter carried that pile off as a stray stockpile, and nothing could reach the destination at ARUCALIS, outside the network until 11-23. A delivery now takes its resources from the station's pile (exempt from the asteroid rule, never returned), and Auto accept skips jobs whose station or destination you can't command."),
    ("1.539.0", "2026-11-24", "A printer tagged for a contract (contract:...) is no destination for prints (Joe): no automation picks it, and a print still aimed at it waits in the app's queue and is handed to a working printer at its spot. Structural fabricator 94700A36, printed as contract goods, had kept taking relay prints."),
    ("1.538.0", "2026-11-24", "Beacon prints waiting in the app's queue at NIO now reach the game (Joe). A print sent to an autofactory that was still unfurling (\"Device is unfurling\") had been noted as autofactories refusing beacons, so no autofactory anywhere was offered a beacon again: answers about a printer's state no longer count as refusals, the bad note is forgotten, and an unfurling printer isn't fed. The civ beacon rule counts beacon prints already waiting in a system's printers instead of ordering another every 3 hours (NIO kept 9 for one body) and drops the extra ones. Prints kept for a printer gone from the device list for an hour are dropped (8 relay prints for structural fabricator 94700A36 since 11-17); the relay and ward orders print those elsewhere."),
    ("1.537.0", "2026-11-24", "A recall brings a fleet back whether or not it has a carrier (Joe). When nothing can board the members, the recall ends at once: a stationed fleet's members are brought home by the loadout pass, and an unstationed fleet's members away from the recall's hub are pinned to it (to:<hub>) and delivered by logistics, or fly there themselves if they can surge. Hold roles (prospectors, rock chasers ...) then wait at the hub for Resume as before."),
    ("1.536.2", "2026-11-24", "The carrierless recall shortcut applies only to a stationed fleet recalled to its own station (the loadout pass brings only those members home); a recall to another receiving point still stalls so you hear about it."),
    ("1.536.1", "2026-11-24", "A recall of a fleet with no carrier to board (only freighters or drones) no longer stalls: members already home stay, and the loadout pass brings the rest home once the recall ends. Miner_9 had stalled 26 h recalling to ALPHARDAN with 6 members at MARKOB, and while it was on that recall nothing would fetch them."),
    ("1.536.0", "2026-11-23", "Automation check fixes. A full device sync no longer undoes an order answered while it was paging (deposits answered with an empty hold came back full, and the next logistics pass sent the carrier to deposit again: five jobs stopped \"Cargo is empty\"); a deposit with nothing aboard now counts as done unless the same job loaded that hold. A mined-out rock (status depleted) is no threat: SOLARES-OBJ-1's two propulsors were told to activate every 5 minutes for 4 hours. Rock chasers skip an exhausted home belt for 12 h (Chaser_5 sent its rigs to FALQUORYX-BELT-1 every 90 s for two hours). The beacon pass logs only lines that changed, so its ~170 repeated lines no longer push everything else out of the automation log."),
    ("1.535.0", "2026-11-23", "Fewer disk writes, part 2 (from the write meter): automation jobs, the automation log and fleets are stored one row per item, and the star catalog one row per star (census stars and locations by entry), so a job step, a log line or a newly found star writes kilobytes instead of the whole value (jobs and the log were about 20 MB a minute)."),
    ("1.534.1", "2026-11-23", "Diagnostics › Performance and the Claude connector's storage figures (table counts, largest values) run on a database connection of their own and are kept 15 minutes: on the shared read connection their whole-table scans held every page up for 20 s or more."),
    ("1.534.0", "2026-11-23", "Fewer disk writes: the survey record (`surveyed`, 8.9 MB) and other players' devices (`others`, 13 MB) are stored one row per entry, so a change writes only what changed instead of the whole value (the survey record was written whole after every finished scan, about 13 a minute, over 100 MB a minute). Diagnostics › Performance lists the MB written per saved value over the last hour."),
    ("1.533.0", "2026-11-23", "Rock chasers: auto launch with no launch-at body aims at the lowest-numbered planet of the home system with no life on it, and skips a body the game refuses (Chaser_2 had two rocks marked and never launched: the body was blank). New option *mine the belt between rocks* (on): while there is no rock to work, the idle rigs mine the home system's richest belt, what the stockpile is lowest on first, until a rock comes in."),
    ("1.532.1", "2026-11-23", "Fleets › Templates saves again: with six templates the grid sent over 1,000 fields and every save was refused (400, Too many fields) without a message."),
    ("1.532.0", "2026-11-22", "Rock chasers: search every 0 h (the new default) starts the next Kuiper sweep as soon as the last one's results are read; existing chasers move to 0 once."),
    ("1.531.8", "2026-11-22", "Regular event lookups (incoming rocks and diversions, AMI history, location events, hubs, trades) use the event index instead of reading all 800,000 stored events: with the disk starved the incoming-rock check held the engine for over 7 minutes."),
    ("1.531.7", "2026-11-22", "The new command-log clean-up is gentler: it finds the cut-off by a quick search instead of reading every old row, deletes 1,000 rows at a time (3,000 a minute), and the daily clean-up waits until the database file is cached after a start. 1.531.6 ran its first clean-up on a cold disk and held the engine for over 15 minutes."),
    ("1.531.6", "2026-11-22", "The command log and notifications are cleaned up once a day, in small batches (Joe: the database had doubled to 1.3 GB on a slow disk). Automation commands keep a week (data uploads kept), your own commands and read notifications a month, unread info notifications a month; unread errors and mentions stay until read. Before, two whole-table deletes ran every few minutes and read the entire database each time. After a start the server reads its database file once, front to back, so the disk cache is warm without running dd by hand."),
    ("1.531.5", "2026-11-22", "The \"Your server\" page shows how long the server has been starting, the attempt and its last log lines (Joe: stuck on a grey \"starting\" after a deploy with nothing to go on). Before, the log showed only once it had crashed. The server logs when it opens its database (with the file and write-log sizes) and how long that took, so a start stuck there shows it. A start no longer scans the whole events table for an old (1.109.0) simulation cleanup: on a slow disk that held the server on \"starting\" for over 15 minutes."),
    ("1.531.4", "2026-11-22", "A carrier already working a pile shuttles instead of far ones flying in (Joe: not several freighters flying a huge distance when one is already there). Logistics no longer sends a carrier that would take longer to reach the pile than a carrier already on that delivery (this pass, or a job still running) takes to come back for the rest."),
    ("1.531.3", "2026-11-22", "Logistics no longer sends a second load for a delivery that just arrived (Joe: the LAOWAOI-OORT shop got about three times the price of two approved trades). A delivery finished since the last stockpile poll now counts as on its way until the stockpile list shows it."),
    ("1.531.2", "2026-11-22", "Fleetless rescues go to the nearest printing hub, not the nearest fleet home (Joe: a negative energy conduit stranded at SOL was taken to Miner_9's belt at ALPHARDAN, 0.3 ly nearer than the SOLARES hub). A covered home without a hub is used only when no hub is covered."),
    ("1.531.1", "2026-11-22", "Print what's missing stays within the supply range (Joe: Chaser_2's cargo freighters were queued at ISOLITHOR). With no autofactory at home, the button took the first factory by device code anywhere; it now skips factories beyond the supply range (at most the 1728 ly sector range) and picks the nearest system."),
    ("1.531.0", "2026-11-22", "Fleets away from home gather and go home together (Joe: Surveyor 9 waited for its loadout in its old home while its members were elsewhere). A new home starts a move together even after a stopped mission; an idle survey or mining fleet whose members sit away from home starts a relocation from where they are (auto-scout checks hourly, Back to station at once)."),
    ("1.529.1", "2026-11-22", "Consolidation fix (Joe: stock was printed again). The wanted trade controllers dropped to 8 at the start, so Loadouts let go of 6 shops that still listed and their 19 types looked unlisted. Wanted controllers now drop only once consolidation is over, and a controller at the shop spot that left the post while still listing rejoins it, after which consolidation carries on and moves its listings."),
    ("1.530.0", "2026-11-22", "Tags & controllers check: rows that never resolved now fix themselves or say what they wait for. "
     "The loadout pass drops a to: tag from a relay or beacon already working in that system (relays at VALRETHIEL, "
     "VELFAROM, LARPHLLAO and ZANHERAR, a beacon at SHINGSSA), fleet tags naming no fleet, extra fleet tags (the first "
     "stays) and to:/at: tags that aren't locations. A member away from home that a running delivery job is bringing "
     "back counts as handled (Miner_9's kit at MARKOB). Devices out of comms range, with no known position or on a running "
     "job are shown as waiting, not as open problems. The open rows are kept for the diagnostics connector (loadout_audit)."),
    ("1.529.0", "2026-11-22", "Consolidate trade controllers (Joe: they hold 10 trades now, not 5). A trade post card has Consolidate shops: the lowest-numbered shops needed (one per 10 stocked types) stay, every listing on another shop is taken down and listed again on one of them straight away (12 per pass, every 5 minutes, until done; Stop consolidating halts it), the fleet wants only the shops it needs, and each emptied controller closes its shop and leaves the fleet as a spare."),
    ("1.528.0", "2026-11-21", "Information beacons (game v4.1.0, Joe): Activity › Info beacons lists yours with description, broadcast switch and comments (delete as owner), other players' beacons found by device scans, and comments on yours; the same card shows on a beacon's device page and the System page shows broadcasts. device.commented raises an info notification. Reviewed game releases 4.0.0 to 4.1.0 and refreshed openapi.json."),
    ("1.527.0", "2026-11-21", "Logistics carriers without a replicant (Joe): with Needs an active replicant aboard, an idle carrier with an empty cradle fetches a spare matrix at the start of every carrier assignment, before it gets other work, instead of only when the 15-minute check caught it idle (the empty heaven vessels were always busy then). The card now says when empty carriers are busy instead of claiming every carrier has a replicant."),
    ("1.526.0", "2026-11-21", "Rock chasers (Joe): auto launch waits until the last launched rock is cleared (the rigs are done with it and its pile is all shipped) or its evacuation hour has come, instead of until it's gone. A launched rock not mined yet still holds the next launch."),
    ("1.525.0", "2026-11-21", "Rock chasers (Joe): when the fleet moves on to a new rock, its freighters first clear the pile left on the old one (until that rock's evacuation hour), then shuttle from the new one. Chaser_1 went to RENGRELOR-OBJ-5 and about 3,400 units on OBJ-4 were lost at its impact."),
    ("1.524.0", "2026-11-21", "Logistics never goes to a rock (Joe): an asteroid's location (STAR-OBJ-n, -KUIPER-n, -OORT-n) is no longer a pick-up for any request, including the pre-impact evacuation and piles the asteroid mining rule leaves; carriers coming from afar could arrive after the impact. A rock chaser's own freighters ship its pile; anything left at the evacuation hour stays."),
    ("1.523.0", "2026-11-21", "Rock chasers (Joe): once the rigs leave a rock, the fleet's transport controller keeps shuttling the pile left there to the drop until the evacuation hour; only then does logistics take over. Before, the shuttle stopped with the rigs and the pile sat (RENGRELOR-OBJ-4, Chaser_1). Reverts 1.521.0, which had logistics haul such piles at once."),
    ("1.522.0", "2026-11-21", "Stranded devices get rescued. A rescue waiting over a day goes first (priority 0, any free carrier), so it no longer starves behind routine deliveries (7 heaven vessels waited from Nov 18 with 222 requests ahead). Devices reserved for a contract or bound for another system are no longer skipped forever: out of range, they wait a day for their delivery (listed as reserved on Fleets › Logistics), then are rescued like the rest."),
    ("1.521.0", "2026-11-21", "Asteroids: a stockpile left on a rock headed for impact is hauled out by logistics as soon as it's seen, not only while rigs mine it or in the last hour. Once Chaser_1's rigs left RENGRELOR-OBJ-4, the rest of its pile (621 volatiles, 360 silicates, 354 carbon not yet on a carrier) waited 4 hours for the evacuation hour."),
    ("1.520.0", "2026-11-20", "Alert review. Dark relay wake trips no longer try to stow deep space relay stations (the game refuses: a heaven vessel went to DALLORAL three times for nothing): a station rides attached on a carrier that can tow it, and a matrix container riding a carrier counts as its replicant. A relay run looking for an L4/L5 point now scans with the replicant riding the carrier, or uses a saved scan (07B7A647's 17-relay run stopped five times with \"no L4/L5 point known\"). A terraform device you switch off no longer raises a Needs you error when the game answers before the command is logged. Asteroid impacts no longer notify (feed and Defence keep them; lost devices still do), and a belt viability note for a belt with no miners, or one a relocating mining fleet works, is logged only."),
    ("1.519.0", "2026-11-20", "Galaxy map › markers (Joe): paste a list of systems (designations, names, or body and spot codes) and mark them for now (a bright green ring on each, gone on reload) or save markers on the server with a shape (circle, ring, square, diamond, triangle, star, cross, flag, pin), a color and a note. Markers keep their size at any distance, draw over everything, and hovering or clicking one picks its system before any star nearby. Saved markers are listed with a remove button each, have their own checkbox under layers, and show on the desktop wallpaper."),
    ("1.518.0", "2026-11-20", "The galaxy map and the desktop wallpaper load fast after a deploy (Joe): each map answer is kept on disk beside the database and encoded once, and an older answer is shown at once while a single rebuild runs in the background (before, every map request after a restart waited 30-45 s for a fresh build, and the wallpaper's first load could run past the proxy's 60 s). The map's first load now tries again (15 s, doubling to 5 min) instead of leaving the wallpaper blank for good."),
    ("1.517.0", "2026-11-20", "One app print queue per spot for every general factory (Joe): autofactories, orbital foundries and structural fabricators at the same location now share it (before, only printers of the same type did), and the epitaxy printers there share their own. Blueprints › Print queues shows each shared queue as one card. When a kind of printer refuses a print, you get a notification naming the printer, the print and the game's answer; that kind isn't offered that print type again, and its kept prints of that type go to another kind of printer at the spot (or stay in the app queue if there's none). Busy, queue-full, locked and missing-resource answers don't count as refusals."),
    ("1.516.0", "2026-11-20", "Dashboard › Print queues shows a line per shared queue (Joe): all the factories at a location together and all the epitaxy printers there together, each the total of prints queued (the app's queue plus the game queues, quantities counted). Vessels aren't counted. The history of the new lines starts now; the old per-printer lines are gone."),
    ("1.515.0", "2026-11-20", "Rock chaser propulsors slow a launched rock until every priority material (the nearest hub's three lowest resources) is mined and picked up from the rock, or until 1.5 h before the impact, when the evacuation takes over, whichever comes first (Joe). Then they switch off and fly to the drop, and the rigs use whatever time is left for the rest."),
    ("1.514.0", "2026-11-20", "Rock chaser propulsors stop pushing a rock once the fleet is done with it (live: Chaser_1's four propulsors kept pushing RENGRELOR-OBJ-2 after it was mined out). They switch off and fly to the drop like any other member left at a rock. Confirmed live that the decrease direction lengthens a launched rock's flight: four propulsors moved RENGRELOR-OBJ-2's ETA about 4 h later."),
    ("1.513.0", "2026-11-20", "Dashboard › Hub stockpiles (Joe): a chart per printing hub (each receiving hub fleet's home, SOLARES, FALQUORYX …) with a line per resource, counting only the stockpiles where its autofactories work (spare printers left out; a hub with none counts its drop point). The title names the hub fleet and those locations. Saved with each inventory poll from this version on, so no extra game reads; the history starts now. 2d / 7d / 30d like the other charts."),
    ("1.512.0", "2026-11-20", "Fleets › Production (Joe): what each mining and rock chaser fleet mined in the last 24 h, 7 and 30 days, units per hour, drones and rigs mining now, and for the chosen window the split by resource, location and day. Devices an AMI controller runs send no mining amounts, so output is measured as the pile gains where each fleet's devices mine (every inventory poll, shared by devices mining there, a rig counting 1.5), from this version on; the game's own mining.stopped totals of the last 30 days show beside it."),
    ("1.511.0", "2026-11-20", "Logistics matches the carrier to the pile (Joe: a hauler shouldn't take a bit of a 500-unit pile and a freighter go there later). A ship with room for at least half the load goes before a smaller one, however near; before, the nearest went first, so a hauler at the pile took 80 and a freighter fetched the rest on another trip. When only small carriers are free and a big enough one is busy, the request waits for it (the Logistics page says so); urgent requests still take any carrier at once."),
    ("1.510.0", "2026-11-20", "Recalling a terraformer fleet works (Joe: Terraformer 1 at ALPHERAG-3, nothing compacted or moved). Recall now and Recall after task now run the fleet's own Return home: the planet is unassigned, the terraform devices switch off, modular ones compact, everyone boards the carriers and they fly to the home system. The general recall used to hold the fleet, which stopped the terraformer pass that knows how to pack it, and asked one carrier to attach everything as it stood. Recall after task lets a running trip finish first. The card shows recalling until it is home; assign a planet to send it out again."),
    ("1.509.0", "2026-11-20", "BobNet: news about another planet or station is no longer grayed as a repeat (Joe: Riker's ALPHERAG-3 / SPACE-STATION-007 settlement line matched the ALKALAROPS-3 / SPACE-STATION-001 one from 11-18). The repeat check keeps planet codes (STAR-n) and SPACE-STATION-n names; stars, other locations, device codes and numbers still count as the same line. The first-seen list is rebuilt once."),
    ("1.508.0", "2026-11-20", "Departures wait for devices still compacting (Joe): any trip that moves a modular device mid-compaction first waits for it to finish (device.compacted) before anything leaves, so a fleet no longer sets off without it or asks to attach it too early. Evacuations never wait: a modular device that can fly cruises to safety as it is, without compacting first or unfurling after."),
    ("1.507.0", "2026-11-20", "Atmospheric regulators attach again (Joe: Terraformer 1 left regulator D1E96D13 at ALKALAROPS-3). On 11-18 it was asked to attach while still compacting; the game refused (\"Cannot attach a large device\") and the app learned that regulators never attach, so the trip to ALPHERAG-3 found no seat for it. A refusal for a modular device no longer teaches anything (it attaches once compacted), and modular types learned that way are forgotten at start; the regulator now waits at ALKALAROPS-3 for logistics."),
    ("1.506.0", "2026-11-20", "Terraformer: no more false Left behind lists (Joe, Terraformer 1 at ALPHERAG-3). The 16 devices it listed rode the second carrier and were unloaded at the planet; the pass right after the trip read a device list from before the unloading and recorded them as left behind, and nothing ever cleared that line. Now the next trip waits for a device list read after the last one ended, the line drops each device once it is at work on the planet, and members still aboard a fleet carrier that is already at the planet are unloaded there."),
    ("1.505.0", "2026-11-20", "Rock chasers wait at the Kuiper belt and slow the rocks they launch (Joe). Between rocks, everything but the haulers and AMI controllers (they run the supply ferry from the drop) gathers at the home system's Kuiper belt, so the sensor array sweeps it and the vector charge is ready close to the launch. Live: Chaser_1's sensor array sat attached to a carrier at RENGRELOR-3-L4 and hadn't searched since 11-19 03:17. For home-system rocks the sensor array and vector charge stay behind at the belt. New option slow launched rocks (on): the fleet's propulsors fly to a rock it launched and push on its speed (decrease first, never diversion) for more mining time; if the ETA moves earlier they switch to increase, and stop if that does too. Trajectory deflectors only change the approach angle (the terraform effect), so the chaser leaves them alone. Spares for a short fleet now go to the home drop."),
    ("1.504.1", "2026-11-20", "Megastructure contributions anticipate the owner rule (Joe, Delta gate): devices owned by a replicant that isn't at the structure are first handed to one of yours that is (change_owner), on the Contribute button and in scheduled deliveries, which now check every minute so the delivering carrier's replicant is still there; with none of yours there the order says so."),
    ("1.504.0", "2026-11-20", "Scheduled megastructure deliveries (Joe): a megastructure's page (e.g. Frontier Assembly at LAOWAOI-OBJ-2) has Schedule a delivery: pick the device types and an amount each (blank: all it still needs), optionally print what no spare covers. Logistics brings spares nearest first within the sector range and contributes them on arrival until the amount is given or the structure is complete; Pause, Resume and Remove on the location page and on Megastructures, which lists every scheduled delivery."),
    ("1.503.0", "2026-11-20", "Fleet missions and other automated jobs the app starts on its own count against the sector range too (Joe): before, any job marked forced skipped the check, so a fleet mission could still be sent on a trip of days. Only command chains you start yourself (and steps you allowed to go far) skip it now; a forced job's trip of unknown length still goes, as before."),
    ("1.502.0", "2026-11-20", "The one-way Delta gate is for trips you send yourself (Joe): a new season rescan sent Delta Logistics' 6AA05D44 from ARADRAXIS through the gate to CENIX, about 10 days from home, because the sector range measured only the gate's short way out. Automated trips no longer take the gate, so a trip out of the Delta sector is measured the long way and refused; the travel form and command chains still offer it. Sector-range refusals from before the gate opened count again, and the season rescan scouts only fleet homes within the sector range of its carrier."),
    ("1.501.0", "2026-11-19", "Orbital foundries count as factories everywhere (Joe): bootstrap compounds, splitting a batch over the factories at one spot, the print planner and the Terraforming page's factory systems now take any general factory, not only devices named autofactory. Decommissioning to learn a blueprint still goes to an autofactory (the game docs name only those)."),
    ("1.500.0", "2026-11-19", "Wards stay out of systems with a hub, anyone's, or a space station (Joe): the game refuses them there (\"Cannot activate a ward in a system with a hub\", ALKALAROPS beside New Havana Station). Systems/Prospects add ward refuses such a system, an open ward order there is dropped and its ward marked spare, fleets set their ward down without switching it on, bootstraps don't ask for one, and a refusal from the game teaches the app any other such system."),
    ("1.498.2", "2026-11-19", "Ward, relay, station and beacon orders take spares and printers only within the sector range (1728 ly), above every other choice (Joe): before, a supply range of 0 (any) or a factory or star with no catalog position slipped past the limit."),
    ("1.499.0", "2026-11-19", "Print queues (Joe): Next up no longer repeats a print waiting for resources, which the panel already shows as the current one (9E13498F showed its one orbital foundry twice), and the time left no longer counts it twice. Each game queue now holds the current print and one more (two before), so everything else waits in the app's queue where any factory at the spot can take it."),
    ("1.498.1", "2026-11-19", "Relay targets list the whole chain while it's on order (Joe asked what New relays meant): before, the next check counted its own orders as up and the row emptied. The column is now To deploy: systems on the chain still without a working relay, ordered or not."),
    ("1.498.0", "2026-11-19", "Relay target prints get their own priority, just ahead of the relay rollout's (Joe): tagged relaytarget, shown as 'relay target' in print queues. A rollout order a target's chain shares is marked the target's and its prints still in the app's queue move up; still one order per system."),
    ("1.497.1", "2026-11-19", "Deep space relay stations only where they pay (Joe): relay target chains and suggested bridges count a station as five relays, so they use one only where it saves five relays or more; otherwise plain relays. Hubs are never ordered to span gaps; the rollout already gives a station only to a system no relay chain reaches."),
    ("1.497.0", "2026-11-19", "Relay targets on Map › Relays (Joe): name a system you visit often and the app orders a relay in every system on the shortest chain linking it to one of your relay networks with a hub (fewest new relays; systems on order count as up, so targets share chains), so it needs no replicant there. Checked every few minutes; dropped orders and broken links are ordered again until you remove the target."),
    ("1.496.0", "2026-11-19", "Spare carriers are no longer borrowed (Joe): device moves use only logistics carriers and a fleet's own carriers, so fleetless spares gather at the nearest hub for you to assign. A new Fleets setting, Borrow spare (fleetless) carriers for device moves, brings back the old behavior. Logistics fleet cards get a release after its run box per member: it leaves the fleet at once so no new run picks it, finishes the run it's on, and is tagged spare to gather at a hub; the fleet then wants one fewer of its type."),
    ("1.495.0", "2026-11-19", "Needs an active replicant aboard works per carrier on logistics fleets (Joe): each idle logistics carrier with an empty cradle, a heaven vessel or a matrix container riding on a mobile fleet or surge platform, fetches the nearest filled matrix tagged spare within the supply range and stows it in the cradle, so it can escort trips beyond the relay network. One spare per cradle; the fleet card shows what it did. Other fleets keep the fleet-wide check."),
    ("1.494.0", "2026-11-19", "Carriers without a replicant no longer follow a roaming replicant out of the relay network (Joe: spare heaven vessels carrying relays were stranded). A system off the network counted as covered while any replicant was in it, so empty vessels flew relays after Surveyor 2's vessel into ALIFMBES, KELAANEL, ZALBOTH and others and were left out of range when it moved on. Device and material deliveries now count such a system only for a replicant that stays put (a stationed fleet at its home, or a fleetless one not in a job); survey, logistics and other moving replicants still keep their relay network active."),
    ("1.493.0", "2026-11-19", "Rock chasers mine less wanted resources only when nothing better is to be had (Joe): rigs on a rock with none of the stockpile's three lowest resources left move on as soon as another rock in reach holds one, instead of grinding out the leftovers."),
    ("1.492.0", "2026-11-19", "Rock chasers use the game docs' list of what each rock holds (Joe): ice volatiles, carbon, silicates; rock silicates, structural, rares; carbonaceous carbon, volatiles, silicates, rares; metallic structural, conductive, rares. Mixed rocks hold three random resources, so they rank after the matching ones. Between rocks that hold the wanted resource, the bigger one goes first, for launches and for mining targets (Joe: larger rocks hold more)."),
    ("1.491.0", "2026-11-19", "Terraforming consoles stop undoing your settings (Joe): a commanded switch or setting stays dotted until a device read shows the game agrees (up to 15 minutes, was a flat 2), and a console redraw asked for before you changed a control is thrown away instead of putting the old value back over your change."),
    ("1.490.0", "2026-11-19", "Rock chasers run on their own (Joe: launch Kuiper objects that provide what the nearest stockpile is low on, mine other resources when idle, and keep them in vector charges). New option follow the stockpile, on by default: rigs mine what the nearest printing hub holds least of first, then everything else; auto launch picks the marked object whose composition holds one of the hub's three lowest resources and keeps one launched rock in flight at a time. Rock compositions are learned from tracked rocks (kv rock_yields). A chaser short of a device, such as the vector charge a launch used up, gets the nearest spare by logistics, and it joins on arrival (the loadout pass never filled unstationed chasers). Idle members left at a rock the fleet isn't working fly to its drop spot at once, loading the rock's pile first (freighter 2CBD7A06 sat at RENGRELOR-OBJ-1 before its impact). The chaser card shows each step of the process: search, marked, launch, inbound rock with its ETA, mine, ship, resupply."),
    ("1.489.0", "2026-11-19", "Prospector tours fill gaps from home outward (Joe: the tours left big unprospected holes inside the relay network). The next star used to be the emptiest neighborhood, which kept sending prospectors to the frontier. Now stars in open ground (over 5 ly from every star prospected from or another prospector's) come first, the innermost 10 ly shell around home first, and in a shell the biggest gap first, so coverage grows as a dense sphere."),
    ("1.488.0", "2026-11-18", "Dashboard › Stockpiles draws every resource on one chart with a shared scale (Joe), so the piles compare at a glance. Each resource keeps its color; the key lists each total, its change over the period and any amount in transit."),
    ("1.487.0", "2026-11-18", "Resonance barges print on epitaxy printers (Joe: they are grown by epitaxial deposition). Prints of resonance_barge go only to printers with the epitaxy feature, like exotic blueprints: loadouts send them there, the app's queue keeps them off general printers, and the Blueprints page lists the barge on the Epitaxy printers card."),
    ("1.486.0", "2026-11-18", "Server start fixed (Joe): the manager waited at most about 2 to 10 minutes for a user's server to answer its health check, then gave up while the server kept running, so it stayed starting for good and every page went to the walkthrough (403 on /_tenant/route). A server busy from its first passes on a large database answered too late. The manager now keeps checking, with a 10 s timeout, for as long as the server runs."),
    ("1.485.0", "2026-11-18", "Server load (Joe): the galaxy map no longer rebuilds without pause. Every open map tab asked for the map overlay on each device event, at most every 5 s, while one build took 30-45 s on a busy server (92 asks in one perf window), so the event loop was always busy and engine passes stretched to 2 minutes. A map answer is now reused for 20 s (overlay), 60 s (all) or 120 s (stars), and at least three times as long as it took to build; while a rebuild runs, callers get the last answer at once."),
    ("1.484.0", "2026-11-18", "Terraformer trips (Joe): the fleet's other carriers board and leave before the carrier with the replicant starts picking up, so none waits behind in a system that goes dark once the replicant has gone."),
    ("1.483.0", "2026-11-18", "Terraforming consoles fixed (Joe): a console stopped redrawing after you clicked a switch in it, since the switch kept focus; now only an open menu or a dragged slider holds it back, so the planet's values move every 20 s too. The devices read keeps only answers at the world, and falls back to the fleets' tags there if the game ignores the location filter (what each read got is in kv location_reads)."),
    ("1.482.0", "2026-11-18", "Crystal synthesis labs take prints from the app's queue (Joe): they have no print queue (queue_size 0), and the game answered Printer is busy to every crystal_seed x2 or x3 the feeder sent, idle as 1476F94F, 16BAE50B and 22A8CE35 were. Printers without a queue now get one print at a time, the best kept one, only while they hold none. Rock diversion prints no longer go to a printer that can't make the propulsor (a lab got one)."),
    ("1.481.0", "2026-11-18", "Terraforming consoles stay current (Joe): while the page is open and the tab shown, each world's console redraws every 20 s and reads that world's devices from the game with the device list's location filter (one read per world, at most once every 18 s however many tabs are open), so statuses, settings and capacity are seconds old instead of up to 4 minutes. The console header shows when its devices were read."),
    ("1.480.0", "2026-11-18", "Terraformer trips fixed (Joe): members that don't fit the carrier with the replicant now board the fleet's other carriers where they stand, and those fly along. Before, Terraformer 1 left ADHARA-2 for ALKALAROPS-3 on one mobile fleet, leaving 11 members and the empty second carrier behind, out of reach once the replicant had gone."),
    ("1.479.0", "2026-11-18", "Megastructure Contribute card fixed (Joe): it reads the game's current fields (title, progress percentage, current and required per type), so the Delta wormhole gate shows 0 of 256 crystal seeds instead of blanks, lists devices the location reports even when the device list lags, and has an all box to tick every eligible device."),
    ("1.478.0", "2026-11-18", "Wormhole trips fixed (Joe): the gate lands in TWAFFY, so the game refuses TWAFFY as a waypoint after it (\"Loop detected: already at TWAFFY\"). Trips through the DELTA gate no longer name the far star, a trip that could take the gate is never routed by a hub instead (86C7569E went DELTA-OBJ-2 to TWAFFY, out to LLYRHAWR and back), and a device already at the gate also tries naming only the far side."),
    ("1.477.0", "2026-11-17", "Galaxy map: *Only systems with* under layers keeps just the systems with the ticked features (space stations, megastructures, scan tags, life, hubs, your relays / wards / beacons / devices, fleet homes, trade posts; any or all), remembered per browser."),
    ("1.476.0", "2026-11-17", "Prints a station deploy job needs jump the print queue (priority \"station job\", behind only prints you queue by hand; tag stationjob), and the materials for them are urgent logistics."),
    ("1.475.0", "2026-11-17", "Station jobs are urgent logistics (Joe: they must be done within 24 hours). The resources a job the runner works needs go at priority 0, right after evacuations and ahead of Sol trades, soonest deadline first, with every carrier instead of the deals lane; the devices a deploy or courier job needs pinned at its location are urgent device moves. The request shows the job's deadline."),
    ("1.474.0", "2026-11-17", "First season 4 patch: a partial asteroid diversion counts as an impact (the game moved them all to impacted; the removed diversion.partial event is gone from the notifications), AMI trade controllers hold 10 listings (was 5), so trade posts need half the shops, and a wormhole transit leg takes no time on the maps. Live API spec unchanged apart from enum order."),
    ("1.473.0", "2026-11-17", "Fewer game reads (about 57 a minute, peaks of 88). The device list is read every 3 minutes "
     "instead of 2 (53 pages at 2,650 devices; Joe). Print-queue panels (Blueprints, device pages) redraw from the cached "
     "list with the app's queue as it is now, instead of one read per factory each minute; commands there still read "
     "the game. An arrival puts the event's location on the cached device (unconfirmed until the next list) instead "
     "of reading it. Trade posts re-read a shop's listings only after a trade event names it, or every 30 minutes. "
     "Replicant details every 30 minutes unless they move (POLL_REPLICANT). A device's permissions are kept 10 minutes."),
    ("1.472.0", "2026-11-17", "Terraformers: a fleet whose monitor left the planet's system (evacuated before an impact) "
     "flies back with everyone, its other carriers too, instead of waiting for stragglers; assigning a planet again "
     "clears an earlier Return home."),
    ("1.471.0", "2026-11-17", "Print queue: a printer that can't print now (compacted, aboard, in flight, or itself a "
     "contract's goods) gets no new prints, and the prints the app kept for it go to a working printer of its type at "
     "its spot (two contract prints sat on a compacted SOLARES autofactory)."),
    ("1.470.0", "2026-11-17", "Missing blueprints: an Autobuy tick per type buys one when Riker's shop lists it (his "
     "listing read hourly while anything is ticked; one unit approved for logistics; skipped while you own one)."),
    ("1.469.0", "2026-11-17", "Print queue: contract and trade prints rank behind fleet prints and ahead of stock and "
               "the relay rollout (relays for a contract too). Components rank just ahead of the print they go into "
               "(a prio: tag) instead of ahead of everything but hand prints."),
    ("1.468.0", "2026-11-17", "Contracts: approved and pre-approved contracts deliver the devices they ask for on their "
               "own, spares first and prints for the rest, with no Deliver devices or Authorize printing step (Stop "
               "delivering devices still holds one back). A contract with several options uses the one that draws "
               "least on what you're low on: share of account-wide stock, spares counted first."),
    ("1.467.0", "2026-11-17", "Print queues: factories at one spot still share the app's queue, but a factory takes a "
               "neighbor's print only once that neighbor's game queue is full. Before, the first factories fed took "
               "everything: 10 matrices planned 2 per autofactory went 4/4/2/0/0."),
    ("1.466.0", "2026-11-17", "Blueprints: the name filter also searches the full description, and a live redraw of the "
               "list keeps the filter and hide vessels (before, every redraw showed all rows again); while a plan has "
               "quantities the Plan and list cards are left alone. Pages can hold a live card with data-live-hold."),
    ("1.465.0", "2026-11-17", "Blueprints › Print queues: each factory group has Clear app queue (every print waiting in the "
               "shared app queue) and Clear game queues too (also the game's waiting prints; the running one carries on), "
               "with a confirm. The loadout, relay, ward and beacon orders behind the cleared prints are dropped and the relay "
               "rollout counts those systems as skipped, so nothing prints them straight back."),
    ("1.464.0", "2026-11-17", "Fleets: the Supplied from setting is gone with the Materials column. Every fleet's prints "
     "and borrowed carriers now stay within the supply range (Fleets › settings)."),
    ("1.463.0", "2026-11-17", "Three fixes from a live health check. Surge plates and other attach-only carriers are no "
     "longer handed a device type the game won't attach (vector charge 0BAC6062 for SOL_Trader was refused 'Cannot attach "
     "a large device' nine times since 04:12, though the type was already learned). Auto-surveys skip moons that don't "
     "exist: a planet's moon count is an estimate until it's scanned, so CHAOPHRA surveys flew to CHAOPHRA-6-39 and -3-1 "
     "('No moon at this location') and stopped after three refusals, three times in three minutes; such a moon is now "
     "marked surveyed and its scan skipped. Auto-relocating mining fleets no longer pick a home any fleet left as dry in the "
     "last 24 h, or one marked as having nothing to mine (Miner_3 went GYREPHIX → ANOAAIEON → GYREPHIX, judged dry each "
     "time, its members strewn over both; Miner_6 took ALPHARDAN hours after Miner_5 left it dry)."),
    ("1.462.0", "2026-11-17", "Device list: read up to 200 pages (10,000 devices) instead of 40. The account passed 2,000 "
     "devices, so every newer device, such as fresh prints for the trade post or the relay rollout, was missing from the "
     "list and was printed again. A list cut short by the cap is now treated as partial."),
    ("1.461.0", "2026-11-17", "Wormhole: automated and planned trips leaving the Delta sector go through the DELTA gate "
     "(DELTA-OBJ-2, one way to TWAFFY) when the game's preview says it's faster, so they fit the sector range; "
     "sector-range refusals from before the gate opened no longer block those legs."),
    ("1.460.0", "2026-11-17", "Trade posts: a listing's overage (stock beyond the number to keep on hand) stays for sale "
     "but counts as a spare for fleets. A fleet short of that type claims it before printing; the trade post delists, "
     "hands the claimed devices to the fleet for delivery and lists the rest again once they have left."),
    ("1.459.0", "2026-11-17", "Contract and trade post supply: a device printed earlier and sold or escrowed since no "
     "longer counts as the result of a newer print order, so each restock is printed once (SOL_Trader types were printed "
     "twice, five minutes apart). Prints are stamped when first seen."),
    ("1.458.0", "2026-11-17", "Trade posts: stock released to spare no longer counts as on its way (40 SOL_Trader types "
     "sat at supplying while their old devices were spares elsewhere); tagged stock pinned nowhere is pinned to the shop "
     "again, extras go spare; component parts never count as stock. An idle spare or untagged device of a stocked type at "
     "the shop joins the listing's escrow instead of blocking it; the post's own controller and relay types are never "
     "listed or supplied (the escrow could take a shop)."),
    ("1.457.0", "2026-11-17", "Terraformers at work get new devices at their planet like a stationed fleet at home: what no "
     "spare covers is printed on the autofactories nearest the planet, tagged for the fleet, and logistics brings it there. "
     "Follows Fleets › settings Print what spares can't cover."),
    ("1.456.0", "2026-11-17", "Fleets: a mining fleet whose home changes now moves together like a survey fleet when its "
     "carriers seat everyone: members in other systems are collected, everyone boards, then it leaves. Without enough "
     "seats it still moves piecemeal. Auto-relocate picks no new home while such a move is under way."),
    ("1.455.0", "2026-11-17", "Fleets: receiving is automatic. Hub fleets (stationed, with a system hub in the loadout, "
     "or a bootstrap's hub) take materials in and no other fleet does, marked hub on the overview. The Materials column "
     "and its receiving selection are gone; fleets already supplying the nearest hub keep doing so. Recall sends an "
     "unstationed fleet to the nearest hub fleet's home, never to a mining fleet's home."),
    ("1.454.0", "2026-11-17", "Impact evacuation: a terraform monitor's report of an incoming asteroid now tracks it, with "
     "the world as a place it strikes (ADHARA-OBJ-3 showed only in Terraformer 1's report at ADHARA-2; nothing tracked it). "
     "Up to 12 hours ahead, fleetless devices there that can't fly are pinned to a safe spot so logistics takes them away; "
     "an AMI device flying out drops its directive first (a patrolling service bot)."),
    ("1.453.0", "2026-11-17", "Auto-relocate (Joe): a mining fleet's home isn't judged dry until at least half its "
     "miners have reached it; until then the fleet's path note says it's waiting for the fleet to arrive (Delta Miner 2 "
     "moved home four times in a day, each new home marked dry before its devices got there). A ward still counts at once."),
    ("1.452.0", "2026-11-17", "Terraforming › Dropping rocks trimmed (Joe): your rocks first with impact time in your time zone "
     "(the game's naive times were read as UTC), countdown and state (in flight, struck, diverted, impact time passed; hidden "
     "two days after impact); one row per system with charges ready at a Kuiper spot, propulsors, deflectors, one Detect "
     "button and Kuiper objects; direction settings only for tools at your rocks or a Kuiper spot instead of every idle "
     "propulsor and charge (about 100 rows live); the how-to folds away."),
    ("1.451.0", "2026-11-17", "Auto-relocate (Joe): a mining fleet never picks a next home beyond the sector range from "
     "where its devices are (a trip the job runner already refused, or a charted and an uncharted star). A home picked "
     "earlier that is out of range goes back to the home before it, which then picks again (Delta Miner 2 had moved "
     "ANSYRA → ASELOLUSP, 180 h of surge away, and every trip there was refused)."),
    ("1.450.2", "2026-11-17", "Recall (Joe): a terraformer fleet comes back to its home, not the nearest receiving point "
     "(Terraformer 1 at ADHARA would have gone to ASELOLUSP, Delta Miner 2's station)."),
    ("1.450.1", "2026-11-17", "Fleets stage error fixed (Joe): \"engine stage run_fleets failed: IndexError\" came from Chaser_1, which had a mission started from the New mission form. Rock chaser, prospector and trade post fleets take no missions (their own pass runs them), so the mission had no phases and broke the whole fleets stage every tick. Such a mission now just ends, and the form is gone from those fleets' cards (the server refuses it too)."),
    ("1.450.0", "2026-11-17", "Away owner handled for you (Joe): when a device command you send gets \"Replicant must be at the device location\", the app hands the device to a replicant that is at it (change_owner) and sends the command again, and says so. With no replicant there it names the owner and where it is. Devices hosting a replicant are never handed over."),
    ("1.449.0", "2026-11-17", "Crystal seeds (Joe): activate kept failing with \"Replicant must be at the device location\". The game wants the device's own replicant there: the 4 seeds at DELTA-OBJ-2 belong to Augustin (at FALQUORYX), and Rufus being at DELTA doesn't count. When a device command gets that answer, the result now names the owner, where it is, and the replicants at the device to hand it to with change_owner."),
    ("1.448.0", "2026-11-17", "Terraforming console (Joe): the Drift line shows the planet's own pull per tick next to the "
     "game's word, estimated from the last 10 reports (the change per tick minus what the devices and active couplings "
     "add); none for a value pinned at 0 or 100 or held by the regulator."),
    ("1.447.1", "2026-11-16", "Print what's missing (Joe): a terraformer's spares already on their way by logistics count, so "
     "they aren't printed again."),
    ("1.447.0", "2026-11-16", "Terraformer fleets (Joe): a fleet at work also takes untagged idle devices for its shortfall "
     "(three thermal lances sat untagged at FALQUORYX-BELT-1), and its Upkeep line says why a type stays short: beyond "
     "the supply range (Fleets › settings) or none free."),
    ("1.446.0", "2026-11-16", "Print what's missing on a fleet takes idle spares first (the same as Fill from spares) and prints only what they can't cover; spares already on their way to the fleet count too (Joe: Chaser_1 needed three cargo freighters)."),
    ("1.445.0", "2026-11-16", "Terraformer fleets (Joe): prints queued for a terraformer beyond its loadout come off their "
     "queues (members count first, then spares on their way), a spare sent for that is no longer needed is made spare "
     "again, and deliveries pinned to an earlier planet are sent on to the new one."),
    ("1.444.0", "2026-11-16", "Print queues (Joe): relays printed for the relay rollout are tagged rollout and wait behind "
     "every other print, stock included; relays ordered by hand or for bridges, beacons and wards keep their place. "
     "Rollout relay prints already waiting in the app's queue are moved to the back."),
    ("1.443.0", "2026-11-16", "Terraformer fleets (Joe): a fleet given a new planet while away takes everyone from the old one "
     "straight there instead of waiting for its full loadout, and Fill from spares or matrix pickup never send its carrier "
     "off while it is out of its home system (Terraformer 1's carrier flew to SOLARES for a regulator and left its devices "
     "at ALAYEBASAN-4); what it lacks follows by logistics."),
    ("1.442.1", "2026-11-16", "Freighters no longer wait at a rock that is about to strike (live: Chaser_1 lost 661BF2A6, "
     "7C59FC44 and 7FB319CA when RENGRELOR-OBJ-1 hit). A transport controller whose directive collects or delivers at a "
     "doomed location has it cleared before the impact, so evacuation can move its freighters. Supply ferries never pick up "
     "at an asteroid's own location, and rock chasers never take a rock as their drop. When a chaser stops mining, its "
     "freighters at the rock fly to the local drop as the shuttle is cleared; the supply ferry then takes the pile to the hub (Joe)."),
    ("1.442.0", "2026-11-16", "Dashboard While you were away card (Joe): trimmed to what matters. Needs you lists only unread "
     "error notifications since your visit began (the bell's filter: no switch-offs you sent, no warnings the automations "
     "handle), repeats folded into one line with a count; Worth knowing lists notable results (events completed, trades, "
     "discoveries, story), also folded. New blueprints, prints, XP and the 8 biggest stockpile changes stay. Arrivals, scans, "
     "directives, switch-ons, mined/delivered totals, game alerts and AMI digests moved to the full /digest page."),
    ("1.441.2", "2026-11-16", "Relays page (Joe): the Live links card is gone, with its per-relay check route. The Console "
     "preset for GET /devices/{relay}/network stays."),
    ("1.441.1", "2026-11-16", "Rock chasers (Joe): while the rigs mine a rock, the fleet's AMI transport controller adopts every "
     "fleet freighter in the system and shuttles rock to the best drop (shortest trip, never the impact target); when the "
     "fleet stops mining the shuttle is cleared and the supply ferry takes the drop's pile to the nearest hub. Unverified "
     "live: a shuttle collecting at an asteroid."),
    ("1.441.0", "2026-11-16", "Needs you holds only what needs you. A terraform device you (or an automation) switched off "
     "no longer raises an error; only one the game switches off does. Terraform anomalies (solar flares, toxic blooms, "
     "eruptions) are one warning each, from forecast to end, in plain words (Volcanic Eruption (dramatic) in 12 ticks). "
     "Mining rigs and drones held for a deal or a trade post's stock don't count as miners, so a system holding only those "
     "isn't 'nothing to mine'. A failing engine stage names the file and line, and the prospector's 'no star left' "
     "warning comes once instead of every minute."),
    ("1.440.8", "2026-11-16", "Rock chasers leave freighters under a fleet AMI controller to it (661BF2A6 ran Chaser_1's ferry "
     "RENGRELOR-3-L4 to SOLARES-BELT-1 while the app gave it rock trips too), and drop shipped piles where that ferry collects."),
    ("1.440.7", "2026-11-16", "Live redraws no longer copy a card into the Rules box (Joe: Blueprints showed a collapsed Details box holding the whole blueprint list). The Rules box loads after the page, so a live redraw paired it with the page's first untitled card and filled it with that card; it now stays out of live redraws on every page that has one."),
    ("1.440.6", "2026-11-16", "Rock chasers ship a rock's pile to the permanent spot (entry point, planet, L4/L5, belt) with the "
     "shortest trip from the rock, by the game's preview, picked once per rock (Joe). Never the impact target, its moons or "
     "its L-points, even when the card's drop names it."),
    ("1.440.5", "2026-11-16", "Rock chaser card: Save, Launch and Call off never sent anything (their answer had no place to go "
     "after the form, so the browser dropped the request). Fixed, and a test now checks every page for that mistake."),
    ("1.440.4", "2026-11-16", "A rock chaser with no target whose rigs are mining a rock still in flight takes that rock back "
     "(clears its skip): Chaser_1 had dropped RENGRELOR-OBJ-1 while its rigs mined it, so no shipping or timely leave."),
    ("1.440.3", "2026-11-16", "Rock chasers trust a finished arrival job: the cached device list still showed Chaser_1's rigs "
     "aboard after they had started mining at RENGRELOR-OBJ-1, so the pass sent them again and the repeat's Already mining "
     "would have dropped the rock for 6 h. Already mining now counts as done for any start_mining step."),
    ("1.440.2", "2026-11-16", "Rock chasers: card changes (mode, criteria, launch, drop) no longer wait for the engine's pass "
     "(up to ~2 min, so the save never came back and Chaser_1's hub mode was lost); while a pass runs they are queued and "
     "applied first thing on the next one, and the card shows them at once. A sensor array is taken to its system's Kuiper "
     "belt before it searches (Joe: detect only works there)."),
    ("1.440.1", "2026-11-16", "A rock you launch is tracked from the launch answer even when no hub in its system detects it "
     "(RENGRELOR-OBJ-1): defense reads it as yours and rock chasers can mine it."),
    ("1.440.0", "2026-11-16", "Fleets: a prospector fleet's card sets the prospecting tour radius (default 30 ly), "
     "one value per home shared by every prospector fleet based there (kv prospect_radii)."),
    ("1.439.4", "2026-11-16", "Every vector charge launch is kept as yours (launched_rocks), whichever form sent it, and "
     "earlier hand launches are backfilled once from the action log: RENGRELOR-OBJ-1, launched from the device command form, "
     "wasn't, so defense would have treated it as a threat. Live: detonate works from the Kuiper belt; an L4/L5 strike is refused, so the launch forms offer only planets and moons."),
    ("1.439.3", "2026-11-16", "Lost devices: a detonated vector charge (status launched) counts as used up "
     "(\"detonated: launched an asteroid\"), not lost, once it is out of sight."),
    ("1.439.2", "2026-11-16", "BobNet roll call: a shop location the opening already names isn't repeated before its "
     "trade controller codes (Joe)."),
    ("1.439.1", "2026-11-16", "Kuiper objects are launched from their belt: the game refuses travel to one (Invalid "
     "destination format), so they leave the travel spot list again. A vector charge deployed at STAR-KUIPER now gets the "
     "Launch form on Terraforming for every object there, rock chasers fly the charge to the belt, and the device command "
     "form has detonate (Kuiper object, strike). Unverified live that detonate works from the belt."),
    ("1.439.0", "2026-11-16", "Closed shops (Joe): an approved trade whose shop answers \"Trade controller is not "
     "active\" is held 6 h, then 12 h, then 24 h between tries instead of a new fulfil job and warning every few "
     "minutes (CF8D0EFF at MENKUNT-2-L4). The Shop page shows the hold beside the approval; changing the number tries now."),
    ("1.438.0", "2026-11-16", "BobNet roll call (Joe): the active relay at the trade post posts it unless you choose "
     "another poster, and it lists only the trade controller codes by location, not what they sell. The shop "
     "Announcement boxes warn that the game posts from a replicant's location and suggest leaving it empty."),
    ("1.437.1", "2026-11-16", "Asteroids a detect run finds in a Kuiper belt or Oort cloud (STAR-KUIPER-n, e.g. RENGRELOR-KUIPER-3) "
     "are offered as travel destinations, with their size and composition (Joe: a vector charge couldn't pick them)."),
    ("1.437.0", "2026-11-15", "BobNet roll call can post straight through one of your active relays (Joe: POST "
     "/devices/{relay} command message), so BobNet shows no poster's location; replicants remain an option."),
    ("1.436.0", "2026-11-15", "Shop page BobNet roll call (Joe): one replicant posts every shop of yours in a single BobNet "
     "message, by location, with each trade controller's code and what it sells, so other players can find the listings. "
     "Post now by hand (editable text) or every N hours; poster, channel (#trade) and opening line are saved. Clear a "
     "trade post's Announcement to leave the roll call as the only shop post."),
    ("1.435.0", "2026-11-15", "Terraformer fleets keep their devices repaired (Joe): service bots come off the carrier at the "
     "planet and patrol there, devices switched off for a repair go back on, a device the game calls non-operational "
     "(Terraformer 1's monitor at 17 %) isn't ordered every 6 minutes, and the card shows an Upkeep line. Members added "
     "after the fleet left come by logistics from the nearest spare and join on arrival; Fill from spares and matrix pickup "
     "no longer send a working terraformer's carrier away from its planet; old to:/at: pins come off members at work."),
    ("1.434.0", "2026-11-15", "Terraforming page (Joe): a place whose terraform monitors are all off lists only them and "
     "their switches, with a count of the other terraform devices there; switch one on and the whole world shows. Places "
     "without a monitor stay off the page."),
    ("1.433.0", "2026-11-15", "Stockpile returns, scarce first (Joe). A resource the gather hub's system already holds "
     "20,000 of (and no print there lacks) is plentiful: returns load the scarce resources of every pile first, fill the "
     "room left with plentiful ones at the same stops, and send structural-only piles home only on carriers nothing "
     "else needs. A return also tops up at piles in systems within a relay hop (7.5 ly) of its own."),
    ("1.432.0", "2026-11-15", "Contracts page no longer reloads after a change (Joe): picking an option, Deliver/Stop "
     "devices, Authorize printing and Restart prints redraw just that contract's card; Refresh traders and Remove "
     "(also on the Shop page) redraw just the shops table."),
    ("1.431.0", "2026-11-15", "Contracts page sorts open contracts into three foldable sections (Joe): approved ones "
     "asking for devices, other approved ones, then the ones not approved. Each section remembers in this browser "
     "whether it's folded."),
    ("1.430.0", "2026-11-15", "Stockpile returns: every stray pile of a system goes home on one trip. The first return "
     "from a system loads the others with the same gather point too, body by body, so freighters leave full instead of "
     "flying to APAMVATS and back for 73 or 80 units at a time (14 piles there). The other piles show \"loaded together "
     "with\" on the Logistics page; skipped piles stay put."),
    ("1.429.0", "2026-11-15", "Terraforming page lists only places with a running terraform monitor (Joe): stock piles "
     "and switched-off kits (SOL-3-1, SOLARES-4-L4, the hub belts) no longer open a world of their own."),
    ("1.428.1", "2026-11-15", "Terraformer fleets: a new planet ends a trip still bound for the old one (Joe: Terraformer 1 "
     "kept surging to MAZARAR-2 after he set ALAYEBASAN-4). The next trip picks everyone up again, its matrix container "
     "too, and flies to the new planet."),
    ("1.428.0", "2026-11-14", "Vector charges may be attached again: the app forgets the one refused attach it learned "
     "on 2026-10-29 (once). If the game refuses again, the type goes back to riding in holds only."),
    ("1.427.0", "2026-11-15", "Unnamed trade controllers (Joe). A controller Loadouts lets go of leaves its fleet's at:/to: pins too: SOL_Trader's 17th controller (B3F801E9, at SOLARES-4-L4) kept at:aelthorion-6-l4, so the spare tag went on and off every 16 minutes. A fleetless device pinned somewhere is no longer made spare where it waits, and a trade post unpins (spare) any controller that left it but is still pinned to its spot. The Shop page names a controller without a shop Spare trade controller, or Trade controller for sale when it is the post's stock, instead of Unnamed shop."),
    ("1.426.0", "2026-11-15", "Notification review (Joe: errors only when you must act). A stopped fleet mission step is a warning now: the mission stalls and retries by itself, and only running out of retries is an error (Surveyor 9's recall stop was an error while the mission went on). Nothing to mine in a system is an error only when some miners there aren't in a stationed mining fleet that picks its next home by itself (Miner_1 at YORCEROTH, Miner_7 at QUECANION were moving on anyway). A newly detected asteroid is a warning, since Asteroid defense takes it from there; the hour-ahead impact warning stays an error. A boarding trip refused with Device is not deployed asks the game where the device is when the cached list names no vessel, so a member already aboard no longer stops the job."),
    ("1.425.0", "2026-11-15", "Terraformer card: Return to <home> (Joe: Terraformer 1 back to SOLARES for a closer planet). It "
     "clears the planet and ends a trip under way; the terraform devices switch off, everyone boards the carrier and it flies "
     "to the home system's entry point, where it waits with everything aboard for a new planet. A new planet set directly also "
     "works: working devices now switch off before they board."),
    ("1.424.1", "2026-11-15", "Terraformer fleets take their own matrix container (and its replicant) aboard the carrier with "
     "everything else, and don't leave without it (Joe: Terraformer 1 left SOLARES without 4B6AA959, Sk3y-34). Before, "
     "replicant holders were left out of the pick-up, so a member container only counted as 'replicant aboard'. It stays "
     "aboard at the planet."),
    ("1.424.0", "2026-11-15", "Dashboard › Stations & megastructures: each system names its nearest printing hub and the straight-line light years to it (Joe)."),
    ("1.423.1", "2026-11-14", "Materials land at a system's autofactories: the drop point is the spot with the most "
     "autofactories, and a spare printer never counts (a spare structural fabricator at SOLARES-4-L4 made the hub spot "
     "the drop point, so the SOLARES-BELT-1 stockpile beside the 3 autofactories was being hauled away from them)."),
    ("1.423.0", "2026-11-14", "Missing blueprints also lists what every known shop sells (Joe): shops found by system and device scans, BobNet opening posts and earlier sightings count, not only the trader directory read."),
    ("1.422.0", "2026-11-14", "Rock chasers with no target gather at home: the fleet's carriers fetch members left in "
     "other systems (within the sector range) and bring them to the home system, and self-flying members fly back on "
     "their own (Chaser_1 sat split over SOLARES and FALQUORYX). A board step told \"already attached\" no longer "
     "deploys the device when the cached list names no carrier: it checks the carriers' lists and the game first "
     "(Chaser_1's end mission stalled on \"Cannot deploy a mining rig\" with the rig already on its own carrier)."),
    ("1.421.0", "2026-11-14", "Print where the materials are (new rule, on by default): a queued print its factory's "
     "stockpile can't pay for moves to another printing hub's autofactory that can, when flying the finished device "
     "costs less than hauling the missing materials (one freighter load per 500 units). Only to factories within the "
     "sector range of where the device goes; components and contract prints stay. The fleet Print button no longer "
     "queues what's already queued for the fleet (Terraformer 1 had 3 bio seeders queued for 1 missing)."),
    ("1.420.1", "2026-11-14", "A survey fleet whose controller sits in another system no longer stalls in its work "
     "phase (Surveyor 8 at SEMAYA, its controller at SOLARES, 8 tries): a fleet carrier fetches it within the supply "
     "range and the fleet comes back to the target. Beyond the range, or after two fetches at one target, it still "
     "stalls with the reason."),
    ("1.420.0", "2026-11-14", "Health check fixes. A stow's answer now puts the device in its vessel on the cached "
     "device list (before, only its status changed): survey fleets re-boarded crew that had just boarded at every hop "
     "(\"Device is already stowed\"), and Surveyor 7 stalled 15 minutes at PHAZHORIX with \"no hold room\" for drones "
     "that sat in that hold. The galaxy map data is built once for requests that arrive together (19 at once took "
     "95-124 s each and held up the engine), the wallpaper's too, and a swoop run's cached map tells scope=mine from "
     "scope=rest."),
    ("1.419.1", "2026-11-14", "Hub balance never moves a logistics carrier the game lists out of comms range, and no "
     "longer counts it at a hub (freighter 137A4E1A, stranded at MENKUNT, was sent SOLARES → FALQUORYX every pass "
     "and refused)."),
    ("1.419.0", "2026-11-14", "Account › Claude connector: a read-only MCP endpoint (/mcp/<id>) so a Claude chat can read "
     "devices, jobs, the automation log, notifications, fleets, logistics, game events, sent commands, performance and the "
     "read budget live, filtered, from the app's own store (no game calls). claude.ai signs in with the app's own OAuth "
     "(client ID replicant-diagnostics, a secret made on the card, shown once, stored as a hash, revocable)."),
    ("1.418.0", "2026-11-14", "Automated trips beyond the sector range (a day of surging) are never sent: rescues and repair "
     "patrols that far are dropped when planned, and any other automated trip that far stops at the trip check instead of "
     "waiting for a Confirm (jobs held for a Confirm stop too). The leg is remembered for a week so nothing plans it again. "
     "Logistics no longer picks carriers or haulers the game lists out of comms range (a mobile fleet at SOL was asked to "
     "tow a hauler there)."),
    ("1.417.1", "2026-11-14", "Terraformer fleets: steering is off by default (Joe: you play it). The fleet still goes to its "
     "planet, deploys and switches its monitor on; you steer on the Terraforming console, and the card's Devices list says "
     "what each kind would do. Tick 'let the fleet steer the devices' to have it play. A disaster or anomaly is an error while "
     "you steer, a warning while the fleet does."),
    ("1.417.0", "2026-11-14", "New fleet role: terraformer (Joe). Assign it a planet or moon and a species on its card. It waits "
     "for its whole loadout and an active replicant aboard (it works outside relay coverage; Needs an active replicant aboard "
     "is ticked for it), flies there with everyone, deploys its terraform devices and steers them from the monitor's reports "
     "like the training: each value outside its band gets the devices that move it, harder the farther it is, stopping as it "
     "nears the middle; strong heaters and coolers only for big gaps; bio seeders once their preconditions hold; nothing pushes "
     "into an active disaster; the atmospheric regulator locks temperature, pressure and hydrosphere once they're in range. It "
     "stays and shows as terraforming while assigned, holding the world in range, until it gets another planet or is recalled. "
     "Disasters and anomalies notify (warnings; errors while steering is paused). A new terraformer fleet starts with a kit "
     "loadout. Fleet card: no New mission section for it."),
    ("1.416.0", "2026-11-14", "Trade post announcements point at the shop (Joe: BobNet showed SK3Y-Ottoline_Bulkferry @ SOLARES). BobNet names only the posting replicant's star, which the app can't change, so the shop's exact location goes into the texts: in place of {spot}, else added to the announcement or description where it fits; the other shops say More listings from Post 1 at that spot. Shops open only once they reach the shop spot, so a controller still on its way never announces itself."),
    ("1.415.2", "2026-11-14", "Shop page: only controllers at a trade post's shop spot join its card (Joe: B3F801E9 is neither at the spot nor in the fleet); before, any location of the post's controllers counted. Trade controllers that are no shop yet are left out of the shop list and folded into one small card at the end, where one can still be opened."),
    ("1.415.1", "2026-11-14", "Shop page: a trade post's shop drop-downs are compact (Joe: smaller and collapsed): one small line each, folded, with a smaller heading when opened."),
    ("1.415.0", "2026-11-14", "Shop page: every AMI trade controller of a trade post sits on the post's card (Joe: SOL trader's controllers still had cards of their own). Controllers in the fleet but not yet placed, controllers held as stock for sale, and any other controller at the shop spot now join it too, marked as such. Each shop on the card is a drop-down showing its trade listings."),
    ("1.414.0", "2026-11-14", "A trade post's shops share one set of shop details (Joe: combine them, only the first announces itself). The Shop page card of a trade post has one Shop details form: its description and BobNet announcement go to the first shop, and every other shop gets a generic description (More listings from Post 1.) and no announcement. Update every shop sends it to all of them at once; new shops open with it."),
    ("1.413.0", "2026-11-14", "Fleet cards show only what fits the fleet (Joe): a fleet with no carrier in its loadout or among its members no longer shows the Seats column or the hold and attach-point budget, just a line saying so (and how many devices can't fly themselves). Its Board everyone button is gone and End mission no longer says it boards. Adding a carrier line brings the counts back as you edit."),
    ("1.412.0", "2026-11-14", "Trade post shops are numbered (Joe: similar names with a number). Each AMI trade controller in a trade post opens as the fleet's name plus its own number (Post 1, Post 2 …), kept for good; a new controller takes the lowest free number. A shop already open under another name is renamed while it lists nothing, so no listing is lost. Extra controllers still come through Loadouts, which brings them to the shop spot. On the Shop page all of a trade post's shops share one card (Joe: one card per fleet), each shop a section of it."),
    ("1.411.0", "2026-11-14", "Trade stock takes spares before it prints (Joe: devices taken out of the trade fleet went spare while their stock was queued to print). The stock prints were ordered while those devices still carried the fleet tag, and once a print was queued the post counted it as covered, so the new spares were never used. Now a free spare in range goes to the post (or contract site) even while prints are queued, and every queued print it covers, or that was ordered twice, comes off the app's print queue. Prints already running or in the game's own queue are left alone."),
    ("1.410.0", "2026-11-13", "One carrier assignment (Joe 2026-11-13): devices bound for another place are requests in the logistics list (device moves, a task category of their own; urgent ones right after evacuations), and one pass every couple of minutes gives each free carrier its work, materials and devices together. The urgent deliveries pass, the freed-carrier patch and the just-printed planning are gone; the rest of the loadout plan still runs every 15 minutes. The pass is also cheaper (relay and geography lookups no longer walk the whole device list per device)."),
    ("1.409.0", "2026-11-13", "Mobile fleets are kept for fleet moves (Joe: mobile fleets for fleet moves, surge plates for the haulers). A logistics run that tows haulers between systems now takes the smallest free ride that seats them, a surge plate or platform, and uses a mobile fleet or surge carrier only when nothing smaller is near; before, it took the biggest, so four mobile fleets towed one or two 80-unit haulers each while mining fleets' rigs moved one per trip on one-seat plates."),
    ("1.408.0", "2026-11-13", "Storage follow-up from the 21:27 snapshot: the star catalog stays in memory across writes (each prospect, census or scan made the next read decode 20 MB again); values up to 8 MB are kept decoded (four read every tick had grown past 2 MB); device list reads come from one blob; the one-time compaction failed on a locked database and now retries; the write-ahead log file is capped at 64 MB."),
    ("1.407.0", "2026-11-13", "Trade posts list past the game's 5-listing cap (Joe: one of nearly every blueprint). Every AMI trade controller in a trade post is a shop of its own with 5 listings: a listed type keeps its shop, the rest fill free slots priciest first, and the post raises its wanted controllers to one per 5 stocked types so Loadouts brings (or prints) more to the shop spot. Types without a slot wait, named on the card, which lists every shop and how full it is. Unverified live that several shops at one spot all list."),
    ("1.406.0", "2026-11-13", "Tagged devices move again (Joe: many devices tagged for movement aren't moving). A batch that mixed devices that only stow with ones that only fly, or held one that does neither, never fit any carrier whole, so none of it moved: SOL_Trader's 27 devices at SOLARES waited for hours. Carriers now take the part of a batch they can, and a device that neither stows nor flies (the hull plate) gets its own line saying no carrier can take it. A carrier that comes free now goes to waiting device moves before the logistics pass, which runs every 2 minutes and had taken each freed carrier long before the 15-minute loadouts pass looked."),
    ("1.405.0", "2026-11-12", "Device list stored one row per device (Joe: build it). Nearly every game event changes one device, and the megabyte list was encoded, hashed, rewritten and decoded again whole each time (about a quarter of the server's remaining busy time); now only changed devices are written and reads come from memory. Nothing else changes: the list moves over at the first start. The database is compacted once after the clean-up, giving the freed space back to the disk (it holds the database for about a minute; Diagnostics › Performance shows the result). CLAUDE.md describes the new code layout."),
    ("1.404.0", "2026-11-13", "The fleet tender at SOLARES no longer waits for good (Joe: now the fleet tender is stuck). Its maintenance drone and service bot were printed and kept as components, but the maintenance rule put them on patrol and they went repairing around SOLARES-4-L4, so the factory never had them. Components are now left out of patrol, wake-ups and the other in-system rules, and the component pass takes any component off an AMI directive so the loadout pass brings it to its factory."),
    ("1.403.0", "2026-11-13", "Logistics: Sol trades and stalled prints are urgent (Joe: Sol's shops cycle and run out of stock; collections for prints missing devices or materials should be high). Priority 0 now holds evacuations, then trades at SOL, then prints a factory is waiting on; every free carrier works them before the task categories. Components a factory is waiting for and devices paying a Sol trade are collected every couple of minutes ahead of the logistics pass (loadout deliveries marked (priority)). The Logistics page marks them Sol trade / stalled print; a bump still overrides."),
    ("1.402.1", "2026-11-13", "Dashboard Story card loads again (Joe: stuck loading). The game's Station Politics opportunity now lists its stations as a name and a location (BALEL-OBJ-2) instead of a system, and the card errored on it; both shapes now link to the system."),
    ("1.402.0", "2026-11-13", "Economy › Missing blueprints (Joe: a list of blueprints I don't have and the devices that have them as components, as targets for trade and research). Every device type without a blueprint on the account, from blueprint components (and how many blueprints each blocks), prints refused as locked, other players' devices in scans and beacon traffic, devices at locations read, shop listings, simulations and types added by hand. Sightings are kept after their sources forget them, refreshed with the beacon reads every 30 minutes. Each type shows a route: decommission one you own, decommission a device built with it, buy at a shop, trade with a player, or research."),
    ("1.401.0", "2026-11-13", "Prints that can never finish no longer block a factory (Joe: SOLARES has stuck prints). SOLARES autofactory 3245B486 sat on an atmospheric regulator for the SOL_Trader trade post (it wants one of every type), waiting for an aquifer tap and a bio seeder whose blueprints are locked, and the fleet tender behind it never started. A print whose components are locked with none on hand anywhere is now refused, Loadouts and trade posts skip such types, and a factory already stuck on one drops that print so the queue moves, with a warning naming what unlocks it (decommissioning one)."),
    ("1.400.0", "2026-11-12", "From the 13:52 snapshot (Joe). One engine pass had waited 3,630 s and a whole tick 1.7 h: when the game answered a request with a long Retry-After (an endpoint's own hourly limit), the app held every read or every command for that long, so prints and jobs sat. Now a wait over two minutes holds only that kind of request; its job step waits it out and everything else carries on. Diagnostics lists endpoints the game is holding, and snapshots carry it. History clean-up: AMI digests, experience gains and scan / search starts are kept a week (they were 330,000 of 539,000 events); each device's newest stays."),
    ("1.399.0", "2026-11-13", "Spares beat prints for components (Joe: the observatories were queued for printing again; they should have used the spares). The components for every queued print now pin free spares first and print only the rest (they were printed straight away). When more is pinned or queued for a spot than its queues need (six spare observatories were pinned to FALQUORYX-BELT-1 for a parallax array needing 3), prints not started yet come off the queue; pins are left as they are (Joe pinned spares by hand). A print already started isn't counted: the spares are used, and what it turns out stays a spare at the hub."),
    ("1.398.0", "2026-11-13", "Spare observatories are used after all (Joe: move them into the autofactory system as part of collecting spares, and move them up when they are waited on). 1.397.0's hubs-only rule and its release of far pins are undone. Spare gathering now also collects compacted spares (it took only idle, stowed, inactive or deployed ones, so the old prospecting observatories compacted at far stars were never brought in), and Loadouts carries components a factory is waiting for before any other delivery: one-device batches sorted last, so the three observatories pinned to FALQUORYX for a parallax array lost every carrier for 10 hours."),
    ("1.397.0", "2026-11-13", "Components come from the hubs only (Joe: why are the galactic observatories out of position for prints?). A print's components were pinned from any spare of that type, first by device code: three old prospecting observatories compacted at DRAQUELIS, MYRRALON and ZALDRALAI were pinned to FALQUORYX for a parallax array, no carrier ever came for them, and since they counted as on their way the factory never printed its own. Spares are now taken only from systems with an autofactory, the factory's own system first; components pinned earlier that still sit in a system without one, on no job, are spares again, so the factory prints what it needs."),
    ("1.396.0", "2026-11-12", "History clean-up also drops what a season reset wiped (Joe): scans, salvage and depleted-site finds, location events and contracts, and asteroid events stored before the last reset go at once, whatever their age. The app already ignored them. The clean-up runs again right after this update."),
    ("1.395.0", "2026-11-12", "From the 02:24 performance snapshot (Joe). An observatory's list of every known star (about a megabyte per running prospect; the runs were still 7.6 MB and read by every map refresh and three passes a tick) is kept in a value of its own, written once and read once. Scanned bodies for the civilization checks are read incrementally: only scan events since the last call. The database's write-ahead log is emptied after the daily clean-up (it had grown to 139 MB). Diagnostics › Performance lists events by kind and the clean-up's state, to show what the month rule keeps."),
    ("1.394.0", "2026-11-12", "Tests only (Joe: build the review's suggestions). test_core.py (10,460 lines, 471 tests) is split by area into test_core_logistics, _loadouts, _fleets, _mining, _relays, _deals, _prints and _messages; the shared helpers and fixtures moved to tests/corelib.py. Run one area with python -m pytest tests/test_core_fleets.py."),
    ("1.393.0", "2026-11-13", "Epitaxy printers print exotic blueprints (Joe: 1476F94F answered This printer can only fabricate epitaxy-class devices). Printers with the epitaxy feature now take prints of blueprints with the exotic feature, and nothing else: fleet loadouts send exotic prints to them first, the app's queue drops other kept prints and refuses a hand print of anything else before the game sees it, and logistics supplies what they have queued. Blueprints has an Epitaxy printers card (their queues and an exotic-only Add to queue); the Plan and Queue a print forms and the Can afford at column leave them out for other blueprints."),
    ("1.392.0", "2026-11-12", "Code layout only, no behavior change (Joe: build the review's suggestions). web.py (5,000 lines) is split by page area: web_core.py (router, templates, sign-in, shared helpers), web_devices.py, web_systems.py, web_map.py, web_planning.py, web_activity.py, web_diag.py and web_deals.py. web.py keeps the dashboard routes and loads the others in the original route order, and still exports the same names."),
    ("1.391.0", "2026-11-12", "Code layout only, no behavior change (Joe: build the review's suggestions). automations.py (7,100 lines) is split by area: engine_base.py (rule table, step helpers, lock), engine_jobs.py (job runner), engine_loadouts.py, engine_fleets.py (missions, recall, fleet runner) and engine_rules.py (contract and mining rules). automations.py keeps events, tick stages and helpers, and still exports the same names."),
    ("1.390.0", "2026-11-12", "Efficiency (Joe: build the review's suggestions). An observatory's run drops its list of every known star once the prospect's result is in (the saved runs had grown to 8 MB). Mining prospects, Systems, the system pages and the salvage rule no longer ask the database whether each system changed: the database counts what it stores per system, so the prospects page goes from about 2,000 queries to a handful, and a stockpile changing in one system no longer makes every other system's sites and salvage be worked out again."),
    ("1.389.0", "2026-11-12", "History clean-up (Joe: a month is enough, older records as totals). Once a day, events older than 30 days are deleted unless the app still reads them: scans, prospects, BobNet posts, location events, trades and contracts, hubs, relays, directives, asteroids, depleted sites, lost devices, blueprint unlocks and AMI adoptions stay, and so does each device's newest event of every kind. Stockpile history older than a week keeps each day's last reading; backlog metrics older than a week keep one average a day. The first clean-up runs in batches over a few account polls. The database file doesn't shrink by itself: the freed space is reused."),
    ("1.388.1", "2026-11-12", "Auto-scout: a survey fleet with a replicant aboard goes beyond relay coverage (still within its home hub's scout radius); one without a replicant stays inside coverage (Joe)."),
    ("1.388.0", "2026-11-12", "Efficiency review (Joe), no behavior change. Saved values read more than once are kept decoded in memory, so a repeat read costs about half and skips the database (decoding saved JSON was about a quarter of the server's busy time in the 11-12 snapshot); a value saved unchanged only moves its timestamp instead of rewriting megabytes (the observatory runs were 8 MB every tick). Relay networks are found by comparing each relay with its neighbors instead of every pair, and the answer is shared while the relays stay the same (about a quarter of busy time; the station swap check took 3.9 s a pass). Ward, relay and beacon orders, logistics, loadouts, fleets, evacuation, stock and BobNet post checks read the shared star lookups instead of copying the whole catalog; system scans and scanned bodies are decoded once per change."),
    ("1.387.3", "2026-11-12", "Prospecting tours no longer stall (Joe). An observatory whose prospect is over but whose result never matched waited 6 h at the star, silently (Prospectors 1, 2 and 5 sat unfurled and idle): it now waits 15 min past the prospect's end (1 h from its start when the end is unknown), says so in its run note, then packs up and moves on. Also: a folded observatory left attached to its carrier at a star it hasn't prospected from (a failed or canceled move) is put down there so it unfurls and prospects, and a retried move with the observatory still aboard skips the second attach. Snapshots carry each prospector fleet's tour note, the observatory runs and the stars prospected from."),
    ("1.387.2", "2026-11-12", "Loadout prints ordered beyond what a fleet still lacks come off the queue (Joe: another system hub queued for Delta Printing Hub, which already has hub 13A4BCE6). Once the fleet has its count, members and devices on their way included, each pass takes the newest extra print not started yet off the game's or the app's queue and drops its order. Before (1.375.0), an order was only canceled when a spare took its place, so a second hub ordered at 00:00 sat queued on DA0371E9."),
    ("1.387.1", "2026-11-12", "A recall to a fleet's own station ends once its directives are cleared and every member is already in that system, instead of stalling for want of a carrier to put everyone aboard (Miner_7, recalled at DOMBTAIRE)."),
    ("1.387.0", "2026-11-12", "Dashboard › Stations & megastructures: Travel order folds out the colony stations in the shortest travel order through all of them (exact, straight-line light years per leg), starting at the end nearer SOLARES (Joe)."),
    ("1.386.0", "2026-11-12", "Snapshot review fixes (Joe). A mining fleet whose miners have all sat at home without mining for 6 hours counts its home as dry and picks a next home (Miner_7 at DOMBTAIRE and Delta Miner 2 at XANSELEN sat 28 and 37 h on a used-up salvage); the log names what its controllers report. Salvage never takes rigs or drones tagged component or pinned with at:, and a resource the game says is used up at a salvage is never asked for there again. A hauler the carrier would first have to fetch from another system no longer holds up a convoy of ships that fly themselves (a loaded freighter at ANCENON waited 4.5 h for 80 units). A small print delivery to another system waits for a fuller hold while another is already on its way there (ANLOREN to ISOLITHOR ran 12 to 37 units a trip). No repair patrol for a system with one device worn to 70 % or more. Survey fleets: the auto-scout distance (100 ly) is now set per home hub, like the relay rollout radii: the box on a survey fleet's auto-scout row sets it for every survey fleet based there."),
    ("1.385.2", "2026-11-12", "Device commands follow the game's list again: the repair command added in 1.376.0 for repair-feature devices the game lists without it (fleet tender) is gone."),
    ("1.385.1", "2026-11-12", "Deliver takes an empty replicant matrix, or a matrix container holding only empty matrices (Joe: an empty matrix was refused as carrying a replicant). A device that does hold a replicant but has no drive now says to fly the vessel it rides in, or to stow it on a vessel or transfer / teleport the replicant, instead of pointing at a travel command it doesn't have."),
    ("1.385.0", "2026-11-12", "Activity › Contacts (Joe): other players' replicants seen by your beacons, owning devices in a scanned system, or posting on BobNet, each with its game profile (description, plan, project, pronouns, XP, location; read once, then daily, a few per beacon read), systems and sources seen, search, hide NPCs, profile text only, a note of your own, hide, and Add by name from the game directory. Traffic names link there."),
    ("1.384.1", "2026-11-12", "Device and AMI pages show text with curly quotes and other non-ASCII characters as typed (Joe: a shop directive showed Don\\u2019t); the action log stores them as typed too. What the game receives was always the same text."),
    ("1.384.0", "2026-11-12", "Trade posts (Joe): a shop spot sets the exact location of the AMI trade controller (pinned there, carried by Loadouts, stock delivered there; listing starts once it is there); the card links to its trades on the Shop page and has List now, which creates, restocks and reprices the trades at once; the Shop page marks a shop run by a trade post and links back."),
    ("1.383.0", "2026-11-12", "Dashboard: a Stations & megastructures card links every system with a colony station (named from the game's station list) or another megastructure (from system scans and contributions, with its type), like the datacenter at MIRFAKA."),
    ("1.382.2", "2026-11-12", "Shop text limits shown (Joe): the trade directive's description (240 characters) and announcement (80) say their limit, stop typing at it and count characters, on the Shop page and the device command form; the Shop page refuses longer ones before sending."),
    ("1.382.1", "2026-11-12", "Fleet drones held by an outside controller are taken back (Joe: Surveyor 6's survey drones at AELTHORION were still run by its old controller, made spare at SOLARES, so the new one surveyed with none). A fleet on station whose drones sit under a controller outside the fleet has that controller release them and its own adopt them (twice per spot at most); the work phase releases before it adopts; a controller made spare or dropped as an extra lets its drones go first; and of two controllers the one running the fleet's drones is the one kept."),
    ("1.382.0", "2026-11-12", "Trade post fleets (Joe): a new fleet role whose AMI trade controller lists one of each device you have a blueprint for (system hubs left out). Fleet details sets how many to keep on hand and a price override per device; the default price is materials x 2 plus 10 % of the materials per print hour, both counting every component, and both numbers are settings. Stock is supplied like a contract (spares, else prints), listed once it is all at the shop and re-listed at full stock after sales; vessels with a replicant aboard and anything holding a matrix are never sold. Logistics brings the proceeds to a printing hub."),
    ("1.381.1", "2026-11-12", "Beacons pinned to a civilization body in another system that already has a beacon of its own drop that pin and stay where they are (Joe: beacons tagged for one place sitting in another; BADU-3-L4, OXETH-BELT-1 and XERLARNIS-5-L4 had waited since October)."),
    ("1.381.0", "2026-11-12", "Fewer notifications (Joe): stellar censuses, completed prints and AMI directives, prospects, relay and hub switch-ons and hub upkeep, salvage finds and auto-read messages, wards/relays/beacons coming up, dark-relay wake trips, long-range stations going spare, fleet moves and missions completing, pathing home changes, repair returns, stale-rescue cancels, season rescans, simulation starts, station jobs accepted and Kuiper launch marks no longer raise a notification. They stay in the event feed and the automation log."),
    ("1.380.0", "2026-11-12", "Beacons at civilization event sites: new option (on by default) also puts a beacon at every civilization with no event yet (intelligent or spacefaring life on a planet or moon) in a system your relay network covers (Joe)."),
    ("1.379.2", "2026-11-12", "Command screen: status colors (green done, amber warning, red alert, purple moving, gray off) no longer take the accent color on links, so beacon marks and other status links show their real state (Joe: they all showed red)."),
    ("1.379.1", "2026-11-12", "Contracts page beacon marks are colored pills with plain words (✓ beacon here, beacon only in system, ✗ no beacon) instead of a satellite emoji (Joe read the green mark at RASTUBAN-2 as red next to its auto-approved note)."),
    ("1.379.0", "2026-11-11", "Survey fleets not launching (Joe). Surveyor 10's crew was left at SYRAXOS while its vessel was back at SOLARES, so nobody could board; every pass the mission still moved on to one more target without leaving, and it ran through 124 of them. Auto-scout counted every star on a running mission's list as taken, so Surveyors 2, 3, 4, 7, 8 and 9 found nothing left to survey and sat at home. Now only the stars a fleet is at or still heading to count as taken, a mission whose members are in a system with no fleet carrier sends a carrier to fetch them (or stalls with the reason) instead of skipping targets, and the fleet card of a free survey fleet says why it has not launched (auto-scout off, waiting for repairs or the loadout, nothing left to survey). Departed missions show their waiting to leave note too, and snapshots include each survey fleet's auto-scout setting and note."),
    ("1.378.0", "2026-11-11", "Dashboard › Stockpiles by location (Joe): each location shows its sector (the star's region) and the total of all its resources, sorted by sector, then largest total first."),
    ("1.377.0", "2026-11-11", "Logistics: the ships of a convoy all leave for their stockpile at once instead of one after the other (a six-ship run had five loaded freighters waiting for hours on the sixth). Cargo devices left attached to an idle logistics carrier are let off, so haulers stuck on plates work again and unload what they still hold. A print delivery from another system fills its hold with more of what it was sent for, taken only from stock no request, home reserve or ship under way has claimed."),
    ("1.376.0", "2026-11-11", "Large (modular) devices, fleet tenders included, show a compacted pill next to their status while folded up and the status does not say so (device page, Devices list, systems, tree). Devices with a repair feature get the repair command on their device page even when the game does not list it (the fleet tender lists none)."),
    ("1.375.2", "2026-11-11", "Stow into on an empty replicant matrix (empty_replicant_matrix) lists matrix containers with an empty cradle too; before, only filled matrices did."),
    ("1.375.1", "2026-11-11", "Stow into on a matrix stowed in a vessel lists the matrix containers where the vessel is (a stowed matrix has no location of its own, so the list was empty)."),
    ("1.375.0", "2026-11-11", "Loadouts never print what a spare at home can fill (Joe: another system hub was queued for Delta Printing Hub with two spare hubs at ISOLITHOR-1-L4). A spare at the fleet's home that is busy right now (on a job, mid-command) is waited for instead of printing another, and a spare at home now takes the place of a loadout print that is still queued: the print comes off the game's or the app's queue (ordering factory or a neighbor fed from it) and its order is dropped. Before, a print ordered while the spares were busy counted as incoming for 48 h, so the spares sat unused and the fleet got one more."),
    ("1.374.0", "2026-11-11", "Fewer long cruises across ISOLITHOR (Joe). A trip into a system whose surges land at the entry point now lands there and goes on in one trip via the Kuiper belt (or Oort cloud). Before, it hopped to the spot as a trip of its own and then sent the rest, which the game still routed from the entry point: a 499 AU cruise of 57 min (DCB956D8, 74ECB101). A trip whose waypoints got a server error (503) or a device still in flight keeps its waypoints for the retry; before, they were dropped and the retry cruised (F7E30727). Cruise-only haulers and the game's own AMI ferry trips still cruise."),
    ("1.373.0", "2026-11-10", "Arrival scans after the season reset (Joe): the stellar census on arrival ran only once per system ever, so systems censused before Season 4 never got one again; a census from before the reset now counts as stale and runs again. The device scan (other players' devices, shops, equipment lockers, replicant interfaces) ran on every arrival, but the traffic poll never rescanned a system where a replicant had sat since before the reset; it now does once, one replicant per system. Other players' device snapshots from before the reset are dropped, and the Lockers page marks lockers last seen before it. The system scan on arrival already redid stale systems (1.362.0)."),
    ("1.372.0", "2026-11-10", "The galaxy map (and the wallpaper's system list) counts a system as scanned only when its stored scan is newer than the last season reset. Before, every system scanned last season still showed the scanned ring after Season 4 made them all unexplored again."),
    ("1.371.1", "2026-11-10", "Loadout prints ordered on one autofactory and fed to a neighbor at the same spot by the shared print queue keep counting as incoming for their fleet. Before, the order was dropped as removed by hand, so the next pass ordered another: Delta Printing Hub (wants one system hub) got 5 queued at ISOLITHOR-BELT-1."),
    ("1.371.0", "2026-11-10", "The loadout option is now Needs an active replicant aboard. Fleets › Overview and each fleet card show whether a fleet with it has one (✓ replicant aboard / no replicant aboard, with the latest pickup note). A fleet without one still picks up the nearest matrix tagged spare within the supply range, never beyond the sector range."),
    ("1.370.2", "2026-11-10", "Pick up a spare replicant matrix takes only matrices tagged spare (Joe: never an active replicant). Before, an untagged matrix lying loose or in a fleetless matrix container counted too."),
    ("1.370.1", "2026-11-10", "Stow into on a replicant matrix lists matrix containers with an empty cradle, loose or riding on a carrier here, and stows the matrix straight into the cradle."),
    ("1.370.0", "2026-11-10", "Fleet loadouts: new option Pick up a spare replicant matrix (a box per template under Fleets › Templates, and on a custom loadout's fleet card). A fleet with it and no replicant aboard, at home between missions, sends its idle vessel for the nearest spare filled matrix within the supply range: loose, in a fleetless matrix container, or tagged spare. The matrix joins the fleet, is deployed out of its host, stows into the vessel, and the vessel flies back. The fleet card shows the latest result."),
    ("1.369.0", "2026-11-10", "Automation notifications (the outliner's Needs you rows) link to the page where you act on them, not all to Automations: a fleet's own notes open its Fleet details, strays the Fleets page, stopped jobs and Confirm waits their row on Automations (logistics trips the Logistics page), evacuation Defence, relay rollout Map › Relays, wards and hubs Wards, station jobs Jobs, simulations Simulations, Console repeats Console."),
    ("1.368.0", "2026-11-10", "Survey fleets: a mission watching a survey controller the game paused (Season 4 time skip) moves on instead of waiting forever (Surveyor 1 at MUSPELION, 18 h). Auto-scout picks only systems inside relay coverage, also with a replicant aboard (Joe: survey within the relay network)."),
    ("1.367.0", "2026-11-10", "Survey controllers the game paused at the Season 4 time skip are launched again when their belt has room for a site. Before, the app took a paused belt_search for one still running, so FENIRON, SOLARES, ANLOREN and ISOLITHOR kept their surveyors idle on belts with no open site."),
    ("1.366.0", "2026-11-10", "Command screen (Joe): the outliner collapses with the › button in its head and leaves a slim OUTLINER tab on the right edge that brings it back; remembered per browser, like the ☰ button in the top bar."),
    ("1.365.0", "2026-11-10", "New season rescans skip replicants whose host can't scan (matrix containers, hubs): the survey fleets' containers answered 'Device does not have system scan capability' every pass and used up the 3-a-pass budget, so no other system got rescanned. Their systems now get a scout trip, scouts must be able to scan, and the arrival scan skips such hosts."),
    ("1.364.0", "2026-11-10", "Season reset, part 3 (Joe): system tags from scans made before the reset are wiped once (a rescan tags the system again), and belt viability records and worked-out marks start over, since every belt regenerated."),
    ("1.363.1", "2026-11-10", "A relay order counts as done only once the relay relays: out of reach the game lists a relay out_of_range whether it's on or off, so the 18 relays refused at Oort clouds were logged 'is up' and the rollout then skipped their systems."),
    ("1.363.0", "2026-11-10", "Season reset, part 2 (Joe): contracts end with the season, so last season's contracts drop off Contracts and the contract rule, and their approvals, choices, completions and supply orders are cleared once. Salvage, life and civilizations found before the reset no longer count (the salvage rule won't send a fleet to old salvage), and the body survey marks are cleared so the auto survey surveys bodies again."),
    ("1.362.1", "2026-11-10", "Season reset rescan visits hub systems first (Joe), then the rest nearest first; replicants already in a hub system scan it first."),
    ("1.362.0", "2026-11-10", "Season reset rescan (Joe): Season 4 made every system unexplored again (FENIRON, a fleet home, listed with no entry point), so scans from before a season change count as stale. A system with a replicant in it is rescanned right away, the arrival scan runs again in systems scanned before the reset, and fleet homes with no replicant get a scout trip by a free logistics vessel hosting a replicant, nearest first, up to 10 per trip, scanning each. A scan puts the system's entry point in the catalog, so arrivals land there again."),
    ("1.361.1", "2026-11-10", "Miners after the Season 4 time skip (Joe): mining rigs left away from their controller's belt are now brought back like drones (Miner_2, Miner_4 and Miner_5 had their rigs idle at L4 points while the controller sat at the regenerated belt, and only drones were counted). A controller whose salvage is used up ('depleted:recalling') gets its next salvage instead of being left alone as still on salvage (Miner_1, 7, 8 and 10 sat paused for days)."),
    ("1.361.0", "2026-11-10", "Season 4 snapshot fixes. Game v4.0.0 switches an FTL relay on only at an L4/L5 point: relay runs now fly to the system's entry point (or another L4/L5 point, scanning a new system first) before each drop, also in jobs already running, and stop with the replicant still there if the relay is refused. Before, two runs left 18 relays dark at Oort clouds and Kuiper belts. Those, and any relay out of reach in a system with none switched on, are woken: a free logistics vessel with a replicant visits them nearest first, stows each, takes it to an L4/L5 point and switches it on. A device pinned (at:) to a system object that is gone loses the pin instead of being refused every pass (3 propulsors for SOLARES-OBJ-6)."),
    ("1.360.1", "2026-11-09", "Jobs: the game shows a station's job board only to a replicant at the station (Joe, live: 400 No replicant at New Havana Station), so boards are read only where a replicant of yours is. Elsewhere the last board read stays, marked with its age, and the Stations card says how many jobs are posted and where to send a replicant."),
    ("1.360.0", "2026-11-09", "Season 4 (game v4.0.0, Joe): Economy › Jobs lists every colony station's job board from anywhere, with filters, reputation per faction, station influence and contributors; accept, complete or abandon a job, and Scan and return for scan jobs. The job runner works a job you hand it (Accept and run): logistics stocks the resources at the station or destination like a contract, devices are sent or printed for deploy jobs, a courier device is pinned to its destination, and it completes the job once a replicant of yours is there; it warns an hour before a deadline. Auto accept (off by default) takes the best open job at the stations and factions you tick. What changed (Dashboard › Story and the pause banner) compares the copy kept before the season change with the galaxy now. The repo's API spec and API_REFERENCE are updated to v4.0.0, and the removed diversion.* events are no longer watched."),
    ("1.359.0", "2026-11-09", "Command screen (Joe, opt-in per browser on Account or /bridge; the classic tabs stay the default, saved as branch classic-ui-1.358.0): the galaxy map fills the screen, an icon rail with a fly-out per group replaces the tabs, an outliner lists what needs you, fleets, replicants and running automations, and every page opens as a window over the map without reloading the screen (fetched as the pointer goes down; the address bar, reload and back work as before). Black with steel window frames and a customizable accent color (red by default). On phones the rail is a bottom bar and the outliner a pull-up sheet. Request meters show only when something is wrong."),
    ("1.358.0", "2026-11-09", "Map › Systems lists each system's galactic region (the star catalog's region, Joe): a Region column, a Region filter and a Sort by region, then distance (both remembered per browser). The system page shows the region next to the star type."),
    ("1.357.0", "2026-11-09", "Simulations finds every datacenter, not only MIRFAKA (Joe could not research at the Delta datacenter): Scan interfaces now, and the 6-hourly read, run a replicant interface scan in each system where a replicant of yours is. The Research card lists the topics of every interface found, each with its own Research buttons."),
    ("1.356.1", "2026-11-09", "Device pages show one Deliver box again (Joe saw two): the box with the destination list loaded into the result area below the form instead of replacing the plain box."),
    ("1.356.0", "2026-11-08", "Scheduled game outages (Dashboard › Story, Joe): paste the announcement or enter a UTC date and time; automations pause 30 min before with a fresh galaxy copy and resume by themselves 15 min after the end. Times show in UTC and your time zone; a non-UTC announcement is refused, not guessed. A new season found meanwhile keeps the pause until you resume. Asteroid evacuations now run through any pause."),
    ("1.355.0", "2026-11-08", "Asteroids: a rock past its impact time is now overdue, not over (SOLARES-OBJ-6 struck 18.5 h after its ETA on 11-08 and destroyed 46 devices). An overdue rock is still read; whatever is at it leaves, no carrier or AMI drone collects its pile, and no propulsors are sent, until the game reports it struck or diverted, its location is gone, or 48 h pass. A mined-out (depleted) rock is evacuated before its ETA too; before, depleted rocks were skipped. Snapshots list which devices asteroid events name."),
    ("1.354.3", "2026-11-08", "Bulk profile import finds a replicant by its name from before the clan prefix (Ordwin_Sparelens finds SK3Y-Ordwin_Sparelens), like the chatter import."),
    ("1.354.2", "2026-11-08", "Bulk profile import: Preview no longer fails silently when a profile sets is_npc (the preview table could not show a true/false value, so nothing appeared)."),
    ("1.354.1", "2026-11-08", "Bulk profile import: a replicant named by its current name or code is found whatever the capitals (Sk3y-23 finds SK3Y-23)."),
    ("1.354.0", "2026-11-08", "NPC chatter: a message that has been posted comes up less often than ones that have not (Joe). Each message keeps a count of its posts; a never-posted one weighs 1, one posted n times 1/(n+1) squared, and the latest one posted never repeats right away. Before, only the last 200 posts were remembered, so older lines counted as new again. Imported messages also find a replicant whose name has since gained a clan prefix (Regina_Solforge finds SK3Y-Regina_Solforge)."),
    ("1.353.0", "2026-11-07", "No automation prints on a vessel while an autofactory is present (Joe: a heaven vessel was printing on another heaven vessel). The Fleets page Print what's missing button took any device that lists enqueue_print, so a vessel whose code sorted first got the fleet's shortfall (a vector charge on a racing vessel on 11-04); it now uses autofactories only. A bootstrap's prints go to an autofactory in its vessel's system when there is one (tagged as the bootstrap's own) instead of the vessel,, and stockpile consolidation no longer counts vessels as factories. Then, in general (Joe): automations never print on a vessel. Every print order the engine sends to a vessel (enqueue_print on a vessel, a replicant's print) is refused with a warning unless it belongs to a job you started yourself (device page, Production, command chains) or a simulation run; a bootstrap with no autofactory in its system now waits and asks you to print its next device on the vessel by hand, then adopts it."),
    ("1.352.0", "2026-11-07", "Deliver a device by hand (Joe): the Device list and the page of every device that doesn't surge itself (tick devices, command Deliver) take a destination, a star or a spot such as SOL-3, and the app writes the tags logistics already follows: to:<star> for another system and at:<spot> for the exact spot. Old to:/at:/lift tags, spare and gather come off, and the fleet tag too unless the spot is in the fleet's home. Cancel delivery takes the tags off again. A relay delivered to a spot in a system that already has a relay is no longer turned spare on the way."),
    ("1.351.0", "2026-11-07", "Moving prints works across the app's print queue (Joe: move #3 autofactory to #1 answered dequeue failed: Invalid index: 0). The move worked the game's queue positions out from the saved device list, which can be minutes old, and sent kept prints back through the app's queue by priority, so the new order was lost. Now the game's queue gets the first prints of the new order straight away (a print pushed off it waits in the app), the kept ones are re-ranked, and every moved print takes the priority that keeps your order, so the feeder no longer moves it back."),
    ("1.350.0", "2026-11-07", "Remove works on prints waiting in the app's print queue (Joe): the panel's Remove now takes a kept print off by its order instead of a queue position worked out from the saved device list, which could be minutes old once the feeder had handed prints to the game, so the click hit the wrong print or the game answered Invalid queue index. The shared app queue on Blueprints › Print queues has a Remove button too."),
    ("1.349.0", "2026-11-06", "Rock chaser Target criteria explained (Joe): the fleet card says how a target is picked, and every setting is grouped (Where it looks, Which rocks, At the rock, Rocks you launched, Kuiper search and launch) with a line on what it does and its default, instead of hover-only hints."),
    ("1.348.1", "2026-11-06", "Rock chasers start their own rigs and scans at the rock. The fleet is never stationed, so the asteroid mining plan treated every member as reserved and did nothing: Chaser_1 sat idle at SOLARES-OBJ-5 until you started a scan by hand (snapshot 04:28), and its rigs stayed idle with carbon still at 100 %. A failed Kuiper belt read (SOLARES has none: 404) is logged once per search instead of retried every tick and covering the fleet note."),
    ("1.348.0", "2026-11-04", "Novel BobNet lines stand out. The Messages page feed lists each page's new lines first, marked blue, then the repeats grayed under a Repeats divider. A repeat says what an earlier saved message said, with place names, codes and numbers left out (NOSOXA is in the rear-view mirror repeats for any star). A hide repeats box (remembered per browser) drops them."),
    ("1.347.0", "2026-11-04", "Every unread message behind the Messages badge is listed. The badge is the game's own unread count, but the page read only the latest 50 messages, so unread ones older than that counted without showing (8 on the badge, none to be found). The sync now also reads the unread messages (unread_only) when the game counts more than the latest page holds, and the card says so if the game still counts more than it lists."),
    ("1.346.1", "2026-11-04", "Held logistics trips stay in sight. A trip held for Confirm whose request had already left the queue (the DELTA print run, delivered, then held on its 29,000 ly way back) showed only far down in Recent trips, so its carriers looked dedicated to a missing task. The Requests card now lists such Held trips first with Confirm trip and Cancel job, and Recent trips marks held jobs."),
    ("1.346.0", "2026-11-04", "Devices that arrived aboard a replicant's vessel are unloaded. The loadout pass looked up the carrier of a stowed device only among the devices it plans for, which leaves out the replicants' vessels, so a device that rode one to its destination had no known place and stayed aboard (the third drone for the SOLARES rig sat in an idle logistics vessel at SOLARES-BELT-1 while the rig waited at 2 of 3 drones)."),
    ("1.345.0", "2026-11-04", "A waiting autofactory says what it waits for. The print queue panel and the Print queues cards show the waiting print (the first in the queue) and what the game says it still lacks, e.g. waiting for components: needs FTL relay 0 of 1, instead of a plain waiting for resources."),
    ("1.344.0", "2026-11-03", "FALQUORYX autofactories unstuck. Relays printed at SOLARES as components for the FALQUORYX relay stations lost their trip: the loadout pass made relays bound for a system that already relays spare, components and contract relays included, so they sat at SOLARES counted as on their way and no relay was printed. Components and contract relays now keep their trip, and the component pass sends on any component pinned to a factory in another system without one. A print that uses components also goes ahead of a waiting print when its components lie free at the factory (mining rigs waited behind the stations with 18 drones idle there)."),
    ("1.343.2", "2026-11-03", "Rock chaser: when no asteroid in flight is known anywhere in its area, the fleet card says so (rocks are seen only when a hub in their system detects them) instead of no rock meets the criteria. Snapshots include each rock chaser's settings and run (target, phase, note). Chaser_1 sat idle at SOLARES-BELT-1 (snapshot 23:43): the last rock the app heard of in time was SOLARES-OBJ-4 (10-25), and no asteroid event at all came after 10-27."),
    ("1.343.1", "2026-11-03", "Trips you send by hand into ISOLITHOR hop at arrival too. Surges into ISOLITHOR land at its entry point (ISOLITHOR-1-L4), and one trip from there to the belt cruises 499 AU (57 min): 5DF3161B and 2D6BFDF1, sent from DELTA by their travel forms, did that (snapshot 13:24). Automated trips already split there; now Go on the device and replicant travel forms starts a short job that does the same (to the entry point, a 30 s hop to the Kuiper belt, then 29 AU), and the route preview says so."),
    ("1.343.0", "2026-11-03", "Devices a trade or contract pays out are picked up even when it pays no resources (Joe: the crystal synthesis lab bought at DELTA-OBJ-2 was left there). They are tagged for the nearest gather point within the sector range, else the run's wait point, and carriers with room bring them in. A payout of resources no longer goes to a gather point beyond the sector range."),
    ("1.342.0", "2026-11-03", "Class-limited printers are no factory (snapshot 12:33): the crystal synthesis lab at DELTA-OBJ-2 got 4 beacon and 10 relay prints the game refuses (This printer can only fabricate epitaxy-class devices), and logistics hauled materials to DELTA for them. Printers with the epitaxy feature, or of a type the game refused that way, no longer take automated prints; the virtual queue drops the ones it kept for them (prints queued there by hand stay), so those relay orders print elsewhere. A logistics device waits after a trip outside the network at its fleet home only within the sector range, else at the nearest covered system in range: freighter 2D6BFDF1 and Percival were set to fly from DELTA to FALQUORYX-BELT-1."),
    ("1.341.1", "2026-11-03", "Relay rollout no longer pauses for want of print slots (VORWYRYR): relay and station prints ordered in the last 20 minutes counted against a factory's 10 game queue slots although they wait in the virtual print queue and take none, so after a few dozen orders in one pass every factory looked full, 5 systems were skipped and the rollout paused. They now count only toward which factory is least loaded. A factory with only print jobs open is no longer treated as busy for another print."),
    ("1.341.0", "2026-11-03", "Parallax arrays count as galactic observatories (Joe): fleets prospect with them, prospector fleets "
     "tour with them, and the galaxy map, Fleets page and system lists show them like observatories. Loadouts still want "
     "each type on its own."),
    ("1.340.1", "2026-11-03", "Trips across ISOLITHOR no longer cruise the long way after their surge hop. A trip split into a hop to the Kuiper belt and the rest sent the rest the moment the hop's arrival came in, while the game still had the device at ISOLITHOR-1-L4: it routed from there and cruised 499 AU (57 min) instead of 29 AU (F7E30727 and 5DF3161B, snapshot 02:23). Now the trip after a hop (and the hop after landing at the entry point) reads the device first and waits up to 2 min until the game shows it at the spot."),
    ("1.340.0", "2026-11-03", "Blueprints › Print queues: autofactories of one type at the same location share one card (Joe). It lists each factory's current print and game queue, the shared app queue once, and the time until everything is printed with all of them working on it. Before, each card counted only its own queue, and the times went wrong once the factories shared the app queue."),
    ("1.339.0", "2026-11-03", "Print queues even out at one spot (Joe): autofactories of one type at the same location share the app's queue of waiting prints, so each one is fed the best of all of them. An idle factory no longer sits empty while its neighbor's prints wait behind it."),
    ("1.338.0", "2026-11-02", "Dashboard › Stockpiles drawn like the other charts (Joe): a chart per resource with its own color, the current total and the change over the period, 2d / 7d / 30d (48 h by default), materials in transit beside the name, and a link to Stockpiles by location. It loads on its own, so the dashboard opens faster."),
    ("1.337.0", "2026-11-02", "Dashboard › Logistics backlog: Devices waiting to be moved has a second line, by a replicant (rescues, and devices sitting in or bound for a system out of command range, which need a logistics device hosting a replicant along). Chart lines get ten distinct colors (lines past the second all looked alike or did not show); past ten they repeat dashed."),
    ("1.336.1", "2026-11-02", "Delta deliveries unstuck (Joe): an approved trade held the nearest logistics vessel with a replicant for itself, even while it still waited for the devices it pays with. In Delta that was the only one (5DF3161B), so the 10 compute cores for the Crystal Synthesis Lab and 5 relays waited at ISOLITHOR for an escort that was never released. A trade waiting for its devices now holds nothing. The Logistics line says tagged devices sit elsewhere for Loadouts to carry, instead of on their way."),
    ("1.336.0", "2026-11-02", "Approved shop trades paid in devices print what no spare covers (Joe: the Crystal Synthesis Lab at DELTA-OBJ-2 was never bought). Its 10 compute cores had no spare within the sector range (the 11 spares sit at SOLARES, 29,000 ly away) and only Contracts had an Authorize printing button, so it waited forever. Approving the trade (Logistics buys) now counts as that OK: the nearest autofactory in range prints them and they are delivered to the shop. The Logistics page waiting line says what is there, coming, printing or short."),
    ("1.335.0", "2026-11-02", "Fill from spares stays within the sector range (Joe): a fleet without a carrier took self-surging spares from anywhere, and a supply range of 0 (any) or past 1728 ly let fills and gathers go farther. The supply range now tops out at the sector range everywhere, and a star with no catalog position (Delta) counts as out of range from a charted one."),
    ("1.334.2", "2026-11-02", "Prints waiting in the app's queue take none of a factory's queue slots: contracts showed no autofactory with queue room within 1728 ly of DRAEUMON and AELMERARN (25 ly from FALQUORYX), and loadouts and ward orders counted the same way."),
    ("1.334.1", "2026-11-02", "Big print orders go to the game 3 at a time (snapshot 00:51): the game refused 28 drones in one print (Not enough queue space, 10 available, 28 requested), so the SOLARES rigs went back in front of their drones. The rest of an order waits in the app's queue."),
    ("1.334.0", "2026-11-02", "Mining rig prints unstuck (snapshot 00:33). A waiting print is still first in the game's queue: deactivate answered Nothing to deactivate, so 1.333.0 never let anything go ahead, and Cancel current print failed the same way. Now the print that fits goes ahead by sending the queue again (it first, the waiting one right behind), and Cancel current print on a waiting factory takes the waiting print off the queue. Components are ordered for every queued print, split over the factories at that location (only the first rig of each factory had drones ordered: about 120 drones were missing for 38 rigs). Prints the game refuses as not unlocked are dropped from the app's queue and not ordered again for 6 hours (a fleet tender's cargo lifter)."),
    ("1.333.0", "2026-11-01", "A print that fits goes ahead of a waiting one (Joe asked): the print a factory works on now is not in the game's queue, so while it waits for resources or components nothing behind it could start. Now the best waiting print with no components of its own, whose cost the stockpile covers with the waiting print's cost set aside, goes first: the waiting print is canceled (as Cancel current print does) and queued right behind it. A component the waiting print needs (a rig's drones) may use that reserve. At most every 10 minutes per factory."),
    ("1.332.0", "2026-11-01", "Virtual print queue (Joe chose it after 44 mining rigs blocked all 5 factory queues): every print the app queues waits in the app's own queue, and each factory gets only its 2 best waiting prints in the game's queue. Prints you queue by hand go first, then components (a rig's drones always before the rig), then relays, relay stations, beacons and wards, then loadouts, then stock. A better print takes a worse one's place in the game's queue, and that one goes back to the app's queue. Long game queues are cut down to 2 the same way. Factory reads list the waiting prints after the game's, so every count of queued prints stays as before. The print queue panel marks them app queue. RS_VIRTUAL_QUEUE=0 turns it off."),
    ("1.331.0", "2026-11-01", "Dashboard: a Print queues card graphs the prints waiting in each printer's queue over 2, 7 or 30 days (sampled every 10 minutes with the logistics backlog)."),
    ("1.330.0", "2026-11-01", "Stuck component prints get unblocked (snapshot 20:41: 44 mining rigs at the head of all 5 factory queues waited for drones, only 18 drones exist, and no drone was printing). A factory waiting for components that no free factory can print queues them itself and moves its prints of that type to the front of its queue, ahead of the waiting item. A new print no longer counts fleet members, contract devices or devices pinned elsewhere at the factory as free components (the fleet drones mining at SOLARES-BELT-1 counted, so rigs were queued without drones). Re-queues no longer queue an item's components a second time."),
    ("1.329.0", "2026-11-01", "Components stay within the sector range (snapshot 20:41): a factory waiting for components no longer pins spares, or prints at a factory, known to be beyond the sector range. Components already pinned that far (spare mining drones at ANLOREN pinned to the FALQUORYX and SOLARES factories, their surge plate trips held at the sector range) have their held trips canceled and are spares again where they are, so a factory in range (ISOLITHOR) can take them."),
    ("1.328.0", "2026-11-01", "Dashboard: a Stockpiles by location card lists what each stockpile holds now (one row per location, one column per resource, linked to the location page) in place of the by location link to the Systems page. The Stockpiles totals card says when the inventory was last synced (every 2 minutes)."),
    ("1.327.0", "2026-11-01", "Spare beacons are reused where they sit (Joe chose this for the retired duplicates): a beacon order takes the nearest spare beacon in reach, even one still monitoring, before printing one, and a print still queued gives way to it. A beacon has no off switch, so before only a new print could fill an order."),
    ("1.326.1", "2026-11-01", "Redundant beacons are only tagged spare: the game has no off switch for a beacon and answered every deactivate on a monitoring one with Nothing to deactivate (40 of 40 on 14:11). Removing a beacon on the Systems page no longer sends deactivate either."),
    ("1.326.0", "2026-11-01", "Duplicate FTL beacons retired, and no more printed (Joe: many at ANOAAIEON). A beacon order printed another beacon every 20 minutes while the first one waited at the factory, since a printed beacon comes out monitoring and a working one never counted as on its way (live 10-25 and 10-30: 194 extra beacons at 32 civilization bodies, 15 at ANOAAIEON-3). A beacon tagged for a system, or pinned to a spot there, now counts until it works in that system. Redundant beacons: each civilization body keeps one beacon, and the extras at the same spot are switched off and marked spare (their at: pin goes), as are spare beacons still working beside another; 40 per pass, Traffic page button for the rest."),
    ("1.325.0", "2026-11-01", "Mining rig rollout fixes (snapshot 13:25). Rigs mine belts: a mining controller adopts rigs with its drones, fleets put them to work on gather_evenly, and the restart rule starts idle rigs at belts (the Mining template wants 8 rigs and no drones, so all 21 rigs sat idle and no belt was mined; unverified live that a controller adopts a rig). A device moved to its fleet's new home loses the old home's to: tag on arrival (Miner_1's rigs kept to:anoaaieon at SOLFAMAR and got a new arrived job every pass, and counted as in transit). A device handed to another fleet loses its old fleet tag (79B8E981 carried Miner_10 and Miner_2). Spare components go to the nearest factory first and are pinned once per pass (SOLARES and FALQUORYX swapped mining drones; three drones carried two at: pins)."),
    ("1.324.0", "2026-11-01", "Standard recall buttons on every fleet card, every role: Recall now cancels what the fleet is doing and brings it back at once; Recall after task lets the current task finish (a mission's work at its target, or a member's job), then brings it back. Back means its station, else the nearest receiving point (a stationed fleet's home or one that takes materials in), and cargo is unloaded there. Logistics, prospector, rock chaser and bootstrap fleets stay held after a recall until Resume. Replaces Recall & return home."),
    ("1.323.0", "2026-11-01", "Logistics no longer considers deliveries beyond the sector range (1728 ly): a contract, trade, print, upkeep or return whose destination is that far from every logistics carrier and the logistics home, or a return whose pile is that far from its gather point, is left off the request list (a muted line on the Logistics page names them) and holds no vessel, and no delivery loads at a pile that far from its destination."),
    ("1.322.0", "2026-11-01", "Clan tag on the Reputation page: type a tag (SK3Y) and preview it in front of every replicant name (SK3Y-Regina_Solforge), then apply like a bulk profile import. The game has no clan field and refuses brackets in names. Tagged names are skipped and the tag is remembered. BobNet mention watching also matches the name without the tag and splits names on hyphens."),
    ("1.321.1", "2026-10-31", "Deep space relay stations get switched on at the drop. A station travels compacted, and the drop sent activate while it was still unfurling (Device is unfurling), so the carrier left it switched off out of reach; rescues then brought every station home as a spare (all 10 sat spare on 10-31). The unfurl now waits for device.unfurled before the switch-on, and an unfurl refused as already unfurling keeps waiting."),
    ("1.321.0", "2026-10-31", "Contracts are pre-approved per location, not per species (Joe: a species with several colonies ticked and unticked together down the list). Each civilization row and contract card approves only its own body; approvals saved per species are spread once over that species' known locations, so nothing already approved is lost. A new setting at the top of the Contracts page auto-approves contracts at every location where a beacon of yours is deployed; those contracts show it and their own box is locked on."),
    ("1.320.3", "2026-10-31", "Contracts approvals save in place, and no page puts back old ticks (Joe: ticks still moved, also on device pages). Ticking an approval no longer reloads the Contracts page: a civilization's pre-approval ticks and locks its contracts' own boxes right away, and unticking it gives them back their own approval. Every checkbox, radio button and dropdown on every page now opts out of the browser's restore after a reload, so each one shows what the app has saved."),
    ("1.320.2", "2026-10-31", "Automated steps the game server fails to answer (Service Unavailable, Bad Gateway, Gateway Timeout, no answer) are sent again every 2 minutes, up to 6 tries, instead of being skipped. In the 12:15 snapshot two logistics trips were skipped that way and their jobs then stopped waiting for carriers that had never left. A freighter its transport controller ferries between two places no longer counts as a stray from its fleet (Miner_5's B102EB12, shuttling MARKOB to SOLARES, was reported with nothing bringing it home)."),
    ("1.320.1", "2026-10-31", "Contracts page checkboxes stay on their own contract (Joe: ticks seemed to move, unapproved contracts showed checked). Approving a quiet civilization moved its row to the bottom and the page reloaded, so Firefox restored the ticks by position onto other rows; the boxes now opt out of that restore (also on Fleets, Automations, AMI schedules and system pages), quiet civilizations keep a fixed A–Z order, and live updates match each contract card by its designation instead of its title. Display only: each box saves only its own contract."),
    ("1.320.0", "2026-10-31", "Adopt lists only devices the controller could adopt (Joe). On a controller's device page and the AMI page: no other controllers (a fleet controller still takes fleet controllers), nothing already under a controller, only the types that kind runs (mining drones; survey drones and belt surveyors; haulers, transport drones and freighters; surge-capable devices for a fleet controller), and only in the controller's own system (a fleet controller reaches anywhere). Maintenance and trade controllers have no known type rule, so only the controller checks apply there."),
    ("1.319.0", "2026-10-31", "Device pages show every running command's finish time (Joe). A Running card lists printing, scans, prospecting, repairs, the current leg of a multi-leg trip, and the app's own countdowns for the device (compacting, unfurling, triangulation), each with a live countdown, clock time and progress bar. The game's status ETAs win over the app's timer of the same kind; the whole trip keeps its own card."),
    ("1.318.0", "2026-10-31", "A survey drone's scan of a planet or moon now counts for civilizations (Joe: ETHIREL-2's spacefaring Drafel, found by a planet scan, showed nowhere). Contracts › Civilizations not asking for anything and the Traffic page's civilization list read the latest body scans as well as the stored system scans, so a civilization shows there (and can be approved ahead of its first request) as soon as a scan finds it."),
    ("1.317.0", "2026-10-31", "Fewer game reads (Joe). An order whose answer names the device and its status (most commands) puts that answer on the device list instead of re-reading the device now and 20 s later; it shows as unconfirmed on device lists until an event about it or the next device list. Other devices the order names are still re-read. Pages that read a belt or body (location page, system belt refresh, scans, Terraforming candidates) now stamp the read, so the engine's belt checks take that copy instead of asking again."),
    ("1.316.0", "2026-10-31", "Less waiting on the server (Joe). The relay rollout and auto scout passes, the two costliest engine stages in the 02:12 snapshot (about 1.2 s and 1.4 s of CPU every tick), stop copying the whole star catalog and run their star searches in a thread, so pages and the event stream keep their turn; auto scout also checks distance before reading a system's scan. Fleet pages' hourly plans are served from the old copy while one refresh runs in the background, and pages asking at the same time share one run. The diagnostics snapshot download is written out in a thread."),
    ("1.315.3", "2026-10-30", "Ships flown by their replicant surge hop now. Logistics, loadouts and fleets send a vessel that hosts a replicant through the replicant's travel order, and route planning (surge hops, hubs, the off-ramp) only looked at device travel orders, so those trips took the game's own route: a repair patrol sent 5DF3161B from ISOLITHOR-1-L4 to ISOLITHOR-BELT-1 on a 499 AU cruise (56 min) instead of a 30 s hop to the Kuiper belt."),
    ("1.315.2", "2026-10-30", "The device page's Stow into list and Console command suggestions no longer offer a carrier's attach points to a device the game refused to attach."),
    ("1.315.1", "2026-10-30", "Messages: civilizations' requests for help are recognized by their \"Broadcast intercepted:\" wording (Joe), instead of a guess at it."),
    ("1.315.0", "2026-10-30", "Errors are now only what no automation will fix and needs you: a trip waiting for your Confirm, a job you started by hand that stopped, a fleet mission out of automatic retries, an evacuation that can't be done, a stalled engine, a paused relay rollout or season, a shop that moved, nothing to mine in a system. Everything the engine plans again by itself (stopped automated jobs, failed stages, belt progress) is a warning. Refusals the engine sorts out (Nothing to activate after a move, Maximum active sites) are skipped quietly. A trip refused for cruising over the Fleets › settings limit now tags the device at:<destination> and lift, and a carrier takes it there and drops both tags (27925A12 at ISOLITHOR-1 was refused every pass, 639 AU from the belt). The Messages page has checkboxes to mark salvage site discoveries and civilizations' requests for help read as they arrive."),
    ("1.314.0", "2026-10-30", "The galaxy map and Map › Relays work out suggested relay bridges in a background thread, so the rest of the server keeps running meanwhile. The 23:27 swoop snapshot showed that search (18-21 s of CPU per map refresh from an open map tab) was what froze the server, not the salvage rule it was blamed on. Diagnostics › Performance now credits a stall that a page request causes to \"(page request)\" instead of the engine stage running then."),
    ("1.313.1", "2026-10-30", "NPC chatter: posts you make by hand (Write a message, Post now) no longer count toward the daily cap."),
    ("1.313.0", "2026-10-29", "Device list: the tag filter folds pins (at:), trips (to:), contracts, home and bootstrap tags into one entry per kind that matches them all, lists fleets in their own group and shows a device count per tag. Delivered devices already lose their to: tag on arrival; the long list was the permanent beacon pins (31 places). A single pin is still found by typing it in the search box."),
    ("1.312.1", "2026-10-29", "During a swoop run the rules that game events set off wait too, in order, until the run ends. Live, a site.depleted event mid-run ran the salvage rule for 19 s and the event handling held the server for 56 s, so every round of the run came late and moves took 42 s to send. The wallpaper's map and panel also serve their last data during a run."),
    ("1.312.0", "2026-10-29", "Cockpit shows the automation engine: busy (the step it is on and about how long is left), held (time left), or idle (next pass in). Hold 5 min pauses automations, and pressing it again adds 5 minutes; Release lets them run. Start while a pass is running holds automations and starts the run as soon as the pass stops at its next step; press Start again to go at once."),
    ("1.311.4", "2026-10-29", "Swoop runs get the server to themselves: from Start (or the swoop.started event) until swoop.complete, at most 3 minutes, no automation tick starts, a running tick stops at its next stage, and the galaxy map serves its last data instead of redrawing. Live, ticks of 18 to 47 s and 21 s map redraws stalled the server, so round 4 of two runs in a row reached the cockpit too late to play."),
    ("1.311.3", "2026-10-29", "A device counts as stowable when its type's blueprint lists the stow feature, even if the device's own features don't (vector charges)."),
    ("1.311.2", "2026-10-29", "Vector charges count as stowable, so rescues and loadouts put them in a hold instead of trying to attach them (the game refuses: Cannot attach a large device)."),
    ("1.311.1", "2026-10-29", "Fixes. The loadout pass crashed (NameError: devices) since 1.308.1 whenever a relaying relay was due at its pin, which stopped everything after it in the pass. A device type the game refuses to attach (Cannot attach a large device: vector charge 42B4755C, rescued twice) is remembered, and carriers then offer it only a hold slot; the rescue says so when none has one."),
    ("1.311.0", "2026-10-29", "Long-range stations step down when a relay will do. Once a plain FTL relay would link a station's system just as well (every network keeps the same systems with the station cut to 7.5 ly), a relay is ordered there; when it works, the station is switched off and marked spare for the next gap, one at a time. Stations pinned to a contract or spot are left alone."),
    ("1.310.0", "2026-10-29", "Acknowledged BobNet mentions drop off the Messages page's Mentioning you card. Each mention has an acknowledge button, and the card has Acknowledge all; reading the mention's notification (bell or Notifications page) counts too. Game messages that mention you lead the list only while unread; once read they sit with the other read ones. The BobNet feed keeps its mention highlight."),
    ("1.309.1", "2026-10-29", "Relay links go back to either end's reach (Joe: relays link to hubs further than 7.5 ly away), so a single deep space relay station bridges a gap of up to 10 ly to any relay or hub, and the rollout no longer adds a second station in the system it links from. Bridge and rollout searches look as far as the longest reach around, so a station or hub's link to a farther system is found."),
    ("1.309.0", "2026-10-29", "Long-range relay stations. The deep space relay station (deep_space_relay_station, 10 ly) counts in your relay networks at its own range, and a link now needs both ends in reach (a hub links a relay only within the relay's 7.5 ly, as seen live). Map › Relays has a long-range stations option: the bridges then put a station where it saves relays, one at each end of a gap no relay chain crosses (Add route orders stations and relays), and the rollout gives a station to a system only a station reaches, plus one in the system it links from. The page shows the station blueprint's cost, and the Systems list has a Station column for ordering one by hand. Stations ride with relays, are placed at L4/L5 and switched on at the drop; pausing relay prints stops station prints too."),
    ("1.308.2", "2026-10-29", "Trips you send by hand inside a system hop too. From the entry point the game refuses the Kuiper belt as a waypoint (\"Loop detected\"), and the device and replicant travel forms then fell back to the game's own route: 5DF3161B cruised 499 AU (about an hour) from ISOLITHOR-1-L4 to ISOLITHOR-BELT-1. Now Go starts a short job that hops to the Kuiper belt first (30 s) and cruises the rest, and the route preview says so. A hand-built chain with the planned waypoints hops the same way."),
    ("1.308.1", "2026-10-29", "A relay pinned to a spot in its system but switched on somewhere else is switched off and flown there, as long as another relay keeps the system covered. Before, only idle devices went to their pin, so the relay sent to the OTHILETH-1-EVT-007 Trade Route Request sat relaying at OTHILETH-1-L4 and the contract waited for it forever."),
    ("1.308.0", "2026-10-29", "Contracts page: each option that asks for devices shows how many of each type are tagged spare (new Spare column) and the option's total cost in resources: what it asks for plus each device's blueprint cost times the quantity. A device type with no known blueprint is named. Version 1.307.0 was left for a parallel thread."),
    ("1.306.2", "2026-10-29", "Game events no longer wait for the automation engine. Each event was handed to the automations before the next one was read, and those wait for the engine's lock, which a tick can hold for over a minute (80 s right after a restart). So during a swoop run the rounds reached the cockpit only after the run had ended. Now events show at once, and the automations catch up in order once the tick is done. The cockpit's What works table also lists the overhead and blocked debris seen live."),
    ("1.306.1", "2026-10-29", "Cockpit throttle has two positions: boost pushes it full up and brake full down (it no longer steps back through the middle). It starts in the middle and goes back there at the start of each round."),
    ("1.306.0", "2026-10-29", "Cockpit follows the real swoop run (from the first live run): a warmup countdown where moves are practice, then each round's debris status (flanking, incoming, clear), description and time limit, with right or wrong on the first move and the buttons locked until the next round. Rounds name only the replicant, so the cockpit now matches them to the vessel's pilot; before, they didn't count as the vessel's events. A What works table tallies every graded move by debris status and lights up the move that worked before. The Flight box is gone, and the events list always has room."),
    ("1.305.0", "2026-10-29", "Travel destinations and system target lists include every moon of a scanned planet (STAR-P-1 up to its moon count), so a moon such as ETHIREL-2-4 is offered before any device has been there. Before, only moons the app had seen were listed; typing the code always worked."),
    ("1.304.0", "2026-10-29", "Cockpit: when the game refuses Start swoop because the run starts somewhere else (live: Vessel must be deployed at ETHIREL-2-4, a moon), the cockpit remembers that spot and fills it into a new Flight box, which previews the trip and flies there on a planned route (surge hops, hubs). An arrival at the spot says you're ready to swoop. Travel forms now offer known swoop spots, and the cockpit lists the moons the app knows in that system."),
    ("1.303.0", "2026-10-29", "Devices › Cockpit: a full-screen cockpit to fly the new swoop debris run by hand (Start swoop, then boost, dodge, dive, roll or brake by button, keyboard or game controller). Debris warnings from the game show in the viewport with their direction and countdown, the move the game names lights up, and run time, score, dodges, hits and ping show as gauges. The debris event isn't in the game's spec, so every event about the vessel shows raw and event types never seen before are marked new. A vessel that lists swoop links to its cockpit from its device page and command form."),
    ("1.302.0", "2026-10-29", "NPC chatter: placeholders {pilot} (who an announcer's post is about, such as Patch calling the exploding moon run at DELTA) and {score} (the number after Score:), so the crowd can cheer or groan for the pilot by name."),
    ("1.301.2", "2026-10-29", "NPC chatter settings: one limiter per channel, how often one of the NPCs may start a post there (all NPCs together; default 24 hours for the general and bots channels, blank means never, other channels such as #trade can get a row). It replaces the per-NPC timer and its two overrides. Replies inside a conversation still don't count."),
    ("1.301.1", "2026-10-29", "NPC chatter: a replicant can post on BobNet only from a system with an active relay (the game answers No active relay in this system). Replies that any NPC may give go to an NPC in a system with one of our active relays or hubs first; an event line from an NPC where the game refused for lack of a relay is skipped for 6 hours without using up its timer."),
    ("1.301.0", "2026-10-29", "NPC chatter: each channel has its own post timer, so an NPC can post once a day on #general and once a day on the bots channel (the general and bots channels can set their own hours). When the game refuses a reply that any NPC may give, another NPC tries it on the next tick (up to 3); an event line stays with the NPC that took part."),
    ("1.300.1", "2026-10-29", "Test update for the {arrival} placeholder (no change in behavior)."),
    ("1.300.0", "2026-10-29", "NPC chatter: a new placeholder, {arrival}, names who a post says just arrived (Riker: Jim-1 just arrived back in SOL), so NPCs can welcome them by name."),
    ("1.299.2", "2026-10-29", "Activity › Chatter no longer fails with a server error once BobNet posts are saved (the channel list read the rows wrongly)."),
    ("1.299.1", "2026-10-29", "BobNet mentions also catch each part of a replicant name with underscores: a post saying Towline or hester counts as mentioning Hester_Towline (parts of 3 letters or more)."),
    ("1.299.0", "2026-10-29", "NPC chatter: Write a message sends a BobNet post now as any replicant you pick, to a channel you pick (the chatter channels, #general, #trade, every channel seen) or type in. Messages can use placeholders, {from} (the system a post names, such as the one Bill just left), {star}, {region} and {poster}, filled from the post or event they answer; a message whose placeholders can't be filled is skipped. Answers cycle through every message before any repeats."),
    ("1.298.0", "2026-10-29", "NPC chatter (Activity › Chatter): replicants marked NPC post canned BobNet lines about game events they took part in (survey done, belt or site mined out, their vessel arriving, salvage, contracts), answer each other in short conversations, and answer posts by other NPCs such as Bill, Riker and Dash. Messages come in by bulk import with a tick per message, go to the general or a bots channel, and post at most once a day per NPC by default (adjustable, with chances and a daily cap); posting is off until switched on. The replicant page and the bulk profile import set the game's NPC flag."),
    ("1.297.0", "2026-10-28", "Relay, ward and beacon orders (relay rollout, system page, Prospects) take spares in reach before printing, and now take a printing hub's own keep-in-stock spares last: the extras at FALQUORYX go out first instead of SOLARES's stock of 8, which would only be printed again. A queued print no longer gives way to a hub's own stock spare."),
    ("1.296.2", "2026-10-28", "Fixes from the 21:03 snapshot. A deal bought several times whose next unit is refused (its price not all there yet) skips the other units at once and the job carries on; before, three refusals stopped it with four alerts (Trajectory Deflector ×10 at ALKALAROPS-OORT, 5 of 50 propulsors there). A fleet's automatic retry now really re-runs the stalled phase: it left the failed job in place, so each retry stalled again at once one phase earlier (Surveyor 3: recall, watch, work, deploy), each a new alert. A survey fleet's watch waits 3 minutes for a fresh device list before it calls the survey done; the cached list could predate the launch (Surveyor 3 recalled its drones a minute after launch)."),
    ("1.296.1", "2026-10-28", "Rescue carriers are sized to the job: the seats every device stranded in a system (for the same home) needs pick the smallest carrier that seats them all, so a big carrier is not sent for one device; when none fits, the one that seats the most goes and the rest get another. Seats to spare pick up rescues in systems within 15 ly on the way."),
    ("1.296.0", "2026-10-28", "Rescues: devices stranded in the same system for the same home share one carrier, and the carrier with the most free seats for them is chosen first (two trade rewards at ALKALAROPS had a carrier each). Out of command range the game names only the star, so once the replicant is in the system the pick-up carrier reads each device's own spot and goes there (or skips the trip when it is already beside it). An out-of-range device pinned (at:) in the system it is in is no longer rescued."),
    ("1.295.1", "2026-10-28", "Blueprints › Can afford at: hide vessels now also hides printing vessels listed as devices (racing vessels and any other vessel type), not only replicants' own vessels."),
    ("1.295.0", "2026-10-28", "Contracts and trades: the stockpile at a deal's location is kept for it and is no longer a source for other deliveries (two trade runs to MENKUNT-2-L4 had loaded 40 carbon and 20 volatiles from the KAMUYIS-4 contract's pile). Devices a deal asks for count as there when they are out of command range at the deal's star and pinned to its location: the game names only the star then, so a shop trade at ALKALAROPS-OORT paid in propulsors would have waited for its devices forever."),
    ("1.294.0", "2026-10-28", "Dashboard › Logistics backlog: resources at a contract's or trade's location, up to what its open deals still pay, get their own line (set aside for contracts and trades) instead of counting as waiting to move; a trade's payout and leftovers there still count as waiting."),
    ("1.293.2", "2026-10-28", "Shop trades: the approve checkbox is gone. The Logistics buys number is the approval: 0 by default (not approved), any other number is how many units logistics still buys, counting down as they are bought."),
    ("1.293.1", "2026-10-28", "An approved shop trade for several units stays approved until all of them are bought. Before, the approval was dropped as soon as a delivery left, so when the replicant arrived before the rest of the price (or the game refused a unit) only one or two were bought (10 vector charges ordered). Now the units a job did not buy stay approved and logistics brings the rest; a refused unit no longer stops the job; changing the quantity of an approved trade takes effect at once."),
    ("1.293.0", "2026-10-28", "Fewer game reads (the app neared the game's 120 GETs a minute). The read limiter counts a rolling minute: the old refilling budget started full and could let through about twice its limit in one minute. The device list is read every 2 minutes instead of every minute (25 GETs a read at 1,214 devices; POLL_DEVICES). A replicant's details are re-read only when it moved, an event names its vessel, you order it, or every 10 minutes (POLL_REPLICANT), instead of all 22 every minute. A device you order is re-read 20 s later only if no event about it already refreshed it. Diagnostics › Performance shows Game reads: GETs a minute over the last 10 minutes by who asked (page, poller, engine stage) and path."),
    ("1.292.0", "2026-10-28", "Printed components are tagged as components: a print's component devices carry the `component` tag, pinned to the factory, without the item's spare, stock or fleet tags, so no loadout makes them spare and no other factory takes them. A factory waiting for components claims the ones already at its location first. Both printing hubs' vector charge prints sat at 4 of 6 impulse charges: the charges came out tagged like the stock print, the hub loadout (impulse charge: 0) kept making them spare, and each hub's component pass sent the other's spares over."),
    ("1.291.1", "2026-10-28", "The way back no longer takes a pile that a request delivers to: F10B1A2F dropped 200 silicates at RILXORAE-3 for Dyson Swarm Seed and took the 500 conductive an earlier trip had left there back to FALQUORYX, round after round (KELMORNEA-3 for Planetary Shield Project the same). A surge's arrival counts at the spot it landed: the game names the star as the destination (15DFB014 landed at BELNULEON-10-L4 with destination BELNULEON), so trips ending at an entry point waited out their hour; a trip step also finishes once its device stands at the destination (F7E30727 and 3E6D7DD7 sat at ISOLITHOR-1-L4)."),
    ("1.291.0", "2026-10-28", "Tags & controllers check: a fleetless device run by the controller of a fleet that is not stationed (such as a logistics fleet) now joins that fleet while the fleet has room for its type, and is released by the controller when the fleet is full (live: hauler F0A908ED under Delta Logistics' consolidate controller A0B8F5C7 joins as its 4th hauler). A device that reached its to: system while still aboard its carrier, or on a running delivery job, is shown as handled: that job detaches it and drops the to: tag (live: transport drone 7B1B81BA at ANLOREN-7-L4)."),
    ("1.290.0", "2026-10-28", "Deliveries use the way back: a logistics ship that drops materials for a print, contract, trade or hub upkeep outside a printing hub's system no longer flies home empty. It loads a stray stockpile in that system or within a relay hop (not in a hub system, at least 25 units, not farther from the hub than the drop-off) and brings it to the nearest printing hub, what the hub's prints lack first. The job row says \"on the way back ... from ... → ...\"; that pile isn't sent another ship the same pass. Ships riding a carrier and payout trips are left as before."),
    ("1.289.0", "2026-10-28", "Four automation fixes from the 10-27 and 10-28 snapshots. Drones left standing `recall_waiting` are adopted again: Miner_2's 8 drones had stood at XERLARNIS-5-L4 since 10-09 and Miner_1's at BELNULEON-10-L4 since 10-26, with no controller. AMI deliveries ask for the level the destination should hold (the game delivers until it holds the requirement): SOLARES hub upkeep asked for the 57/130 shortfall while 69/158 was there, so every delivery ended at once with nothing moved, every 5 min for hours; the same applied to contract deliveries and consolidation. Trips into a scanned or hub system land at its entry point, so the Kuiper off-ramp is now a 30 s hop of its own after arriving instead of a via the game cruised 527 AU to (Delta trips ISOLITHOR to ANLOREN and back took about an hour and their waits gave up), and a wait lasts until the current leg's ETA when that is later than the trip's. Contract and print runs take their materials from a system that can spare all of it before a nearer one with only a little (one contract had sent three freighters, two for 19 and 10 units)."),
    ("1.288.1", "2026-10-28", "Device page Stow into lists every carrier here with room: a free hold slot (stowed) or, on plates, platforms, carriers and mobile fleets, a free attach point (the carrier attaches it). Before, only vessel holds were offered, so the list was empty wherever the carriers had no hold; full holds are left out, and an empty list now says why."),
    ("1.288.0", "2026-10-28", "Automations: every job row (active and recent) says what its carriers carry or will pick up: device types and codes with their state (to pick up, aboard, dropped) and materials to load, read from the job's stow, attach and load steps (and a loadouts delivery's device list)."),
    ("1.287.0", "2026-10-28", "A printing hub short of keep-in-stock devices first takes the other hub's extras: spares there beyond that hub's own stock are sent over (a carrier brings them, and they arrive as spares, switched off) and only what is still missing is printed. SOLARES kept printing relays for its stock of 8 while about 95 spare relays sat at FALQUORYX."),
    ("1.286.0", "2026-10-28", "Idle spares are gathered at the nearest receiving point: each goes to the home of the closest fleet set to receiving (FALQUORYX, SOLARES, ISOLITHOR), within the supply range, instead of all going to one spare depot. A spare already in a receiving system stays there. A spare depot set on the Fleets page still takes them all."),
    ("1.285.0", "2026-10-28", "Order more than one from a shop: each trade row has a quantity. Buy buys that many one after another (the game sells one unit per call) and stops at the first refusal; approve × n has logistics deliver n prices in one trip and execute the trade n times (at most the listed stock)."),
    ("1.284.1", "2026-10-28", "Keep-in-stock prints stay at their hub: spare gathering no longer takes a hub's stock print of a type that hub keeps in stock to the spare depot. SOLARES kept printing propulsors, relays and wards to refill its stock while each one was shipped to FALQUORYX (about 140 spare propulsors there for a stock of 10)."),
    ("1.284.0", "2026-10-27", "Fleets sort themselves out. A device of one fleet run by another fleet's controller is released so its own fleet's controller takes it back, and the idle-miner rule only hands a drone to its own fleet's controller (or a fleetless one): Miner_8's drones were mining for Miner_9's controller at SOLARES. Members on their way home that haven't left yet become spares where they wait once the fleet has its count (Delta Force had 4 more miners waiting in ISOLITHOR for 1 open place). Unstationed fleets (survey, logistics, prospector) drop members beyond their loadout as spares the next time they're idle at a hub; blank loadout types stay don't care, and replicants' vessels, matrices, matrix containers, carriers with devices aboard, a fleet's relays, beacons and wards and reserved devices are never dropped."),
    ("1.283.0", "2026-10-27", "Logistics haulers go where the pickup is: a free logistics carrier with a seat (a surge plate, platform or carrier) now fetches a hauler or transport drone from another system, tows it to the stockpile to load, and on to the receiving location. Before, only haulers already in the pickup system were used."),
    ("1.281.1", "2026-10-27", "Rescues leave reserved devices alone: a device tagged for a contract, or tagged to: another system, is no longer brought home when it is out of command range (its deal or its own trip handles it)."),
    ("1.281.0", "2026-10-27", "Bulk profile import on the Reputation page: paste JSON of replicant code (or current name) to name, description, plan, project and pronouns, preview what changes and what is wrong (unknown replicant, too long, duplicate or taken name), then apply. Only changed fields are sent, one profile edit per replicant. Bulk tag edits on the Device list no longer lose a tag when the device refresh after the order lands at the same moment."),
    ("1.280.1", "2026-10-27", "Another player's devices stay out of your device list. Re-fetching a device after an order (the datacenter's replicant interface after a simulation, say) added it even when it was someone else's, and it then lingered 12 hours as unlisted, with a rescue request on the Logistics page. Devices the game names another owner for are dropped on the next sync."),
    ("1.280.0", "2026-10-27", "Logistics page: every logistics job still going has Cancel job (and Confirm trip when it waits for your Confirm), on its request row and under Recent trips. Old jobs are no longer left off (the page showed only the last 15), and a skipped request still shows its running job: C02BCAB4 sat a day at SOLARES waiting for a Confirm the page never offered."),
    ("1.279.2", "2026-10-27", "Surge hops inside a system go as one trip with the spot as a waypoint again (the game takes it from a belt to ISOLITHOR-1-L4); only when the game refuses it as a loop (from the entry point to the belt) does the device hop to the spot first and cruise the rest. Hand-sent trip previews offer the waypoint again."),
    ("1.279.1", "2026-10-27", "Surge hops inside a system are trips of their own: the game refuses a surge spot as a waypoint there (\"Loop detected: already at ISOLITHOR\"), so trips from ISOLITHOR-1-L4 to the belt cruised 499 AU for 57 min. Now the device hops to the Kuiper belt first (30 s), then cruises the rest. Hand-sent trip previews no longer offer the refused waypoint inside a system."),
    ("1.279.0", "2026-10-27", "Server speedups from the sampling profiler (snapshots of 2026-10-27): the device sync's lost-device check looked at every catalog star against every relay (about 3 s each sync; now each relay looks only at the stars in its reach, ~13 ms); the map's relay bridges are kept until your relays or the catalog change, and the star grid is built once per catalog update; which controller runs which drone (asked by many engine passes) folds in only new AMI events instead of replaying them all; the desktop wallpaper's map and dashboard data are kept half an hour."),
    ("1.278.0", "2026-10-27", "Device list: filters switch in the browser, with no trip to the server. The page holds every device and hides the ones outside the filter, so narrowing a filter is near instant (about 50 ms for 1,060 devices instead of half a second plus any server stall); the search box asks the server only which devices match the text. Hidden devices are unticked so a bulk command never reaches one you cannot see, and the command counts follow the filter."),
    ("1.277.1", "2026-10-27", "Uploaded devices leave the device list at once instead of lingering 12 hours as unlisted (the reserved tag kept being re-sent to them and failed with Device not found). A data device deployed at the datacenter that drops out of the game's list counts as uploaded, so chips consumed earlier are cleared on the next sync and added to the Data uploads count; the Lost devices page names the reason."),
    ("1.277.0", "2026-10-27", "System page: under Bodies, each system object of the scan (a space station or another megastructure) folds out with its stage, status, progress, description, requirements and contributors, and Full system scan folds out the whole scan."),
    ("1.276.0", "2026-10-27", "Galaxy map: megastructures from system scans show again. They were filed under their designation (SPACE-STATION-006), which names no star, instead of their STAR-OBJ-n location, so none ever showed. Space stations (megastructure type space_station) get the silver wheel instead of the hexagon."),
    ("1.275.0", "2026-10-27", "Galaxy map: colony space stations get their own mark, a silver wheel lower right of the star, with its own checkbox. The game reports no station object (so they never counted as megastructures); the systems come from the story overview (the twelve colony worlds) and stay marked after the storyline ends."),
    ("1.274.0", "2026-10-26", "FALQUORYX and SOLARES print for each other: a fleet print, a keep-in-stock print or a ward / relay / beacon order goes to the other printing hub's autofactory when the home stockpile can't cover it and the other one can, and a carrier brings the device over. Only hubs within the sector range (1728 ly) share, so Delta stays apart."),
    ("1.273.0", "2026-10-26", "The three heaviest engine passes (salvage, restart idle miners, reopen sites) each run every third minute, on a minute of their own, instead of all three every minute: together they held the server about 13 s of every minute, so pages stalled (the first tick after a start still runs them all). Diagnostics › Performance has a Where the server is busy table: a sampling profiler that names the functions holding the server, inside the engine or not, to find the next thing to move."),
    ("1.272.0", "2026-10-26", "Simulations › Data uploads no longer lists devices already uploaded (the interface consumed them): the app keeps the uploaded codes and shows a count by type instead. Uploads sent before this version are recovered once from the action log."),
    ("1.271.1", "2026-10-26", "Surge hops out of a system to a body elsewhere now end with the destination's star as the last waypoint (the game refused ISOLITHOR-KUIPER straight to KHAZENEN-BELT-1, so the trip fell back to the game's own slower route)."),
    ("1.271.0", "2026-10-26", "Rescues can be paused: Fleets › Logistics › Pause rescues stops all rescues, or just one fleet's, for 6 h, a day, 3 days, a week or until resumed. Paused rescues stay listed (marked paused) but nothing is sent; a timed pause ends by itself, and a rescue already under way goes on."),
    ("1.270.0", "2026-10-26", "Repeat on the Devices page: Repeat on ticked turns the picked command into one repeat per ticked device (every N minutes, optionally stopping at a find), and a device page's Command card has its own Repeat button and lists that device's repeats with Stop / Resume and Delete. A repeat waits, without counting an error, while its device doesn't offer the command (still scanning, say) and sends as soon as it does."),
    ("1.269.0", "2026-10-26", "Console can repeat a command: Repeat sends the POST, PATCH or PUT request now and again every N minutes until you stop it (Console › Repeating: Stop / Resume, Now, Delete), such as a replicant belt scan or a survey drone search. Finds in the command's system (device.discovered, salvage.discovered) are counted on the row and notify each time; the repeat keeps going unless set to stop at the first find. Three failed sends in a row stop it."),
    ("1.268.0", "2026-10-26", "Orders show without a refresh: an order you give (or each step of a chain you started, such as stow or attach before a trip) asks the game for the devices it touched right away and again 20 s later, and for 10 minutes any event about them does too. Arrivals refresh the arriving device (up to 30 per 10 minutes). The device page is live (status, current task, trip, details, carrier rows, events) and follows changes within seconds for a minute after an order. Its trip line counts down, and when it reaches zero the page loads the new location."),
    ("1.267.0", "2026-10-26", "Live pages: 24 pages (Dashboard, Fleets, Logistics, Systems, Stars, Traffic, Contracts, Automations, Notifications, Messages and more) redraw their cards by themselves when devices, jobs or game events change, from the app's cache with no game calls: at most once a minute per tab, only while it is visible, never a card you are typing in or just used. Filters stay applied. The header's ● live switch pauses it. Pages that ask the game when opened (device, replicant, location, Leaderboards, Blog) stay manual."),
    ("1.266.2", "2026-10-25", "A bootstrap hub made before 1.257.0 still asked for a surge carrier (Delta Force · Hub kept printing toward one): its loadout now wants a surge plate instead, switched on the next bootstrap pass."),
    ("1.266.1", "2026-10-25", "Recent on BobNet shows times in the app's time zone (TZ) like the rest of the page, instead of the game's UTC."),
    ("1.266.0", "2026-10-25", "Messages: the event-stream BobNet feed has a search box (text, poster, channel or system, any case) over every message the app has saved, and both BobNet cards have an Older button. The feed pages back 80 at a time; Recent on BobNet follows the game's next_cursor for older pages from the relay (per channel too)."),
    ("1.265.1", "2026-10-25", "Map › Systems always shows the relay, beacon and ward columns; the Wards, beacons & relays and only systems missing one options are gone (the filters cover them)."),
    ("1.265.0", "2026-10-25", "Map › Systems: the relay, beacon and ward add / remove buttons are checkboxes that save in the background without reloading the page, so several can be ticked in a row. New filters show only systems with each checked or unchecked, and by civilization (has one, missing a beacon, all have beacons, none), remembered in the browser."),
    ("1.263.0", "2026-10-25", "Fleet details starts with an index of the fleets: a name opens that fleet alone, without loading the rest, and otherwise each card loads as it scrolls into view (the page is about 56 KB instead of 5 MB). The Tags & controllers check is kept an hour like the plans, with a Refresh button. Pages now read the database through their own connection, so they no longer queue behind the engine's queries. Diagnostics › Performance shows each engine stage's CPU time and a new Server stalls table (times the server could not answer for over a second, by the stage running then) to show which passes to move off the server next."),
    ("1.262.0", "2026-10-25", "Blueprints › Can afford at has a hide vessels checkbox that leaves replicant vessels out of the column (remembered in the browser)."),
    ("1.260.1", "2026-10-25", "Fleet details loads faster: each fleet's Add / remove devices list of devices to add loads when you open the box (it was every device once per fleet, over half of a 5 MB page; now about 0.9 MB), the loadout plan matches to: tags to stars without a pass over the whole star catalog (also speeds up the engine's loadout pass), and the star catalog is read only when a destination list is remade."),
    ("1.260.0", "2026-10-25", "Carrier balancing has a leeway (Fleets › Logistics › Carriers per hub, default 25 % of a hub's share, at least one carrier): a carrier only moves from a hub more than the leeway over its share to one more than the leeway under it, or to a hub with none, so small imbalances even out by themselves instead of sending plates across the 500 ly between the hubs. A stocked contract that a logistics job is already on its way to fulfill gets no second replicant: three replicant carriers had left for Geothermal Surplus at ELUSORYR-3, two after it was done."),
    ("1.259.0", "2026-10-25", "Hub upkeep: the game draws a hub's upkeep from the stockpile at the hub's own location. The Upkeep "
               "page has a Hub upkeep card per active hub: its price per 20 % (upkeep_requirements), the target on site (back "
               "to 100 % plus one step), what is there now, whether a maintenance drone patrols its system, and the delivery. "
               "Logistics tops each hub's spot up to the target (new hub upkeep task category, urgent below 50 %); the pile "
               "there is kept for the hub and never consolidated away. Rule option: Keep maintenance drones patrolling › "
               "Logistics stocks hub upkeep (on)."),
    ("1.258.0", "2026-10-25", "New fleet role: rock chaser, for asteroid mining inside relay coverage, in its home system "
               "(hub) or roaming to covered systems within a radius. Fleet details has its target criteria (size, resource "
               "priority, hours of mining after the trip, when to leave, ship-at amount, drop). It picks and tracks a target, "
               "carries its rigs there and mines it; a fleet hauler ships the pile out as soon as it reaches the ship-at "
               "amount; 80 minutes before the ETA (or once the rock is mined down) everything boards at once and flies to the "
               "next target. A sensor array searches the Kuiper belt and marks objects for launch, launched with a fleet "
               "vector charge from the card or automatically. Unverified live: rig commands, the slots-full error text, "
               "where detect_object must run."),
    ("1.257.0", "2026-10-25", "A bootstrap hub's kit has a surge plate instead of a surge carrier, and the heaven vessel does the mass transport: from the outposts stage on the loadout pass lends the bootstrap's own vessel (hold 10) to its fleets, so it ferries the outposts' kits the hub's autofactory prints, though it hosts the replicant. A bootstrap's devices now always ride apart from other fleets' in a delivery batch."),
    ("1.256.0", "2026-10-25", "Restart idle miners has a Mine one site at a time option (off by default) for drones without an AMI controller: each restarted drone goes to the open site with the least of its resource left (start_mining with a target), so the sites run out one after another and each freed survey drone searches again while the other sites keep the drones busy, instead of every site running out within minutes and the belt going dry for an hour. A refused target falls back to any site. Controllers pick their own sites, so their drones are left alone."),
    ("1.255.0", "2026-10-25", "Diagnostics: checkboxes choose what a snapshot includes (stockpiles, controllers, belts, events, idle drones, raw device pages, fleets, logistics, relays, asteroids, last commands, performance, version history), kept for the next one. The sections that make requests share the 60-request budget, so leaving one out lets the others read more controllers, belts or idle drones; the rest only cost file size."),
    ("1.253.2", "2026-10-25", "Mining controllers get maintain_ratios again: the game now wants the ratios under configuration.ratios (it refused the flat form every pass for the Delta Force hub and the print-tilted schedules). Back to the belt no longer tries to fly drones a controller holds in another system (they cannot surge): they are released for a controller there, so Miner_7's 9EE3E14D no longer stops on three drones at SOLARES. Logistics balancing never sends a carrier back the way another of its class is still flying (plates went SOLARES to FALQUORYX and back two minutes apart)."),
    ("1.253.1", "2026-10-25", "A fleet mission whose members cannot all board (the carriers here are full) now stalls with an alert and retries by itself, instead of waiting silently: Surveyor 2 sat 41 h at FALQUORYX because its heaven vessel also held an FTL slingshot that is not in the fleet, so its eighth survey drone never fit. The note names such extra cargo, and Launch anyway also works on a mission stalled before leaving."),
    ("1.253.0", "2026-10-25", "Pausing the relay rollout (Map › Relays) now stops relay printing: relay print jobs still on their way are canceled, relay prints waiting in an autofactory queue for a system are dequeued, and relay orders waiting on a print are dropped (the rollout orders those systems again on Resume, without skipping them). While paused no relay order prints one, the Systems list and lost-print re-sourcing included; spares are still sent and idle relays switched on. A Pause prints button does the same while the rollout is not running."),
    ("1.252.0", "2026-10-25", "Surge spots follow the game docs: only the Oort cloud, the Kuiper belt and the entry point (a planet's L4/L5 is no longer counted: live dry runs cruised there). The system page lists its surge spots under Bodies."),
    ("1.251.2", "2026-10-25", "Bootstrap drones mine whatever the open sites hold, even a resource the belt's catalog does not list (mining drones mine volatiles too): at ISOLITHOR-BELT-1 six drones sat idle beside five sites of volatiles only."),
    ("1.251.1", "2026-10-24", "Every travel estimate uses the planned route (surge hops, a hub on the way, the off-ramp, the star before a spot in another system), not the game's own: a device's travel command (its preview names the waypoints and the time saved, a refused plan goes the game's way), the sector range check on automated trips (a trip over 24 h by the catalog is previewed by its planned route, so a hub can bring it under), and the asteroid mining trip time. The replicant travel form, Stars and Map previews had it since 1.243.0; fleet moves, missions and logistics go through the job runner, which plans every trip."),
    ("1.251.0", "2026-10-24", "Game v3.6.2. Simulations has a Data uploads card: devices with the data feature (such as a guidance chip) deployed at the replicant interface, with a replicant there, can be uploaded for analysis, by hand only since the upload consumes the device; devices elsewhere or stowed say why they cannot go yet. A scan that discovers a device (device.discovered) raises a notification. Console preset and API reference for the upload endpoint; the repo spec copy is refreshed. Hubs now help arrivals and cost upkeep only while active: the route planner already counted only our active hubs."),
    ("1.250.0", "2026-10-24", "Survey controllers adopt belt surveyors (confirmed live), belt surveyors first: when re-opening sites, in a mining fleet's belt_search, in a survey fleet's survey_system, in AMI surveys on arrival, and in the AMI schedules' and hand-off's adoption of idle drones. Without a controller belt surveyors still search or scan on their own."),
    ("1.249.0", "2026-10-24", "Belt surveyors are their own loadout item again (owner): 1.248.0's stand-in for survey drones is undone, so loadouts, the Fleets roster, prints and a bootstrap hub's wants count belt surveyors and survey drones separately. Everywhere the app works with survey drones it still takes belt surveyors too, belt surveyors first: belt searches, site re-opening, a mining fleet's work, asteroid scans, a bootstrap home's ratio and searches, a supply system's surveyors (belt surveyors picked first), a survey fleet's scans, and the counts."),
    ("1.248.1", "2026-10-24", "Planned routes name a system's star before a surge spot reached from another system, as the game requires. A hub plus the off-ramp (via CAELZAROR, ISOLITHOR-KUIPER) was refused (\"Cannot travel directly from CAELZAROR to ISOLITHOR-KUIPER (different systems)\") and the trip fell back to the game's route; now it goes via CAELZAROR, ISOLITHOR, ISOLITHOR-KUIPER. Applies to the replicant travel form and automated trips; a refused surge hop on an automated trip keeps only its hub waypoint."),
    ("1.248.0", "2026-10-24", "Belt surveyors are printed and shipped in place of survey drones. A fleet loadout's survey drones are filled by belt surveyors first (members, spares, then prints of belt surveyors once their blueprint is known); a loadout that names belt surveyors itself counts them on their own. The Fleets roster counts them in the survey drone row. Carriers attach them, since they can't stow. A bootstrap hub folds its belt surveyors into its survey drone count, and a supply system wants its full share of surveyors even when the vessel can only take survey drones: the loadout pass sends or prints the rest."),
    ("1.247.0", "2026-10-24", "Belt surveyors (said to search belts about 4x faster than survey drones) are used wherever belts get searched, and go first: re-opening sites at a worked-out belt and filling a belt's free site slots, a mining fleet starting work at its belt, and the asteroid scans. They search on their own (no AMI controller takes them). They count as survey drones on the belt viability card and the drone tally, in a bootstrap home's survey-per-miner ratio and its hub loadout, and a stationed fleet's belt surveyors at home fill its survey drone loadout (extra survey drones go spare)."),
    ("1.246.0", "2026-10-24", "Relay rollout: each seed system has its own radius (Map › Relays, one box per seed, or STAR:ly in the seeds list), so SOLARES can stay close while FALQUORYX reaches far. Seeds you don't set use the default radius. A system counts for the nearest seed whose radius it lies in."),
    ("1.244.0", "2026-10-24", "Mining fleets may work a hub home: a stationed fleet's home blocks mining missions (target list, Launch check, Prospects scoring) only when that fleet has miners in its loadout or among its members. Explore missions still keep out of every stationed home."),
    ("1.243.0", "2026-10-24", "A replicant's travel preview and Go plan the route like automated trips: surge hops to a Kuiper or Oort point, a hub on the way when the game's previews say it's faster, and the off-ramp nearest the destination. Before, the form sent only the destination and the game's own route takes none of them (FALQUORYX to ISOLITHOR-BELT-1 surged to ISOLITHOR-1-L4, then cruised 499 AU). The preview names the waypoints and the time saved against the game's direct route; a refused waypoint falls back to the game's route."),
    ("1.242.0", "2026-10-24", "Asteroid impacts (system.object_impacted, diversion.impacted) are warnings now, so they no longer raise the bell's badge; impact warnings stay errors. Messages: unread game messages come first with a blue edge and a dot, read ones (salvage notes the app marks read) are dimmed under a Read divider, the card shows how many are unread, and an unread only box hides the rest."),
    ("1.241.1", "2026-10-24", "Relay orders whose print never happened are retried. Relay (and ward, beacon) orders went to the two SOLARES autofactories, whose print queues hold only 10, so most prints never got queued; the order still said printing and sat until it expired after 3 days (73 relay orders on 2026-10-23). Now a print order with nothing in a queue, nothing tagged for it and no job on it after 20 min sends a spare (16 stock relays sat at the belts meanwhile) or prints again on a factory with a free slot, and its 3 days start over; with every queue full it waits for a slot and doesn't expire."),
    ("1.241.0", "2026-10-23", "Beacons reach the civilization's body. A beacon in a civilization's system but not at its body (most were left at the relay's L4 point by a relay run, with no vessel left in the system to move it) is now pinned to the body, and the loadout pass sends a carrier that picks it up and drops it there; until then no second beacon is printed. Beacons ordered for a system with a civilization are pinned to its body from the start, so the run drops them right there. Contracts then shows the beacon instead of in system."),
    ("1.240.0", "2026-10-23", "Logistics carriers spread over the hubs. One logistics fleet still works anywhere, nearest carrier first, but each hub (FALQUORYX, SOLARES; ISOLITHOR once it is within the sector range) now has a share of every carrier class, weighted by its demand over the last 3 days, at least one each, and a carrier idle 30 min at a hub over its share flies to a hub under it. The Logistics page shows a Carriers per hub card. The loadout supply range now defaults to the sector range (1728 ly) instead of 100 ly, so fleet moves and spares may borrow carriers from the other hub (a saved 100 becomes 1728; set it lower on Fleets settings to limit it again)."),
    ("1.239.1", "2026-10-23", "Fleet moves with one-seat carriers. A borrowed carrier in no fleet (a spare or taxi surge plate) that brings a moving fleet home one device at a time now waits at the drop while more of the batch waits, instead of flying home and back between trips (Miner 5 SADICHBIA to BADU: about 4 min a trip instead of 20). The strays list and the move alert say a member is waiting for a free carrier when the loadout pass has it queued, instead of nothing is bringing it home."),
    ("1.239.0", "2026-10-23", "Idle drones at a dry belt, and a supply system for a dry bootstrap hub. Idle miners now mine what the belt's open sites still hold, first what the factories they feed wait for (their own system's, or the hub their fleet sends to), instead of retrying a resource no open site has (ISOLITHOR-BELT-1: 7 miners idle on conductive while sites held silicates the autofactory needed). Idle survey drones search a belt with fewer than 5 open sites even when it isn't worked out. A bootstrap hub whose autofactory waits 3 h for a resource the hub belt lacks offers a supply system within 7.5 ly whose belt has it (your OK on the Fleets page): part of the hub's miners (supply miners setting, default 4) and survey drones move there, the vessel prints a relay for each system, a surge plate and a transport hauler, and the hauler rides the plate to bring what the hub waits for."),
    ("1.238.0", "2026-10-23", "Logistics task categories. Each request belongs to a category (queued prints, trades & contracts, rescues, shop listings, repair patrols, stockpile returns) and every free logistics carrier is given one category with work, which it keeps until that category runs dry, so rescues, shop visits and repair patrols are no longer starved by a long list of deliveries. Evacuations still go first with every carrier; leftover carriers then help any category, stockpile returns last. The Logistics page shows each request's category and each carrier's. The logistics fleets' repair devices are kept for repair patrols."),
    ("1.237.0", "2026-10-23", "Game v3.6.1. A new blueprint's notification says how it was unlocked (experience, achievement or decommissioning), and the Events feed lists blueprint.unlocked. Decommissioning a device made from components now unlocks the components' blueprints too: the device page and the components warning say so. API reference and game notes updated (the spec itself is unchanged)."),
    ("1.236.0", "2026-10-23", "Cargo rides where the attach points are. Each device type knows its hold and attach points, and a matrix container's one slot is its cradle (never cargo): cargo handed to it goes on the surge platform it is attached to, which flies. Surge plates, platforms and mobile fleets now carry beacons too (the carrier flies to the beacon, attaches it, detaches it at the drop). A platform with a populated matrix container attached counts as a replicant vessel everywhere in deliveries."),
    ("1.235.0", "2026-10-23", "Ordered beacons ride a carrier's multi-drop run with relays, so one vessel with a hold drops several (17 waited for a carrier each). Moving a beacon to a civilization's body no longer picks a vessel whose hold is full or that is itself towed (matrix container 10D7491E failed No storage space every 90 s), and a failed try waits 30 min. The idle-miner restart treats No <resource> remaining at any active site quietly and mines another resource of the belt for 3 h."),
    ("1.234.0", "2026-10-23", "Beacon and relay deliveries move again. A beacon comes out of the printer already monitoring, so the loadout pass took an ordered beacon (tagged to another system) for a placed one and never sent a carrier: 22 sat at the SOLARES and FALQUORYX belts. Relays go first: the logistics pass now leaves the nearest free logistics vessel hosting a replicant to the loadout pass where relays or beacons wait for an escort beyond the network (Logistics page: Kept free to escort)."),
    ("1.233.6", "2026-10-23", "A mining step the game refuses with \"No <resource> remaining at any active site\" is skipped quietly and no longer stops the job with an alert; a bootstrap fleet leaves that resource alone at the belt for 3 h and mines something else (its status says which resources no open site has)."),
    ("1.233.5", "2026-10-23", "Reverted 1.233.3: a bootstrap fleet's home receives materials only when the fleet is set to receiving on the Fleets overview."),
    ("1.233.4", "2026-10-23", "Bootstrap hub and outpost kits include a maintenance drone (tagged to the bootstrap, printed by the hub's autofactory)."),
    ("1.233.3", "2026-10-23", "A bootstrap fleet's home receives materials: stray stockpiles return to it when it's the nearest receiver, supplying fleets and delivered salvage can pick it, and the Logistics backlog counts stock there as received."),
    ("1.233.2", "2026-10-22", "The Prospects page scores stay put again (no stock weighting; it's where wards are chosen); "
     "only a mining fleet picking its next home weighs what waiting prints lack. Drones lean that way too: a gather_evenly "
     "AMI schedule on a mining controller runs maintain_ratios toward the resources waiting prints lack (among what its belt "
     "has), and Restart idle miners starts a drone on the most-needed one. Bootstraps are left out both ways."),
    ("1.233.1", "2026-10-22", "Prospect scores (a mining fleet's next home, bootstrap choices) weigh what waiting prints lack "
     "much more: up to 4× instead of 1.35×, so a belt rich in it beats a richer belt without it."),
    ("1.233.0", "2026-10-22", "System map: working drones orbit the site they work (a survey drone's tracking site, a "
     "miner's last mining event) instead of their location marker; drones with no known site still circle the location."),
    ("1.232.3", "2026-10-22", "README restructured for skimming: a map legend with icons drawn from the map's own "
     "markers (docs/icons, tools/make_legend_icons.py), a pages table and a screenshot grid; the full detail moved to "
     "docs/FEATURES.md in sections, tables and short bullets."),
    ("1.232.2", "2026-10-22", "Dashboard: long replicant names and locations on the Replicants card are cut short with an "
     "ellipsis (hover for the full text) instead of spilling out of the card."),
    ("1.232.1", "2026-10-22", "A mining controller whose salvage ran out ('depleted:recalling') goes back to its belt "
     "with its drones, including drones left recall_waiting (Miner_1 at AEMEROTH sat with 8 idle drones). Repair patrols "
     "go only to systems the relay network covers or a fleet's home, not ones lit by a passing replicant (one was "
     "stranded out of range at ERAJAELAE). A bootstrap fleet's home piles are no longer sent for (Delta Force at ISOLITHOR)."),
    ("1.232.0", "2026-10-22", "Dashboard: cards can be reordered (drag the handle, or the arrows) and folded, remembered per "
     "browser; Achievements moved to the bottom. Logistics backlog adds request age and lead time, carrier use and hold fill, "
     "stalled / auto-retrying missions and expired orders; a new Trends card shows devices by fleet role, mining output per "
     "hour (estimated from pile gains where something mines) and systems you can command / your relay network covers."),
    ("1.231.0", "2026-10-22", "Dashboard: Logistics backlog card, sampled every 10 minutes and kept 30 days (2d / 7d / 30d): "
     "resources not in a receiving stockpile (other piles, logistics holds), devices waiting to be moved (strays, to: / at: "
     "devices not there yet, rescues), and open / unmet logistics requests."),
    ("1.230.0", "2026-10-22", "Galaxy map: another player's hub (a star the catalog flags has_hub with no hub of yours) "
     "shows as the hub node in coral instead of your gold, with its own other hubs checkbox under Icons."),
    ("1.229.0", "2026-10-22", "System map: each working drone orbits its site as a small dot, clockwise; survey drones "
     "orbit farther out, counterclockwise, with a light blue scanning beam aimed at the site (the drones toggle hides them)."),
    ("1.228.1", "2026-10-22", "Hub routing reads the hub list and star positions from the shared catalog lookups instead "
     "of re-reading the whole star catalog for each trip."),
    ("1.228.0", "2026-10-22", "Hub routing uses every hub, not just yours: any star the catalog flags has_hub is tried as "
     "a waypoint on long automated trips (a hub speeds up every ship arriving in its system)."),
    ("1.227.0", "2026-10-22", "Blueprints: each device lists every other field the game sends with a value (relay range, "
     "print queue slots, strength, current hubs, and any field added later), zero and empty ones left out; the full "
     "description opens under the short one"),
    ("1.226.0", "2026-10-22", "Systems: Add a beacon covers every local civilization in the system (one beacon at each "
     "civilization body; the request stays open until all have one, sending a spare or printing the next as needed); "
     "a system with a beacon at one civilization but not another offers Add again"),
    ("1.225.0", "2026-10-22", "Systems and Prospects: remove now deactivates your ward, relay or beacon and marks it spare, "
                              "so a later add elsewhere can send it."),
    ("1.224.0", "2026-10-22", "Galaxy map: relay networks draw only their links, no ring at each relay system "
                              "(rings stay for relays on order, switched off, or in a suggested bridge)."),
    ("1.223.0", "2026-10-22", "Contracts: each contract and quiet civilization shows whether your beacon is at its body "
               "(green), only elsewhere in its system (amber) or missing (red)."),
    ("1.222.0", "2026-10-22", "Console: the release command lists only the devices that controller currently controls."),
    ("1.221.0", "2026-10-22", "Surge off-ramp: a trip to another system arrives at that system's surge spot nearest the "
               "destination (Kuiper, Oort, an L-point) when the game would arrive much further off, instead of cruising "
               "the rest (2D6BFDF1 surged to ISOLITHOR-1-L4, then had 499 AU to cruise to ISOLITHOR-BELT-1)."),
    ("1.220.0", "2026-10-22", "Sector range (the rescue range, renamed): every automated trip longer than a day at the "
               "game's surge pace, or of unknown length, waits for Confirm on the Automations page (one alert). Logistics "
               "carriers only serve stars within the sector range (1728 ly): a far sector gets its own logistics fleet. "
               "Cause: freighter 2D6BFDF1 sent from SOLARES on a 241 h trip to fetch the ISOLITHOR stockpile."),
    ("1.219.0", "2026-10-22", "Repair patrols: logistics carriers take the logistics fleets' own repair devices to the "
               "most worn systems that lack one (one per six worn devices, most missing capacity first), drop them at the "
               "worst device and set them to patrol. Trips over a day wait for Confirm, like rescues."),
    ("1.218.0", "2026-10-22", "Stalled fleet missions retry by themselves: the stalled phase runs again after 15 min, then "
               "30 min, 1 h … up to 6 h apart, eight tries in all, before waiting for Retry. A stall at a new spot starts "
               "over; only the first stall at a spot notifies. The fleet card shows the next try; comms-range stalls keep "
               "resuming once back in range."),
    ("1.217.0", "2026-10-22", "Galaxy map relay networks: each network has its own color (a new palette clear of the "
               "hazard red, resource orange and anomaly magenta), and a hub's links are a darker shade of it."),
    ("1.216.3", "2026-10-22", "Surge hops go in the trip's own `via` (one travel command, as the game takes it) instead of "
               "separate trips: the nearest surge spot when leaving from a belt or a body, then (inside a system) the spot "
               "nearest the destination, before any hub waypoints. A refused `via` takes the game's own route."),
    ("1.216.2", "2026-10-22", "Surge hops on departures too: a surge-capable device at a belt or a body first cruises to the "
               "nearest surge spot (Oort, Kuiper, entry point, a planet's L4/L5) when the game would cruise much further — "
               "leaving a system it cruises to the entry point (ISOLITHOR-BELT-1 → ISOBAREA: 3544 s, by the Kuiper belt "
               "515 s). Inside a system it then hops on from there."),
    ("1.216.1", "2026-10-22", "A bootstrap takes every device of its own aboard before it leaves for a new home (one set on "
               "its card) or the hub: before, a new home left the drones at the old one, and the hub move checked only the "
               "first device it found. A vessel already at its new home doesn't fly back for strays."),
    ("1.216.0", "2026-10-22", "Desktop wallpaper: every Galaxy page layer can be switched on or off (layers=, grouped as "
     "on the Galaxy page in the Octos add-on 1.5.0), and follow= keeps the galaxy centered on a replicant as it travels "
     "(the system view shows the system it's in). The galaxy map data names the device each replicant rides in."),
    ("1.215.0", "2026-10-22", "Logistics batches deals at one location: when several approved trades or contracts wait at "
     "the same place, the stock there pays the first ones and a single delivery brings what all the others lack (as far as "
     "the carriers hold); its replicant then fulfills them all. The others show as delivered together with it."),
    ("1.214.0", "2026-10-22", "Surge hops: a trip inside a system by a surge-capable device standing at a surge spot (Oort, "
               "Kuiper, entry point, a planet's L4/L5) hops first to the spot nearest the destination when that saves at "
               "least 30 AU (and a quarter of the cruise), then cruises the rest. A refused hop cruises as planned."),
    ("1.213.0", "2026-10-22", "A bootstrap's home can be set on its card (until the hub is chosen): it starts over there, "
               "compounding at that system's belt. Choosing the hub moves the home to it. Explore fleets without a survey "
               "controller send a drone parked at a Lagrange point to the belt (or a body) before it scans: the game refuses "
               "a survey from there."),
    ("1.212.1", "2026-10-22", "An explore fleet without a survey controller scans with its own survey drones again: a drone "
               "with no controller was taken for the (missing) controller's, so the work phase found none and every system "
               "was marked surveyed without a drone scan (Delta Force). A bootstrap fleet runs no missions: one left over is stopped "
               "on its next pass, and the mission runner skips bootstraps."),
    ("1.212.0", "2026-10-22", "Galaxy map layers are grouped by how they draw: view, clouds and glows, rings and waves, "
               "lines, icons. Every toggle and its saved setting stay as they were."),
    ("1.211.0", "2026-10-22", "Bootstrap hub and outpost choices weigh asteroid risk: a system with an incoming object "
               "now is never offered; each past asteroid there (up to 3) costs 10 points and hazard system tags 15, and the "
               "reasons say so. The hub's autofactory isn't printed while an object heads for the hub."),
    ("1.210.2", "2026-10-22", "Converting a fleet to a bootstrap from its Save row shows why when it can't (the message "
               "was swallowed), stops a running mission instead of refusing, and finds the heaven vessel when the replicant's "
               "matrix is deployed on its own. A bootstrap first takes a loose matrix of its own aboard, so the vessel never "
               "flies off out of command range. A rescue job is canceled when its device is in command range again (or "
               "joined a bootstrap) before the rescue moved it: the DELTA heaven vessel was still due to fly home to BADU."),
    ("1.210.1", "2026-10-22", "A rescue to a star whose position the app doesn't know (DELTA) waits for your Confirm too: "
               "its distance counted as nothing before, so it went without asking."),
    ("1.210.0", "2026-10-22", "Bootstrap is a fleet role: pick it in a fleet's role select and Save to convert the fleet "
               "(the Convert button is gone); Back to a normal fleet takes the role to return to. The Fleets overview shows a "
               "bootstrap's stage. Logistics never rescues a bootstrap's devices (out of range on purpose: drones left mining "
               "while the vessel surveys; seen at DELTA). The home kit counts what else is aboard (matrix, slingshot) against "
               "the hold, so no drones are left behind at the move."),
    ("1.209.3", "2026-10-22", "The system page shows an object (STAR-OBJ-n) only while it exists: an asteroid still "
               "open on the Defense page, or a structure in the latest scan. Past asteroids stay in Defense › Concluded."),
    ("1.209.2", "2026-10-22", "Beacons with a destination (to: / at:, a fleet or a contract), e.g. printed beacons waiting "
               "at a belt for their civilization's system, are no longer marked redundant and spare. A working fleetless "
               "beacon the civ beacon pass marks spare keeps the tag; before, that pass and Loadouts flipped it every few minutes."),
    ("1.209.1", "2026-10-22", "A stowed slingshot is no longer offered for firing (the game answers \"Slingshot must be "
               "deployed\"): the replicant page says which vessel holds it and to deploy it first."),
    ("1.209.0", "2026-10-22", "A logistics rescue with more than a day of travel waits for your Confirm on Fleets › "
               "Logistics (one alert; the OK holds two days). An asteroid whose name a former rock used is no longer "
               "closed by that rock's old impact event (FALQUORYX-OBJ-2 went unread and unevacuated). Propulsors still "
               "pushing leave 45 minutes before the impact (was 30; a Defense rule setting). A fleet mission stalled "
               "on 'out of comms range' resumes by itself once its members are back in range."),
    ("1.208.1", "2026-10-22", "A slingshot stowed in a vessel counts as being where the vessel is: firing it with the "
               "replicant (or its matrix) in the same hold, and linking it to a matrix in that hold, now work."),
    ("1.208.0", "2026-10-22", "Bill's BobNet move post no longer sends a replicant after him: it stops an ongoing follow, "
               "and following his trail is started by hand on the Trail page only. Get listing on his shop is a "
               "logistics job like any other shop's (after a move, once his shop is seen again)."),
    ("1.207.1", "2026-10-22", "Asteroid mining: of several survey drones searching a belt, the one whose search started last "
               "goes to scan the rock."),
    ("1.207.0", "2026-10-22", "Device scans on arrival (and the traffic poll) keep the equipment lockers they see: the "
     "Lockers and System pages list them with their code (new ones too), and a row's Retrieve uses that code directly."),
    ("1.206.1", "2026-10-22", "Asteroid mining: the scanning drone is an idle survey drone, else one searching a belt for a "
               "new site (called off first); never one tracking a site."),
    ("1.206.0", "2026-10-22", "Console: presets for the rest of the live API (webhook, overview, replicant profile, "
               "scan, mine, print, transfer, teleport, cancel travel, relay posts, permissions, trades, research, simulations, "
               "location events, megastructure contributions, all leaderboards, blog posts), each with a description."),
    ("1.205.2", "2026-10-22", "Asteroid mining: a survey drone stays at a rock being mined and scans it every 30 minutes (a "
               "setting) until the cutoff, instead of a visit every 6 hours."),
    ("1.205.1", "2026-10-22", "Asteroid mining: a rig is sent only when, after the trip (the game's travel preview), an hour of "
               "mining (a setting) is left before the one-hour cutoff."),
    ("1.205.0", "2026-10-22", "Asteroid mining rule (game v3.6.0, off by default, on Map › Defense): fracture rigs mine "
               "asteroids one resource at a time in your priority order, idle rigs in the system go to a rock with a free "
               "slot, rocks you launched keep a share of each resource for their terraform effect, a survey drone scans "
               "rocks for exact amounts, and the stockpile is hauled out while they mine. A diverted or off-target rock "
               "now recalls only the propulsors early; rigs keep mining until the hour before the ETA."),
    ("1.204.0", "2026-10-22", "Console: every preset has a short description, and a new Lockers group finds equipment "
               "lockers and retrieves one (POST /devices/{locker}/retrieve). Duplicate presets removed."),
    ("1.202.0", "2026-10-22", "Game v3.6.0: an off_target asteroid (system.object_off_target) counts as diverted, so no more "
               "propulsors are sent or printed for it, and its devices are evacuated (it is flung out at the ETA; before, "
               "evacuation skipped it). Defense shows the resources left on an asteroid; impact alerts give the "
               "description and say when a mined-out rock had no terraform effect."),
    ("1.201.1", "2026-10-22", "Lockers: the Retrieve-by-code card from 1.200.0 is gone (the row's Retrieve does it)."),
    ("1.201.0", "2026-10-22", "Lockers: once a locker's price is all on site, its row offers Retrieve instead of Deliver; "
     "it scans from your replicant at the locker and retrieves."),
    ("1.200.0", "2026-10-22", "Lockers: retrieve straight from a locker's code (the docs' POST /devices/{code}/retrieve); "
     "the scan for lockers reads every page and falls back to an unfiltered scan."),
    ("1.199.0", "2026-10-21", "A device pinned to a spot (at: tag, e.g. a locker's price) is dropped right at that spot by "
     "its carrier, not at the system's entry point; one that can't fly and sits elsewhere in its pin's system is "
     "fetched by a carrier (3 compute cores for the TWAFFY-OORT locker were left at TWAFFY-11-L4)."),
    ("1.198.0", "2026-10-21", "Galaxy map: each galactic region gets its own background color, a soft glow round "
     "its stars. The region the view is centered on has none; the others fade in with their distance from the view's "
     "center. A region colors checkbox under layers turns it off."),
    ("1.197.0", "2026-10-21", "Extra relays are marked spare before delivery: a relay waiting to go to a system where "
     "one of yours already relays, or a second one bound for the same system, loses its to: tag and becomes spare "
     "where it is. One already aboard a carrier or on a running job keeps its trip and is spared on arrival."),
    ("1.196.0", "2026-10-21", "Relay, ward and beacon orders never print a second one for a system when a print "
     "tagged for it is already printing or waiting in a factory queue. An extra relay idle in a system where one of "
     "yours already relays is marked spare, so the next order sends it on."),
    ("1.195.0", "2026-10-21", "Relay deliveries: a carrier fills its hold with relays for several systems even when "
     "another replicant printed them (they are handed over as they board); before, those went one per trip and many "
     "orders expired. A new relay, ward or beacon order sends one already tagged for that system instead of printing "
     "another. Diagnostics snapshots list every device past 500, plus the relay orders and rollout state."),
    ("1.194.0", "2026-10-21", "Fleet missions: a carrier still outside the target system with the crew aboard "
     "(the trip there did not take it) flies again before unloading or working, instead of stalling on \"the survey "
     "controller is in another system\" at every resume; it stalls with the reason after two more tries."),
    ("1.193.0", "2026-10-21", "Survey missions: a member too far to cruise to its work spot (over the Fleets › settings "
     "limit) rides the fleet's carrier there instead of stalling, and a survey crew is never dropped at the Kuiper belt "
     "or Oort cloud: with nothing known inside the system yet it stays aboard until the work phase takes it in."),
    ("1.192.0", "2026-10-21", "Lighter engine pass: lookups over the star catalog (positions, wards, place tags, "
     "prospecting) are built once per catalog update instead of copying the whole catalog several times a pass, and the "
     "season copy (megabytes) is no longer read every pass just to check its age. A pass on a 42,000-star catalog went "
     "from 1.6 s to 0.4 s in testing, so pages wait less behind it."),
    ("1.191.0", "2026-10-21", "A spare given a destination is no longer spare: pinning one (locker delivery, components, "
     "simulation prep) drops its spare and stock tags, and the loadout pass drops the spare tag from any device with a "
     "to: or at: pin that is not just being gathered at the spare depot."),
    ("1.190.0", "2026-10-21", "Faster Fleets pages: the loadout plan, prospect rankings and destination lists are kept "
     "for an hour instead of recomputed on every load (Fleet details took 31 s live); a fleet or loadout edit or the "
     "Recompute button refreshes them."),
    ("1.189.0", "2026-10-21", "A device's page says what it's doing: a fleet member shows its fleet's status (mission, "
     "phase and latest step, stationed, relocating), a logistics vessel its current task and step, any device the "
     "automation job working it."),
    ("1.188.0", "2026-10-21", "Strays: members away from their stationed fleet's home are listed on the Fleets page; "
     "one riding another fleet's idle carrier is let off for the loadout pass to bring home, one stuck away an hour is "
     "reported once, and a move to a new home stays open (and is reported) until every member is there."),
    ("1.187.0", "2026-10-21", "Fleet members stay with their fleet: an idle logistics carrier takes another fleet's "
     "members home instead of dropping them at a receiving point, and any carrier lets off other fleets' members it "
     "would carry away before it leaves on a trip."),
    ("1.186.2", "2026-10-21", "The logistics drop-off never lets off a replicant: matrices, matrix containers (the "
     "cradle feature), vessels hosting a replicant, and anything with a matrix inside stay aboard."),
    ("1.186.1", "2026-10-21", "Auto survey on arrival leaves a fleet's vessel and its passengers alone away from the "
     "fleet's station (Surveyor 1's heaven vessel, flown into PHEVENIA, had its survey controller and a drone deployed "
     "and sent off while the fleet was boarding them)."),
    ("1.186.0", "2026-10-21", "Fleet missions board anyone not aboard before every leg and before the trip home, not "
     "only before the first departure (a survey fleet left AINELRAMU for PHEVENIA without its survey controller, which "
     "the recall had withdrawn but never boarded)."),
    ("1.185.0", "2026-10-21", "A fleet's new home no longer waits for a complete loadout: it moves now and the loadout "
     "pass fills it there. A survey fleet still collects every member it has first, from other systems too. A new home "
     "stays pending only while nothing could be commanded there."),
    ("1.184.0", "2026-10-21", "Galaxy map: markers from the system scans' tags, an orange gem (lower left) for resource rich "
     "and a magenta spiral (upper right) for an anomaly, each with its own checkbox; a star's info lists all its tags "
     "(hazardous ones in red)."),
    ("1.183.0", "2026-10-21", "Mining fleets moving to a new home no longer assemble first: their own carriers and the "
     "logistics fleets' each load as many members as they hold and leave as they fill. Survey fleets still collect every "
     "member, from other systems too, and move together."),
    ("1.182.0", "2026-10-21", "Systems page: a System tags section lists every tag in the cached system scans with the "
     "systems carrying it, most common first; hazardous tags in red."),
    ("1.181.1", "2026-10-21", "Galaxy map: the hazard haze also marks systems whose scan tags them hazardous (the tags "
     "shown next to a system page's name); the star's info lists those tags."),
    ("1.181.0", "2026-10-20", "Galaxy map: a red haze pulses around systems an incoming object still threatens (the object's "
     "system and its impact target's, from Defence), with its own hazards checkbox; the star's info names the object and "
     "the time to impact."),
    ("1.180.4", "2026-10-20", "Logistics no longer tries to fulfill a contract or trade while part of its price is still on "
     "its way (Construction Boom at PERHALIEL-4 failed every pass with Event criteria not met): it waits for the deliveries. "
     "Loadouts send only a vessel hosting a replicant to pick up devices in a system outside the relay network, also when "
     "the destination is covered (a surge platform flew alone into SOL for a gas separator and was stranded there)."),
    ("1.180.3", "2026-10-20", "Fleets: the Templates grid spans the full page width (Settings below it). Blueprints: the Plan "
     "card sits above a full-width blueprint list instead of beside it, so the list no longer ends up squeezed under it on a phone."),
    ("1.180.2", "2026-10-20", "Logistics no longer rescues a device out of command range when its at: tag names the spot "
     "where it is: it was stocked there on purpose (compute cores at MIRFAKA-OBJ-1 sent a heaven vessel to fetch them)."),
    ("1.180.1", "2026-10-20", "Prints the app queues to fill a locker's price, a simulation's cores or missing components are "
     "spread over the autofactories at the chosen stockpile, evenly by print time, instead of all going on one of them."),
    ("1.180.0", "2026-10-20", "Stars: one route-from dropdown of replicants above the list and a preview button on each star, "
     "instead of a button per replicant on every row. Demo galaxy: systems answer scans (planets, a belt) and another "
     "player's outpost shows up; the System screenshot shows ELNYXOTH."),
    ("1.179.0", "2026-10-20", "Demo galaxy for the mock server (RS_MOCK_DEMO=1): about 2,100 real star positions, 44 systems, "
     "500 devices and 18 replicants shaped like a live account, with made-up names and codes "
     "(tools/make_demo_galaxy.py builds it from a snapshot). The screenshots in docs/screens now show it."),
    ("1.178.0", "2026-10-20", "Screenshots of every page in docs/screens, shown in the README (taken from the mock game "
     "server); tools/screenshots.py takes them again."),
    ("1.177.0", "2026-10-20", "Story card: the season's likely end (the latest end date among storylines and events, "
     "2026-10-31 for season 3) with days left; the game's own season end date wins if it ever sends one."),
    ("1.176.0", "2026-10-20", "Live API spec checked (one new endpoint, GET /overview, already read; repo openapi.json "
     "refreshed). Story card: shows each item's end date, event reward, its list of stars or datacenters and the Ark's stop."),
    ("1.175.0", "2026-10-20", "Shop list: Get listing reads a shop's trades now when a replicant of yours is in its "
     "system (the game answers only then), else logistics sends a device hosting a replicant there at the lowest "
     "priority (new tier 6, shop listing) and the trades are read once it arrives. For Bill's shop it follows his trail "
     "once from SOL and reads the trades when the shop is found."),
    ("1.174.0", "2026-10-20", "Refresh traders says what it found: how many replicants it asked, how many traders the "
     "game listed, and any errors (it used to show nothing when the directory was empty). The traders table shows the "
     "last directory read and what the game's directory covers. A shop whose trades can't be read shows its trade "
     "count and stock, and a directory entry without a location (Bill's) keeps the last known one."),
    ("1.173.0", "2026-10-20", "Device scan on arrival (new rule, on by default): a replicant's vessel arriving in another "
     "system scans its devices at once, not at the next traffic poll. Every device scan now adds other players' trade "
     "controllers to the shops list, with their trades, since system scans don't list shops."),
    ("1.172.0", "2026-10-20", "New page Map › Terraforming candidates: surveyed planets and moons rated for a species "
     "(picker), ranked by the estimated time to habitable with a kit of n devices of each kind, showing each attribute's "
     "gap, the devices it takes, the distance to your nearest autofactory and whether the system is commandable (both "
     "as filters). Gravity out of range, gas giants and intelligent natives are dropped. Read surveyed bodies reads "
     "their details (25 a click, again after a week). README caveats updated."),
    ("1.171.0", "2026-10-20", "Shops stay listed until you remove them (Remove on the traders table, after you checked): "
     "a failed trade, a trader refresh that no longer lists a shop out of reach, or a system scan without it (it said "
     "shops: [] at ROSALIATE with a shop there) no longer drops it. Shops with no trades read are listed too. A BobNet post (X is open "
     "for shoppers! ... Find me in the Oort) moves that owner's shop to the poster's system (STAR-OORT), or lists it "
     "until its controller is seen. Bill is the exception: closed from his BobNet move post until seen again."),
    ("1.170.0", "2026-10-20", "Galaxy map: the dashed routes of ships in transit and of fleets move toward where they are "
     "going (still when the system asks for reduced motion). Fixes from a code review: lookbacks over game events (devices "
     "given away in trades, canceled prints) compare real times, not text in the game's -04:00 offset, which cut 4 hours "
     "off each window; two unused reads dropped and dead code cleaned up."),
    ("1.169.2", "2026-10-20", "Fixes from the 17:08 snapshot alerts: an attach that finds the device on another carrier "
     "has that carrier detach it (a deploy only frees stowed devices); cargo on a carrier a running job holds waits for "
     "it; a delivery that failed twice sits out 6 hours; no return trip for a pile an AMI ferry already moves, and a "
     "return load takes what is left; an unescorted trip does not leave for a system gone out of comms range; ETAs in "
     "the log are real UTC."),
    ("1.169.1", "2026-10-20", "Logistics: an unmet request says where it loads and where it goes, how many cargo devices "
     "are on jobs, moving or taken by higher requests, and why the nearest free one was passed over; a rescue lists each "
     "vessel with a replicant aboard and what keeps it."),
    ("1.169.0", "2026-10-20", "An approved trade holds only the nearest logistics vessel with a replicant aboard (it held "
     "them all, so fleet carriers towing a replicant sat out relay runs and rescues). A device's page offers attach to a "
     "carrier at its location, stowable devices included."),
    ("1.168.0", "2026-10-20", "Blueprints: each device says how it travels between systems (flies itself, stowed, "
     "attached, or compacted then attached) and what it carries (hold and attach slots, cargo)."),
    ("1.167.3", "2026-10-20", "Notes only: travel via a waypoint to a body in another system is confirmed live (the "
     "game flies the final leg once the destination star is the last waypoint)."),
    ("1.167.2", "2026-10-20", "Logistics: a priority you pick shows at once (it used to wait for the next pass, so the "
     "reload looked like it was cleared), the menu keeps it selected, and evacuation and rescue are accepted too."),
    ("1.167.1", "2026-10-20", "A device reserved for a system (relays above all) loses its stock tag along with spare; "
     "the stock pass also drops it from devices already taken for a fleet or a system."),
    ("1.167.0", "2026-10-20", "Travel via a waypoint (by hand or a hub route) adds the destination's star when the "
     "destination is a body in another system, as the game requires. Logistics fly a carrier that tows a replicant's "
     "matrix container by the carrier's own travel (the replicant's travel moved the container, which can't surge). AMI "
     "schedules skip controllers out of comms range. Diagnostics snapshots include the logistics state and jobs."),
    ("1.166.2", "2026-10-20", "Logistics: an approved shop trade in a system warded by someone else (SOL) is a request "
     "again; the ward lock only keeps contracts out, as for missions."),
    ("1.166.1", "2026-10-20", "While an approved shop trade waits on logistics, the loadout pass (device moves, relay "
     "runs) leaves the logistics vessels with a replicant aboard free, so one can fulfill the trade before it expires."),
    ("1.166.0", "2026-10-20", "Every vessel in a logistics fleet is available to automation, replicant vessels included: "
     "the loadout setting 'Allow replicant vessels as carriers' and the civ-beacon rule's 'use replicant vessels' option "
     "are gone. Another fleet's replicant vessel still isn't borrowed inside the network."),
    ("1.165.1", "2026-10-20", "Device page › Carrier: a device too far to cruise over to the carrier is picked up by "
     "the carrier (nearest stop first) instead of being sent on a long cruise that the engine then refused."),
    ("1.165.0", "2026-10-20", "Logistics: an idle carrier drops off leftover cargo and devices unrelated to its work "
     "(not logistics devices, its replicant or matrix, or devices bound somewhere) at the nearest receiving fleet or hub."),
    ("1.164.1", "2026-10-20", "Galaxy map: a label that would cover another fades out where it is instead of jumping "
     "below it, and fades back in when the spot is clear; crowded star names fade rather than pop."),
    ("1.164.0", "2026-10-20", "Relay rollout: no fixed number of orders at a time; as many stay open as logistics "
     "vessels with a replicant have free hold slots. Loadouts: a carrier fills its free hold with relays bound for "
     "several systems at the same pick-up point and drops them system by system, nearest first."),
    ("1.163.0", "2026-10-19", "No automatic assignment outside the network: a fleet's next home and an explorer's or "
     "scout's next system must be commandable (an active relay network, one with a replicant in it, or a replicant "
     "riding along), not just have a relay. Salvage counts like a belt when ranking systems."),
    ("1.162.1", "2026-10-19", "Fixes from a snapshot: a loadout carrier's room counts what the game lists aboard "
     "(haulers already attached made attaches fail with full capacity); no belt search for 90 minutes after the game "
     "refuses one with Maximum active sites; a fleet doesn't relocate (or fly solo) to a home outside an active relay "
     "network without a replicant aboard: it stays pending, and a relocation under way stalls before traveling."),
    ("1.162.0", "2026-10-19", "Map › Relays: Relay rollout puts a relay in every system around seed systems you name, "
     "nearest first and chained outward, a few orders at a time; failures are skipped until retried."),
    ("1.161.0", "2026-10-19", "Galaxy map: markers get their own shapes (replicant diamond, devices square, hub node, "
     "new-find starburst, scanned dotted ring, prospected brackets) instead of nested rings; markers, mining sparkles "
     "and names shrink and fade with distance from the view's center; crowded star names keep the most important one."),
    ("1.160.1", "2026-10-19", "BobNet: the live feed shows the system each poster is in, and Recent history includes "
     "NPC posts."),
    ("1.160.0", "2026-10-19", "Season changes: a new season number in /overview pauses automations until you resume them "
     "(banner, Dashboard › Story, or pause by hand); a copy of devices, fleets, loadouts, orders and star positions is "
     "kept every 6 hours and frozen while paused."),
    ("1.159.0", "2026-10-19", "Dashboard: a Story card from the game's new GET /overview (season, storylines, events "
     "with their location, opportunities, NPCs), read every 30 minutes."),
    ("1.158.1", "2026-10-19", "A component the game refuses to print (climate processors need a terraform monitor, "
     "whose blueprint is locked) no longer blocks the item's own print: it is logged and the item queued."),
    ("1.158.0", "2026-10-18", "A print that needs components uses the ones already at the factory and pins spares "
     "before printing new ones; Contracts: Restart prints for prints that never came out."),
    ("1.157.0", "2026-10-18", "Long automated trips go via one of your hubs when the game's previews say that is at "
     "least 10 min and 5 % faster (arriving at your hub is 25 % faster); a refused waypoint goes direct."),
    ("1.156.0", "2026-10-18", "Systems page: a distances from picker (as on Mining prospects), a Distance column, and "
     "the list sorted nearest first."),
    ("1.155.0", "2026-10-18", "Galaxy map: the layer checkboxes, the legend and the info panel fold away (remembered in this "
     "browser); selecting a star or measuring opens the info panel again."),
    ("1.154.0", "2026-10-18", "Components (and simulation cores) are printed at an autofactory where they're needed first, "
     "then in that system, before the least busy one elsewhere."),
    ("1.153.0", "2026-10-18", "Comms coverage corrected: a relay's range only links it to other relays, and it delivers "
     "commands to its own system alone. A system is commandable only with a relay or hub of an active network in it, or "
     "a replicant. Logistics, rescues, scouting and auto-relocation follow; the relay map's coverage too."),
    ("1.152.0", "2026-10-18", "Comms coverage: a system where your devices report out of comms range (and none in range) "
     "isn't counted as commandable, whatever the relay distances say, so logistics sends a replicant along or doesn't go."),
    ("1.151.0", "2026-10-18", "Component prints: every print the app queues puts its component devices ahead of it on the "
     "same factory, tagged like the item; a factory waiting for components gets spares sent or them printed at another "
     "autofactory. Blueprints list component devices and an all-in material cost."),
    ("1.150.0", "2026-10-18", "Defense: a propulsor still pushing is deactivated before it's recalled (it won't travel while active)."),
    ("1.149.0", "2026-10-18", "Fleets: a recall's wait for a drone ends as soon as the drone is aboard a carrier at the "
     "meeting point (a survey controller with recall on stows them itself; each wait used to run out its hour). Lockers: "
     "a Deliver button sends a locker's price (spares pinned there, the rest printed), and the System page lists its lockers."),
    ("1.148.0", "2026-10-18", "Systems: a scan's system objects (megastructures at STAR-OBJ-n, like TWAFFY's Derelict Ring) "
     "are listed as travel destinations and on the System page."),
    ("1.147.0", "2026-10-18", "Logistics: pick-ups any job still has to make (fleet missions and relocations too), and "
     "loads made since the last stockpile poll, are reserved; a replicant a job is about to move no longer counts as "
     "covering its system, so such deliveries get an escort. Asteroid alerts no longer repeat the impact time; a "
     "stalled prospecting tour no longer reports the move that brought it there."),
    ("1.146.0", "2026-10-18", "Loadouts: deliveries use logistics-fleet carriers (or spare carriers in no fleet); "
     "another fleet's carrier only picks up its own fleet's members and is never borrowed."),
    ("1.145.0", "2026-10-18", "Loadouts: a carrier borrowed away from its fleet's home goes home to its fleet after "
     "the delivery, not back to where it was borrowed (Miner 0.5's cargo vessel flew back to FRANZAN)."),
    ("1.144.0", "2026-10-18", "Device list: filter by owning replicant (by name), e.g. to reassign the devices of a "
     "replicant gone into a simulation with the bulk change_owner command."),
    ("1.143.0", "2026-10-18", "Terraforming training: a run's console shows and graphs only that run's reports (the "
     "training world keeps its name from run to run), and a run's end clears every report from the virtual galaxy. "
     "Real terraforming is unchanged."),
    ("1.142.0", "2026-10-18", "Terraforming console: the device cards keep a fixed order by what they primarily do "
     "(Control, then temperature, pressure, oxygen, toxicity, hydrosphere, biosphere) and never move; out-of-range "
     "values only mark the cards that fix them."),
    ("1.141.0", "2026-10-18", "Terraforming console: sliders no longer snap back. A world card is not redrawn while "
     "one of its controls is held (touchscreens too); a redraw arriving meanwhile is fetched again on release. A slider's "
     "number follows it, and a setting the game has not confirmed yet is dashed, like a switch."),
    ("1.140.0", "2026-10-17", "Terraforming console: the monitor and the regulator share one Control card, first; the "
     "device groups follow in order of what they fix (main effect on an out-of-range value, then side effects, then the "
     "rest), each marked with what it fixes."),
    ("1.139.0", "2026-10-17", "Simulations: queuing asks the interface at once whether it offers the scenario and at "
     "what entry cost (refused with what it does offer), then preps right away: cores counted, the replicant sent. "
     "A free run shows Entry cost: free."),
    ("1.138.0", "2026-10-17", "Logistics reaches every logistics device, however far: the supply range no longer "
     "limits it. Nearer devices (by relay hop) still go first, and a carrier to ride is picked nearest first too."),
    ("1.137.0", "2026-10-17", "Terraforming console: switches and settings no longer flip back. What you commanded "
     "shows (dashed while pending) until the game reports it, up to 2 min; a world's controls and refreshes no longer "
     "overlap"),
    ("1.136.0", "2026-10-17", "Terraforming console: each world refreshes itself every 15 s, with lights, a gauge and "
     "an hour-long graph per attribute (target range shaded), switches, strength sliders and direction pickers that "
     "answer at once. Fix: direction and strength now show as set (read from the device's settings), not reset to increase"),
    ("1.135.0", "2026-10-17", "Terraforming judges worlds for a target species: ranges from GET /species environment "
     "(Humans by default, selectable and remembered), including biosphere and tectonic; readiness, heading and the "
     "regulator warning follow them"),
    ("1.134.0", "2026-10-17", "Terraforming: the regulator doesn't lock in (it holds temperature, pressure and "
     "hydrosphere and can be switched off): wording fixed, and the page shows since when it has been regulating"),
    ("1.133.0", "2026-10-17", "Terraforming: each world says whether it's ready to lock in or which values are out of "
     "the habitable range, and the regulator's confirmation says so (the training didn't end with values out of range)"),
    ("1.132.0", "2026-10-17", "Terraforming: a Heading column (in range in N ticks, leaves the range, moving away; "
     "30 s ticks), and a running monitor's own report (terraform_status in the device list) shows when no event has"),
    ("1.131.0", "2026-10-17", "Terraforming training controls: the Terraforming page on a run (?sim=) with its devices, "
     "the monitor's values against the habitable ranges, all on / all off per kind, and a confirmation before the "
     "regulator locks the world in. The engine no longer plays a build order in that scenario. TODO.md started"),
    ("1.130.0", "2026-10-17", "Build orders mine carbon: the built-in orders now mine in a mining drone's cost ratio "
     "(mine: structural 4, conductive 2, carbon 1, silicates 1; stored copies updated). mine: takes weights and rejects "
     "unknown resources; saving refuses an order whose print needs a resource no earlier step mines"),
    ("1.129.0", "2026-10-17", "Simulations page: Available simulations lists every known replicant interface (also "
     "ones other players' device scans saw) with its scenarios, read every 6 h or on demand; Approve one and its entry "
     "cost and a replicant go there. Free scenarios (terraforming training) need no compute core. Build-order buttons "
     "for the new steps"),
    ("1.128.0", "2026-10-17", "Simulation build orders: new steps survey, controller: <directive>, next system, each "
     "system: / repeat. A built-in Mining Rush: spread out order prints drones, survey drones and a mining controller, "
     "hands each system to its controller and flies on. A yield quota counts every system mined"),
    ("1.127.0", "2026-10-17", "Keep in stock moves to the loadouts: a Stock column beside Want in each fleet's loadout "
     "editor and a second box per type in the Templates grid (followed by the template's fleets); printed at the fleet's "
     "home. The Fleets overview box is gone"),
    ("1.126.0", "2026-10-17", "Print queues: move a waiting print to the front, up or down (the queue is rebuilt, since the game "
     "can't reorder). Printing hubs (fleets taking materials in) can keep device types in stock as spares: printed one at "
     "a time on an idle factory, supplied by logistics last, kept behind other prints. Idle logistics devices gather at "
     "the nearest printing hub, towed by a free carrier when they can't fly"),
    ("1.125.0", "2026-10-17", "Simulations: when one of a run's jobs finishes, its next step starts at once instead of on the "
     "next engine tick (a minute of real time is much more of the run's faster clock). Galaxy and System maps draw stars "
     "by size: the scan's radius when known, else the typical radius of the spectral class. In a simulation's galaxy map "
     "the rings shrink to fit the virtual stars' tighter spacing"),
    ("1.124.0", "2026-10-17", "Galaxy map: a prospecting observatory shows only its wave (the cone is gone)"),
    ("1.123.0", "2026-10-16", "Galaxy map: a prospecting observatory's cone is gray, and a wave runs out from its system to "
               "the cone's reach, like the survey wave"),
    ("1.122.0", "2026-10-16", "Civilization beacons: the automatic pass never has a replicant print one on its vessel any more "
               "(a replicant sitting at the event body still did, since its print lands in the vessel's queue); the "
               "'Print on a replicant's vessel' option is gone. Place beacon on the Traffic page can still do it"),
    ("1.121.0", "2026-10-16", "Device page: stowed in, attached to, controller and the other device-code fields link to "
               "that device, and a carrier's stowed and attached devices are links too"),
    ("1.120.0", "2026-10-16", "Fleets: materials setting is receiving or supplying the nearest receiver (no need to pick a "
               "fleet); the overview shows which receiver that is; missions that ferry deliver to the receiver nearest "
               "their belt"),
    ("1.119.0", "2026-10-16", "Fleets: assemble first stops the fleet's AMI controllers (clears directives, withdraws launched "
               "ones, releases their drones) so drones sent to board aren't pulled back to work or into new scans; a move "
               "refused while a drone scans waits for the scan and tries once more"),
    ("1.118.0", "2026-10-16", "Prospector fleets: before each move the carrier collects every member it doesn't carry yet "
               "(the matrix containers stayed at home), then takes the observatory on; members it can't take are named "
               "in the tour note"),
    ("1.117.0", "2026-10-16", "From the OpenAPI spec: Leaderboards and Blog pages (write, edit, delete your posts); game "
               "API health on the dashboard; system pages show location events, the game's stockpiles and nearby stars "
               "(added to the map); replicant event log; device permissions with grant / revoke; console presets"),
    ("1.116.0", "2026-10-16", "Game v3.5.2: devices a print uses up count as used from print.started; a canceled print's "
               "returned devices aren't lost (and its countdown clears); tutorials show their graduation; terraforming "
               "explains a world with no effects (settled by a species); stars show their radius"),
    ("1.115.0", "2026-10-16", "Simulations: a run's device list and galaxy show only the virtual galaxy (the game lists the "
               "replicant's real devices too); the run player no longer counts real devices as the run's"),
    ("1.114.0", "2026-10-16", "Simulations: a run's devices and galaxy now open the normal Devices page and Galaxy map on "
               "that run's own data (?sim=<run>), with a banner; the separate world page is gone"),
    ("1.113.0", "2026-10-16", "Fleets: mining and survey fleets come home for repairs when a member is at or below 50 % "
               "(recall, return, unload as usual); at home, members below 85 % are deployed from their vessel so the "
               "maintenance drone repairs them"),
    ("1.112.0", "2026-10-16", "Simulations: Runs in the game replaces the raw view: each run with its replicant and time "
               "left, End early, and a devices & galaxy page per run (devices, stock, a top-down map of the virtual "
               "stars around its replicant)"),
    ("1.111.0", "2026-10-16", "Simulations: build-order steps as buttons (scan system, deploy all, mine until objective; "
               "mine: with resource checkboxes; print N of any blueprint; wait: N of a resource or total; undo)"),
    ("1.110.0", "2026-10-16", "Simulations: programmable build orders. Write named orders on the Simulations page (scan "
               "system, deploy all, mine: resources, print N type, wait: N resource, mine until objective); the next run "
               "follows the one you choose, the run card crosses off each step and the timeline records when"),
    ("1.109.0", "2026-10-16", "Simulations: the virtual galaxy (VIRT… systems) is kept apart from the real one. Its devices, "
               "stockpiles, stars and surveys are stored separately and its events only wake the run's own jobs (no "
               "alerts, timers, rules or survey marks); what an earlier run left among the real data is moved out at "
               "startup. The Simulations page shows it in a Virtual galaxy card"),
    ("1.108.0", "2026-10-16", "Simulations: a run the game reports as yours but the app has no record of is taken over "
               "(checked every 5 minutes); the prep pass no longer saves over a run started meanwhile; the game's view "
               "of the run shows whenever the interface is known"),
    ("1.107.0", "2026-10-15", "Simulations: the datacenter's replicant interface (Bill's F4791EDF at MIRFAKA-OBJ-1) is "
               "known from the start; a device scan from the replicant there confirms or corrects it once per run"),
    ("1.106.0", "2026-10-15", "Dashboard: Achievements panel (yours with XP and when, total XP, and the ones still to "
               "earn with how many players have them)"),
    ("1.105.0", "2026-10-15", "Jobs that move a scanning survey drone wait for its scan to finish first (no more "
               "'Cannot cruise while scanning' stopping an assemble or recall). Attach steps refused as already "
               "attached: done if it rides a carrier of the same fleet; otherwise it is deployed, then attached again"),
    ("1.104.0", "2026-10-15", "Attach steps: a device already attached to that carrier counts as done; attached to "
               "another carrier, it is detached there and attached again (no more stopped prospecting tours)"),
    ("1.103.0", "2026-10-15", "Fleets: the status table and the fleet cards list fleets alphabetically by name"),
    ("1.102.0", "2026-10-15", "Auto-scout: worn members of a fleet back home for repairs are deployed out of their "
               "vessel, since only deployed devices get repaired"),
    ("1.101.0", "2026-10-15", "New from the docs: Terraforming page (Map: each monitored world's status, couplings, bio "
               "seeder checklist, device strength / direction / on-off; dropping rocks: detect Kuiper objects, launch with a "
               "vector charge, steer — rocks you launch aren't diverted by asteroid defense); Simulations: research topics at "
               "the interface, all-player leaderboards, the game's view of a run; Economy › Lockers: equipment lockers. "
               "Fleets routes moved to their own module. CLAUDE.md: game facts and token-saving practice."),
    ("1.100.0", "2026-10-15", "Game messages saying \"Salvage discovered:\" are marked read (any text field, either id / "
               "read field name). Civilization beacons, asteroid-defense propulsors and maintenance drones are never printed "
               "on a vessel (replicant vessels take print orders too): only on an autofactory."),
    ("1.99.0", "2026-10-15", "Galaxy map: a violet hexagon marks megastructures (from system scans, your contributions and "
               "the MIRFAKA datacenter), with its own checkbox. Asteroids are named by their location designation: an "
               "impact warning (which names none, and comes from where your devices are) is filed under the asteroid "
               "tracked in that system, else the system's scan names it; the warned place is evacuated too and shown on "
               "the Defense card. Detections saved without a designation take their location as name."),
    ("1.98.0", "2026-10-15", "Relays: a delivered relay is switched on while its carrier is still there (one left off "
               "out of reach can't be commanded). Galaxy map: a relay out of range but switched on is a network of its own; "
               "a relay switched off gets a red ring unless its system has a working relay or hub. Whether an out-of-range "
               "relay is on comes from the last activate / deactivate, relay.activated, or the last time the device list "
               "showed it relaying or inactive (e.g. while a replicant was there)."),
    ("1.97.0", "2026-10-15", "Asteroids: diverted enough is a setting (impact likelihood, default 1 %), an asteroid with "
               "propulsors on it is read every 5 minutes, and a diverted-enough read recalls them at once; an event is over "
               "once its impact time passes (no more reads, alerts or evacuations; listed under Concluded); the warning's "
               "destination shows in the card title. Evacuation never sends devices to where they already are. A relay "
               "dropped off at an L4/L5 point is switched on. Galaxy map: one range sphere per system, from its working "
               "relay or hub. Snapshots carry the tracked asteroids, their events and the evacuation log."),
    ("1.96.0", "2026-10-15", "Fleets split: the landing page has fleet status (loaded just after) and templates; the slow "
               "parts (fleet cards, next pass, tags check, spare & on the way) moved to Fleet details. Propulsors are "
               "recalled as soon as an asteroid is diverted enough. Prospector fleets tour stars within 30 ly of home, one "
               "prospect per star (already surveyed uses up the star), emptiest direction first, with a stall alert. "
               "Galaxy map: saved marker checkboxes, rings sized by how many are shown, prospected-from marker, my-ward "
               "shield, survey waves, gold hub links (relay pairs sharing a hub hidden). Hubs link by distance only (15 ly) "
               "and are placed at L4/L5."),
    ("1.95.0", "2026-10-15", "Simulations page (Economy): queue a run (compute cores and a replicant to the datacenter's "
               "interface), a ready nag, Start, the bootstrap logic plays it recording its build-order step times, then "
               "everything from inside it is purged and the report kept; the next build order learns from the scores. "
               "Console: presets for every documented query with fill-in blanks. Relays: live links per relay/hub. "
               "Replicant page: transfer / teleport into an empty matrix. Megastructures: progress, Contribute, leaderboard. "
               "v3.5.1: attach_used counted, tracking_site shown. Lost page: explained disappearances with the reason. "
               "Logistics: cross-system print deliveries leave at least a quarter full. Fixes: stopping what isn't running "
               "counts as done; a device already aboard its own fleet's carrier isn't sent to board it; salvage messages "
               "don't raise the Messages badge; relocations prefer carriers where the riders are."),
    ("1.94.0", "2026-10-13", "Travel destination: one field to type any system or location code, suggesting your systems "
               "then the 150 nearest explored ones; the spot list follows. Trail: Bill leaving his shop resets to SOL, "
               "so a departure from his shop's system sends the follow to SOL, and his move posts clear the beacon logs "
               "and restart at SOL. Logistics: an In transit card (every hold with materials: what, where, heading for, "
               "which run, with totals); the dashboard's stockpiles show + N in transit."),
    ("1.93.1", "2026-10-13", "Galaxy map: labels next to arrows (ships in transit, other players' arrivals and departures) "
               "that land on each other are stacked a line apart; all map text hides when zoomed out so far that a "
               "light-year is under 1.5 px on screen."),
    ("1.93.0", "2026-10-13", "Fleet moves: surge-capable members that aren't needed as carriers (e.g. cargo freighters) no "
               "longer hold a relocation up; each flies straight to the new home from wherever it is once its current "
               "task is done. A move already waiting picks its solo flyers on the next pass."),
    ("1.92.0", "2026-10-13", "Checked against the published docs. Game news on the dashboard (changelog and blog every 6 h, "
               "new versions and posts ring the bell). Asteroids: an impact warning starts evacuation even for an "
               "object never seen detected; v3.5.0 diverted/impacted events close objects (a partial diversion keeps "
               "it open); naive ETAs read in the account's time zone. Devices lost to a diversion or sent to another "
               "replicant count as gone; devices used up by prints, megastructures or trade escrow aren't lost. AMI "
               "digests: survey scans are stored and wake jobs on adopted devices. Missed events are backfilled "
               "before the stream reconnects. Busy miners are deactivated before a move. Recalled arrivals don't "
               "complete waits. Per-endpoint 429s (catalog, feedback, webhook) no longer stall every request. "
               "Autofactory cancel uses deactivate; Repair now skips patrolling drones; withdraw keeps the "
               "directive; launch failures are logged; hub shield from the first activation and upkeep stock at the "
               "hub's location; shop listing needs an active relay; the catalog is re-read 5 min after a prospect; "
               "mining.relocated tracked; evicted_miners is a count; feedback up to 2000 characters; command form: "
               "travel via/dry_run, start_mining target, corrected descriptions."),
    ("1.91.0", "2026-10-13", "Speed: the to:-tag pass no longer rebuilds the star catalog lookup per device (it took ~37 s "
               "a tick and froze the server); the star catalog is decoded once per change; per-system resources are "
               "memoized until that system's events, details, scan or the stockpiles change; pages get served between "
               "engine stages. Dashboard: tutorial progress (GET /tutorials). Trail page: the sighting, follow log and "
               "departures update live. Follow-to-the-end text for Bill says it stops at his AMI trade controller."),
    ("1.90.0", "2026-10-13", "Diagnostics: a Performance panel (slowest pages and requests with database, game API, engine "
               "lock and saved-value costs; engine stage timings and lock holds; storage sizes), also in snapshots; a "
               "Server-Timing header on every page and slow requests logged. Large modular devices can be printed "
               "compacted (Blueprints, planner, print queue). The Fleets templates grid keeps its header row and type "
               "column in view while scrolling. Deleting a fleet takes its tag off its devices. Restart from SOL clears "
               "the trail first."),
    ("1.89.1", "2026-10-13", "Prints spread over the autofactories at the same stockpile by default: the Blueprints planner "
               "(only \"keep it on one\" stops it — an unticked box that hadn't been drawn yet put 3 matrices on one of two "
               "autofactories) and Queue a print."),
    ("1.89.0", "2026-10-13", "Trail: any of the followed replicant's devices a scan sees is a sighting (not his beacons), "
               "the newest sighting wins, and finding his AMI trade controller ends the follow and lists his shop there. "
               "Devices paid away in a trade or contract are no longer counted as lost."),
    ("1.88.0", "2026-10-13", "Logistics brings a deal's payout home: right after a contract or trade is fulfilled, the "
               "delivering ships load the materials it pays out and the convoy takes them to the nearest gather point; "
               "devices it pays out are sent there as deliveries once they show up at the site."),
    ("1.87.2", "2026-10-13", "Logistics counts what a trip on its way is going to pick up as gone from that stockpile "
               "(and what an AMI controller was handed), so later passes don't send more ships to a pile that's about to "
               "be empty (four haulers found KELMORNEA-3 bare)."),
    ("1.87.1", "2026-10-13", "Galaxy map on phones: lower resolution and 30 fps, one resize after the keyboard closes "
               "(picking a system could freeze it), a reload if the browser drops the graphics, labels moved only when "
               "the camera moves. Bill's move post clears the old beacon trail (keeps the last 3 hours and his beacons)."),
    ("1.87.0", "2026-10-13", "Hubs share their print reserves so each queue is paid for about as many hours ahead; a "
               "queued print may draw on its own system's reserve (stock no longer stuck on a belt pile next to its "
               "factory), and consolidation does the piles holding what prints lack first. Logistics fleets are never "
               "stationed nor send materials, and members an AMI controller adopted are released. The Blueprints page "
               "filters live by name and feature. Roadmap: GUPPI theming."),
    ("1.86.1", "2026-10-13", "A device riding in a carrier counts as where the carrier is: no more trips to a blank "
               "destination (a beacon stowed in E1029CB0 at SOLARES failed every pass). The carrier already holding it "
               "delivers it without reloading; one riding another vessel is deployed out of its hold or detached by its "
               "carrier first. Only a destination fleet's old stockpiles follow it to a new home."),
    ("1.86.0", "2026-10-13", "Asteroid evacuation (game v3.5.0): devices leave an asteroid due within the hour or on the "
               "impact warning (propulsors at 30 minutes; grounded ones board a carrier), their pins to it are dropped, "
               "and its stockpile is logistics' top priority; system.object_diverted / object_impacted close tracked "
               "objects. Logistics rescues stranded devices (a replicant goes to command them, or a carrier picks them "
               "up), consolidates home systems' piles, draws on piles beyond the network with an escort, and lists piles "
               "with no gather point. Relay ranges come from blueprints. to:<location> tags become to:<system> + at:<location>."),
    ("1.85.1", "2026-10-12", "Logistics: cargo freighters fly themselves (the game won't attach a large device); only "
               "haulers and drones ride a carrier. A ship still holding what a request needs (e.g. from a failed trip) is "
               "used first and delivers without loading again."),
    ("1.85.0", "2026-10-12", "Logistics fleets (Fleets › Logistics) replace trade fleets (each becomes a logistics fleet once "
               "its run ends): materials for queued prints, approved contracts (or a pre-approved civilization's) and "
               "approved trades are delivered on demand by priority, home systems keep their print reserve, stray stockpiles "
               "go to a gather point or follow a moved fleet; convoys share one escort and ride a free carrier; in-system "
               "work goes to a free AMI transport controller. Outside an active relay network nothing goes without a "
               "replicant (a fleet carrier with a matrix aboard counts). Map › Relays: relay networks by color, active or "
               "not, suggested bridges and Add route; galaxy map relay layer (off by default). A new device type's "
               "directives are read from the game and remembered."),
    ("1.84.0", "2026-10-12", "Bill's BobNet move posts ('NOSOXA is in the rear-view mirror') reset the trail: his old shop "
               "location is set aside, the trader directory is re-read, and a follow picks him up where he left. The "
               "Contracts page has a Trades section: every shop you know of, where it was last seen, and its trades."),
    ("1.83.0", "2026-10-12", "The Carrier card is on every carrier: attach carriers (surge plates, platforms, surge carriers, "
               "mobile fleets) list what's attached and what they can attach, with detach / attach; a cargo vessel stows "
               "what fits the hold and attaches the rest. Hold and attach points are counted separately."),
    ("1.82.0", "2026-10-12", "Device commands from either side: stow, deploy, attach and detach list the devices that fit "
               "(a carrier's hold or attachments, or carriers here) and go to whichever device the game expects. Only the "
               "side a device is capable of is shown."),
    ("1.81.0", "2026-10-12", "Waits on a trip follow its ETA: a refused step or an arrival wait keeps going until the ETA "
               "+30 min (one extra hour when no ETA is known), no longer up to 48 h."),
    ("1.80.0", "2026-10-12", "Trips log their expected arrival (UTC, and how long); a step refused while something is still "
               "traveling waits for that ETA instead of retrying every 5 min (up to 48 h on long trips), and the jobs list "
               "shows 'expected' / 'next try'. A carried device isn't 'arrived' while its carrier is still on the way."),
    ("1.79.0", "2026-10-12", "Fleet gathering only fetches spares and stray members within the loadout supply range "
               "(no 500 ly trip for one drone). Launch anyway still boards members standing by the carrier."),
    ("1.78.0", "2026-10-11", "Trades: shops from system scans and every replicant's directory are offered (newest sighting "
               "wins); trades paid in devices get spare ones delivered and deployed at the shop; a failed trade stalls the run "
               "and sets that shop aside until it's seen again, and a run notices when a newer scan has the shop elsewhere. "
               "Trail: Bill is picked up at SOL when there's nothing to follow or the trail goes cold (restart from SOL)."),
    ("1.77.0", "2026-10-11", "Long-cruise checks skip surge-capable devices: no warning on their manual Travel, and "
               "automations aren't held back for them."),
    ("1.76.0", "2026-10-11", "Long cruises: no automation sends a drone or AMI controller on an in-system cruise longer than "
               "the max cruise (Fleets › settings) — the step says why instead; a manual Travel that long asks first "
               "(Send anyway)."),
    ("1.75.0", "2026-10-11", "Survey crews stay aboard when they get home and don't deploy in a system that's already "
               "surveyed. A fleet member riding in another fleet's vessel that's on its way somewhere is left out of "
               "boarding and recall instead of failing them; 'in transit' refusals are retried."),
    ("1.74.0", "2026-10-11", "A job waiting for a device to arrive moves on once the device is already standing at the "
               "destination (its arrival may have come before the wait began)."),
    ("1.73.0", "2026-10-11", "Missions: nobody leaves until every passenger is aboard a carrier (a boarding step runs first; "
               "Launch anyway still overrides). Resuming a stalled recall re-runs the recall, not the wait before it, and an "
               "explore fleet's watch ends when its survey controller has no directive. 'Device is not in a star system' is "
               "retried like other in-transit refusals. Snapshots carry each mission's phase, note and recent log."),
    ("1.72.0", "2026-10-11", "Systems list: a Fleets column (homed here / on a mission here) instead of replicants; add, "
               "remove or cancel your ward, FTL relay and FTL beacon per system (activate one there, else send a spare, else "
               "print one); a civilization mark, and a requested beacon goes on to the civilization's body. Survey crews no "
               "longer drop relays or beacons, and the deploy-beacon rule is gone. Galaxy map: your systems load first, the "
               "rest of the catalog after; long-press measures on touch screens. A fleet with a new home moves once its "
               "loadout is together in any one system, not only the old home."),
    ("1.71.0", "2026-10-11", "Prospects: a stationed fleet's home is scored for review (marked home, sorted among the open "
               "systems, still never a mission target), and a flag marks every system where a fleet of yours is homed."),
    ("1.70.0", "2026-10-11", "Fleet recall: a launched AMI controller is withdrawn first (its drones called back, waiting "
               "for ami.withdrawn) before it travels to board; if it's still not deployed, the job stops saying so."),
    ("1.69.0", "2026-10-11", "Ward prints go to the autofactory with the shortest queue (counting wards already ordered), then the "
               "nearest; compacted or carried factories are skipped. A ward print still queued gives way to a spare ward that "
               "turns up in range, and removing a ward order drops its queued print. A to: tag naming a fleet means that "
               "fleet's home, and every to: tag is cleared on arrival. Snapshots carry the merged device list, ward orders "
               "and ward jobs."),
    ("1.68.0", "2026-10-11", "Prospects is a Map tab, with a Ward column (yours / theirs / your hub / on its way) and add "
     "ward (activate an idle one there, else send a spare, else print one in range; switched on once deployed, 25 cap) / "
     "remove (deactivate). Device list (renamed from Fleet): bulk add tags / remove tags on ticked devices."),
    ("1.67.0", "2026-10-10", "Long trips: waits for an arrival last until the game's ETA (+30 min) and are extended while "
     "the device is still moving (up to 48 h) — seen live: Surveyors' wait timed out mid-surge to the Sol zone and its "
     "deploys failed; 'Cannot … while travelling' refusals are retried every 5 min while still on course. A canceled "
     "trip, an arrival somewhere else, or a carrier that turned back now stops the job (missions stall) instead of "
     "carrying on, so nothing is deployed anywhere but the destination."),
    ("1.66.1", "2026-10-10", "Fleets › Add / remove devices: devices in other fleets are offered too, marked with their "
     "fleet (adding one moves it over), grouped and sorted — fleetless first, then by fleet, system and type."),
    ("1.66.0", "2026-10-10", "Fleets never leave with a partial loadout: a launch with gaps is refused (Launch anyway "
     "overrides), a mission waits at gather (refilling from spares) until everything is aboard, auto-scout and "
     "auto-deals wait, and a new home stays pending — the fleet keeps its current home, where it's filled — until the "
     "loadout is complete (Move anyway overrides)."),
    ("1.65.0", "2026-10-10", "Loadouts: a borrowed carrier only comes from within the supply range of the pick-up (seen "
     "live: five carriers flew ~500 ly empty to move one drone each) — a fleet's own carriers, and a new home across the "
     "gap, still go any distance; spares are only gathered to a depot in range. Fleets: Supplied from — a hub whose "
     "autofactories and carriers supply a fleet at any distance. Bootstrap: Back to a normal fleet."),
    ("1.64.0", "2026-10-10", "Bootstrap: Convert to bootstrap on a fleet with a replicant's vessel (its members become "
     "the bootstrap's own); mining controllers on salvage or resting at a dry belt are left to the salvage rule, and "
     "get their ratios back as soon as they return to an open belt."),
    ("1.63.0", "2026-10-10", "Bootstrap: the hub and every outpost get an AMI mining controller (maintain_ratios, the mix "
     "the bootstrap's missing devices cost, refreshed when it shifts) and an AMI survey controller (belt_search)."),
    ("1.62.0", "2026-10-10", "Devices › Lost: devices out of sight (surging, left out of the device list, out of relay "
     "range with no replicant there, or aboard a carrier that is) with their last known location and heading, until "
     "they're seen again; recent finds listed, write-off to stop tracking."),
    ("1.61.0", "2026-10-10", "Bootstrap fleets (Fleets page): a heaven vessel with three mining drones compounds at home "
     "(drones mine the belt, the vessel mines rares and volatiles, the replicant prints survey and mining drones), surveys "
     "every system within 10 ly, waits for your OK on the hub, moves there, prints an autofactory, then builds three "
     "outposts (your OK on each) that keep the relay chain and ferry materials to the hub; wards when they cost under 6 h "
     "of output. Self-reliant: only its own devices (boot:<id>). Mining prospect scores now weigh yield (scarce 1 to "
     "rich 10) × density × rarity, so rares-rich belts rate high."),
    ("1.60.0", "2026-10-10", "Contracts with several options: a Fulfill with picker per contract (default: whichever is "
     "ready first). The chosen option drives readiness, material deliveries and trade runs, device supply, auto-fulfill "
     "and the Fulfill button."),
    ("1.59.0", "2026-10-09", "System page, Other players here: each player's drone totals by type, a count of their "
     "mining drones on each belt's viability line, and the full device scan (table of everything it found, plus the raw "
     "JSON as the game sent it)."),
    ("1.58.0", "2026-10-09", "Relays: an explore fleet's relays and beacons wait at home as cargo (the placement step no "
     "longer sends them to the L4/L5 point and the wake-up rule no longer switches them on), and no relay is placed or "
     "activated in a system where one of yours already relays. Of a survey crew's relays already working at home, one "
     "stays as the system's relay (leaves the fleet); the others are switched off and boarded on the next mission."),
    ("1.57.1", "2026-10-09", "System page, Other players here: one row per device (owner, type, code, location) so you "
     "can tell which device is which."),
    ("1.57.0", "2026-10-09", "Other players on the maps: their fixed devices (beacons, relays, wards, hubs, factories, "
     "observatories, controllers) from the latest scan of each system (a replicant arriving scans it; System page has a "
     "button), someone else's ward or hub as a shield, and arrows for arrivals and departures your beacons logged in the "
     "last hour with the likely other end of the trip. On the Galaxy map they fade with distance from the view's center. "
     "The followed trail is drawn in gold; Trail has a Reset button. Traffic sets how often beacons are read."),
    ("1.56.0", "2026-10-09", "A stationed mining or explore fleet whose home changes (edited, moved on when dry, go now, or "
     "advancing) moves in one relocation mission whenever its carriers' hold slots and attach points cover every rider; "
     "otherwise the loadout pass carries it piecemeal, and the log says why. In a fleet's travel phase the vessel carrying "
     "a replicant gets its travel command last, so the others are still in control range when theirs goes out."),
    ("1.55.0", "2026-10-09", "Replicant cooperation: Account page sets replicant_cooperation (individual / shared), each "
     "replicant's profile its cohort_permission (private / public); boarding skips the owner hand-over when cooperation "
     "already allows it, and ownership errors carry a hint to these settings. An advancing explore fleet now moves in one "
     "relocation mission (observatory compacted, everyone aboard before anything leaves, travel together, unload), so "
     "nothing is stranded out of relay range. Path forward form shows the saved heading; re-saving keeps its vector."),
    ("1.54.1", "2026-10-09", "The loadout pass (and contract printing, the spare depot, decommissioning) never counts a vessel "
     "as an autofactory: a fleet's replenishment print had been queued on an idle heaven vessel, which never prints from a "
     "queue. Device list: a stowed or attached device shows its carrier's location ('in <carrier>'), and the system "
     "filter finds it."),
    ("1.54.0", "2026-10-09", "Explore fleets with an observatory get the Path forward box and 'advance along the heading': "
     "once the observatory has prospected every direction from home, the farthest star ahead (inside the cone, within the "
     "hop distance, default 30 ly; inside relay coverage unless a replicant rides along) becomes the fleet's home and the "
     "loadout pass carries it there, leaving a relay and a beacon behind when it has them."),
    ("1.53.0", "2026-10-09", "Contracts page: a collapsed list of civilizations with no open contract (from system scans, "
     "and places that asked before), each with the auto-fulfill approval checkbox. American spelling throughout the UI, "
     "logs, comments and docs; the Map tab reads Defense (the game's own names, like travel.cancelled, are unchanged)."),
    ("1.52.0", "2026-10-09", "Contracts: each contract has an 'Approve fulfilling contracts from <species> automatically' "
     "checkbox, off by default. The Work on contracts rule and trade fleets' auto-fulfil only take contracts whose species "
     "(from the body's scan; else the body itself) you approved; the Fulfill button and runs you start still work."),
    ("1.51.1", "2026-10-09", "Fleets page: the observatory note shows only on fleets that have an observatory or whose "
     "loadout wants one. README rewritten as a current per-tab overview; roadmap trimmed to open items."),
    ("1.51.0", "2026-10-09", "System page reorganized into Resources (one row per resource: richness, open sites, % left, "
     "≈ units left, salvage, stockpiled), Belts (per belt: richness, viability line, open sites with % left) and Bodies "
     "(planets, moons, L-points with their salvage, stock and devices) — replacing Resources available, Locations, "
     "Belts, Belt viability and Planets. ≈ units left: open sites' % left × what a site gave before running out "
     "(mining history; belts of the same richness until a belt has its own). Galaxy map: relay/hub range off by default."),
    ("1.50.0", "2026-10-09", "Galaxy map: a faint cone for each observatory prospecting now, from its system along the "
     "direction, darker as the scan progresses (at most ~15 %, never hiding what's behind); reach learned from past finds "
     "(≈25 ly until then); 'prospecting' toggle. The observatory pass no longer sends a second prospect to one already "
     "prospecting, and stands aside while loadouts is moving the observatory to another system (no unfurl/compact "
     "tug-of-war)."),
    ("1.49.0", "2026-10-08", "Auto-scout surveys the nearest unsurveyed systems (scanned, every body but the belts surveyed) "
     "within 100 ly of home, ring by ring, one system after another — only inside relay coverage when no replicant rides "
     "along; a member down to 50 % ends the run (it finishes that system and goes home), and a run starts only with every "
     "member at 85 % or more. Every fleet's observatory unfurls and prospects wherever it's deployed — the heading (else "
     "outward from Sol) then 13 more directions, each until it finds nothing new ('already surveyed' counts) — and compacts "
     "when every direction is tried or its fleet is leaving. enqueue_print on a replicant's vessel sends the replicant's "
     "own print (one at a time); bulk and contract printing skip vessels."),
    ("1.48.3", "2026-10-08", "Placed beacons and relays (deployed, monitoring or relaying where they are) are never spare, never "
     "sent to fill a shortfall or gathered at the spare depot; leftover spare tags on them are removed (seen live: 13 "
     "working beacons the Surveyors dropped carried an old spare tag). A stationed fleet's own placed beacon at home still "
     "counts toward its loadout; misplaced relays are still reported."),
    ("1.48.2", "2026-10-08", "Galaxy map is live: it redraws ships in transit, fleets, supply lines and mining when the live "
     "stream says something departed, arrived or changed (at most every few seconds), and a travel command's answer — "
     "yours or an automation's — goes on the cached device at once, so a new trip shows within seconds instead of after "
     "the next device sync."),
    ("1.48.1", "2026-10-08", "Contracts with alternative options (Famine Assistance: 3 orbital farms, or a nutrient synthesizer "
     "and resources …): a trade run counts the contract as ready at the site when any option is complete there, not only "
     "the one whose resources it set out with; a fulfill the game refuses with 'Event criteria not met' sends the run back "
     "to waiting at the site (up to 3 tries) instead of stalling. The Contracts page says the options are alternatives "
     "and which one devices are delivered for."),
    ("1.48.0", "2026-10-08", "Devices › List: tick devices (or all listed) and send them one command, with its fields. "
     "Before sending, the ticked devices that can't take it are listed and skipped — the command isn't available to "
     "them right now, an automation job is using them (unless included), or a deploy/detach while the carrier is between "
     "systems. Each device's result is shown. set_directive, prospect and message stay per device."),
    ("1.47.2", "2026-10-08", "A surge plate still tagged taxi but run by no controller and not in taxi mode is idle where its "
     "ferry left it: it now goes home to its fleet like any device left behind (seen live: Printing Hub 1's four plates in "
     "ITHVALAI, flagged by Tags & controllers but never moved). Plates the game reports in taxi mode aren't flagged."),
    ("1.47.1", "2026-10-08", "Supply range (Fleets › Settings) defaults to 100 ly instead of 15; a saved 15 (the old "
     "default) becomes 100 once."),
    ("1.47.0", "2026-10-08", "Contracts that ask for devices get them delivered: 'Deliver devices' on the Contracts page (or "
     "a trade fleet's run on the contract) tags fleetless spare or idle devices in supply range for it, and the loadouts "
     "pass flies or carries them to the exact location. Whatever no spare covers is printed only after you press "
     "'Authorize printing' (nearest autofactory in range, tagged for the contract). The trade run waits at the site "
     "until the devices are there; auto-fulfil takes a device contract once it's set delivering; stationed fleets "
     "leave the contract's devices alone; when the contract closes, leftovers become spare."),
    ("1.46.9", "2026-10-08", "Contracts that ask for devices: a trade run carries resources only, so auto-fulfil no longer "
     "picks a contract whose devices aren't already at its location; the Fleets page lists the devices a contract also "
     "needs, and starting a run on one warns that they must be sent there first."),
    ("1.46.8", "2026-10-08", "Blueprints page: the 'Can afford at' printers flow into as many columns as the screen allows "
     "(so each row stays about as tall as the device's description), and the blueprint table takes two thirds of the "
     "width with the plan beside it."),
    ("1.46.7", "2026-10-08", "Survey missions without a survey controller: the survey is only done once the drones have been "
     "idle for 3 minutes and no job (auto-survey drives them body by body) is using them. At DABAH the drone was caught "
     "idle between two moons, the survey was called done and the recall failed ('Cannot cruise while scanning')."),
    ("1.46.6", "2026-10-08", "Map › Stars: the unexplored stars' route buttons (one per replicant) are labeled with the "
     "replicant's name under 'route from', with a tooltip saying it's the game's preview and nothing moves."),
    ("1.46.5", "2026-10-08", "Galaxy map: a left-click no longer draws a line from your replicant to the star (the distance "
     "is still in the panel); lines come only from the right-click measuring tool."),
    ("1.46.4", "2026-10-08", "Missions: fleet members riding in a vessel that isn't one of the fleet's carriers (the "
     "Surveyors' survey controller and drones were stowed in Trader_1's heaven vessel in AEMEROTH) are now collected — "
     "deployed out of that vessel, then boarded by assemble (same system) or the gather tour (another system). A survey "
     "no longer runs with a controller that isn't in the target system: the mission stalls and says where it is."),
    ("1.46.3", "2026-10-08", "Survey missions: the relay / beacon check at launch counts the fleet's own relays and beacons, "
     "not only what's already aboard its carriers — it said '0 aboard' a minute before assemble stowed all of them. And "
     "the 'no relay there and no replicant rides along' warning is skipped when the crew carries a relay for each system."),
    ("1.46.2", "2026-10-08", "Contracts: when the game answers 'Event already completed by this account', the fulfill "
     "step counts as done — a trade run carries on to collect and go home instead of stalling with an error — and the "
     "contract is marked completed so it isn't picked again."),
    ("1.46.1", "2026-10-08", "Galaxy map: measuring is on the right mouse button only — the first right-click on a star sets "
     "the first point, the second sets the other and shows the distance, the third clears both (a right-drag still "
     "pans; the browser menu no longer opens on the map). Left-click just opens the star."),
    ("1.46.0", "2026-10-08", "Print queue panel: the tags of the print in progress and of each queued print can be edited. "
     "The game can't change a queued print, so the app keeps the edit and re-tags the device the moment it's printed; "
     "the loadout order behind it follows at once (moved to another fleet or system, or dropped when no to: tag is "
     "left), so the old fleet stops counting it as on its way."),
    ("1.45.5", "2026-10-08", "A replicant's vessel moves with its fleet: when a stationed fleet's home changes (by hand or "
     "when it picks its next home itself), its vessels hosting a replicant fly there too — devices stowed in them come "
     "along. Only after a home change, so a replicant you send elsewhere afterwards isn't pulled back."),
    ("1.45.4", "2026-10-08", "Loadouts: a replicant's vessel tagged into a fleet counts toward that fleet's loadout (it "
     "wasn't counted, so SOL's fleet got a second heaven_vessel printed); the planner still never spares or swaps it."),
    ("1.45.3", "2026-10-08", "Diagnostics snapshot: includes the last 60 commands sent (by you or the automations) and "
     "what the game answered, so a 'did that work?' can be checked from the snapshot."),
    ("1.45.2", "2026-10-08", "Supply range for fleet loadouts (Fleets › settings, default 15 ly; 0 = any): a fleet's "
     "missing devices are only printed on autofactories — and only taken from spares — within that distance of its "
     "system. Out of range, the loadout line says 'no autofactory within N ly' instead of printing far away (a fleet "
     "in SOL was being supplied from FALQUORYX)."),
    ("1.45.1", "2026-10-08", "Renamed fleets: taking a device out of the fleet while the game still has its old fleet: "
     "tag removes that tag too (otherwise it rejoined the fleet at the next sync)."),
    ("1.45.0", "2026-10-08", "Trail: 'follow to the end' — the replicant that scanned flies to the system the latest "
     "departure points at, finds and reads the target's beacons there, and goes on system by system (the next "
     "candidate if a system has no record of them) until one shows the target arriving and not leaving; then a "
     "notification the badge counts. Progress, a log and Stop on the page. System pages: a 'surveyed' checkbox beside "
     "each planet and belt (auto-survey skips surveyed bodies); once all are surveyed — or a survey controller finished "
     "the system — the boxes give way to a '✓ system surveyed' indicator. Renaming a fleet now renames its id and its "
     "fleet: tag: other fleets' materials, print orders and jobs follow at once, devices show the new tag straight away, "
     "and the engine retags them in the game (retrying every 10 minutes until all carry it)."),
    ("1.44.0", "2026-10-08", "Path forward for stationed mining fleets (Fleets page). A heading (outward from Sol through "
     "the home, toward a star, or x, y, z) fixed when set, with a cone either side. 'Observatory prospects along the "
     "heading': the fleet's galactic observatory (unfurled first if folded) prospects in that direction when fewer than "
     "3 known systems lie ahead, at most every 4 h. 'Move on when the home runs dry': after 2 h dry (no belt and no "
     "salvage left, every belt 'consider moving', or another player's ward), the fleet picks the best-ranked system "
     "ahead from the mining prospects — never one that's unscanned, outside your relay coverage (no relay within 7.5 ly, "
     "no hub within 15 ly), warded, another fleet's home, or another mining fleet's next home or mission target — "
     "announces it and makes it its home after 30 min unless you cancel (or 'go now'); the loadout pass then moves the "
     "fleet. Auto-scout explore fleets visit prospected stars ahead of a mining fleet's heading first."),
    ("1.43.4", "2026-10-08", "Fleets page faster. The mining-prospect ranking read every scanned system's resources from "
     "the events table once per mining fleet's home on every load; it now does that once and keeps it for a minute (or "
     "until the catalog, devices, fleets or scans change), and those per-system reads use two new indexes (built once "
     "at the first start, which may take a few seconds on a big database) — about 5–10× faster each. Fleets sharing a "
     "home share one destination list, and the destination and unscanned-star lists no longer build a record for "
     "every star in the catalogue."),
    ("1.43.3", "2026-10-08", "Trail: a travel time beside each candidate system (and the likely next stop) for the "
     "replicant that scanned — the game's own estimate, loaded as the rows come into view and kept for half an hour; "
     "hover for the distance and the arrival time."),
    ("1.43.2", "2026-10-08", "Mining controllers no longer overheat on a dry belt. Seen live at LORSELAN: eight drones mined "
     "out five small sites in eight minutes, a ten-minute-old belt read still listed them, and the controller was "
     "relaunched onto nothing — it then logged ami_overheat every 20 s and lost about 9 % capacity an hour. Open-site "
     "counts now leave out sites mined out since the belt was read, and a controller exhausted at a belt with no open "
     "sites rests (its directive is cleared, drones stay put; option 'Rest a controller whose belt has no open sites' "
     "under Salvage when mining sites run out). AMI schedules leave a resting controller alone; once the survey drones "
     "open a site, back to the belt relaunches it with the directive and settings it had."),
    ("1.43.1", "2026-10-08", "Code review fixes. Safety: a command that timed out is no longer resent (it may have "
     "happened); the account-wipe blocklist can't be dodged with ./.. in a path; several places that put game text or "
     "URL values into HTML without escaping are fixed (a print-queue list, the cargo buttons, hx-vals with player "
     "channel names, error messages, the wallpaper caption). Robustness: an engine stage that fails no longer stops the "
     "stages after it (said once in the bell); an event with odd data no longer skips its timers and notifications; "
     "Backfill now runs the automations too; a device list that really shrank is accepted after three syncs; fleet "
     "edits wait for the engine instead of racing it; old actions and read notifications are pruned after 30 days. "
     "Fixes: Reset & reform no longer pulls devices out of a running mission; dequeue_print counts from 0 on the "
     "command form; a stalled or stopped fleet isn't sent recruiting; a paused trade run keeps its deal and two auto "
     "fleets can't spend the same stock; Trail doesn't burst notifications for a new beacon's backlog; a failed "
     "decommission is retried; belt_search finishing no longer marks the whole system surveyed; multi-leg trips move "
     "along their legs on the map; KEL no longer picks up KELMORNEA's sites; console presets work again."),
    ("1.43.0", "2026-10-08", "Map › Wards & hubs: your wards against the 25 cap (activate / deactivate; activating past the "
     "cap or in a system with your hub is refused), and every miner a ward evicts is logged and noted in the bell. Hubs: "
     "the 7-day shield, capacity as last reported less 10 %/day after it, last maintenance and what it used against the "
     "stockpile in the hub's system; a warning when the shield ends within a day, capacity drops under 50 % or the "
     "system can't cover one maintenance. Observatory prospects: the stars they find are highlighted on the Galaxy map "
     "until something scans them, and explore fleets get 'auto-scout prospects' (when free, visit the nearest unscanned "
     "ones, up to N a run). Replicant page: edit the public profile (name, pronouns, description, plan, project) and see "
     "its reputation; Economy › Reputation shows the account's standing and the species you know."),
    ("1.42.1", "2026-10-08", "Trail: the page keeps what was last entered (the replicant that scanned, the one stars were "
     "loaded around, the last beacon code and system). Each departure's candidate systems get a travel button that sends "
     "the replicant that scanned for the beacons (and its vessel) there."),
    ("1.42.0", "2026-10-08", "Map › Trail: follow a replicant (Bill) through the audit logs of their public FTL beacons. "
     "Find them in the directory, find their beacons in a replicant's system (or add a code), read the logs; each "
     "departure's direction vector is matched against the stars the map knows (smallest angle, nearer first, relay range "
     "marked) to give the next stop, and an arrival with nothing after it says where they are. 'Load the stars around' a "
     "replicant adds the nearby stars to match against. The beacons are re-read every 15 minutes and each new move raises "
     "a notification the badge counts."),
    ("1.41.0", "2026-10-07", "Trade runs: a run only waits at the site once the whole price is there; short with nothing on "
     "its way, it goes back to gathering (cargo still aboard at the site is deposited again), and materials on another "
     "vessel heading there are waited for. The replicant riding with the trade fleet fulfills (contracts get it in the "
     "request template). Trade fleets get 'auto-fulfil contracts' and 'auto-fulfil trades': when free, the fleet starts "
     "the nearest deal your stockpiles can pay for (contracts first, not in another player's warded system, a trade at "
     "most once a day)."),
    ("1.40.0", "2026-10-07", "Galaxy map loads progressively: the stars first (a small answer with only the fields the map "
     "uses), then drones, mining, ships in transit, fleets and supply lines. Mentions: a message naming Sk3y-1, Sk3y-4 or "
     "just Sk3y counts (base names without the -N), and mentions count in the bell's badge alongside errors. BobNet's "
     "repeat guard is per channel (the same text to another channel still goes)."),
    ("1.39.0", "2026-10-07", "BobNet: the same text to the same channel within 10 minutes isn't sent again (Messages page "
     "and a relay's message command); Send is disabled while sending and the box clears once it's sent. Messages that "
     "name one of your replicants (whole word, any case; your own posts aside) raise a warning notification, are listed "
     "first under 'Mentioning you', highlighted, and BobNet has a 'mentions only' filter."),
    ("1.38.0", "2026-10-07", "Decommission at an autofactory (device page): pick an autofactory (nearest first) and the "
     "device leaves its fleet, is carried there by the loadout pass (compacted first if large, a ward stops warding before "
     "it moves) and is decommissioned on arrival, so the autofactory learns its blueprint. Cancel keeps it where it is."),
    ("1.37.0", "2026-10-07", "Notifications are errors, warnings or info, like the Automations log, with toggles and counts "
     "on the Notifications page; the bell's badge counts unread errors only. Site and salvage depletions no longer raise "
     "notifications (they're expected; the event feed and digest still have them)."),
    ("1.36.2", "2026-10-07", "Devices tree: devices aboard a carrier count in the carrier's system (13 stowed devices showed "
     "as an empty '?' system), the device's own stowed-in / attached-to is used, and a device with no location says why. "
     "Contracts: another player's ward or hub has a species interaction lock, so contract missions there are refused and "
     "the contracts rule skips them (trades with traders still go)."),
    ("1.36.1", "2026-10-07", "Galaxy: stars from every stored observatory prospect are added to the map (finds from before "
     "1.36 too), the catalog is followed across pages if the game ever pages it, and the map and 'refresh catalog' "
     "say where the stars came from (the game's catalog lists only the starter region's 12). Wards: a system where one "
     "of your drones is mining doesn't count as warded against you (the catalog flags every starter system has_ward)."),
    ("1.36.0", "2026-10-07", "Galactic observatory: the prospect command offers an aim — outward (default), toward Sol, "
     "sideways, toward a star (worked out from the star catalog), or a custom vector — instead of typing numbers. Stars "
     "a prospect finds are added to the map and the catalog is re-read when it reports back."),
    ("1.35.1", "2026-10-07", "Another player's system hub keeps us out like a ward: a system flagged has_hub with no hub of "
     "ours counts as warded (missions, stationed fleets' miners, mining rules, prospects). Trades may still go there."),
    ("1.35.0", "2026-10-07", "Mining prospects (Systems › Mining prospects): every scanned system scored for a mining fleet "
     "— belt richness and density, known sites and salvage, belt viability, distance and relay cover — with what you're "
     "short of or a waiting print needs tipping it slightly; mining-mission targets are offered best prospect first. "
     "Another player's system ward: no mission can target that system (trades excepted) and one that finds its target "
     "warded stalls before unloading; a stationed fleet whose home is warded gets no mining controllers or drones sent, "
     "and the mining rules leave warded systems alone."),
    ("1.34.0", "2026-10-07", "System page: 'Your devices here' — every device of yours in the system (and aboard carriers "
     "there) with where it is, status, capacity, fleet and controller, plus a per-type summary. Galaxy: stars are crisp "
     "points with a small halo instead of soft glows. Every page's scripts and styles now load with the version in the "
     "URL, so a redeploy is never hidden by a cached copy (the Galaxy page could keep showing the old map)."),
    ("1.33.3", "2026-10-07", "Mining missions on salvage: when one salvage is used up, the fleet moves on to the next one "
     "in the system it hasn't used (back through the work phase) and only ends its work when none is left."),
    ("1.33.2", "2026-10-07", "Mining missions: the watch phase also ends when the salvage is used up (gather_salvage "
     "'depleted:complete' in a system without a belt) and, for a fleet without a controller, when no drone has mined for "
     "the grace period — it used to wait for an 'exhausted' belt that never came."),
    ("1.33.1", "2026-10-07", "Overheating mining controllers: the game warns that a controller running drones in many "
     "places multi-tasks and overheats (ami_overheat). A controller at a belt whose drones sit idle elsewhere (not on "
     "salvage) now gets them flown back and re-adopted; the diagnostics snapshot names controllers whose drones are in "
     "other places."),
    ("1.33.0", "2026-10-07", "Automations log: errors / warnings / info toggles with counts (remembered in this browser), "
     "and the whole log (last 300 entries) instead of the last 60. Errors are entries where something stopped or failed; "
     "other alerts (skipped steps, warnings) are warnings."),
    ("1.32.0", "2026-10-07", "Mining controllers parked away from a belt (e.g. left at a Lagrange point after a delivery, "
     "'gated:cold_repair', logging ami_overheat) go to their system's belt, taking their drones and the system's idle "
     "unassigned mining drones, which they adopt, then re-set the directive and launch. In a scanned system with no belt, "
     "miners go to salvage; with no salvage either, an alert once a day. Snapshots include the controllers' game logs and "
     "the diagnosis names controllers logging ami_overheat or gated by the game."),
    ("1.31.0", "2026-10-07", "Galaxy and wallpaper: what each system is mining right now, as colored four-point sparkles "
     "orbiting its star (one per drone mining, one orbit per resource; the legend and the wallpaper's stockpile rows give "
     "the colors). The markers around stars (your devices, scanned, hub, replicant, fleet) are thin rings now instead of "
     "stacked glows. A 'mining' checkbox / production=0 hides the sparkles."),
    ("1.30.3", "2026-10-07", "Large devices: the app remembers a device is folded when the game says so (device.compacted, a "
     "compacted print, a compact refused as already compacted) even when its status doesn't, so the loadout pass sends "
     "the carrier instead of ordering compactions again and again; unfurling clears it. Fleet membership: adding a "
     "device that's already in the fleet no longer sends its tag in both add and remove (refused by the game)."),
    ("1.30.2", "2026-10-07", "Moves of large devices: a compact refused because the device is already compacted counts as "
     "done and the move goes on (already compacting: it waits for device.compacted); an unfurl refused because the device "
     "isn't folded counts as done too."),
    ("1.30.1", "2026-10-07", "Desktop wallpaper: its scripts are loaded with the client version in the URL and the page "
     "itself isn't cached, so a redeploy takes effect at once (a cached older script could ignore newer settings such as "
     "relay/hub range). The client and add-on versions show in the wallpaper's bottom-right corner."),
    ("1.30.0", "2026-10-07", "Supply lines on the galaxy and the desktop wallpaper: an arc from each fleet's system to the "
     "fleet its materials go to, from a mining mission to its drop point, and along a trade fleet's run. Amber for "
     "materials, blue for trade; faint and dotted while only planned, solid while a ferry or mission runs it, with dots "
     "flowing while something travels along it. The wallpaper panel lists them, system views show the ones touching that "
     "system, and supply=0 (or the Galaxy page's 'supply lines' checkbox) hides them."),
    ("1.29.0", "2026-10-07", "Desktop wallpaper: a dashboard panel (device activity, stockpiles with their 48-hour trend, "
     "your fleets' missions), fleet markers on the galaxy (where each fleet is, what it's doing, a dashed line to where "
     "it's headed), fleets listed under each system, and settings to hide relay/hub range, fleets or the panel. The "
     "Galaxy page shows fleets too (the new 'fleets' checkbox)."),
    ("1.28.0", "2026-10-07", "Desktop wallpaper: the galaxy and system maps as a live Windows wallpaper with the Octos add-on "
     "(github.com/sk3ynet/replicant-space-octos). Account › Desktop wallpaper makes revocable, read-only wallpaper links; "
     "/wallpaper/ pages show the galaxy, one system or a cycle through your systems. Off until you make a link."),
    ("1.27.0", "2026-10-07", "Diagnostics: send feedback (bug / idea / typo) to the game's developers. Device pages: Cancel travel "
     "while a device is moving (a vessel hosting a replicant cancels through its replicant). A job waiting for a trip "
     "that gets canceled stops waiting at once (the device turns back to where it started)."),
    ("1.26.4", "2026-10-07", "A manual deploy or detach is refused while the carrier is traveling (slingshot E28DBE58, deployed "
     "mid-surge, came out between systems with no location)."),
    ("1.26.3", "2026-10-07", "Vessels hosting a replicant can be added to a fleet under Add / remove devices (marked 'hosts "
     "<name>'): the replicant then travels with the fleet."),
    ("1.26.2", "2026-10-07", "System wards go with their fleet instead of being left behind: put system_ward in a fleet's "
     "loadout; it's deployed and activated where the fleet unloads and deactivated ('stop warding') right before it "
     "boards when the fleet leaves, then activated again where it's unloaded next."),
    ("1.26.1", "2026-10-07", "Systems list: a Wards, beacons & relays checkbox adds a column for each (and 'only systems "
     "missing one'). Survey crews drop and activate a system ward too, in each system without one of yours, and warn "
     "when there aren't enough aboard (or the 25-per-account limit would be passed)."),
    ("1.26.0", "2026-10-07", "Owner hand-off: a device boarding a carrier another replicant owns is handed to that replicant first "
     "(change_owner), and its fleet's keep-owner setting takes it back at the destination; so loadout deliveries use any "
     "free carrier again (their own replicant's first). A device hosting a replicant is never handed over. Starting a "
     "mission to a system without a relay of yours warns when no replicant rides with the fleet."),
    ("1.25.4", "2026-10-07", "Large devices start compacting as soon as a move is planned, in a job of their own; the carrier is "
     "only assigned once they report compacted (no carrier idling for 2+ h). The compact step waits 30 % of the print time "
     "+ 30 min (4 h when unknown). Loadout prints of large devices bound for another system are queued flat-packed."),
    ("1.25.3", "2026-10-07", "Fleet moves: a stationed fleet's carrier away from home is only sent home when no delivery needs "
     "it (Miner 1's carrier kept being sent home instead of fetching its 31 devices); the biggest batches get carriers "
     "first; a carrier delivering to its own fleet's home stays there; devices tagged for a fleet's old home are "
     "re-tagged to the new one."),
    ("1.25.2", "2026-10-07", "Survey drones tracking a site are deactivated right before a job moves them (and activated once "
     "unloaded) — moving Miner 1 and 2 failed every pass with 'Cannot cruise while tracking a site'. Device commands "
     "have descriptions (above the fields, and as tooltips in the command picker)."),
    ("1.25.1", "2026-10-07", "Large devices (feature `modular`: autofactories, galactic observatories) are compacted before any "
     "job moves them and unfurled once they land ('Cannot attach a large device' when carrying new observatories)."),
    ("1.25.0", "2026-10-07", "Trade fleets take on contracts as well as trades: freighters pick up what the site is short of "
     "from the nearest stockpiles, deposit it at the site, the fleet waits for a replicant there (a fleet vessel hosting one "
     "goes along) and fulfills, then loads the rewards and takes them to the nearest system whose fleet takes materials "
     "in before going home."),
    ("1.24.0", "2026-10-07", "Survey crews drop FTL relays and beacons: in each system without one of yours the carrier deploys a "
     "relay at the L4/L5 point (and activates it) and a beacon; if the survey finds a civilization, the beacon is moved to "
     "that body before the fleet leaves. Starting a survey warns when there aren't enough aboard for the systems in the "
     "list, and the fleet card shows what's aboard."),
    ("1.23.7", "2026-10-07", "A fleet with no autofactory of its own that prints on another fleet's (e.g. the printing hub's) "
     "spreads its prints over all of them again, not just the first (1.23.5 put Miner 1's and Miner 2's on one)."),
    ("1.23.6", "2026-10-07", "Prints taken off an autofactory queue stop counting as incoming for their fleet (Remove / Clear / "
     "Cancel in the queue panel forgets them; one the factory no longer holds is dropped within 10 minutes), so the "
     "loadout pass queues the rest again. A stationed fleet's card lists its queued prints with Forget these."),
    ("1.23.5", "2026-10-06", "A fleet with its own autofactory prints its loadout on it (waiting there for materials if "
     "short); a fleet without one uses a fleetless factory before another fleet's. A device pinned with an at: tag stays "
     "there instead of being sent to its fleet's home."),
    ("1.23.4", "2026-10-06", "Loadout prints spread over a system's autofactories across passes too: prints this app queued "
     "that the device list doesn't show yet count as that factory's load (one print a pass all went to the same factory)."),
    ("1.23.3", "2026-10-06", "Loadout deliveries only use a carrier owned by the same replicant as the devices it carries "
     "(others are refused: 'belongs to a different account'). A mission carrier that arrives in the Kuiper belt or Oort cloud "
     "flies to a Lagrange point (else a planet) before unloading. A stow that finds the device already aboard counts as done. "
     "Devices already headed home are no longer held by a site they track in the old system."),
    ("1.23.2", "2026-10-06", "Moving a stationed fleet's home brings its whole working group: controllers that are coordinating, "
     "the drones they run and survey drones holding sites in the old system now go home too (the controllers drop their "
     "directives and let their drones go as they leave). Ferry freighters and taxi plates stay at their jobs. "
     "Loadout deliveries no longer borrow a carrier from a fleet that is on a mission."),
    ("1.23.1", "2026-10-06", "Mining missions to a system with no asteroid belt salvage instead: the drones fly to the body of "
     "the biggest known salvage and the mining controller gets gather_salvage there (no made-up belt code). With no belt "
     "and no known salvage the mission stalls with that reason. change_owner on a device the replicant already owns counts as done."),
    ("1.23.0", "2026-10-06", "Fleet owner: pick the replicant that owns a fleet; Set owner now hands every member to it "
                             "(change_owner), and keep re-checks every 5 minutes. Devices hosting a replicant are left alone."),
    ("1.22.1", "2026-10-06", "Mission targets are checked against known systems (did-you-mean on a typo) and offer every catalog "
                             "and census star. The production planner no longer gives gather orders to a fleet's controller that "
                             "isn't at its station. to:/at: tags that aren't locations are ignored and flagged; the print queue "
                             "refuses a typed destination that isn't a location."),
    ("1.22.0", "2026-10-06", "Drone badges on the system map (M mining, S survey, T transport, R maintenance; count, colored by "
                             "activity, hover for each drone; toggle). The galaxy map's system panel lists drones by kind."),
    ("1.21.1", "2026-10-06", "change_owner sends the new owner as `target` (the game rejected `replicant_code`)."),
    ("1.21.0", "2026-10-06", "BobNet channels on the Messages page: list them from a relay, tick the ones to listen to (or join "
                             "by name) and save to the account; recent messages from the relay. Fleets that aren't stationed now "
                             "stay aboard their carriers when they get home — only cargo is deposited."),
    ("1.20.0", "2026-10-06", "Devices in transit on the system and galaxy maps: an arrow on a dashed route pointing where they're "
                             "going, with progress and time left, updated live. Devices traveling together show as one. On a "
                             "system map, surges in or out sit on the rim toward the other star."),
    ("1.19.0", "2026-10-06", "Stellar census: new rule Stellar census on arrival (on) and Map › Stars with a census button per vessel; "
                             "census stars (beyond the catalog's ~70 ly) are merged into the catalog so the map, routes and "
                             "travel know them. Map › Stars lists unexplored stars nearest a chosen system. Travel destinations "
                             "are a system-then-location picker (census stars included). Nearest stars on the Replicant page page "
                             "through 20 at a time."),
    ("1.18.2", "2026-10-06", "Fetch, don't fly: a cruise-only device more than Max cruise AU (default 30, Fleets › Settings) "
                             "from its carrier is picked up by the carrier, nearest first, instead of cruising across the system "
                             "to board — fleet boarding, recall, gather/fill and loadout deliveries. Deliveries now board everyone "
                             "at the pick-up point before the carrier leaves to fetch beacons or far devices."),
    ("1.18.1", "2026-10-06", "Fleet recall / boarding no longer orders a device that's already flying: one already on its way "
                             "to the carrier is just waited for (up to its ETA), one flying elsewhere lands first. Fixes the "
                             "Surveyors recall stalling on \"Device is already in motion\" after survey_system recalled its drones. "
                             "The mission log flags a controller that runs the fleet's drones but isn't in the fleet."),
    ("1.18.0", "2026-10-06", "Home fleets are gone: one Fleets page, and any fleet can be stationed at its home system, where the "
                             "loadout pass keeps it at its loadout (fleetless devices there join it, extras become spare, spares "
                             "and prints fill it) and the in-system rules work its devices. Materials are a fleet setting: send "
                             "to another fleet, or take materials in. Templates stay. On upgrade each system's home fleet becomes "
                             "a stationed fleet and the next pass turns home: tags into fleet tags."),
    ("1.17.1", "2026-10-06", "docker-compose.yml is now the multi-user stack (the single-user one moved to "
                             "docker-compose.single.yml). OWNER_EMAIL defaults to the first ALLOWED_EMAIL."),
    ("1.17.0", "2026-10-06", "Multi-user mode (docker-compose.multi.yml): one app server per Google account, each with its "
                             "own game key, database and automations. A manager starts and supervises them and routes each "
                             "signed-in user to theirs; newcomers get a walkthrough at /_tenant/ to register a game account, "
                             "find the API key in the verification email and paste it (checked with the game before it's "
                             "stored). Owners keep their key and history; All servers lists and restarts everyone's."),
    ("1.16.0", "2026-10-05", "Mobile fleets can follow a template (the loadout comes from it, so editing the template "
                             "updates every fleet on it). New rule Fill mobile fleets from spares (and a Fill from spares "
                             "button): an idle fleet takes the nearest idle spares of its missing types, its carrier picks them "
                             "up and flies back. Fleets › Reset & reform: wipe the assignment tags (home/to/fleet/spare/gather) "
                             "and rebuild fleet, home-fleet and spare assignments from where devices are, releasing drones run "
                             "from outside their group; previewed before anything is sent."),
    ("1.15.0", "2026-10-05", "Navigation: 19 tabs regrouped into 6 (Dashboard, Devices, Map, Fleets, Economy, Activity) with "
                             "sub-tabs; URLs unchanged; Account, Diagnostics and Console under the user menu. Rule settings moved "
                             "onto the pages they work on (Rules panel); Automations keeps an on/off overview, jobs and the log; "
                             "AMI schedules moved to the AMI page. Loadouts is now Fleets › Home fleets (phases are templates; "
                             "mobile fleets based in a system are listed with it); Fleets is Mobile fleets."),
    ("1.14.0", "2026-10-05", "Several autofactories in a system share the printing, evenly by print time (each print goes to the "
                             "factory that would finish it first, counting its current print and queue): loadout passes, the "
                             "Blueprints planner (Spread over N autofactories), fleet Print missing and defense propulsors; "
                             "maintenance drones and civ beacons go to the least-loaded one. Mining and explore missions can't "
                             "target a system with a home fleet (a loadout phase): only its home fleet works it."),
    ("1.13.2", "2026-10-05", "Late events (over 30 min old when they arrive, e.g. the stream catching up after the 1.12.2 "
                             "deadlock: ~44 h of site.depleted alerts at once) go in the Events feed without notifications, and "
                             "don't fire the arrival or salvage rules; the first live event after them posts one catch-up note."),
    ("1.13.1", "2026-10-05", "Slingshot reworked to match the game docs: fire only a slingshot at the replicant's location "
                             "(teleport to its linked matrix); Link pairs a slingshot with a matrix at the same location (stowed in a "
                             "vessel that then carries it away). Relays: L4/L5 only."),
    ("1.13.0", "2026-10-05", "Placement: FTL relays go to a Lagrange point (they only activate there) and are activated "
                             "there; AMI mining controllers go to the asteroid belt; AMI survey controllers go to the belt, or the "
                             "inner system when there is none — loadout passes, the explore fleet's work phase and the arrival "
                             "auto-survey. Working devices in the wrong spot are only reported. Replicant page: FTL slingshot card "
                             "(link to a matrix if needed, then teleport; refuses below 80 % capacity)."),
    ("1.12.3", "2026-10-05", "Fix: Stop/Resume/End on a stalled fleet mission deadlocked the automation engine (the page took the "
                             "engine lock, then canceled the mission's job, which took it again) — seen live: no rule, event or "
                             "loadout pass ran for ~43 h. The engine lock is now re-entrant; a watchdog alerts when it is held for "
                             "over 10 min, and snapshots show the engine status and last tick. Fleet deploy: 'Device is already "
                             "deployed' counts as done. Loadouts: when a system has too many of a type, the device already tagged "
                             "home:<system> is kept (FALQUORYX's home autofactory was about to be made spare)."),
    ("1.12.2", "2026-10-03", "Moving a system's devices: when no surge carrier is in the system, the nearest free one elsewhere flies in, "
                             "picks them up and goes back afterwards (seen live: 26 devices in AEMEROTH stuck 'waiting for a carrier'). "
                             "Spare devices are no longer re-adopted by AMI schedules / Restart idle miners (released drones were being "
                             "taken back within minutes). The ferry's controller, freighters, drones and taxi plates are never made spare; "
                             "the beacon at a civilization's body is never made spare. Snapshots include the loadout config."),
    ("1.12.1", "2026-10-03", "Civilization beacons: an existing beacon in the system (e.g. the Kuiper/Oort one) is moved to the civ body "
                             "by a vessel before anything is printed; with no free vessel it waits instead of printing a second one. "
                             "Beacons already at a civilization's body are never taken."),
    ("1.12.0", "2026-10-03", "Redundant beacons (a system that already has a beacon at a civilization's body, or a second beacon in a "
                             "system) are tagged spare — Traffic page 'Mark spare' or the civ beacon rule. Loadouts gather idle spares "
                             "at a spare depot (set it, or automatic: a materials destination system with an autofactory); they stay "
                             "spare there. Carriers pick up devices that can't fly (beacons) by going to them."),
    ("1.11.1", "2026-10-03", "Beacons at civilization event sites: placed as soon as a survey discovers an event (not only on "
                             "completion). New ways to get one there: a vessel picks up a loose beacon tagged civ/spare and carries "
                             "it; otherwise one is printed on the system's autofactory (tagged civ) and fetched on a later pass. "
                             "Vessels hosting your replicant are only used if you allow it."),
    ("1.11.0", "2026-10-03", "Traffic page: each beacon's audit log read every 10 min, visitor alerts for other replicants, and "
                             "civilization contact (civ follow-up requests need a beacon AT the body where you completed an event — "
                             "Kuiper/Oort beacons don't count) with Place beacon + rule 'Beacons at civilization event sites'. "
                             "Defense page + rule: incoming asteroids, propulsors needed vs time left, activate/send/print. "
                             "Upkeep page + rule: maintenance drones kept on patrol, wear per system. Shop page: open a trade shop, "
                             "add/remove trades (escrow check), buy from other traders. README roadmap."),
    ("1.10.1", "2026-10-03", "A print bound for another system is dispatched as soon as it comes out (print.completed → device "
                             "list refreshed → its delivery or own surge started), instead of waiting for the next loadout pass."),
    ("1.10.0", "2026-10-03", "Print queue 'deliver to': choose a system and a location (or type one) when adding a print. Same system: "
                             "the game's oncomplete travel takes it there; another system: to:<system> + at:<location> tags, the loadout "
                             "pass delivers it and then sends it on to the spot. at: pins keep devices at their spot (sent back if "
                             "they wander; only a controller already there adopts them)."),
    ("1.9.3", "2026-10-03", "Loadouts fill shortfalls by role across all systems — AMI controllers, then survey drones, then mining "
                            "drones, then the rest — so surveyors are queued before the miners that depend on their sites."),
    ("1.9.2", "2026-10-03", "Loadouts: no extra miners sent to (or printed for) a system whose belts have no open sites; spares that "
                            "are still working (mining, tracking …) wait until idle instead of failing 'Cannot cruise while mining', "
                            "and aren't replaced by prints meanwhile. Tags check flags devices run by a fleet's controller that "
                            "aren't in the fleet."),
    ("1.9.1", "2026-10-02", "Fix: print queue Remove sent a 1-based index; dequeue_print is 0-based, so it removed the next item."),
    ("1.9.0", "2026-10-02", "New rule 'Consolidate stockpiles at the autofactory': stray piles in a system (e.g. contract leftovers) are "
                            "hauled to its autofactory by a free in-system transport controller (delivery directive), piles with what "
                            "the factory is waiting for first; open contract locations are left alone. Shown on the Loadouts page."),
    ("1.8.1", "2026-10-02", "Loadout changes reassign controllers: devices made spare are released by their controller (no more spare "
                            "tag flip-flopping while a controller still runs them). New 'Tags & controllers check' on the Loadouts "
                            "page lists any mismatch between tags, controller assignments and the loadouts, and whether the next pass fixes it."),
    ("1.8.0", "2026-10-02", "Belt viability: tracks search times and site lifetimes per belt (from data already read), shows search ÷ "
                            "site life, survey drones needed to keep the miners busy and a verdict on each System page and in "
                            "Diagnostics; 'Belt viability alerts' rule warns once when a belt passes the threshold and names the "
                            "nearest cheaper belt."),
    ("1.7.2", "2026-10-02", "Diagnostics: a belt with no open sites shows the survey searches under way there (drones, % done, when "
                            "the first new site is due) instead of telling you to start a search."),
    ("1.7.1", "2026-10-02", "Devices missing from GET /devices (e.g. freighters surging between systems) are kept for up to 12 h "
                            "at their last position, flagged in transit, unless an event says they're gone — fleets and loadouts "
                            "keep counting them. Sites/salvage only show on the map and Locations list while they're live; sites at "
                            "0% everywhere count as used up; belts your devices are at are re-read every 20 min."),
    ("1.7.0", "2026-10-02", "Fleets: 'End mission & board' — stop the mission now, clear controller directives, bring every device "
                            "back aboard its carriers (stow or attach) and stay where it is. 'Board everyone' does the same for an "
                            "idle fleet. 'Recall now' is now 'Recall & return home'."),
    ("1.6.3", "2026-10-02", "Diagnostics: an idle fleet controller with no directive is shown as waiting for a mission, not as a problem."),
    ("1.6.2", "2026-10-02", "Back to the belt leaves a controller alone while its drones are mining (partial exhaustion, e.g. "
                            "exhausted:['silicates','structural'] while mining the rest). A detach that fails with 'not attached to "
                            "this carrier' counts as done (carriers release cargo on arrival)."),
    ("1.6.1", "2026-10-02", "Fleets: whether a device fits in a hold comes from its own features/commands (stow), not a type list; "
                            "live data confirms drones and controllers stow, transport drones/haulers don't."),
    ("1.6.0", "2026-10-02", "Fleets: cargo vessels (50 hold + 3 attach) and other vessels with a hold count as carriers. The carrying "
                            "budget shows hold slots and attach points separately; stowable riders go in a hold first, transport "
                            "drones/haulers need attach points. Boarding stows or attaches accordingly; unloading deploys or detaches."),
    ("1.5.0", "2026-10-02", "Back to the belt: mining controllers left 'exhausted' at used-up salvage (or stale-exhausted / paused at a "
                            "belt that has re-opened) bring their drones back, re-adopt and relaunch. AMI schedules no longer write off "
                            "a stale 'exhausted'. Salvage recall defaults on. Snapshot reads every belt in mining systems and the "
                            "last 3 h of events. Clean shutdown within Docker's stop timeout."),
    ("1.4.1", "2026-10-02", "Fix: snapshot failed on devices with no location (stowed: location null). A diagnosis error no longer "
                            "loses the capture; failures name the file and line."),
    ("1.4.0", "2026-10-02", "Version + server-run history: log entries and jobs are stamped with version/run; restarts are logged "
                            "with what changed; snapshots carry the history so old information can be told apart."),
    ("1.3.3", "2026-10-02", "Diagnostics page: live read-only snapshot (download as JSON) and a per-drone mining diagnosis."),
    ("1.3.2", "2026-10-02", "Salvage read from its body's resource_sites (resources_remaining_pct); refresh finds belts without a "
                            "stored scan; salvage no longer listed by its body counts as used up."),
    ("1.3.1", "2026-10-02", "Arrivals: idle unmanaged drones join their system's controller; maintenance drones get the patrol "
                            "directive at home (no activate); bound (to:) devices skipped by in-system rules; leaving controllers "
                            "release drones and clear their directive."),
    ("1.3.0", "2026-10-02", "Fleet builder: line-list loadout editor (auto-save, qty 0 removes), attach points available vs needed."),
    ("1.2.0", "2026-10-01", "Contracts tracker + fulfill, re-open sites, mobile fleets (mining/explore/trade), ferry fixes, "
                            "partial device-list guard while the replicant travels."),
    ("1.1.0", "2026-09-30", "AMI schedules, print queue panel, tree by type, loadouts with phases/spares/prints/deliveries, "
                            "salvage when depleted, system resources on the map."),
    ("1.0.0", "2026-09-29", "Web client: dashboard, devices, systems, events stream, since-last-login digest, automations engine."),
]

HERE = Path(__file__).parent


def _fingerprint() -> str:
    h = hashlib.sha256()
    for p in sorted(HERE.rglob("*")):
        if p.is_file() and p.suffix in (".py", ".html", ".js", ".css") and "__pycache__" not in p.parts:
            h.update(p.relative_to(HERE).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:10]


FINGERPRINT = _fingerprint()
BUILD = os.environ.get("APP_BUILD") or os.environ.get("GIT_COMMIT") or ""
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
MAX_RUNS = 50


def label() -> str:
    return f"v{VERSION}" + (f" ({BUILD[:10]})" if BUILD else "") + f" · {FINGERPRINT}"


def _vt(v: str) -> tuple:
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return (0,)


def changes_since(old: str | None) -> list[tuple[str, str, str]]:
    """CHANGES entries newer than `old` (all of them if old is unknown)."""
    if not old:
        return []
    return [c for c in CHANGES if _vt(c[0]) > _vt(old)]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def register_start(db) -> tuple[dict, dict | None]:
    """Record this run; returns (this run, previous run)."""
    runs = await db.kv_get("server_runs", []) or []
    prev = runs[-1] if runs else None
    me = {"run": RUN_ID, "version": VERSION, "fingerprint": FINGERPRINT, "build": BUILD,
          "started_at": _now(), "last_seen": _now(), "stopped_at": None}
    runs.append(me)
    await db.kv_set("server_runs", runs[-MAX_RUNS:])
    return me, prev


async def heartbeat(db) -> None:
    runs = await db.kv_get("server_runs", []) or []
    for r in reversed(runs):
        if r.get("run") == RUN_ID:
            r["last_seen"] = _now()
            break
    await db.kv_set("server_runs", runs)


async def register_stop(db) -> None:
    runs = await db.kv_get("server_runs", []) or []
    for r in reversed(runs):
        if r.get("run") == RUN_ID:
            r["stopped_at"] = r["last_seen"] = _now()
            break
    await db.kv_set("server_runs", runs)


def start_notes(me: dict, prev: dict | None) -> list[str]:
    """The log lines a start writes."""
    lines = [f"server started — {label()}, run {me['run']}"]
    if not prev:
        lines.append("no earlier run on record (history starts here)")
        return lines
    how = (f"stopped cleanly at {prev['stopped_at']}" if prev.get("stopped_at")
           else f"did not stop cleanly — last seen {prev.get('last_seen')} (killed, crashed or hard redeploy)")
    lines.append(f"previous run {prev.get('run')} (v{prev.get('version')} · {prev.get('fingerprint')}) started {prev.get('started_at')}, {how}")
    if prev.get("version") != VERSION:
        lines.append(f"upgraded v{prev.get('version')} → v{VERSION}")
        for v, d, text in changes_since(prev.get("version")):
            lines.append(f"  v{v} ({d}): {text}")
    elif prev.get("fingerprint") != FINGERPRINT:
        lines.append(f"same version, but the code changed ({prev.get('fingerprint')} → {FINGERPRINT}) — VERSION wasn't bumped")
    return lines


def age_of(entry: dict, runs: list[dict]) -> str:
    """'current' for this run; 'earlier run' for this version's earlier runs; 'older version' otherwise;
    'unversioned' for entries written before versioning existed."""
    if not entry.get("run"):
        return "unversioned"
    if entry.get("run") == RUN_ID:
        return "current"
    return "earlier run" if entry.get("v") == VERSION else "older version"
