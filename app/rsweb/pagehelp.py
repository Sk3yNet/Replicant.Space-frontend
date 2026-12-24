"""Help for a new player: one explainer per page (the ? button at the top of every page, `partials/page_help.html`)
and a glossary of game and app words (the /help page and `term()` hover tips).

An explainer is found by the page's URL first (longest matching prefix in ROUTES), then by the page key the route
passes as `active`, so pages that share a key (a device page and the Device list) still get their own text.
Keep the text plain, short and in American spelling; game names stay as the game spells them."""
from __future__ import annotations

from markupsafe import Markup, escape

# Words a new player meets everywhere. Keys are lowercase; `term("relay")` shows the definition on hover or tap.
GLOSSARY: dict[str, str] = {
    "replicant": "You. A replicant is a mind that lives in a replicant matrix aboard a vessel or device. It can travel, "
                 "scan, print, trade and command devices in its own system. You can have several.",
    "matrix": "A replicant matrix holds a replicant. An empty matrix lets you copy a replicant or move one (Transfer at "
              "the same spot, Teleport over the FTL network).",
    "device": "Anything you own in space: vessels, drones, relays, factories, beacons. Each has an 8-character code "
              "(like 3BF0ED09), a status and a list of commands the game allows right now.",
    "heaven vessel": "The starting ship: three mining drones and a replicant matrix aboard. It carries devices, not "
                     "materials.",
    "autofactory": "A factory that prints devices from blueprints, paying with the stockpile where it stands. A system "
                   "with autofactories is a printing hub.",
    "blueprint": "The recipe for a device type: what it costs and how long it takes. You can only print types you have "
                 "a blueprint for.",
    "stockpile": "Materials at one location. Mining adds to it; prints and charges take from it. Only cargo devices move "
                 "materials elsewhere.",
    "relay": "An FTL relay links to other relays within 7.5 light years (15 to a hub). A system is commandable when a "
             "relay or hub there belongs to a network that has a replicant somewhere in it.",
    "relay network": "Relays and hubs that link to each other. Every system on a network with a replicant in it can be "
                     "commanded from anywhere.",
    "hub": "A system hub. Links relays up to 15 ly away, and arriving in a system with an active hub is 25 % faster. "
           "Hubs cost upkeep and only work at L4/L5 points.",
    "ward": "A device that keeps other players' miners out of a system. The game allows 25 per account, never in a "
            "system with a hub or space station.",
    "beacon": "An FTL beacon records who passes through a system (its audit log) and makes contact with civilizations. "
              "It has no off switch.",
    "in range": "Whether the game can deliver commands to a device: it needs a replicant in its system or a working "
                "relay network that reaches it. Out of range devices just sit until reached.",
    "surge": "Fast travel between systems. Surges start and end only at surge spots (Oort cloud, Kuiper belt, entry "
             "point); everywhere else devices cruise slowly.",
    "l4/l5": "Lagrange points beside a planet: stable spots where relays and hubs can switch on.",
    "belt": "An asteroid belt: where drones mine. A survey drone's scan shows what it holds.",
    "rock": "An asteroid (STAR-OBJ-n). Mining rigs mine rocks. A rock headed for impact destroys anything left there.",
    "fleet": "A named group of devices with a role (mining, survey, logistics …) and a loadout. The app runs it: "
             "refills it, moves it and sends it on missions.",
    "loadout": "The devices a fleet should have, by type and count. Missing ones are sent from spares or printed.",
    "spare": "A device tagged spare is free for any fleet or order to take.",
    "tag": "A label on a device. The app reads tags such as fleet:…, spare, to:SYSTEM (send it there) and at:SPOT "
           "(keep it there).",
    "logistics": "Carriers that move materials and devices on demand: print costs, trades, rescues, upkeep.",
    "carrier": "A device that can carry others: stowed in a hold or attached (towed). Large devices must be compacted "
               "first, or fly themselves.",
    "compact": "Folding a large device up for transport. It must unfurl at the destination before it works.",
    "job": "An automation job: ordered game commands the app sends for you, some waiting for an event such as an "
           "arrival. Listed under Activity › Automations.",
    "rule": "An automation rule: a standing order (mine, scan, evacuate, place relays …) that creates jobs on its own.",
    "ami": "AMI controllers are AI devices that run other devices with a directive (mine, survey, trade …).",
    "contract": "A request from an in-game civilization or event, with rewards. Each must be approved before the app "
                "works on it.",
    "trade controller": "An AMI controller that runs a shop: it holds listings other players can buy.",
    "bobnet": "The game's public chat between replicants, by channel.",
    "season": "A game era. A season change skips time: devices may move, events end and directives pause.",
    "impact": "An asteroid hitting a body. Anything left at its location is destroyed; the game warns an hour ahead.",
    "salvage": "Wreckage left in space that can be collected for materials.",
    "notification": "The app's alerts. Only errors (things no automation will fix) count on the red badge; warnings are "
                    "handled by the app.",
}

# (title, what the page is for, things to know or do, glossary words that matter here)
H = tuple[str, str, list[str], list[str]]
PAGES: dict[str, H] = {
    "dashboard": ("Dashboard", "Your home screen: what happened while you were away, what needs you, and how the "
                  "economy is doing.", [
        "<b>While you were away</b> sums up everything since your last visit. Start here.",
        "<b>Alerts</b> lists problems no automation will fix. The red bell badge counts the same ones.",
        "<b>Story</b> shows the season, time-limited events and announced game outages.",
        "<b>Tutorials</b> lists the game's own tutorials and the hint for your next step.",
        "Logistics backlog, capacity, trends and stockpile charts show whether materials keep flowing.",
        "Cards can be dragged (⠿), moved (▲ ▼) and folded (▾). The layout is kept in this browser.",
    ], ["replicant", "stockpile", "logistics", "season", "notification"]),
    "digest": ("What happened", "Everything that happened over a time window, not only since your last visit.", [
        "Pick the number of hours at the top. Needs-you items come first.",
    ], ["notification"]),
    "season_report": ("What changed", "After a season change: which devices moved, vanished or changed, so you can "
                      "check before automations resume.", [
        "Automations stay paused until you press <b>Resume automations</b> in the banner.",
    ], ["season"]),
    "tree": ("Device tree", "All your devices, grouped by system and then by type, with stowed devices nested inside "
             "their carrier.", [
        "Open a system to see what is there. Click a device to open its command panel.",
        "Use it to see at a glance where everything is and what rides inside what.",
    ], ["device", "carrier"]),
    "fleet": ("Device list", "Every device you own in one table, with filters.", [
        "Filter by type, status, system, owning replicant, tag or free text. Filters work instantly in the browser.",
        "Tick devices to send one command to all of them, or to Repeat a command every few minutes.",
        "Type a pin such as <code>at:sol-3</code> in the search box to find devices kept at one spot.",
        "Click a code to open the device page.",
    ], ["device", "tag", "in range"]),
    "device": ("Device page", "One device: what it is doing, its details and every command the game allows it now.", [
        "<b>Command</b> lists only what the game offers this device right now. Destructive commands ask first.",
        "<b>Running</b> shows the fleet or automation job working this device, if any.",
        "Factories show their print queue. Carriers show what they hold.",
        "<b>Deliver</b> sends this device somewhere: the app finds a carrier for it.",
        "Tags change how the app treats it (spare, to:, at:, fleet:). The device log comes from the game.",
    ], ["device", "tag", "carrier", "in range"]),
    "replicant": ("Replicant page", "One of your replicants: where it is, travel, scans, printing and its profile.", [
        "<b>Travel</b> previews the route first (surge hops, hubs on the way) and shows the time saved.",
        "<b>Actions</b> runs scans, mining and printing from this replicant.",
        "<b>Profile</b> is what other players see. <b>Move to another matrix</b> transfers or teleports it.",
        "<b>Event log</b> is the game's history for this replicant.",
    ], ["replicant", "matrix", "surge"]),
    "ami": ("AMI controllers", "Controllers that run other devices for you with a directive.", [
        "Each controller shows its latest digest. Pick a directive and its target to set it to work.",
        "<b>Adopt</b> puts devices under a controller, <b>Release</b> frees them.",
        "<b>AMI schedules</b> re-issue a directive whenever a controller goes idle.",
    ], ["ami", "trade controller"]),
    "lost": ("Lost equipment", "Devices the app can't see right now, with their last known place and heading.", [
        "A device is lost while surging, out of relay range with no replicant nearby, or aboard such a carrier.",
        "It moves to <b>Seen again</b> once it shows up. <b>Write off</b> stops tracking one.",
    ], ["in range", "surge"]),
    "cockpit": ("Cockpit", "Fly the swoop debris run by hand.", [
        "Pick a vessel that can swoop, press <b>Start swoop</b>, then make one move per round. The first 20 s are "
        "practice.",
    ], []),
    "map": ("Galaxy map", "A live 3D map of the stars, your devices, fleets, relay networks and hazards.", [
        "Drag to turn, scroll or pinch to zoom, click a star for its card (travel, bookmark, system page).",
        "The layers panel turns on and off clouds, rings, lines and icons. Choices are kept in this browser.",
        "Markers can be dropped as temporary rings or saved shapes. Bookmarks keep stars you return to.",
        "<b>legend</b> at the bottom left explains each icon and color.",
    ], ["relay network", "hub", "ward", "fleet"]),
    "stars": ("Stars", "Unexplored stars nearest a system, with travel time and route, and star censuses.", [
        "Pick a system and see which unexplored stars are closest.",
        "<b>Run a census</b> lists the stars a vessel can sense.",
    ], ["surge"]),
    "systems": ("Systems", "Every system you know, nearest first.", [
        "Pick the system to measure from under <i>distances from</i>. Filter by region, sort by region or distance.",
        "Click a system for its page: bodies, belts, your devices and stockpiles there.",
    ], ["belt", "in range"]),
    "system": ("System page", "One system up close: a top-down map, your devices, stockpiles, belts, bodies and "
               "other players here.", [
        "The map shows working drones circling the site they mine and surge spots under Bodies.",
        "<b>Resources</b> and <b>Belts</b> show what can be mined. <b>From the game</b> is the latest scan.",
        "<b>Broadcasts</b> shows information beacons here and their comments.",
    ], ["belt", "rock", "surge", "stockpile"]),
    "megastructures": ("Megastructures", "Colony stations and other megastructures, with scheduled deliveries to them.", [
        "Schedule a delivery and logistics carries it there.",
    ], ["logistics"]),
    "rescan": ("Life rescan", "Planets surveyed before a game release that revealed new life, queued to be scanned "
               "again by survey fleets.", [], ["fleet"]),
    "prospects": ("Mining prospects", "Every scanned system scored out of 100 for mining: yield, belt density and "
                  "rarity of what is there.", [
        "Mining fleets use these scores (weighted by what your prints lack) when they pick their next home.",
        "Pick where distances are measured from to find good systems close by.",
    ], ["belt", "fleet"]),
    "relays": ("Relay network", "Your relay networks, gaps between them and the plan to extend them.", [
        "<b>Networks</b> groups relays and hubs that link. Only systems on a network with a replicant are "
        "commandable.",
        "<b>Bridges</b> are the links that hold networks together. <b>Relay targets</b> and <b>Relay rollout</b> show "
        "where the next relays go.",
    ], ["relay", "relay network", "hub", "l4/l5", "in range"]),
    "traffic": ("Traffic & contact", "What your beacons see: civilization contact, visitors and each beacon's log.", [
        "A civilization's contract needs a beacon at its body. Extra beacons in a system become spares.",
    ], ["beacon", "contract"]),
    "trail": ("Trail", "Follow a replicant (Bill's shop, for example) through public beacons' logs.", [
        "1 Pick who to follow, 2 pick the beacons to read, 3 match against stars. Travel buttons take you there.",
        "Following only starts by hand here: nothing automatic pulls a replicant off its work for it.",
    ], ["beacon"]),
    "wards": ("Wards & hubs", "Your wards against the 25 cap, hub shields and upkeep.", [
        "No ward works in a system with a hub or space station. Other players' warded systems are left alone.",
        "Hubs need upkeep stocked at their own location; warnings show when it runs low.",
    ], ["ward", "hub"]),
    "defence": ("Asteroid defense", "Asteroids heading for an impact, with an estimate of what it takes to push them "
                "off course.", [
        "<b>Defend now</b> sends propulsors. Anything left at an impact site is destroyed, so the app evacuates first.",
        "A diversion never reaches 0 %: 1 % counts as diverted.",
    ], ["impact", "rock"]),
    "terraforming": ("Terraforming", "Worlds with a terraform monitor: their attributes, trends and the devices "
                     "changing them.", [
        "Switch devices on and off and set strength and direction. The monitor reports every 30 s tick.",
        "Effects are words (negligible, weak, moderate); projections show when each attribute reaches its target.",
    ], []),
    "tfcandidates": ("Terraforming candidates", "Surveyed planets rated as terraforming targets for a species, "
                     "quickest first.", [
        "Each shows the gap per attribute, the time to close it, the devices it takes and the distance to a factory.",
    ], []),
    "maintenance": ("Upkeep", "Wear per system and repair coverage, and each hub's upkeep supply.", [
        "Repair devices in logistics go where the wear is. Hub upkeep is topped up by logistics deliveries.",
    ], ["hub", "logistics"]),
    "fleets": ("Fleets", "Each fleet's status against its loadout, plus templates, settings and strays.", [
        "A fleet has a home and a role. The app keeps it at its loadout: extras become spares, gaps are sent or "
        "printed.",
        "Missions run phase by phase (assemble, gather, travel, deploy, work, return, unload). A fleet never leaves "
        "short unless you tick <b>Launch anyway</b>.",
        "<b>Recall now</b> stops what a fleet is doing and brings it home; <b>Recall after task</b> waits first.",
        "<b>Strays</b> are members away from home and why. <b>Templates</b> are ready-made loadouts for new fleets.",
    ], ["fleet", "loadout", "spare", "tag"]),
    "fleet_production": ("Fleet production", "What each mining fleet mined over 24 hours, 7 or 30 days.", [
        "Measured from stockpile gains where each fleet works, per resource, place and day.",
    ], ["fleet", "stockpile"]),
    "fleet_details": ("Fleet details", "Each fleet's members in full, what the next pass would do, and a check of "
                      "tags and controllers.", [
        "<b>Next pass would…</b> previews the loadout pass before it runs.",
        "<b>Spare & on the way</b> shows devices heading to fill gaps.",
    ], ["fleet", "loadout", "spare", "ami"]),
    "logistics": ("Logistics", "Every open delivery request and the carriers working on them.", [
        "Requests run in priority order: urgent (impacts, stalled prints, Sol trades) first, then prints, local and "
        "long-range moves.",
        "<b>Carriers per hub</b> shows where idle carriers wait. A trip on hold says what it waits for.",
        "Outside the relay network a replicant must ride along, or nothing goes.",
    ], ["logistics", "carrier", "stockpile", "relay network"]),
    "reform": ("Reset & reform", "Start fleets over: clear fleet tags and rebuild them from templates.", [
        "Read <b>What it does</b> and <b>What it doesn't touch</b> before pressing anything here.",
    ], ["fleet", "tag"]),
    "blueprints": ("Blueprints & production planner", "Your blueprints, what you can afford, print queues and the "
                   "planner.", [
        "Each blueprint shows its cost, print time and how the device travels between systems.",
        "<b>Queue a print</b> picks a factory; <b>Print queues</b> shows each factory's queue with move arrows.",
        "Epitaxy printers take only exotic blueprints.",
    ], ["blueprint", "autofactory", "stockpile"]),
    "missingbp": ("Missing blueprints", "Device types you have no blueprint for, where they were seen and where to "
                  "get them.", [
        "Sources are listed with routes. <b>Add a type</b> by hand to track one.",
        "Autobuy can buy one from a known shop when you allow it.",
    ], ["blueprint"]),
    "gameevents": ("Contracts", "In-game events and civilization contracts: what they ask, what they pay and "
                   "progress.", [
        "Any one option completes a contract. Approve one, or pre-approve a whole civilization, before the app works "
        "on it.",
        "Approved contracts deliver and print on their own. <b>Trades</b> lists shop trades you approved.",
        "Paying in devices needs them deployed at the exact location with a replicant there.",
    ], ["contract", "trade controller", "beacon"]),
    "jobs": ("Station jobs", "Jobs posted by the colony stations for crew, leaders and traders (Season 4).", [
        "<b>Boards</b> lists open jobs with filters and why you can't take one. <b>Accept and run</b> hands one to the "
        "runner.",
        "A board shows only to a replicant at that station.",
    ], ["replicant"]),
    "reputation": ("Reputation & species", "Your standing with the account and each replicant, and known species.", [
        "<b>Bulk profile import</b> edits many replicant profiles at once. <b>New replicant</b> copies one into an "
        "empty matrix.",
    ], ["replicant", "matrix"]),
    "shop": ("Trade shop", "Your shops (trade controllers), what sold, and other traders.", [
        "Each controller holds up to 10 listings. <b>BobNet roll call</b> posts every shop's code in one message.",
        "A listing is only fulfilled when you approve that one trade.",
    ], ["trade controller", "bobnet"]),
    "simulations": ("Simulations", "Training runs at the datacenter: a virtual galaxy seen through a replicant.", [
        "Queue a run on a replicant interface. Its devices and stars are kept apart from your real galaxy.",
        "Research and data uploads are here too.",
    ], ["replicant"]),
    "lockers": ("Equipment lockers", "NPC lockers that hand out a set loadout once per account.", [
        "<b>Deliver</b> sends a locker's price there; <b>Retrieve</b> shows once it's all there.",
    ], ["spare"]),
    "automations": ("Automations", "Every automation rule, the jobs they run and the log.", [
        "Rules run on the server, even with the browser closed. Each creates jobs: ordered commands.",
        "Switch a rule on or off and set its options on its card. <b>Cancel</b> stops a job.",
        "A failing step is logged and skipped; a failing critical step stops the job with an alert.",
    ], ["rule", "job"]),
    "events": ("Events", "The full local history of game events, with filters.", [], []),
    "stream": ("Event stream", "Game events live as they arrive.", [], []),
    "messages": ("Messages", "Game messages and BobNet chat.", [
        "Unread messages come first. The search box searches every saved message.",
        "BobNet posts that name one of your replicants get their own card while there are any.",
    ], ["bobnet"]),
    "contacts": ("Contacts", "Other players' replicants you have come across, with their profiles.", [
        "Seen in beacon logs, in systems you scanned, or on BobNet. Add notes; hide NPCs.",
    ], ["beacon", "bobnet"]),
    "infobeacons": ("Information beacons", "Beacons that broadcast a message to anyone who scans their system.", [
        "Write the text (about 2,000 characters at most), activate it, and read comments left by others.",
    ], ["beacon"]),
    "chatter": ("NPC chatter", "BobNet posts by your NPC replicants, and a form to write a message yourself.", [
        "NPC replicants post canned lines about events and answer each other. Settings and the queue are here.",
    ], ["bobnet"]),
    "notifications": ("Notifications", "Alerts and accomplishments.", [
        "Only errors count on the badge: they need you. Warnings are handled by the app. Routine notices mark "
        "themselves read.",
    ], ["notification"]),
    "leaderboards": ("Leaderboards", "Every board the game keeps, top 10 each, your replicants in bold.", [], []),
    "blog": ("Blog", "Read and search the game's blog, or post as one of your replicants.", [], []),
    "account": ("Account", "Your game account, this client's settings and the interface.", [
        "<b>Interface</b> switches between the classic tabs, the command screen and the desk (floating windows over "
        "the map).",
        "<b>Theme</b> and accent color apply to this browser only.",
        "<b>Server</b> shows the app version and its history.",
    ], []),
    "diagnostics": ("Diagnostics", "A live snapshot of the game and the app for troubleshooting, and the performance "
                    "panel.", [
        "Pick sections and download it as JSON. Feedback to the game's developers is sent from here.",
    ], []),
    "console": ("API console", "Call any game API endpoint directly.", [
        "Presets fill in the path and body. <b>Repeat</b> sends a command every N minutes until stopped.",
        "Commands here go straight to the game: double-check before sending.",
    ], ["device"]),
    "help": ("Help", "How the app works and what its words mean.", [], []),
}

# URL prefixes for pages that share a page key with another (longest first wins).
ROUTES: list[tuple[str, str]] = [
    ("/digest", "digest"), ("/season/report", "season_report"), ("/devices/", "device"), ("/replicants/", "replicant"),
    ("/systems/prospects", "prospects"), ("/systems/", "system"), ("/megastructures", "megastructures"),
    ("/rescan", "rescan"), ("/fleets/production", "fleet_production"), ("/help", "help"),
]
ROUTES.sort(key=lambda r: -len(r[0]))


def key_for(path: str, active: str | None) -> str | None:
    for prefix, key in ROUTES:
        if path.startswith(prefix):
            return key
    return active if active in PAGES else None


def page_help(path: str, active: str | None) -> dict | None:
    """The explainer for the page at `path` (page key `active`): {key, title, what, points, terms: [(word, text)]}."""
    key = key_for(path or "", active)
    if not key:
        return None
    title, what, points, terms = PAGES[key]
    return {"key": key, "title": title, "what": what, "points": [Markup(p) for p in points],
            "terms": [(t, GLOSSARY[t]) for t in terms if t in GLOSSARY]}


def tip(text: str, label: str = "?") -> Markup:
    """A small help mark: shows `text` on hover, keyboard focus or tap (CSS .tip in app.css)."""
    return Markup('<span class="tip" tabindex="0" role="note" aria-label="{t}" data-tip="{t}">{l}</span>').format(
        t=escape(text), l=label)


def term(word: str, shown: str | None = None) -> Markup:
    """`shown` (default the word) underlined dotted, with the glossary definition on hover or tap."""
    text = GLOSSARY.get(word.lower())
    if not text:
        return Markup(escape(shown or word))
    return Markup('<span class="term" tabindex="0" data-tip="{t}">{w}</span>').format(t=escape(text),
                                                                                      w=shown or word)


def all_pages() -> list[dict]:
    """Every explainer in menu order, for the /help page."""
    from .web_core import NAV
    seen, out = set(), []
    order = [k for _g, _h, subs in NAV for k, _u, _l in subs]
    extra = ["device", "replicant", "system", "digest", "season_report", "megastructures", "rescan", "fleet_production",
             "account", "diagnostics", "console"]
    for k in order + extra:
        if k in PAGES and k not in seen:
            seen.add(k)
            title, what, points, _terms = PAGES[k]
            out.append({"key": k, "title": title, "what": what, "points": [Markup(p) for p in points]})
    return out
