# Bowls Club Rink Booking System — Requirements Document

**Version:** 2.10
**Date:** October 2026
**Status:** Describes the system as it runs. Live for the whole membership since 10 August 2026.

---

## 1. Project Overview

A web-based rink booking system for a bowls club, allowing members to view rink availability and make bookings from any device including mobile phones, tablets, and laptops. The system is built using open source tools on a Linux platform. The club does not use Linux, it has Windows 11 networked PCs.

The system replaces an Excel/VBA booking system. Pre-scheduled fixtures and block bookings are loaded in batches — from workbooks the system builds, and league fixture files — rather than re-entered manually.

---

## 2. Licensing and Wider Availability

This system is developed by Russell Gadd for Palmerston Bowls Club and is released under the GNU General Public License v3 (GPL v3). It is freely available for use and adaptation by any bowls club or similar organisation.

The GPL v3 licence requires that anyone who distributes a modified version of this software must make their modifications available under the same licence terms. This ensures that improvements made by other clubs remain open and available to all.

### Use by Other Clubs

Any club wishing to adopt this system is welcome to do so. The system is designed to be configurable for different club setups without code changes — session times, number of rinks, booking horizons, and similar operational parameters are controlled through configuration files.

Clubs adopting this system are strongly encouraged to use an AI coding assistant — in particular Anthropic's Claude with Claude Code — for installation, configuration, and ongoing maintenance. This system was itself built using Claude Code and would not have been a practical undertaking without it. The project documentation is written with this workflow in mind, and a technically capable club member with no prior web development experience can manage the system independently using Claude Code, without requiring a professional developer or ongoing support from the original author.

### Improvements and Contributions

Clubs that make improvements to the system are encouraged to contribute those improvements back via the project's GitHub repository at `https://github.com/rustlegit/rink-booking`. While this cannot be made a condition of use beyond the GPL v3 terms, shared improvements benefit all clubs using the system and are very welcome.

---

## 2A. The System in Brief — for Other Clubs

A short account of what the system does and of the Palmerston practices built into it, so that another club can judge the fit before reading further. Section references point to the detail. Booking type names are defined in the Glossary (Section 3).

### What it does

- Shows each day as a grid of rinks against sessions, and lets members see what is free and book it — from a phone, tablet or computer at home, or at a touch-screen kiosk in the club. The same layout is used for all devices and was designed to be accessible for elderly members (Section 7)
- Holds the club's fixtures — leagues, matches, drives, club events — which admin loads in batches: workbooks downloaded from the system, edited and uploaded again, and CSV files from the league system (Section 11)
- Lets members book the rest themselves: casual roll-ups and their own competition ties (Section 9.3)
- Sends emails for each booking or amendment advising all players and opponents (Section 12)
- Shows members a list of all bookings they are involved in either as booker, partner or opponent (Section 9.9)
- Prints a daily sheet for the duty steward, one page per day (Section 9.7)
- Takes its member list from the club's membership database by CSV export; members are not added or edited in the booking system (Section 9.8)
- Backs itself up off-site each night and keeps printable copies of the coming days' sheets as a fallback for a day when the system cannot be reached (Section 15)

### What it doesn't do

The system handles rink bookings only. It takes extracts from the club's membership system and from the league programmes, and leaves those jobs to them.

- **It is not a membership system.** Members join, renew and change their details in the club's own membership database. The booking system reads a CSV export of it; members are not added or edited here (Section 9.8)
- **It does not generate or run leagues.** The league programme is drawn up in a separate league system, and its fixtures are uploaded here as a CSV file. There are no league tables (Section 11)
- **It does not run competitions.** Entries, draws and the progress of each competition are handled elsewhere. Members book the rink for a tie they have arranged, for a specific competition. Competitions included are specified by a table admin sets up and updates as needed, including Club, County and National competitions (Section 9.3)
- **It takes no rink fees or other payments.** The daily sheet carries rows for the steward to reconcile the day's cash by hand (Section 9.7)

### Who uses it

- **Members** book for themselves and name their partners and member opponents
- **Stewards** are members given a PIN; with it they can book for others, move and cancel bookings, and print the daily sheet
- **Admin** is one account, which also uploads fixtures, runs the membership update and manages stewards

### Palmerston practices that may differ at another club

Most of these are settings. Where a practice is built into the code, the entry says so.

- **Sessions.** The day is divided into fixed sessions (five at Palmerston, 9:30am to 6:15pm) and a member's booking is for one session or two consecutive ones; a fixture uploaded by staff may span more. There is no booking by the hour. Session times are a setting (Section 5)
- **Rinks.** Eight at Palmerston; the number is set when the system is installed
- **What "roll-up" means.** At Palmerston a roll-up is a casual game one member books and others may join, up to eight players. The organised session that some clubs call a roll-up is here a Mixed Drive
- **Fair access for other members.** The roll-up booker adds those members he plans to play with. Other members may join later up to the maximum set by the booker, normally 6. A booker may set a lower limit only while the session has enough spare capacity, so that in a busy session rinks are not held by ones and twos. The limit available is calculated at the time according to rules which can be adjusted (Section 9.3, Roll-up reduction budget)
- **Rink reallocation.** The rink allocated to each league game is chosen at random when the fixtures are uploaded from a separate league system (not included). A member booking a competition game may take over a rink assigned to a league game, mixed drive or ladder game if there is a different spare rink, and the system then re-draws the rinks at random for that session. Rink allocations are frozen from the day before play. Rink reallocation can be switched off by a setting in booking_types.toml (Section 9.6)
- **Competition games are booked by the players.** The member arranging a tie books the rink and names partners and, in a club competition, the opponents. While a date is being agreed with the opponents, up to three alternative bookings for the same competition can be made, which are automatically linked in a provisional group; confirming one releases the others (Section 9.3, Provisional groups)
- **Competitions available are held in a table.** The table can include club, county and national for different types men, women, mixed, open and format singles, pairs, triples, fours. The table fixes whether a double session is automatically booked and sets how many partners and opponents can be named (Section 9.3)
- **Teams need not be complete.** "J Smith + another" is an accepted booking. The system marks the team as incomplete and takes no further action
- **How far ahead.** Members book competitions up to 42 days ahead, and roll-ups and the Ladder up to 7 days ahead, counting only days the club is open. Staff are not limited
- **Late finish.** A two-session game may start in the last session of the day and run on. The grid slot is marked to alert staff (Section 9.4)
- **The normal week.** "normally closed" maps can be defined to avoid having to individually mark regular closed times as unavailable (Section 5). These also deal with shutdowns like Christmas
- **Identification at the kiosk.** A member with no email address can use the kiosk (Section 9.1). They only need their membership number, with an optional PIN
- **The daily sheet.** Its layout, and the cash reconciliation rows at its foot, are Palmerston's. Another club edits one template file (Section 9.7)
- **Membership database.** Membership data is imported from a separate club membership database (not included) (Section 9.8)
- **Running it.** Palmerston's system runs on an external hosting company PythonAnywhere. The club kiosk is controlled from a Raspberry Pi which accesses the club broadband / wifi. A third party cloud backup provider Backblaze B2 is used for backups. Postmark is used to send emails (Sections 4, 8 and 15)

---

## 3. Glossary

| Term | Definition |
| ---- | ---------- |
| **Session** | A defined time period during which rinks are available for play, identified by its start time in 24-hour numeric format (e.g. 1400 for 2pm). Sessions are typically 2 hours in duration, though the system stores only the start time — no end time is recorded. |
| **Slot** | A single rink reservation occupying exactly one session. A slot is the atomic unit of the booking system. A multi-session booking consists of N linked slot records — one primary slot and N−1 continuation slots. |
| **Multi-session booking** | A booking spanning two or more consecutive sessions on the same rink. Represented in the database as N linked slot records: the primary slot (`is_double_session = true`, `num_sessions = N`) and N−1 continuation slots (`is_double_continuation = true`, linked to the primary via `primary_slot_id`). Treated as a single unit for booking and cancellation purposes — cancelling the primary automatically cancels all continuations. The term "double-session" is used in the UI and member-facing text to mean any multi-session booking. |
| **Booking** | The act of reserving a slot, or as a verb the process of making that reservation |
| **Provisional slot** | A slot reserved but not yet confirmed, held as part of a provisional group |
| **Provisional group** | A set of alternative provisional bookings for one competition match, made by a member who needs to hold several possible dates or sessions while a date is agreed, intending to confirm one and release the rest. The alternatives may be on the same day (Section 9.3) |
| **Batch** | A named set of slots loaded by upload — a sheet of a batch workbook, or a league CSV file — representing a schedule such as a league fixture list or match programme |
| **Rollup** | A casual booking created by a member for informal play, open to other members joining by tapping the card. A joiner may also bring named members and visitors, up to the maximum. The booker sets a maximum number of players at booking time (default 6; can be increased up to 8, lowering it below 6 may be possible depending on the session's roll-up reduction budget — see Section 9.3). The booker may hand the roll-up over to a member who has joined if the booker can no longer play. When `rollup_close_allowed = true` in club_settings.toml, the booker may close the booking at any time to prevent further joining |
| **Reserved** | A casual booking for a pre-planned game with a group already decided. Closed from the outset — other members cannot join. **Withdrawn September 2026:** no longer offered to members or on staff proxy bookings (`member_create_allowed = false`).  Note: Any reversal of this decision would require code changes. |
| **Mixed Drive** | Some clubs call this a Roll-up. A staff-only pool booking type covering a regular organised drive across multiple rinks, uploaded via CSV. When `pool_member_joining = true`, members join via the system and rinks are allocated by the organiser on the day. When `pool_member_joining = false`, as it is at present, the card shows the first text column of the CSV (e.g. "Club Night") and members do not interact with it via the system. |
| **Friendly Match** | A staff-only pool booking type for friendly matches against visiting clubs or internal friendlies, uploaded via CSV. Currently `pool_member_joining = false` — selection is managed via a manual club noticeboard process. A toml change to `pool_member_joining = true` will enable system-based joining when the club is ready. |
| **Other** | A staff-only booking covering any organised club activity that does not fall under another booking type — coaching sessions, social events, special sessions, or similar. It is created either by the Other workbook or by staff on the grid (Book as Other); the label supplied in the workbook or typed by staff is what members see on the card. Staff booking or editing one on the grid may also tick it onto the club website's calendar (Section 11, The Club Calendar). |
| **Staff** | Any user with elevated booking system privileges — either a steward or admin. Used throughout this document where a permission or action applies equally to both roles. Where only admin may act, "admin" is used explicitly. |
| **Ladder** | A pool booking type for informal singles competition across multiple rinks. Staff upload a set of rinks for a session via CSV. Members join the event pool up to the total capacity across all allocated rinks; each member joins for themselves, choosing their own games. All members who have joined arrange games on arrival; rinks and pairings are allocated by the organiser at the time, not by the booking system. Additional rinks may be automatically allocated from free rinks if demand exceeds uploaded capacity, subject to a configurable minimum reserve of free rinks. Auto-allocated rinks are freed if the pool size drops back below the capacity of the remaining rinks because of members leaving. |
| **Pool booking** | A booking model where staff upload one or more rinks for an event and members join a shared participant pool rather than booking a specific rink. All rink cards for the event in that session show the same pool — member count, spaces remaining, and (when `pool_member_joining = true`) a participant list and join button. Rinks are allocated by the organiser on the day. See Section 10. |

---

## 4. Technical Approach

### Stack

- **Backend:** Python with Flask
- **Database:** SQLite — a single file, `db/rink.db`. A club of this size does not generate the write concurrency PostgreSQL exists to solve, and the one-file database is what keeps backup, restore and recovery simple
- **Database access:** Flask-SQLAlchemy, with Flask-Migrate (Alembic) for schema changes
- **Frontend:** HTML, CSS, Bootstrap (served from the app's own static files), vanilla JavaScript (no JS frameworks)
- **Authentication:** Flask-Login
- **PDF:** WeasyPrint, for the steward's daily sheet
- **Outside services:** Postmark for email, Backblaze B2 for off-site backups
- **Hosting:** PythonAnywhere
- **Web server:** Managed by PythonAnywhere

### Development Environment

- Linux command line
- Claude Code (CLI tool)
- Open source throughout

---

## 5. Club Configuration

### Configuration files

All club-specific settings are stored in `.toml` files — plain-text files with a simple `key = value` structure. TOML stands for Tom's Obvious, Minimal Language. The files can be read and edited with any text editor, or by asking Claude Code to make changes. No special software is required.

The main configuration files are:

| File | Purpose |
| ---- | ------- |
| `config/club_settings.toml` | Club-specific parameters — sessions, booking rules, colours, member sync |
| `config/system_settings.toml` | Technical parameters — timeouts, background task intervals, retention periods |
| `config/booking_types.toml` | Definitions and rules for all booking types |
| `config/secrets.toml` | Credentials — never committed to version control |

A fifth file, `config/dev.toml`, exists only on a development machine — see Section 14.

The application validates the configuration at startup and refuses to start, with a message naming the problem, if a setting it checks is missing, the wrong type, or outside its permitted range. Section 14 lists what is not checked.

**Values quoted in this document.** Where a setting is named with a value after it — `booking_cutoff_minutes` (60), for example — the value is Palmerston's at the time of writing, given to make the text concrete. It is not fixed in the code: unless the text says a value is fixed, it is a setting in one of the files above and another club may choose differently.

---

| Parameter             | Value                     | Notes                                                        |
| --------------------- | ------------------------- | ------------------------------------------------------------ |
| Number of rinks       | 8                         | Database-driven — adding or reducing rinks requires no code changes |
| Sessions per day      | Defined by session config | See session configuration below                              |

Note: The concept of a season is not relevant to the system itself. Fixture data is uploaded in batches covering whatever period is appropriate. Gaps such as Christmas or summer maintenance are handled by a map of the normal week that closes the period (see the closed-week map below); a closure of particular rinks or sessions can also be entered as Closed slots. Staff (admin and stewards) can book any future date; this is a rule in the code, not a setting. Members have a limited booking horizon, which is a setting.

Note: The 2D-scroll grid accommodates any number of rinks through natural scrolling on all device types. No layout changes or data model changes are required if rinks are added or removed — the number of rinks is entirely database-driven. The kiosk is the one exception on layout: its card and text sizes are set so that Palmerston's 8 rinks and 5 sessions fill the club's 1280×1024 screen with no scrolling. A club with more rinks or sessions, or a different screen, adjusts those sizes in the kiosk block of the grid template (`app/templates/main/grid.html`).

### Session Configuration

Sessions are identified by a numeric ID equal to their start time in 24 hour format — for example 1100 for 11am, 1815 for 6.15pm. No end time is stored. The display converts numeric IDs to human-readable format e.g. "6.15pm".

This approach means session timings can be changed in future without code changes, and the system naturally handles transitions between old and new session sets.

**Session config table**

Each record contains an effective-from date and the set of session start times applying from that date onwards. To find which sessions apply on any given date, the system looks up the most recent record with an effective date on or before that date.

Rules for managing this table:

- Records are added only. An existing record cannot be edited, and there is no way to delete one.
- New records must have an effective date later than both the most recent existing config record and the latest slot date in existence — the system enforces this.

**Example:**

| Effective from | Sessions                           |
| -------------- | ---------------------------------- |
| 2026-04-01     | 0930, 1130, 1400, 1600, 1815       |

**Managing session times**

Session times are defined in `config/club_settings.toml` under `[session_times] times = [...]` as a list of 24-hour integers. This is the only place session times are ever edited. The app validates this list at startup and refuses to start if it is missing, empty, contains out-of-range values, or is not in ascending order.

The running app reads session times from the database, not from the config file. The config file and CLI command are the management interface only.

- **Initial setup:** `setup_production.py` reads the times from config and seeds the first `session_config` DB row on first run. Its effective date is `effective_from` in `[session_times]` where that is set — `2026-01-01` at Palmerston, so that batches dated before the install day can be uploaded — and the day of the run where it is not. Idempotent — skips if any record already exists.
- **Changing session times:** edit `club_settings.toml`, then run `flask apply-session-times YYYY-MM-DD`. The command reads the new times from config and inserts a new row. It refuses with a clear message if the date is not after both the most recent config record and the latest slot date in the DB — and reports the earliest safe date when it rejects.

There is no staff panel UI for session times. Changes are an operational event requiring a config file edit and CLI command — not a routine admin action.


### Normally-Closed Sessions (Closed-Week Map)

The club is not open for every session of every day — Sunday afternoons and evenings, for example, are normally shut, and the summer and winter weeks differ. These normal closures are **derived from a dated map of the normal week**, not uploaded as closed slots, although additional specific closures can be created as slot bookings, uploaded as a batch upload or by editing on the grid.

**Why derived and not stored.** A session that is normally shut is occasionally used — a Friendly Match on a Sunday afternoon. If the closures existed as real slot records, arranging that match would mean editing the closed batch to remove the slots the match will occupy before it can be uploaded. Deriving them removes that step entirely: the match's slot is simply created, and a real slot always beats the map on the rink it occupies. Nothing has to be detected, cancelled or re-created, so batch upload needs no closed-slot conflict logic.

**The timeline.** A map is an effective-from date and a shape — the set of (weekday, session time) cells that are normally shut. It governs every date from its effective date until the day before the next map begins, or indefinitely if no map follows it. The latest map to have started wins; there are no end dates and no map types. Dates before the first map have no derived closures, which is the state the system starts in. A temporary shutdown period is therefore two maps: the shutdown shape, then the normal shape again afterwards. A map with no cells is valid and closes nothing.

Each map carries a short name — Standard Winter, Christmas shutdown — which is how admin tells one from another in the panel; it has no effect on behaviour.

Maps are dated because the grid renders weeks ahead.

**What may be changed.** A map whose effective date is still in the future may be edited or deleted. A map that has already started is immutable, as session config records are — the past must keep rendering as it actually was.

**The booking guard.** Any change to the timeline may open a session but may never close a booked one. Add, edit and delete are each rejected if a cell that the change would newly close holds a live member booking (roll-up, reserved, competition, or a member-joined pool event), and the clashing bookings are listed so admin can talk to those members first. Deleting a future map hands its period back to the map before it and moving an effective date shifts a boundary in both directions. Batch-uploaded slots are ignored by the guard.

**Opening a session for members.** A single dated session that the map would close can be opened for booking by an exception record (date and session time, whole session, all rinks). This is the mirror image of a one-off closure

It is done on the grid, not in the staff panel: staff tap any free rink in the session and choose "Open this session for booking", and tap a free rink in an opened session to choose "Return to normally closed". Both act on the whole session on that one date, whichever rink was tapped. This is staff-level, like blocking a rink. The staff panel lists the sessions opened from today on, read-only, so admin can see what is open without scrolling the grid.

**Derivation.** A cell is closed when the map in force on that date closes its (weekday, session time), no exception opens that date and session, and no live slot occupies the cell. Staff are exempt: staff may book into a normally-closed session, and doing so is what opens it. Pool auto-allocation may not start an event in a normally-closed session, but may take further rinks in one where the event already sits, and members may always join such an event.

A derived closure appears on the grid and the daily sheet exactly as a slot-backed closed card does, so the two are indistinguishable.

The first map is seeded from `config/club_settings.toml` at first run in the same way session times are. After that the database is authoritative. Unlike session times, maps are maintained by admin in the staff panel — a seasonal change is a routine club decision.


---

## 6. User Roles

### Admin

Admin has full control over the system. There is one admin account.

- Full control over all slots — can add, move, modify, or cancel any slot of any type including batch and league slots. The system does not block admin actions on any slot type since unforeseen circumstances must always be resolvable
- Cancelling a batch slot cancels it in the booking system but does not alter the batch record — a workbook downloaded after the cancellation no longer has the slot; a workbook downloaded before it, or a league CSV still holding the fixture, puts it back when uploaded (the workbook review lists such grid changes)
- Manages member accounts via CSV sync from membership database
- Can download and upload batch workbooks and league CSV files
- Can grant and revoke steward status and set steward PINs
- Can view all live slots and filter by date range, member, booking type, and status (all or provisional). Cancelled slots are found in the booking record, not here
- No forward booking limit
- Subject to the rink reallocation freeze in the same way as members
- Can reprint steward daily sheet at any time from the grid header on the office PC
- All admin actions on slots are logged and attributed to admin; notifications to affected members indicate the action was performed by staff

**The admin login:**

Admin is a separate login, not a member account. Its name, email address, password and PIN are held in `secrets.toml`, and it has no membership card. Signed in as admin, every staff action is available at once, with no PIN prompt and no grace period. The admin PIN has one use: unlocking the staff panel after it has been locked or has timed out (Section 9.7). Admin owns no bookings; a booking admin makes is a proxy booking for a named member, or a staff booking type. The kiosk has no admin sign-in.

**Moving a slot:**

Moving a slot works as a cut and paste to a free target slot on a different date, session, or rink. All linked data — named partners, opponents, batch_id, provisional group membership, slot status — carries across to the new position unchanged. If the target is occupied by a reallocation-allowed slot and a free rink exists in that session, the standard rink reallocation routine is invoked automatically in order to free up the slot required.

A double-session slot must be moved as a pair to two consecutive free sessions on the same rink. If this is not possible, staff should cancel the slot and create a new booking as appropriate. A booking of more than two sessions (an uploaded row) cannot be moved, as it cannot be swapped; its rink is changed in the batch workbook. Provisional slots can be moved without restriction. Rink reallocation may be necessary in either or both  sessions.

A pool slot that came from a batch upload (Ladder, Mixed Drive, Friendly Match) can be moved by hand only to a free rink in the same session, and both halves of a double must be free; reallocation is not invoked for it, and a move to another date or session is refused ("A Ladder rink can only be moved to a free rink in the same session."). The event is unchanged by the move: its participants stay on the anchor slot, which keeps its id. No email is sent, since the participants keep their date and session and are not placed on a rink. The batch workbook is downloaded from the grid, so it shows the rink at its new number. A pool slot created by hand moves like any other slot.

**Swapping two rinks:** staff may swap the rinks of two bookings in the same session, of any type except Closed. A swap exchanges either two single bookings, or a double and whatever is on the other rink in both its sessions: a double starting in the same session, or any mix of single bookings and free rinks. A single booking in the second session therefore moves across to the double's old rink, and a double can reach a rink whose second session holds a single, which a move cannot do. Starting from a double, a free rink may be tapped as the other side. A swap is refused if it involves any other double, a booking of more than two sessions, the second half of a double (a double is swapped from its first session), two halves of a double on different rinks, a Closed card, or two rinks of the same pool event. Nobody changes date or session, so no clash check applies; the booking types' reallocation flags and the reallocation freeze do not apply either, since a swap is a staff decision with both bookings in view and displaces nobody to an unchosen rink. The steward first sees a list of every booking that will move; the swap is made only if the grid is still as listed. Each booking moved gets a booking record entry ("Rink swap. Moved from …") and its booker, partners and opponents get the moved email, except on a pool rink, as for a move. Uploaded slots are marked as modified, and the workbook downloaded from the grid shows them at their new rinks.

Exception: a double-session slot moved to the last session of the day becomes a late finish (Section 9.4) — a single slot carrying the hourglass. Where `late_finish_allowed = false` the move is refused.

**Staff are not held by the booking cutoff on the day.** Staff may move, edit or cancel any of today's bookings — in the hour before its session, after play has started, or after it has been played — and may move one into any session today, including to another rink in the same session. A game moved on the day to a rink that has come free then holds that rink in both sessions of a double, so the second session is no longer shown free. Only an earlier day is shut: its bookings offer Move alone, so a game that could not go ahead is carried to today or a later date — the alternative being a cancellation and a fresh booking that loses the partners, the opponents and the group. The same applies to removing a participant from a pool event or roll-up, and to reinstating a cancelled booking from the booking record: it may return to any session today or later. Members keep the cutoff for their own bookings. Creating a booking and joining one stay behind the cutoff for everyone.

### Steward

A steward is a club member who has been granted steward status by admin. There can be multiple stewards.

A steward can:

- Add, move, modify, or cancel any slot of any type. The system does not block steward actions on any slot type since unforeseen circumstances must always be resolvable
- View all live slots and filter by date range, member, booking type, and status
- Make proxy bookings on behalf of members
- Reprint the steward daily sheet from the grid header on the office PC
- Book with no forward booking limit

A steward cannot:

- Download or upload batch workbooks, or upload league CSV files
- Manage member accounts
- Grant or revoke steward status or set steward PINs
- Access system configuration

All steward actions on slots are logged and attributed to the steward. Notifications to affected members indicate the action was performed by staff.

Steward status is granted by admin and recorded against the member's account. A steward PIN is set by admin at the time of granting — this is a short numeric PIN separate from the member's login password and separate from the kiosk PIN. A steward can change their own steward PIN from their account settings page, on entering the current one. A steward is not a second login: they sign in as the member they are, and the PIN is what elevates them.

**Steward privilege elevation:**

Stewards browse and use the system as a normal member. When they need to perform a privileged action — such as cancelling another member's slot — the system prompts for their steward PIN before allowing the action. On successful PIN entry an elevated mode is granted for a configurable grace period. Each subsequent privileged action resets the timer, so the grace period runs from the last action rather than from PIN entry. If no privileged action is taken within the grace period the elevation expires and the PIN must be re-entered. The grace period duration is defined by `staff_pin_grace_minutes` in system_settings.toml (5 minutes). Elevation also ends `staff_pin_max_elevation_minutes` (30) after PIN entry, however recently the steward acted. The countdown in the header shows the time left before whichever of the two limits comes first.

### Member

- Registered club member
- Can log in and manage their own slots
- Must be one of the players in any slot they make
- Cannot create a booking in another member's name (but may name partners and opponents, and may sign up other members and visitors when joining a roll-up; see Section 9.3)
- Cannot displace an existing slot
- Booking horizon limited to `default_booking_horizon_days` in club_settings.toml (42 days); the same horizon applies to joining a roll-up or pool event
- Cannot book any session within `booking_cutoff_minutes` of its start time (club_settings.toml, default: 60 minutes)

---

## 7. Responsive Design and Accessibility

### User Profile

The membership is predominantly retired. Many members will have less than perfect eyesight, reduced finger dexterity, or limited experience with touchscreen devices. Accessibility is a core design principle throughout, not an afterthought. The UI must be genuinely comfortable for the majority of actual users.

### Accessibility Requirements — All Screen Sizes

- Large text throughout — minimum font sizes to be generous, no small print
- High contrast between text and background — avoid subtle or low-contrast colour schemes
- Large tap and click targets — buttons, cards, and interactive elements sized for less steady fingers
- Clear text labels on all controls — do not rely on icons alone for functional controls. Standard header icons such as log-out are acceptable exceptions where the icon is universally recognised and its position is conventional.
- Simple uncluttered layout — every element on screen has a clear purpose
- Avoid requiring precise gestures — scrolling should be natural and forgiving; tap targets sized to prevent accidental activation

**Tooltips:** a button that shows only an icon should say what it does when the mouse rests on it (a tooltip), and should carry a hidden label for screen-reader software. Every such button has both: the menu, calendar, log-out and panel-width buttons, the date-strip arrows, the calendar's month arrows and close button, the panel close button, the cross that removes an opponent, and the delete key on the three number keypads. The note and late-finish badges have tooltips. The PROV and INC badges are text and need none. A tooltip shows with a mouse; a touch screen, the kiosk included, does not show one.

### Screen Layouts

A single device-agnostic layout is used on all screen sizes — phones, tablets, the club kiosk, and desktop PCs. There are no breakpoints or alternative layouts for different device types. Any device can reach any rink and session by scrolling.

#### Sticky Header

A two-row sticky bar occupies the top of the screen and remains visible at all times while the grid scrolls beneath it.

**Row 1 — site header:**

- **Left:** club name
- **Right, for a member:** their name, then Bookings (opens My Bookings; on the kiosk shown only when a member is identified), Account, Help, the calendar date picker icon, the Today button and the log-out icon. On a narrow screen — 480px and below for a member, 1199px and below for a steward — Bookings, Account and Help fold into a ☰ menu, which also holds FAQ
- **For a steward:** the Steward access chip, which asks for the PIN and, once elevated, shows the countdown; while elevated, Staff panel and Print sheet appear to its left (hidden on small or portrait screens — see Staff Panel Access below)
- **For admin:** ← Slots (back to slot management), Staff panel and Print sheet
- **On the kiosk:** Steward access, the inactivity countdown, Bookings and the identified member's name, the calendar icon and Today. No log-out, Account, Help or Print sheet

The header background colour is configurable per role, making it immediately obvious which role is active. Four colour parameters are defined in club_settings.toml: `colour_primary` (member header background, also used for navigation button fills and calendar highlights), `colour_accent` (active states and selected date — typically a darker shade of `colour_primary`), `colour_steward_header` (header background when a steward is logged in), and `colour_admin_header` (header background when admin is logged in). The example values use club blue for members, green for stewards, and muted pink for admin.

**Row 2 — date strip:**

A horizontally scrollable strip spanning approximately 30 days in the past through to as far ahead as needed. Date cells are fixed-width — the number of dates visible at once follows naturally from the screen width, with cells the same comfortable size on every device. The active (currently displayed) date cell is double-width and highlighted in blue; all other cells are standard width. Tapping any cell fetches that date's bookings in the background and redraws the grid, without reloading the whole page. The strip does not auto-scroll when a date is tapped — it stays in its current position.

The strip scrolls by touch on touchscreen devices. Mouse users have three equivalents: rolling the mouse wheel while hovering over the strip scrolls it horizontally, the strip can be dragged with the mouse (a drag does not register as a tap on the cell under the pointer), and ‹ › arrow buttons at each end of the strip scroll it by most of a screenful of dates per press.

When the active date cell has scrolled out of the visible strip area, the grid beneath dims and becomes non-interactive. The member must scroll the strip back to bring the active date into view or navigate to a new date.

#### Grid Area

The grid fills the remaining viewport height below the sticky header. It scrolls in both directions: horizontally to move between sessions, vertically to move between rinks. No browser scrollbars are shown — the grid pans naturally on touch and by mouse wheel or trackpad.

- The rink number column is frozen on the left edge — always visible regardless of horizontal scroll position
- The session header row is frozen at the top — always visible regardless of vertical scroll position
- Cards have a minimum width of 160px at 13px base font size — readable on all screen sizes
- Tapping any card opens the booking detail panel immediately; no hold time is required

#### Date Navigation

- **Date strip:** tap any visible date cell to show that date's grid
- **Today button:** switches to today if not already the active date; always scrolls the date strip so today is at the left edge
- **Calendar picker:** opens a full-month calendar overlay for arbitrary date selection; after selection the strip scrolls to bring the newly active date into view. The month and year heading is itself a control: tapping it replaces the days with the twelve months of that year, where the carets step a year at a time and tapping a month returns to the day view for it. A date several months out is therefore two taps and a choice rather than a run of caret clicks. The heading occupies a fixed width in both views, so the two carets hold their position as the month changes
- **Background polling:** a 30-second background poll fetches current slot data and silently re-renders the grid if anything has changed since the last render

#### Staff Panel Access

The staff panel needs a PC, or a tablet held in landscape. The Staff panel and Print sheet buttons in Row 1 are hidden on a screen narrower than 600px, on a landscape screen shorter than 500px, and on any portrait screen narrower than 1200px — so a phone in either orientation and a tablet in portrait do not show them. If a staff member reaches the staff panel URL on such a screen, a full-screen message says "This screen is too small or in portrait. Please use a PC, or a tablet held in landscape (turn it sideways)." The panel itself tests for landscape with a height of at least 500px, or a width of at least 1200px, and re-tests on rotation, so turning a tablet sideways clears the message.

#### Kiosk

The club kiosk uses the same universal grid layout as all other devices. The two-row sticky header, scrollable date strip, and 2D-scroll grid behave identically on the kiosk's touchscreen.

The kiosk is served from a dedicated URL path — `<booking_url>/kiosk` — which the application uses to identify kiosk requests and serve the appropriate variant of the UI. The Chromium browser on the Raspberry Pi is configured to launch this URL in kiosk mode on boot. No detection logic is required — the URL itself is the declaration. The kiosk variant suppresses the log-out button and the print function, shows the My Bookings button only when a member is identified, and enables the anonymous browse mode and card-number identification flow described in Section 9.1. See Section 8 for hardware details.

Access to the `/kiosk` URL is restricted by IP address. The default, `kiosk_allowed_ip` in system_settings.toml, is `0.0.0.0/0` (any IP) and suits development; that file is published with the code on GitHub. The real club address is set as `KIOSK_ALLOWED_IP` in `secrets.toml`, which exists only on the server and is never published, and which takes precedence — so the club's IP address does not appear in the published code. In service the value is the club's broadband public IP address. Because the app is hosted externally on PythonAnywhere, all traffic from the club network — including the kiosk — arrives with the club's public IP (the kiosk's LAN address is invisible after NAT). The restriction therefore blocks all access from outside the club premises, and admits any device on the club network, members on the club wi-fi included; it is the most specific restriction achievable with external hosting. See Section 8.

### Rink Cards

Each rink is represented by a card in the session view. Cards are the primary interactive element — tapping a card opens the booking detail panel.

#### Design Principle

The primary purpose of the card display is to show at a glance which rinks are free and which are taken. A member scanning for a free rink needs to see this immediately. Detail about what is on a taken rink is secondary and is available instantly on tap, since the full day's data is already loaded in memory.

Cards display up to three lines of text on all screen sizes. Card text is a fixed size — line 1 at 13px, lines 2 and 3 at 12px — on every personal device. The kiosk page carries its own larger sizes (19px and 18px), chosen so that all 8 rinks and 5 sessions fit its screen without scrolling.

#### Card Text

Cards display up to three lines of text. Line 1 is bold or larger than lines 2 and 3. Booking types that use fewer than three lines leave the remaining lines blank — card height is consistent regardless of type. All three lines are subject to truncation if content is longer than the available card width.

For pool booking types with `pool_member_joining = true`, all rink cards in the same pool (same session, same batch, same booking type) show identical text and a shared participant count rather than rink-specific content. The rink number label is still shown in the left column as normal.

| Booking type | Line 1 | Line 2 | Line 3 |
| ------------ | ------ | ------ | ------ |
| Free | "Free" in grey italics — or "Booking opens 14 Oct" on a date beyond every member horizon | — | — |
| Rollup | Roll-up | Booker name | — |
| Reserved | Reserved | Booker name | — |
| Competition | Category e.g. "Mens National" | Format e.g. "Triples" | Booker name |
| Match | text1 e.g. "Mens County" | text2 e.g. "Mason Trophy" | text3 e.g. "Banister Park" |
| League | text1 e.g. "Mens Triples" | text2 e.g. "Jackmen" | text3 e.g. "Down Line" |
| Mixed Drive (`pool_member_joining = false`) | text1 e.g. "Club Night" | — | — |
| Mixed Drive (`pool_member_joining = true`) | text1 e.g. "Club Night" | Members joined / capacity | — |
| Friendly Match (`pool_member_joining = false`) | text1 e.g. "Friendly" | text2 (optional) | — |
| Friendly Match (`pool_member_joining = true`) | text1 e.g. "Friendly" | Members joined / capacity | — |
| Ladder | Ladder | Members joined / capacity | Places taken in each hour, e.g. "Hour 1: 5/8 · Hour 2: 3/8" |
| Other | text1 e.g. "Coaching Session" | text2 (optional) | text3 (optional) |
| Closed | Closed | — | — |

For match, other, league, friendly match and mixed drive slots, card text is populated directly from the workbook's text columns, or the league CSV, at upload time — see Section 11. Which lines come from the upload is set per type by `line1_source`, `line2_source` and `line3_source` in booking_types.toml.

A card may also carry badges in its corner: **PROV** (provisional), **INC** (an incomplete competition team), **MARKER?** (a confirmed singles competition game with no marker named yet), an hourglass (late finish) and 📝 (a booking note on a roll-up or reserved card).

Roll-up and Reserved cards additionally show a **player-count row** in place of a third text line: a row of player icons with the current count (and, for roll-up, the maximum, as *count/maximum*). When the booker has entered a **booking note**, a small **note badge** (📝) is shown in the card corner instead of the note text — there is not room to show the note alongside the player count and up to `rink_capacity` names, so the full text is read by tapping the card to open the booking panel. On the steward daily sheet the same note is shown as a **"See note"** flag (see the steward daily print in Section 9.7 and its known limitation).

#### Card Colour Coding

Colour coding supplements text — it does not replace it. The system is fully usable regardless of ability to distinguish colours. Colour blindness affects a significant minority of users — text labels are essential not optional. Each type's background, border and text colour is set in booking_types.toml and copied onto the slot when it is created, so a change of colour is not automatically propagated to existing bookings.

A free card is white with a subtle border and the word "Free". The booking types fall into five colour families, so that a member reads the family before the type:

- **League** — League, cyan (`#66ffff`). Black text.
- **Competitions** — Competition, blue (`#2a63b8`). White text.
- **Club organised** — red through rose: Match red (`#bf1616`, white text), Mixed Drive salmon (`#f0968a`, black text), Friendly Match pink (`#f5b8cd`, black text).
- **Member, non-competition** — amber through yellow: Ladder amber (`#f0b45c`), Reserved (`#f2d873`) and Roll-up (`#f5e6a0`) two close yellows. Black text on all three.
- **Other** — Other green (`#178050`, white text), and Closed a neutral grey (`#9c9c9c`, black text).

Card colours are strong ones. A light colour is used only where it is vivid; a pale, washed-out colour is avoided because such a card is hard to tell apart from a free rink, which is white.

#### Muted Cards — Read Only

Cards are muted once their session is closed to booking — from `booking_cutoff_minutes` (60) before the session starts, and permanently from then on. The muting desaturates the booking type's own colour rather than replacing it with a grey wash, so the card stays recognisable as its type and the text label remains visible. A free card is not muted — it keeps its white look and simply stops opening a booking form.

There are two levels. A session partly or completely in the past is desaturated and faded. A session in the near future within the cutoff, is faded only and keeps its full colour.

A muted card opens for information only. Tapping one shows the booking exactly as an unmuted card does but with no action buttons. There is a closing line saying either that the session has passed or that bookings for it closed `booking_cutoff_minutes` before the start. No change can be made to a muted card. The continuation half of a double session does not open, as its content belongs to the primary card in the previous session.

#### Provisional Competitions

Provisional competition slots display a PROV badge in amber in the top-right corner of the card, consistent with the badge used for all provisional slots. The badge is amber (#ffc107 with black text) to signal a pending state clearly. This is unambiguous and accessible.

#### Multi-Session Slots

Whether a member may book a double session is controlled by the `double_session_allowed` field in `booking_types.toml`. Currently only competition has this set to true — all other member-created booking types are single-session only. When `double_session_allowed` is true for the selected booking type, the booking form presents a double-session option. Bookings spanning three or more sessions are not available to members regardless of booking type — staff can create multi-session slots of any length via batch upload.

The N linked cards occupy the same rink row in adjacent session columns. The primary card has a subtle right-edge colour bar. Each continuation card shows the same text and colour as the primary but at reduced opacity, with a matching left-edge bar. The paired bars across adjacent session columns provide a visual link. No text label distinguishes a continuation card — members recognise the repeated muted card as a continuation of the booking in the previous column. Closed is the exception and carries none of this styling: a multi-session closure renders identically in every session it covers, with no bars and no reduction in opacity, because the sessions are not one event running on — the club is simply shut for each of them. The steward's daily sheet follows the same rule and prints CLOSED alone in every session of a closed run.

All N session columns are always visible in the grid — continuation cards appear in adjacent session columns to the right of the primary. Batch uploads are validated to ensure the requested number of sessions does not overflow the sessions available on that date, except that a row running exactly one session past the end of the day is accepted as a late finish (§9.4).

#### Booking Detail Panel

Tapping a rink card opens the booking detail panel. Since the full day's data is loaded in memory, this is instant with no server round-trip. The panel slides up from the bottom of the screen as a rounded card, inset slightly from the viewport edges so its full outline is visible — making clear that the whole panel is on screen with nothing cut off below.

**Free card:**

The panel opens ready for a new booking to be entered. Member selects booking type and completes the relevant fields for that type (see Section 9.3).

**Pool card (`pool_member_joining = false`):**

The panel shows the card text (line1/line2/line3 from the CSV) and no further detail. No participant list, no join button. Behaviour is identical to a match or other slot from the member's perspective.

**Pool card (`pool_member_joining = true`):**

The panel shows the event name, the participant count against the capacity of the rinks currently allocated (marked *full* when they are equal), the participant list, and a Join button. The button is offered even when the count shows full, because a join may bring another rink into the event by auto-allocation; the server decides, and answers "Sorry, this event is full" where no rink can be added (Section 9.3).

**Booked card (non-pool):**

The panel shows the same information to all users. Available actions vary by role and relationship to the slot.

Panel content:

- Rink number and session time, as the panel's title. The date is not repeated — it is the date on the grid
- Booking type, as the heading (for a competition, its category and format)
- Booker name (where applicable)
- Players (all people in the slot regardless of how they were added)
- Where two members named in the same slot or pool event share a name, each is shown with their membership card number after it — "John Smith (1010)" — so they do not read as one person entered twice. A name that is alone in its list is shown without a number. This is the one place a member sees another member's card number (compare Section 9.3, where search is by name only)
- Current player count and maximum (for rollup and ladder)
- Card text lines 2 and 3 (for match, league and other batch slots)
- Opponents (for competition slots, if any have been named)
- Booking note, if one was entered
- Banners: provisional, incomplete team, late finish. A confirmed slot shows no status line
- For staff: the internal booking type key, the batch identifier for a batch slot, and a "Modified since upload" flag

There is no double-session indicator in the panel: the paired bars on the grid cards are the cue, and My Bookings marks the entry "double session".

Available actions:

- **Own confirmed slot:** Edit, Cancel
- **Own provisional slot:** Confirm, Edit, Cancel
- **Rollup booked by another member (open and not full, within horizon):** Join — optionally bringing other members and/or visitors, up to the maximum player count
- **Rollup booked by another member (closed, full, or beyond horizon):** view only; beyond the horizon the panel says "This roll-up opens for joining on" and the date
- **Rollup booked by another member, viewer has joined:** Withdraw from this booking
- **Rollup — own slot:** toggle open/closed (only when `rollup_close_allowed = true`, or when slot is already closed); adjust maximum players; add members; remove members (with reason); **leave and hand over** the roll-up to a member who has joined (or cancel it)
- **Pool slot (pool_member_joining = true, within horizon):** Join — for a pool with `pool_member_guests = true` (none at present), optionally signing up other members at the same time
- **Pool slot (pool_member_joining = true, member already joined):** Leave
- **Pool slot (pool_member_joining = true, beyond horizon):** view only, with the note "This event opens for joining on" and the first day on which the event's date comes inside the horizon. Horizons count open days, so that day is found by walking back from the event over open days
- **Pool slot (pool_member_joining = false):** view only
- **Any slot whose type has `reallocation_allowed = true` (League, Mixed Drive, Ladder):** Book this rink — starts a competition booking that moves the occupying slot to a free rink (Section 9.6). Offered to members, alongside whatever else the panel offers. Staff book it for a member: the panel has its own member search ("Book this rink for a member"), since the member chosen on an earlier panel is cleared when that panel closes, and choosing a member opens the booking form for them; "Change member" returns to the rink's panel. A steward signed in as themselves is offered both. Not available for booking roll-ups.
- **Reserved slot booked by another member, viewer is a named partner:** Withdraw from this booking (Note: Reserved slot type has been withdrawn)
- **Competition slot booked by another member, viewer is a named partner:** Withdraw from this booking. The team then renders as incomplete — the INC badge on the card and the banner in the panel — until the booker names a replacement. Not offered on the second card of a double session: the partner records belong to the first slot, which that card only displays
- **Staff — any slot:** Move, Swap rink (not on a Closed slot, nor on an earlier day) and Cancel (labelled Unblock on a Closed slot). Edit is offered on roll-up, reserved and competition slots, and Edit text on an Other slot, which also holds its club calendar tick and start time; match, league, mixed drive, friendly match, ladder and closed slots have no edit from the grid and are changed by re-uploading their batch. On a slot from an earlier day, Move alone is offered; on today's slots all of them stay offered after the cutoff — see Section 6, Moving a slot
- **Staff — pool event or roll-up:** remove an individual participant (with the participant notified)
- **Staff — pool event (`pool_member_joining = true`):** add a member to the event on their behalf (with the member notified) — see _Staff proxy joining_
- **Staff — free card:** Book on behalf of member
- **Any other booked slot:** view only

**Confirmation dialogs:**

All irreversible actions require a confirmation step before proceeding. The confirmation dialog states the specific consequence of the action, not just a generic "are you sure" prompt. Examples:

- Cancel: "This will cancel your booking for 2:00pm on Friday 2 Oct, Rink 4. Continue?" — "roll-up" or "double-session booking" in place of "booking" where it applies
- Confirm provisional: "Confirming this slot will cancel 2 other provisional slots in this group. Continue?"
- Withdraw from a rollup, a reserved rink or a competition team: "This will remove you from the booking. Continue?"
- Leave pool event: "This will remove you from [event name]. Continue?"
- Remove member: the booker enters a reason first, then a confirmation states the consequence and displays the reason they have entered: "This will remove [name] from your roll-up and send them the reason you have given: "[reason]". Continue?" With no reason entered, the booker is asked whether to add a reason or remove anyway
- Staff cancel: "This will cancel [member name]'s booking for [session] on [date], Rink [n]. Continue?", with an optional reason that is included in the email to the member. Removing a Closed slot asks only "Unblock this rink?"
- Organiser handing over a roll-up: "Hand over and leave this roll-up?"
- Staff removing a pool participant: "Remove [name] from this event?"
- Staff move: "Move booking?" with "[member name]'s booking will move to [date], [session], Rink [n]."
- Staff swap: "Swap rinks?" with one line per booking that will move: "[type] ([member name]), [session(s)]: Rink [n] to Rink [m]."

Actions that are easily reversed — such as toggling a rollup open or closed (when `rollup_close_allowed = true`), or adjusting max players — do not require a confirmation step. Neither does shortening a double session: it is made in the edit form and takes effect when the member saves the edit.

### Kiosk

The booking kiosk uses the same universal grid layout as all other devices — see Screen Layouts above. The kiosk is member-facing by default — there is no log-out button and no print function. The My Bookings button is shown when a member is identified and hidden in anonymous browse mode. A "Steward access" button in the header allows a steward to elevate via their PIN and access staff actions without logging in. See Section 8 for hardware details and the steward kiosk access flow.

---

## 8. Club Hardware

### Member Booking Kiosk

A touchscreen kiosk on the steward's desk for use by members who do not have a smartphone or prefer not to use one. Without this the steward would be required to make bookings on behalf of members which is not practical.

**Hardware:**

- Raspberry Pi 5 running Raspberry Pi OS (Debian-based Linux), in the shelf unit under the desk
- An iiyama ProLite T1732MSC-B1SAG touchscreen: 17 inch, 1280 × 1024, anti-glare, run in landscape with nothing rotated. The kiosk page fits all 8 rinks and 5 sessions on it with no scrolling. The monitor has its own mains supply
- Wired to the club network, with the club wi-fi stored on the card as a second route
- Reached on the club network by name, `kiosk.local`; its address is a lease from the router

**Mounting:**

The screen stands on a bolt-down SpacePole near the left end of the steward's desk, facing the members. Two pins through the head limit it to turning about 20 degrees, so a steward using it walks round to the members' side. The desk is too high for a seated member to see the screen; a member in a wheelchair books through the steward. `docs/kiosk-mounting-spec.txt` is the specification it was fitted to.

**Software:**

- Chromium browser in kiosk mode — launches fullscreen on boot pointing at the dedicated kiosk URL (`/kiosk` path). This URL tells the application it is serving the kiosk and triggers the appropriate UI variant — no staff panel button, no print function, anonymous browse mode enabled.
- No browser navigation visible — members cannot navigate away from the booking system
- Auto-starts on boot with no manual intervention required
- Restarts itself at 04:00 every day. The kiosk keeps the page it loaded when it started, so the restart is what brings a change to the booking system to the kiosk
- Managed remotely via SSH from a computer on the club network — browser can be restarted, Pi rebooted, and configuration changed without physical access to the device
- An on-screen keyboard for the text fields of the booking form (names, notes), opening on the ABC layout with a QWERTY toggle, and returning to ABC when the member's session ends

`docs/kiosk-pi-build.txt` builds the card and `docs/kiosk-resilience.txt` keeps the kiosk running.

**When the booking server cannot be reached:**

There is no local fallback page on the Pi. The kiosk shows what Chromium shows. The steward works from the printed daily sheet, and from the copy the office PC downloads each morning (Section 15.2). If a server is undergoing maintenance the kiosk shows the system's own maintenance message and clears it by itself when the window closes.

**Member identification on the kiosk** is described in Section 9.1, _On the club kiosk_.

**Kiosk URL restriction:**

The `/kiosk` URL (and its supporting endpoints `/kiosk/identify`, `/kiosk/grid-data` and `/kiosk/abandon`) is restricted by IP address — `kiosk_allowed_ip` in system_settings.toml, overridden by `KIOSK_ALLOWED_IP` in secrets.toml where one is set. Requests from outside the allowed address or range receive a 404.

| Setting | Where |
| ------- | ----- |
| `"0.0.0.0/0"` | The published default — local development, any IP allowed |
| Club's broadband public IP | The live server, as `KIOSK_ALLOWED_IP` in secrets.toml — restricts access to club premises (see note in Section 7) |

A daily check emails the alert address when the live allow-list is wider than one address, and when `/kiosk` has been reached from outside the club.

**Steward access on the kiosk:**

A "Steward access" button is displayed in the kiosk header (when at least one active steward is configured). Tapping it presents a list of steward names; selecting a name prompts for that steward's PIN. On successful PIN entry the steward gains elevated privileges for the **in-grid steward actions** — move a slot, swap the rinks of two bookings, book on behalf of another member or of visitors, add a member to or remove one from a pool event, edit "Other" card text, cancel a booking, close a rink, and reinstate a cancelled slot — with the grace period countdown shown. The **staff panel itself is not available at the kiosk**: the kiosk is member-facing only (see §9.7), so a steward needing the panel (batch uploads, member sync, booking record, etc.) uses a personal device or the office PC. Elevation ends when the grace period expires, on a hard maximum from PIN entry regardless of activity, or when the steward drops elevation, and identity then returns to anonymous browse mode.

### Steward Tablet

Not provided at launch. The steward uses the printed daily sheet to manage sessions and collect fees, and can use the member booking kiosk if they need to check for changes during a session.

If it is later decided to provide the steward with a dedicated screen, the setup will be the same type of hardware as the member booking kiosk — same kiosk mode software, same SSH management approach. The steward would log in with their staff credentials.

### Office PC

The club office PC (Windows 11, networked) is used by stewards and admin to access the booking system via a standard browser. The office PC has access to the club network printer. 

The office PC downloads the steward sheets from Backblaze each morning, so that today's sheet prints from a desktop shortcut with no login and no booking system (Section 15.2). `docs/office-pc-steward-sheets-setup.txt` sets that up. The steward daily print can also be triggered from the Print sheet button in the grid header — the browser print dialog routes to the network printer in the normal way.

### General Note

All devices access the booking system via a browser — no software installation required beyond the browser. The booking system UI must work well on touchscreen devices of varying sizes since the club kiosk is as important as personal smartphones and laptops.

---

## 9. Core Features

### 9.1 Member Authentication

**On personal devices (phone, tablet, laptop):**

Members log in with their email address and password. Because some members share an email address — typically a couple using a single household email — the login form handles disambiguation automatically:

- The login form always shows email address and password fields
- When the member tabs out of the email field, the system silently checks in the background whether that email address is registered to more than one account
- If it is, a membership number field is revealed and must be completed before proceeding
- If the email address is unique, no membership number field is shown
- Members with no email address have no online login and can only use the club kiosk

**Password set and reset:**

The membership number is always required when setting or resetting a password, regardless of whether the email address is currently unique. This ensures that if a duplicate email situation arises later, each account already has its password correctly associated with the right membership number.

**Card number change:**

When a member is issued a replacement card with a new number, the membership sync updates the card number on their account. The password is not affected: the member logs in with the same email address and password as before. A kiosk PIN is kept too, with one exception — a PIN may not be the same as the card number, so a PIN that equals the new number is removed at the sync, and the confirm screen names the member so they can be told to set a new one from Account. At the kiosk, the old card number goes on working until the sync that carries the new one is applied.

**Session persistence:**

Members remain logged in until they log out or their session expires after a period of inactivity (`member_session_timeout_minutes` in system_settings.toml, 20). Before that, after `member_inactivity_minutes` (17) without interaction, the page asks whether the member is still there; answering keeps the session alive.

The login form has a "Keep me logged in" box. It has no effect for the admin login, which is never remembered: the admin is answered only in a session that a password login started, so the lock and the inactivity timeout always apply. A member who ticks it is signed back in from a remember-me cookie when the session has expired, so on that device the inactivity expiry does not ask for the password again. A login, and its remember-me cookie, name the member by their person_id from the membership database, never by the row number in the members table, which a restore from backup can hand to someone else. Deactivating a member ends any login they hold. Passwords are at least 8 characters. Wrong passwords are counted in login_attempt, per email typed and source IP together, and per source IP: after `login_max_failures` (5) for one email from one address, or `login_max_failures_per_ip` (200) from one address across all emails, within `login_cooldown_minutes` (15), the form answers "Too many incorrect attempts. Please wait 15 minutes and try again." — checked before the password, so a correct password from that address is refused too until the window passes. Wrong guesses from one address never hold the owner out from another, and an email that is no member's cools down the same way, so the answer does not reveal who is a member. The account page's current-password check counts on the same limit, per member and address. A login that names no member, or a member with no password, takes as long to answer as a real password check. A cooldown, never a lockout; a correct password clears the failures that named that account, as does a new password set by code or on the account page.

**New member first login:**

Account exists in the system before the member first accesses it — created via membership database sync, with no password set. The member activates it themselves from the login page; the system never emails them unprompted.

**First login flow:**

1. Member chooses "First time? Activate your account" and enters their email address and membership number. Either request form will do: the two links on the login page sit one above the other, and a member who has never had a password reads "Forgotten your password?" as their door just as readily. Whichever form is used, the account's own state decides which email is sent — an activation code to a member who has not set a password, a reset code to one who has. After the request, the page says the same thing whatever happened — that a code has been sent if the details were recognised — and never says whether the email address and membership number matched an account. That is deliberate: the form cannot be used to find out who is a member
2. The system emails a 6-digit code, valid for one hour. Requesting another code invalidates the previous one. Repeat requests made within `auth_code_resend_cooldown_minutes` of a code being sent do not send a second email: the code already in the member's inbox is still valid, and without this anyone holding a member's email address and membership number could use the request form to bomb that inbox. The page responds identically either way, so the suppression is invisible and reveals nothing about whether an account exists
3. Member enters the code. Normally the page asks for nothing but the code, because the request it belongs to is remembered in the session. If the code is entered in a browser that did not request it — a different device, or a mail app's in-app browser with its own cookies — the page asks for the email address and membership number as well, and identifies the member from those. The login page carries a third link, "Have a code? Enter it here", which opens this page directly: a member who left it to fetch the email has a way back without requesting another code. Entry is throttled per member and per source IP either way (cooldown, not lockout — see Section 14.3)
4. Member sets their password. The page stays usable for as long as the code itself is valid — one hour from the moment it was emailed, which is the hour the email promises. This is independent of the login session and its inactivity timeout. One limit applies: if someone else starts a code request in the same browser, the page stops working and says so. A member who abandons the page on a shared browser — the club kiosk, the office PC, a tablet at home — must not leave a live form behind that the next person to sit down can submit, and the pages of this flow are sent with caching switched off so that the Back button cannot resurrect one either
5. System immediately presents the option to set a kiosk PIN: "Would you also like to set a PIN for use at the club kiosk? This prevents anyone else making bookings in your name at the club screen. You can set or change this at any time in your account settings."
6. Member taps Yes — enters and confirms a 6-digit numeric PIN
7. Member taps No or Skip — kiosk access remains card-number only

PIN management (set, change, or remove) is available at any time from the member's account settings page.

**On the club kiosk:**

The kiosk operates in anonymous browse mode by default. Any visitor can swipe through dates and sessions to view availability without identifying themselves. Member identification is only required when initiating a booking action.

- Kiosk displays the booking screen in anonymous browse mode on startup and whenever no member is identified
- When a member taps a rink card, the system prompts for their membership card number on an on-screen numeric keypad
- On successful card lookup the system displays a confirmation step: "Is this you? [Member name]" with Yes and Not me buttons. This prevents mis-bookings from an incorrectly entered card number.
- If Yes and a PIN has been set, a 6-digit PIN prompt follows
- The member's name then appears in the header and the booking panel opens
- If Not me, the card entry screen is shown again with a prompt to re-enter the number
- If the card number is not found, system displays "Member not found with that number — please check and try again"
- After a booking is made, identity is cleared immediately when the panel closes. The kiosk returns to anonymous browse mode. The next booking requires a fresh card number entry.
- The member's name in the header is a button that ends the session at once. Walking away after a booking leaves the kiosk in anonymous browse mode without it
- From the moment of identification, an inactivity countdown runs and is shown in the header. Any interaction — touch, tap, swipe, keypress, or typing — resets it. After a configurable timeout (`kiosk_inactivity_seconds` in system_settings.toml, 120 seconds) without interaction, whether mid-booking or browsing, any open booking panel is closed, identity is discarded, and the kiosk returns to anonymous browse mode
- If the member closes the booking panel without completing a booking, the countdown continues. If the member taps another rink card within the timeout window they are already identified and do not need to re-enter their card number
- With no member identified, a kiosk left showing a date other than today returns to today after `kiosk_browse_reset_seconds` (120) without a touch, behind a 10-second touch-to-stay banner naming the date it is leaving. The same timer sets the screen to the new day after midnight

**Kiosk PIN:**

Any member may optionally set a 6-digit PIN for kiosk use. This protects against another person making bookings using their card number. The PIN is separate from their login password — short and numeric, suited to touchscreen entry.

- Setting or changing a PIN requires being logged in on a personal device
- PIN is opt-in — members who do not set one are unaffected
- The option to set a PIN is offered during the first login flow and is available at any time in account settings. It can also be removed in account settings.
- PIN must not be the same as the member's membership card number — the system enforces this at the point of setting

### 9.2 Availability View

- Date navigation using the scrollable date strip, calendar picker, and Today button as described in Section 7; grid scrolls horizontally through sessions and vertically through rinks
- Full calendar visible to members beyond their booking horizon — all slots visible but not bookable. The booking horizon is a configurable parameter (`default_booking_horizon_days` in club_settings.toml, 42 days). Individual booking types may set a shorter horizon via `booking_horizon_days` in booking_types.toml (e.g. roll-ups and reserved slots: 7 days) — see Section 9.3 for how the booking form presents this
- **A horizon counts only days the club is open.** A day on which every session is closed — by the closed-week map, or by closed slots covering every rink of every session — does not consume a day of any horizon, so the window steps over it. This reproduces the club's practice under the paper system: in the week before a maintenance shutdown the sheets put on the wall were those for the week after it, not sheets for days nobody could book. A day that is only partly closed (a winter Saturday shut from 4pm) is an ordinary day and counts. The rule applies to every booking type's horizon and to joining as well as creating; staff remain exempt from horizons altogether. Because closures can only add days, the window never shrinks below the plain calendar count, and an existing booking is never affected — the horizon is tested when a booking is made or joined, not afterwards
- Sessions within `booking_cutoff_minutes` of start time are closed to booking: their cards are muted on the grid and open read-only when tapped (Section 7, Muted Cards — Read Only). The check is made again when a booking is submitted: a form opened before the cutoff and submitted after it is refused
- Sessions the club is not normally open for are shown as Closed on every rink that holds no booking, derived from the closed-week map (see Section 5, Normally-Closed Sessions), unless a dated exception has opened that one session, in which case its free rinks show as free and members may book them. Tapping such a cell tells the member the club is not normally open for that session and offers no booking form. Members cannot create a booking in a normally closed slot, and cannot extend a double-session booking into one; the request is refused server-side as well, because the reallocation route arrives by the same path. Staff are exempt. Joining is unaffected: a member may always join a roll-up or a pool event that already sits in such a session

### 9.3 Member Booking

#### Slot status

All slots have one of the following statuses:

- **Confirmed** — standard slot, rink reserved
- **Provisional** — slot pending confirmation, see provisional groups below
- **Cancelled** — slot cancelled, rink freed

#### Standard booking flow

1. Member navigates to the desired date using the date strip or calendar picker, and scrolls the grid to the desired session
2. Member taps a free rink card
3. Member enters details, selects booking type, and completes fields according to booking type rules (see Section 10)
4. Member confirms
5. System checks at the moment of confirm that the slot is still free — no lock is held while the member fills in the form (optimistic concurrency). If the slot has been taken by another member in the meantime, the booking is rejected, a clear message is shown ("Sorry, that rink has just been booked by someone else"), and the member is returned to the availability view showing current data
6. Confirmation shown on screen immediately
7. Confirmation sent by email where applicable
8. Named playing partners, and named opponents on a competition booking, notified by email where they have an email address

#### Booking type selection and horizons

The booking form presents a selector of the booking types members may create. Each type is evaluated against its booking horizon for the date being viewed: a type whose horizon falls short of that date is shown greyed out and disabled, with a short explanation beneath the selector (e.g. "Roll-up bookings can be made up to Tue 15 Sep"). The member learns the rule at the point they encounter it rather than after filling in the form. If no member booking type is bookable that far ahead, the booking form is replaced by a message giving the same date. The same gating applies when copying an existing booking to a date beyond the copied type's horizon, and to the Join button on a roll-up or pool event.

Horizons are stated to members as **the last bookable date**, not as a number of days, because the two differ whenever a closed day falls in between (see Section 9.2). The server resolves each horizon to that date and sends it to the grid with every refresh, so the date the member is shown, the date the grid gates on and the date the server enforces are one value. A free cell lying beyond every member horizon says when booking for it opens, which is likewise a date the server derives by walking back over the closures.

Staff are exempt from booking horizons, including when making a proxy booking, and always see the full selector. Greying out is a UI convenience only — the server independently enforces the horizon when the booking is submitted.

The horizon applies equally to **joining** an existing booking: a member may only join a roll-up or pool event whose date is within the type's horizon. Beyond the horizon the Join button is replaced with a note stating how far ahead it can be joined, and the server enforces the same limit (staff exempt).

#### Staff proxy booking

Staff (steward or admin) may make a booking on behalf of a named member — for example when a member phones the club and cannot access the system themselves. The booking form runs exactly as it would for the member: the staff member selects the member on whose behalf they are booking, and all fields and validation apply as if that member were making the booking. The slot owner is the member, not the staff member. The slot record notes which staff member created it. The standard confirmation email is sent to the member. All normal rules apply including session clash checks and partner validation. The booking horizon is the exception: staff are exempt, so a proxy booking may be placed further ahead than the member could book themselves. The member chosen applies to one booking: it is cleared when the booking is made and whenever the panel closes, so each proxy booking starts by choosing the member. A proxy booking sent after the staff member's steward elevation has lapsed is refused and the PIN is asked for, never made in the steward's own name.

Proxy booking is available to stewards and admin. It is not available to ordinary members — a member cannot book on behalf of another member.

#### Staff proxy joining

Staff (steward or admin) may also sign a member into a pool event that members can join — in practice the singles ladder — from the event's detail panel: they search for the member by name and the member is added as an ordinary participant, able to leave on their own afterwards. This is the counterpart of the Remove button beside each name, and is what a steward at the kiosk needs, since no member is identified at the kiosk while the steward is elevated, and a steward joining from their own device would otherwise have to enter the ladder alongside the member. All the joining rules apply unchanged — session clash, capacity, the spare rink reserve and auto-allocation — except the booking horizon, from which staff are exempt as they are for a proxy booking. The member is emailed a confirmation naming the staff member who added them.

Proxy joining is available to stewards and admin. It is not available to ordinary members, who may only sign up other members alongside themselves as part of their own join.

#### Edit booking flow

The booker taps Edit on their own slot. The original booking form is re-presented pre-populated with all current values. All fields are editable. On confirm, all normal validation runs including the session clash check. Partner changes trigger email notifications: newly added named partners receive the standard partner-added notification; named partners who are removed receive a partner-removed notification informing them they are no longer listed on the booking.

Partner entry behaviour is determined by the `partner_entry` field in the booking type rules table (see Section 10):

- **none** — no partner entry presented (match, ladder)
- **optional** — partner entry presented, naming not enforced (rollup, reserved)
- **required** — partner entry presented, and anyone named is validated as a member in a can-book membership category (competition). This governs validation, not completeness: a booking with fewer partners than the format's team size is accepted

**Match slots:** no partner entry — team selection is managed outside the system by the team captain.

**Competition slots:** the member may name their playing partners, and anyone they name must be a club member; the system does not require the team to be complete. Entering as "J Smith + ANO", with the partner still to be decided, is normal club practice, and the game card — not the booking system — is the record of who actually played. An incomplete team is marked rather than prevented: the slot carries an **INC** badge on the grid card, in the mobile card, in the booking panel and in staff slot management, and the booking confirmation email adds a line saying how many partners are still to be named and that the booker can add them by editing the booking. Nothing further acts on it — no booking is blocked, chased or cancelled for being incomplete. The partner search presents only members in a can-book membership category; the system validates all selected partners against this same list. The booking appears in the My Bookings list for all named partners. Member also selects:

- **Competition type** — selected as two fields: category and format. Both come from the `competition_types` table in the database. Admin adds, edits, deactivates and reactivates competition types in the staff panel (Section 9.7), and a change takes effect at once; members may not add new values. `config/competition_types.csv` only seeds the table on first run and is not read by the running application.
  - **Category** — a composite string combining competition level and gender, e.g. "National Mens", "County Ladies", "Club Mixed".
  - **Format** — gender-neutral, e.g. "Singles", "Pairs", "Triples".
  - **Team size** — each competition type carries the number of players in the team, 1 to 4, inclusive of the booker. This is the cap on how many partners and how many opponents may be named.
  - Category and format are copied as separate fields onto the slot record at booking time and are not linked back to the table — subsequent edits to a competition type do not affect existing bookings.
- **Match detail** — a single optional free-text field for the specific match description and opponent, e.g. "Semi-final vs J Smith" or "Mason Trophy vs Banister Park". Not shown on the card — visible in the booking detail panel only.

Match detail is likewise copied onto the slot record at booking time.

**Opponent naming:** after a competition booking is made, the names of the opposing team members can be recorded against the slot. The number of opponent slots matches the team size from the competition format — a Triples booking can have up to three opponents named. Any logged-in member may add or remove opponent names at any time: the booker, the opponents themselves, or any other member. There are no restrictions on who may act. A name already on the opponent list cannot be added again (duplicate check). Opponents must be members in a can-book membership category, and a member already in another slot in that session cannot be added (the session clash check below). When a member is added as an opponent they receive an email notification and the slot appears in their My Bookings list with the role "Opponent". The "Add Opponent" button appears in the booking detail panel for all competition bookings. Opponents are removed from the slot if they are deactivated.

**Marker (singles):** a singles competition game needs a marker, whom the booker arranges. Any competition type with a team of one — club, county or national — shows a Marker box on the booking form and the edit form; the singles ladder is not a competition and has none. The marker is a typed name of up to 40 characters, not a member lookup, because a marker need not be a club member. It is optional and can be added later; only the booker (or staff editing the booking) can enter or change it. It belongs to the one booking and is not copied across a provisional group, since a marker is arranged for a date. While a singles booking is **confirmed**, still to come and has no marker, its card carries the **MARKER?** badge (on a double session, the first session's card only), its panel says no marker is named yet, My Bookings marks it for the booker, and the booker's combined email says "MARKER STILL TO BE ARRANGED"; a provisional booking carries no reminder. It is a reminder only — nothing is blocked or cancelled for want of a marker. A named marker is shown in the panel, in My Bookings and on the date's line in emails. The marker is not printed on the steward's daily sheet.

**Competition double session and late finish:** the member selects whether a competition booking requires a double session. If double session is selected, the member chooses a start session and the system handles the booking as follows:

- If the chosen start session has a free following session on the same rink, both sessions are reserved as a normal double-session booking
- If the chosen start session is the last session of the day, a single session is accepted as a late finish — see Late Finish below. The booking form tells the member that the card will show an hourglass

This allows the member to select from all available start sessions. The system determines which scenario applies based on the chosen session.

**Rollup slots:** the booker names any partners who have already agreed to play at booking time using the standard recent partners list and search field. Naming partners at booking time is optional — the booker may leave the slot empty and allow the game to fill entirely by joining. Partners named at booking time receive an email confirmation. The booker sets a maximum player count (2–8, inclusive of themselves and any partners named at booking time); the form starts at 6. The maximum can be adjusted by the booker at any time after booking - adjustment is subject to roll-up reduction budget below.

**Roll-up reduction budget.** Raising a roll-up's maximum is always allowed. Lowering it below `reduction_baseline` (6) is subject to a remaining allowance drawn from a per-session budget, so that booking in a busy session cannot unduly reduce rink space for others to join:

- For each  booking the budget is reduced by 6 minus the chosen maximum:  a maximum of 4 reduces the budget by 2.
- **Free rinks** = active rinks minus every rink held by a booking that is not a roll-up (league, competition, match, pool events, Other, Closed).
- The session's budget is `reduction_budget[free rinks − 1]` from `[rollup]` in club_settings.toml; initially `0,0,0,4,4,4,8,8` — three or fewer free rinks allow no lowering, four to six allow one roll-up at 2 or two at 4, etc.
- The budget remaining available to be used by the next roll-up is the session budget minus the cost of every roll-up already in the session.
- The booking form offers only the maxima the session can afford. There is no explanation on the form. If another member spends the budget while the form is open, the save is refused with "That maximum is no longer available for this session — please choose again." and the list is re-offered from the new figure.
- The rule is checked when a roll-up is booked and when an edit **lowers** its maximum, never afterwards. Keeping or raising a maximum is always allowed. The budget depends on how many rinks are free, so a fixture added to the session later can shrink it below what roll-ups already there have used; those roll-ups are left as they are, and only further lowering is refused. Staff proxy bookings are held to the same rule.
- `rollup_close_allowed` must stay false while the budget is in use. Closing a roll-up stops anyone else joining it whatever its maximum, without using any of the budget — so with closing allowed, a booker could keep a rink for two people by booking at 6 and closing it, and the budget would restrain nobody.

Joining a roll-up (including bringing guests) and handing it over are covered under _Joining a rollup_ below.

**Reserved slots:** playing partners are optional. The booker may name them using the standard partner entry mechanism. No joining mechanism exists for reserved slots. New Reserved bookings can no longer be made (see the Glossary).

#### Joining a pool event

When a member taps any rink card belonging to a pool booking type with `pool_member_joining = true`, the detail panel opens showing:

- Event name (from line1 of the slot record)
- Total capacity across all currently allocated rinks for this event in this session
- Current number of members joined
- List of members who have joined (names visible to all)
- Join button (if the member has not already joined)

The panel carries no note that rinks and pairings are allocated by the organiser on the day.

**Joining flow:**

1. Member taps any pool card for the event
2. Detail panel shows the pool information as above
3. Member taps Join. On a ladder they first say how many games they want (see _Games on a ladder_ below). For a pool with `pool_member_guests = true`, the member may also sign up other members at the same time. No type has it at present: the singles ladder had it until October 2026, when it was switched off because each joiner now chooses their own games and a member signing up someone else cannot know that choice. Members only; visitors are not offered for pools.
4. System checks the session clash constraint — the joining member, and each member they are signing up, must not already be in another slot in this session
5. Members are added to the pool (slot_partner records created against the anchor slot — the lowest-id uploaded slot for this event; the members need not know which slot record carries their name)
6. Confirmation shown on screen; all pool cards for the event immediately update to show the new count
7. Email confirmation sent to the joining member, and a "you have been signed up" notification to each member they added
8. Auto-allocation check runs — see below

**Games on a ladder (`hour_choice = "first_second"`):** a ladder session is two one-hour singles games, hour 1 starting at the session time and hour 2 an hour later. A session stays two hours and a slot stays one rink for one session; the choice is held against the person. Each person joining must pick one of:

- **2 games if space permits**
- **Only 1 game in hour 1**
- **Only 1 game in hour 2**

There is no default, and a join without a choice is refused. The same question is asked when staff add a member to the ladder. Each hour holds half the event's places (rinks × `max_players` ÷ 2). The first two choices take an hour-1 place and the third an hour-2 place, so everyone knows when to turn up. Where an hour has no place left it is not offered; with only hour 2 left the panel says so and gives its start time, and the server refuses a full hour with "Hour 1 is full — hour 2 still has room." A further rink is taken only when the whole event is full, never because one hour is.

Hour-2 places nobody has taken go, as second games, to the "2 games" people in the order they joined. They are lost again, latest joiner first, as people join hour 2: nobody plays twice until everyone plays once. Nobody is emailed when a second game is gained or lost.

The detail panel shows the count in each hour, and lists the names in joining order rather than alphabetically, because the order is what explains who has a second game. A name carries **(h1)** or **(h2)** when that person has one game, in that hour, and no mark when they have two; a "2 games" person with no second game as things stand shows (h1). A line under the choices explains the marks. The ladder card's third line shows the same two counts ("Hour 1: 5/8 · Hour 2: 3/8").

On joining, the confirmation on screen says what the person has been given and waits for OK rather than closing itself: the hour and start time of a single game; or, for "2 games", either two games as things stand, or "one game so far, in hour 1 … No second game is free at the moment". When staff add a member the same sentence names that member.

There is no change button: a member leaves and joins again, and then counts as having joined at the later time. Anyone who joined before the choice existed is read as "2 games if space permits".

**Whole-group admission:** when a member signs up others, the group is admitted together or not at all. Because a pool grows by auto-allocating rinks, the true limit is how many free rinks remain after the spare reserve. If the whole group will not fit, no-one is added and the member is told how many places are available so they can sign up fewer.

**Pool auto-allocation:**

After each join, the system checks whether current pool size exceeds the capacity of the currently allocated rinks (uploaded + previously auto-allocated). If so, and if `pool_spare_rink_reserve` is satisfied, a free rink in the same session is randomly selected and a new slot record is created for it (`auto_allocated = true`, same batch_id, same booking type). When a member signs up a group at once, as many new rinks as the group needs are allocated together (still leaving `pool_spare_rink_reserve` free rinks).

Auto-allocation condition: free rinks available in session − rinks needed ≥ `pool_spare_rink_reserve`.

If the free rinks satisfying the reserve condition cannot seat the whole join, the join is denied — "Sorry, this event is full" when even the joining member does not fit, or "Only room for N more players right now — please add fewer" when some but not all of a group fit.

**Pool auto-deallocation:**

After each withdrawal or leave, the system checks whether the current pool size fits within one fewer rink. If so, the most recently auto-allocated rink is freed (its slot record cancelled). Uploaded rinks are never auto-deallocated — only auto-allocated rinks may be freed in this way.

Threshold for freeing one auto-allocated rink: pool size ≤ (allocated rink count − 1) × `max_players`. On a ladder, both hours must also still fit without the rink: neither hour may hold more than half the places of the rinks that would remain.

This check fires on every withdrawal and may fire multiple times if several members leave in quick succession, freeing rinks one at a time until the pool fits the remaining allocation.

**Leaving a pool event:**

Any participant may remove themselves from a pool event at any time before the session. No reason is required. Email confirmation sent to the leaving member. Auto-deallocation check runs after removal.

**Staff removal of a participant:**

Staff (admin or a PIN-elevated steward) may remove an individual participant from a pool event (and likewise from a roll-up, or from any other booking holding named partners). The removed participant is notified that they have been taken off the booking, which itself continues. Where the booking has an owner, the booker is notified as well, naming the member of staff who made the change. Pool events have no owner, so trimming a Ladder notifies only the participant. The auto-deallocation check runs after removal, so freeing a member may release a surplus auto-allocated rink. This is the mechanism for trimming a pool — for example to make room to cancel a rink.

**Cancelling pool rinks:**

Pool participants are all held on the anchor slot. When staff cancel some but not all of a pool's rinks, the participants must not be orphaned: if the anchor rink is among those cancelled, its participants are first moved to the lowest-id surviving rink (which becomes the new anchor). A partial cancellation is refused if the surviving rinks could not hold the current number of participants — staff must remove some participants first, or cancel the whole event. Cancelling all rinks of the pool cancels the event and notifies every participant. This applies to both single-slot and bulk cancellation. A batch re-upload that changes an event's rinks moves its participants onto the anchor as it then stands before trimming any automatic rink no longer needed; where every uploaded rink had been cancelled and the participants sat on an automatic rink, a new uploaded rink becomes the anchor and they move to it.

#### Visitor partners

For rollup and reserved booking types, a member may include a visiting non-member as a partner by entering "Visitor" as a free-text partner entry. No member record is required for a visitor. No email notification is sent to a visitor entry. This applies to member-created bookings and staff proxy bookings alike.

Visitors do not apply to competition, ladder, match, league, mixed drive, friendly match, other, or closed booking types.

#### Partner entry

When naming playing partners, the member is presented with two input methods:

- **Recent partners list:** tappable name buttons showing the member's most recently used partners (up to `recent_partners_list_size`, 10). The list is drawn from bookings the member made themselves — the partners they named and the members who joined their roll-ups. People they played with on someone else's booking are not included. Tap a name to add them immediately. Only active members appear in this list.
- **Search field:** for partners not in the recent list, the member types part of a name, and matching active members are offered to choose from. The search is by **name only** — membership card numbers are deliberately not accepted here. A member who types a number is told "Search by name, not membership number" rather than "No members found", so the message names what the box wants. The same applies to the opponent search field. The staff proxy-booking search is the one exception and does accept a whole card number — see _Staff proxy booking_ — because the member is at the desk holding the card.

The number of recent partners shown is a configurable system parameter. This will be monitored after launch and adjusted if the list is too long for the available screen space.

#### Session clash check

At confirm time, the system checks that neither the booker nor any named partner is already present in another slot in the same session (Confirmed or Provisional — Cancelled slots are excluded). If a clash is found the booking is blocked with a clear message identifying who the clash is for. This check applies to all booking types, including when a member joins a rollup or pool event, and when a member is added as an opponent. It covers both sessions of a double-session booking. When an edit changes a one-session competition booking to two, the booker, partners and opponents are each checked in the added session; a booker who is already on a rink there is refused with "You already have a rink booked in the following session.", and staff editing the booking see the booker's name in place of "You".

One exception: alternative bookings for the same match may overlap where they start in different sessions. Provisional bookings for the same competition (same category and format) that start in different sessions do not clash with each other, because only one of them will be played — confirming one cancels the rest. This allows, for example, a double session at 9:30 and a double session at 11:30 on the same day as alternatives. Where the booker already holds a confirmed booking for that competition starting in a different session, it does not block the new one either, because making the new booking turns the confirmed one back to provisional and puts the two in one group (see Provisional group matching). Two bookings that start in the same session always clash, whatever the competition: a member holds one rink per session. A member changing rink cancels the booking and then books the new rink, copying the cancelled booking (see Copy booking).

- A named partner can remove themselves from a slot
- The booker is notified by email when a partner withdraws
- When a member who joined a rollup via the card tap withdraws, the booker is notified by email

#### Joining a rollup

Any active member may join a rollup that has not reached its player maximum and (when `rollup_close_allowed = true`) has not been manually closed by the booker, provided the session is more than `booking_cutoff_minutes` away and the date is within the roll-up's booking horizon. Beyond the horizon the Join button is replaced with a note stating how far ahead the roll-up can be joined (staff exempt).

**Joining flow:**

1. Member taps the rollup card
2. Detail panel shows the booker's name, current players, player count against maximum, and a Join button
3. Member taps Join. Before confirming they may bring others along — named members and/or visitors — up to the number of free places
4. The joining member and each named guest is added to `slot_partners`
5. Confirmation shown on screen immediately
6. The booker receives an email notification that the member has joined; each named member the joiner added is emailed that they have been added
7. The slot appears in the joining member's My Bookings list

**Bringing guests:** the group (the joiner plus any named members and visitors) is admitted together, up to the maximum player count. If it would exceed the maximum, the join is refused and the member is told how many places remain so they can add fewer. Session clash checks apply to the joining member and to each named member. Each named member is an independent participant who may leave on their own; a visitor guest, having no member record, can only be removed by the booker or staff.

**Playing one hour only (`hour_choice = "one_hour"`):** anyone on a roll-up may be marked as playing one hour only. The booker sets it for themselves and the players they name, when creating or editing the roll-up; a member joining sets it for themselves and for anyone they bring. It is a tick-box per person, "… is playing one hour only", kept small because it is the exception. Ticking it shows a second line under that person with the two start times — "at 2pm" and "at 3pm" for a 2pm session — neither chosen in advance; unticking it removes the line and puts the person back to the whole session. The booking is not sent while anyone ticked has no hour chosen: those lines turn red with "Choose which hour" and a message names the person. The mark is a label for the steward's fee and for knowing when to turn up, and changes no count: the rink still holds its maximum number of names whatever their hours, and neither hour has a limit of its own. A marked name shows as "J Smith(h1)" or "J Smith(h2)" in the detail panel, in My Bookings and on the daily sheet, and the confirmation email says "You are down to play hour 1 only, starting at 2:00pm" (or hour 2 and its time). Roll-ups marked before 8 November 2026 did not record the hour: those names keep "(1h)" and the email "You are down to play for one hour only.", and an edit leaves such a mark as it is unless it is changed. Reserved rinks are not offered the mark.

When the player maximum is reached the system automatically closes the slot to further joining. If a player subsequently leaves or is removed, the slot automatically reopens — unless `rollup_close_allowed = true` and the booker has manually closed the slot, in which case it remains closed regardless of current player count.

Members who join via the card tap are not notified of each other's presence beyond what is visible in the detail panel. No notification is sent to existing named partners when a new member joins.

#### Handing over a rollup (organiser action)

The organiser (booker) may leave a rollup they can no longer play, provided the session is still bookable:

1. Organiser opens their rollup and chooses Leave roll-up
2. If members have joined, the organiser nominates one of them (visitors are not eligible — they cannot own a booking) and confirms; that member is promoted to organiser (their participant record is withdrawn and `member_id` on the slot is set to them). The old organiser is removed
3. The new organiser inherits all organiser actions (adjust maximum, add/remove members, close, cancel) and is notified by email; the departing organiser receives a leave confirmation
4. If no member has joined, hand-over is not offered — leaving is presented as a cancellation of the roll-up instead

#### Removing a participant (rollup)

The booker may remove any other participant from their rollup, whether named at booking time or joined subsequently. Staff (admin or a PIN-elevated steward) may also remove a participant from any rollup — see _Staff removal of a participant_ under Section 9.3.

1. Booker opens the slot detail panel
2. Booker selects the member and chooses Remove
3. Booker may enter a freeform reason. If none is given, the system prompts "You have not given a reason for removal — do you want to add one?" If the booker declines, the removal goes ahead with no reason
4. Removed member receives an email notification including the reason given. Where none was given the email carries no reason line at all
5. If the slot was auto-closed by reaching the maximum, it automatically reopens following the removal

#### Multi-session slots

- Members may book one or two consecutive sessions. Bookings of three or more sessions are staff-only via batch upload.
- All sessions in a multi-session booking are linked and treated as a single booking unit
- A member's Cancel on either card cancels the whole booking: the primary (first) session and all linked continuation sessions. The confirmation dialog names it as a "double-session booking", and the cancellation email is marked "(double session)"
- To shorten a double-session booking to a single session, the member edits the primary slot and unticks "Double session" — the continuation slot is cancelled automatically

#### Copy booking

When a member or staff member opens a free rink card to make a new booking, the booking form includes a "Copy from existing booking" option alongside the standard booking type selector. This allows the booker to populate the form from any of their own past or current bookings — or, when staff are making a proxy booking, any of the proxy member's bookings — saving re-entry of details for repeat bookings such as a weekly rollup, multiple provisional competition slots for the same match, or a national competition progressing to the next round. Copy is available for the member-bookable types: competition and rollup. A Reserved booking can still be copied: it comes up as a roll-up with the same players, at the lowest maximum the session's budget allows that still holds them. It is also offered when starting a competition over a reallocatable slot (the "Book this rink" reallocation flow — see Section 9.6); in that mode the copy list is filtered to reallocation-eligible types (i.e. the member's competitions) so only a valid source can be chosen. All normal rules and checks apply regardless of how the form was populated.

**Copy flow:**

1. Member taps a free rink card
2. Member selects "Copy from existing booking"
3. System presents a scrollable list of the booker's own bookings — or, when staff are making a proxy booking, the proxy member's bookings. The list holds the most recent bookings and is shown in date order, earliest first. Cancelled bookings dated today or later are included and marked cancelled, so a member changing rink can cancel and copy; past cancelled bookings are excluded. The depth shown is bounded by the slot retention period (400 days at Palmerston — see Section 15.6) and by a limit of 120 bookings.
4. Member selects the booking to copy from
5. Form populates with all applicable details from the source booking — booking type, description, competition fields, partners, double session flag, max players for rollup. For competition bookings, if the source booking was provisional, the Provisional checkbox is pre-ticked in the copied form.
6. Member reviews and edits the pre-populated form as needed — all fields remain fully editable
7. Member confirms in the normal way

**Validation at copy time:**

Partners from the source booking who are no longer active members are silently omitted from the copied form — their personal data has been scrubbed and there is nothing useful to present. The booker will see fewer partners than the original booking and can add replacements manually in the normal way.

**Notifications:**

Named partners copied from a previous booking receive the standard email notification for the new booking. This acts as a natural prompt for partners to check they are available — if not, they can contact the booker directly. The responsibility for ensuring partners are available and details are correct before confirming lies with the booker.

#### Provisional groups

Used for competition bookings where the exact date is not yet known — member books across several possible dates, intending to confirm one and release the rest once the date is agreed.

- Member creates a group of two or more provisional bookings across different dates — additional bookings are added to the group automatically when booking subsequent dates (see Provisional group matching below)
- A double-session booking counts as one booking within a provisional group
- All bookings in a group share the same competition category and format
- Provisional bookings are disallowed within `min_days_before` days of the session (default: 7). Staff — booking by proxy or for themselves — are told the session is outside the normal provisional window and offered an override; editing an existing booking is exempt for staff outright
- Each provisional booking has a **confirmation deadline** computed at booking time: `min(booking_date + confirmation_window_days, session_date − 2)` — ensuring evening bookers receive a fair window and the deadline never falls after the auto-cancel threshold
- Staff proxy bookings have no confirmation deadline and are never auto-cancelled; staff can give a member's own provisional booking the same exemption (see Hold below)

**Confirmation deadline, reminders, and auto-cancel:**

The typical scenario: the booker contacts the opponent after booking; the opponent discusses with their partners and responds within a day or two. If there is no response by day three the confirmation deadline fires, prompting the booker to chase.

1. **At the confirmation deadline** — reminder email sent to the member; notification sent to admin; slot is marked amber in slot management
2. **At session_date − 4** (2 days before auto-cancel) — if the group's soonest slot is still unconfirmed, a pre-cancel warning email is sent to the member and admin. For bookings made at exactly the prohibition limit (`min_days_before` days ahead) the two dates coincide; only the pre-cancel warning is sent that morning, to the member and to admin, and the deadline reminder is not sent
3. **At session_date − 2** — on the first daily run in which the session is fewer than two days away, any provisional slot still unconfirmed is automatically cancelled; member receives a cancellation notification listing all slots cancelled

Each warning is sent once per group, not once per slot. The days of the pre-cancel warning (four to two days before the soonest slot) and the number of warnings (two) are fixed in the code; only the confirmation deadline follows `confirmation_window_days`.

Provisional slots that have passed their confirmation deadline are shown amber in the slot management panel. All other provisional slots are shown normally regardless of how far away the session is.

**Switching auto-cancel off:** `provisional_auto_cancel` in `club_settings.toml` `[provisional]` (default `true`) decides step 3. Set to `false`, nothing is cancelled automatically: an unconfirmed provisional booking stays on the grid until the member confirms it or it is cancelled by hand, and once its session arrives it is treated like any other booking. Steps 1 and 2 still happen on the same days. The two emails are reworded — they ask the member to confirm, say that the rinks on the other dates are held meanwhile, and make no mention of a cancellation — and the admin copy of the second says that auto-cancel is off. There is no hold while it is off: Hold, Release and the HELD badge are not shown, and a group with no stored deadline — a staff proxy booking, or one held when the setting was switched off — is reminded like any other, against the deadline it would have been given, `min(booking_date + confirmation_window_days, session_date − 2)` taken across its live dates. A hold in place when the setting is switched off is kept and applies again when it is switched back on.

**Hold:** with auto-cancel on, staff can put a hold on a provisional group in slot management. A held group has no confirmation deadline: it is not auto-cancelled, gets neither email, and is not shown amber. The hold belongs to the group, so it covers every date the member has provisionally booked for that competition, and a date the member adds later joins the group without ending it. Confirming one date still cancels the others. Staff can release the hold up to three days before the group's soonest date; the group then gets a fresh confirmation deadline, `min(today + confirmation_window_days, soonest date − 2)`, and both emails can be sent again. A staff proxy provisional booking is stored the same way, so it shows as held and can be released likewise. Each hold and release is written to the booking record against every date in the group.

**Config values** (in `club_settings.toml`):

| Setting | Default | Purpose |
|---|---|---|
| `confirmation_window_days` | 3 | Days from booking date to confirmation deadline |
| `min_days_before` | 7 | No provisional bookings permitted within this many days of the session |

System constraints enforced at startup (cannot be configured away): `confirmation_window_days ≥ 1`; `min_days_before ≥ confirmation_window_days + 4` — ensures the confirmation deadline always falls at or before session_date − 4, so the slot is always amber by the time the pre-cancel warning fires.

**Provisional group matching:**

When a member makes any competition booking, provisional or confirmed, the system checks whether they already hold a future booking for the same competition category and format — provisional or confirmed. If they do, the bookings are alternatives for one match, so all of them must be provisional and in one group: a member who asked for a confirmed booking is told so and must agree before the booking is made. Every provisional booking belongs to a group from the moment it is made — a first booking forms a group of one — because the group is what carries the confirmation deadline and the auto-cancel. A group is "open" until it is resolved: it stops being open when one of its bookings is confirmed, when its bookings are auto-cancelled, or when they have all been cancelled by hand.

- If an open group is found and has fewer bookings than the configurable maximum, the new booking is added to that group automatically — no action is required from the member
- If an open group is found and is already at the maximum, the booking is blocked. The member is shown: "Your provisional group for [category] — [format] is full. Cancel an existing booking in the group before adding another."
- If no open group is found, a new group is created holding the new booking
- If the member already holds **confirmed** bookings for the same competition and confirms the warning that follows, those bookings revert to provisional and join the group with the new one. Editing a booking into such a competition does the same

Category and format are both required for the match — the same category with a different format, or vice versa, is treated as distinct.

The maximum number of bookings permitted in a provisional group is defined by `provisional_max_slots` in club_settings.toml (default: 3).

**Group consistency:**

Every booking in a provisional group represents the same match, so all bookings in a group carry identical details:

- **Partners and opponents** — identical across the group at all times:
  - A new booking joining a group applies its partner and opponent entries to every booking in the group. If they differ from what the group already holds, the booker is shown a warning ("the players and opponents entered here will replace those on the other bookings in the group") and must confirm before the booking is made.
  - Editing any booking in a group applies the partner and opponent changes to every booking in the group (the edit form shows a note that changes apply to the whole group). If the players or opponents on the booking have changed since the edit form was opened, the save is refused with "The players or opponents on this booking have changed since you opened it. Close it and open it again to see who is on it now." and nothing is changed.
  - An opponent added or removed via the booking panel is added to or removed from every booking in the group. Any member other than the booker can do this from the panel — usually one of the opponents, but it need not be; the booker and staff use the edit form instead.
- **Single/double session** — identical across the group. The two directions are treated differently because they are not symmetric:
  - **Adding a second session (single → double)** is **rejected**, both when a new booking would join the group and when editing an existing group booking. Mirroring it to every booking drags in per-date last-session-of-day checks and can force rink reallocations of other members' bookings on other dates, and can fail on one date while succeeding on another. In the edit form the Double session control is disabled for a single-session group. To make a group double, the member cancels its bookings and rebooks.
  - **Removing the second session (double → single)** is **allowed** and mirrored across the group. It is purely subtractive — each booking's second session is simply released; no rink is needed, no reallocation occurs, and it cannot fail. Because it cannot be undone in place (the group cannot be made double again without cancelling and rebooking), the member is shown a **serious warning** naming the number of bookings affected and must confirm before it proceeds.
  - (Confirming a provisional booking cancels its siblings, leaving a lone booking; single/double may then be changed freely, as it is no longer part of a group.)
- **Category and format** — changing category or format via edit keeps the group intact: every booking in the group moves to the new category and format together. If the member has other bookings for the new category/format, the groups are merged. If the merged group would hold more than `provisional_max_slots` bookings, the change is refused and nothing is altered.
- **Booking note** — deliberately **not** mirrored. The note belongs to the individual booking, providing the one channel for recording a genuine per-date difference within a group — for example a substitute playing on one of the dates because the regular partner is unavailable. The mirror warning and the edit-form group hint both point the booker at the note for this case ("if you genuinely want a different player or opponent for this date only, record it in the Note").
- **A date already played** — a date whose session has been played, or is inside the booking cutoff, is the record of that game and is left as it is. A change to the group's other dates is not copied onto it, and confirming another date does not cancel it: it stays provisional beside the confirmed date. A staff edit of it changes that booking alone: it is not copied to the group's other dates and does not group the booking with the member's other bookings for the competition. A booking already played is never gathered into a group, so a member may book the next round on the day the last was played.

**Confirming a provisional booking:**

1. Member taps the provisional booking card
2. Detail panel shows booking details, status as Provisional, and two actions: Confirm and Cancel
3. Member taps Confirm
4. Confirmation dialog states the consequence: "Confirming this booking will cancel N other provisional bookings in this group. Continue?"
5. Member confirms
6. This booking status changes to Confirmed; all other bookings in the group whose session is still to come are cancelled. A date already played is left as it is
7. Member receives a single consolidated email listing all cancelled bookings

### 9.4 Late Finish

A late finish is a double session that starts in the last session of the day (6:15pm at Palmerston). It arises from a member's competition booking (see above), from a batch upload, or from a staff move onto the last session. The slot is made as a single slot and the rink is reserved.

The hourglass on the card is the notice that somebody is staying on beyond the last session. The chief steward is also emailed about short-notice changes. Staff take no action on either.

**On booking:**
- Slot created with `is_double_session = false` and `late_finish_approval` set. `is_double_session` is false because the system holds no second session for the booking to occupy — the play runs on past the last session of the day — so the slot is a single slot, and it is `late_finish_approval` that marks it as running on. Any value in `late_finish_approval` marks a late finish; the name of that column dates from when a late finish needed approval, which it no longer does
- The chief steward is emailed when an evening starts finishing late (its first late finish) or stops (its last late finish is cancelled, edited to a single session, or moved away), and only when that evening is fewer than `chief_steward_notice_days` days away (`club_settings.toml` [late_finish], 5 at Palmerston: today and the next four days; 0 = no emails). A second late rink on an evening that already finishes late sends nothing
- The email gives the session date and time and, when the evening starts finishing late, the number of rinks running late
- The same rule applies to every path — booking, edit, cancellation, staff move, batch upload, member deactivation and the daily jobs — because it is decided on each database commit, not by the individual routes

**Batch uploads:**
- A row whose sessions run exactly one session past the end of the day is accepted as a late finish, for every batch type except Closed. It is stored the same way as a member's late finish — a single slot with `is_double_session = false` and a `late_finish_approval` — and keeps `num_sessions` as given in the workbook, so uploading it again reads as unchanged. (A batch row of two or more sessions that fits inside the day is stored as a double session in the ordinary way.) A row running further past the end is still rejected
- The upload review screen lists each late-finish session and its rink count

**Display:**

- The card on the grid carries an hourglass badge; slot management shows the same ⏳
- The booking panel shows a "Late finish" banner
- The steward daily sheet prints LATE FINISH beside the rink, in the blank column after the last session

**Editing:**

- A member (or staff) may change a late finish back to a single session by editing it, as with any double session

**Provisional bookings:**

- A provisional competition slot may be a late finish, and counts as a double session when the group's session counts are compared. It is confirmed normally

### 9.5 Cancellation

- Member can cancel their own confirmed or provisional slots
- Cancellation confirmation sent by email
- A member's Cancel on any session of a multi-session booking cancels the whole booking, the primary and all its continuation sessions; the confirmation dialog names it as a "double-session booking". A member cannot cancel one session of it on its own
- To shorten a double-session booking to a single session, the member edits the primary slot and unticks "Double session" — the continuation slot is cancelled automatically
- Cancelling one slot in a provisional group cancels only that slot; the group remains active if other slots exist, and its confirmation deadline is recomputed to two days before the earliest surviving date. It is only ever loosened, and is anchored to the dates the member still holds rather than recomputed from today, so cancelling a date cannot buy a fresh confirmation window; warnings already sent against the old deadline are cleared. Cancelling the last remaining slot dissolves the group
- Staff can cancel any slot; affected member notified by email indicating which role performed the action
- Named partners notified by email if a slot they are named in is cancelled
- Members who joined a rollup via the card tap are notified by email if that slot is cancelled
- Pool events: individual members leave rather than cancel the event. Staff can cancel an entire pool event (all rinks); all joined members are notified by email.

### 9.6 Rink Reallocation

A booking may be made on a rink that is already occupied, where the two conditions below both apply; the system then moves the occupying slot to a free rink. If either condition is not met, the rink cannot be booked.

- The incoming booking type has `can_trigger_reallocation = true`. Competition, Match, League, Friendly Match and Other carry the flag
- The occupying slot type has `reallocation_allowed = true`: League, Mixed Drive and Ladder

**Where it happens.** Reallocation happens when a member, or staff by proxy, books or edits a competition; when staff Move a slot onto a rink held by a reallocation-allowed slot — the Move tests the occupying slot's flag only, whatever type is being moved; and when a batch upload of Match, Friendly Match or Other puts a row on such a rink (Section 11). League carries the flag but is never acted on: it is itself reallocation-allowed, and a league upload takes free rinks only.

**The flow.** The panel of an occupied slot whose type allows reallocation offers **Book this rink**. It opens the booking form with the type selector limited to the types that may trigger reallocation — for a member, Competition — and the form says so before anything is submitted: "The existing session on this rink will be moved to a free rink to accommodate your booking." Copy from existing booking is offered here too, filtered to the same types.

**The offer is made only where the move can happen.** Where no rink is free in the session, or the session is inside the freeze window, the panel does not offer Book this rink and says why instead: "No rink is free in this session, so this booking cannot be moved to make room." or "Bookings are not moved to another rink within 2 days of the session." The same test decides whether a double session is offered over a reallocation-allowed slot in the following session, and whether the anonymous kiosk offers Tap here to log in on such a slot. The server applies both rules again when the booking is submitted, since the page may be a poll behind; a booking that arrives after the last free rink has gone is denied.

- The reallocation routine randomly reassigns all reallocation-allowed slots in the session across available rinks, not just the one in the member's way — this produces a fair random assignment each time
- If reallocation proceeds, the slot is confirmed and the confirmation message says "Rinks have been reallocated to accommodate your booking."
- If the session is within the reallocation freeze window (today and tomorrow by default) — the booking is denied, rink assignments are frozen. The freeze applies to everyone: members, stewards, admin and staff proxy bookings alike, to a staff Move, and to a batch upload
- The freeze window is a configurable parameter stored in club_settings.toml (`reallocation_freeze_days`, default: 2)
- A reallocation writes no entry in the booking record for the slots it moves, and sends no email


### 9.7 Staff Panel

Staff share a single panel. The kiosk is member-facing only and does not provide access to the staff panel.

#### Navigation and default views

The booking grid and the staff panel are two distinct areas of the application. A button in the header bar allows staff to move between them.

- **Members** see only the booking grid. The staff panel is not accessible to members.
- **Stewards** land on the booking grid on login — their primary role is session management. Once elevated by PIN, a button in the header bar navigates to the staff panel.
- **Admin** also lands on the booking grid on login. The Staff panel button in the header bar is always present for admin.

#### Staff panel structure

The staff panel uses a sidebar navigation with a main content area. The sidebar contains the following entries:

1. **Slot management** — view, move, and cancel any live slot; print a selection; shows provisional group status and expiry, with Hold and Release on a provisional booking (Section 9.3); filter on date range and Booking Type, Status (All, Provisional), Member name
2. **Booking record** — view and filter booking record events by date range; CSV download; reinstate a cancelled slot (stewards and admin)
3. **Batch management** — download and upload batch workbooks, upload league CSV files, and review each upload (admin only). There is no remove button: a workbook batch is removed by deleting its sheet, a league batch by uploading an empty file of the same name (Section 11)
4. **Member accounts** — sync from membership database, deactivation (admin only)
5. **Steward management** — grant/revoke steward status, set steward PINs (admin only)
6. **Competition types** — add, edit and deactivate the competitions members can book (admin only)
7. **Closed session maps** — the closed-week map: define which sessions the club is normally shut for, dated so a seasonal change can be staged in advance, and see which single dates have been opened for booking (admin only; the opening itself is done on the grid by staff)

Session times are not managed through the staff panel: they are defined in `club_settings.toml` and applied via the `flask apply-session-times` CLI command (see Section 5), which is appropriate because changing them is a rare operational event — Palmerston's have not moved in twenty-five years. Competition types are seeded on first run from `config/competition_types.csv` and maintained thereafter in the panel. The closed-week map is deliberately in the panel and not in a config file or a CLI command: a seasonal change is a routine club decision, and routing it through a server console would put the work back on the developer that the admin handover exists to remove.

Admin-only sidebar entries are visible to stewards but greyed out and inaccessible. This makes the permission boundary clear without requiring stewards to navigate somewhere and receive an access-denied message.

**Badge counts:** provisional groups approaching expiry are flagged with an amber indicator within slot management.

#### Steward daily print

The steward daily print is launched from a **Print sheet** button in the grid header, accessible to admin and to stewards with privileges enabled. The button prints the sheet for the date currently shown in the grid: the staff member navigates the grid to the day they want, presses Print sheet, and the print dialog opens automatically over the grid — the sheet is rendered into a hidden frame on the page rather than a separate tab, so there is no extra tab to close afterwards. There is no separate on-screen date selector — the grid is the natural place to find and view a day, and the printed sheet is generated from whatever day is on screen. The sheet renders in its true A4 layout, so what prints matches the on-screen booking data. The button is not present on the kiosk — printing is an office PC operation.

Print can be generated and reprinted at any time on the day. A member's provisional booking has been confirmed or auto-cancelled two days before its session, so it does not reach the day's sheet as provisional. A provisional booking made by staff for a member, or one staff have put a hold on, is never auto-cancelled and can still be provisional on the day, as can any provisional booking while `provisional_auto_cancel` is false; it prints like any other booking, and the sheet does not mark it as provisional.

The printed sheet's layout is specific to Palmerston (its footer rows — Other Income, Total, Z Report, Steward Name — reflect this club's end-of-day cash reconciliation). A printed operational form cannot be expressed generally in configuration, so for clubs adopting the system the **`daily_sheet.html` template is the customization point**: a club edits that one file to match its own sheet, and the route supplies the booking data unchanged.

The daily print shows per session:

- Session time
- Rink number
- Booking type
- Member name or description
- Named playing partners. Roll-up, Reserved and Competition print the full list of players, booker first. A competition's named opponents follow its team in the same list, unmarked — the steward takes a fee from every player. From four names up a competition's list is set in two columns in the smaller size. A roll-up player marked as playing one hour only prints as "J Smith(h1)" or "J Smith(h2)" ("J Smith(1h)" for a mark made before the hour was recorded), the mark directly after the name so the two stay on one line; where the cell is too narrow the name is shortened, not the mark
- Double-session flag where applicable. The second and later sessions of a multi-session booking repeat the primary's heading lines and the booker's name, followed by CONTINUATION, but not the full player list: the sheet is one row per rink, so the players are already printed on the same row in the column to the left, and repeating them costs more of the fixed 24mm row height than an eight-rink day of double-session fours leaves on an A4 page
- For pool events **members can join** (Ladder): consolidated participant list across all rinks for the event, total count, and number of rinks allocated. The ladder's (h1)/(h2) marks are not printed: the sheet is made early on the day while second games can still change, and the steward reads them from the screen in the last hour, when the booking cutoff has closed the list. Mixed Drive and Friendly Match are pool bookings for rink allocation only — nobody joins them in the system — so they print their batch text lines like any other fixture, which is what the steward needs at the desk (the format, the opposing club). Keyed on `pool_member_joining`, so the participant layout returns of its own accord if members are ever allowed to join those types
- For roll-up and reserved slots carrying a member booking note: a compact **"See note"** flag rather than the note text itself

**Known limitation — booking notes on the sheet.** A roll-up or reserved slot can hold up to `rink_capacity` (8) players, whose names already fill the rink cell; there is not enough room to also print the booking note in full. The sheet therefore shows only a **"See note"** flag, and the steward reads the full text by tapping the slot card on the kiosk. This is an accepted trade-off. Note the consequence for the **offline fallback** (Section 15.2): when the site is unreachable and the steward is working from a printed sheet or the office-PC PDF snapshot, the kiosk is also unavailable, so the note text (e.g. a "1 hour" half-fee instruction) cannot be recovered from the sheet alone. If a future need makes this material, the middle-ground fix is to print the note truncated to the available width instead of a fixed flag.

#### Output format

- All interactive review-and-confirm flows (batch upload diff, member sync diff, batch removal report) are displayed on screen
- Member deactivation produces a downloadable HTML record of every affected booking — this is the one case where a saved copy is essential before confirming an irreversible action. The full detail is shown on screen for review before committing, and after the commit the Member accounts page offers the record behind a **Download the record** button. The record lists only the deactivated members who had future bookings; when none of them had any, no record is written and no button is offered. It is a click and not an automatic download because browsers block a download with no user gesture behind it. The record stays on the server for `deactivation_report_retention_days` (7), so a failed download can be repeated. Timestamps in generated file names use the club's local timezone (see Section 9.8)
- The steward daily sheet is generated as a browser-printable HTML page on demand, and also as a scheduled PDF task pushed to Backblaze B2 for fallback recovery purposes (see Section 15.2)
- File output for other reports is deferred — to be added if the need emerges in practice

#### System configuration

Editing `club_settings.toml`, `system_settings.toml`, and `booking_types.toml` is performed outside the interface by editing the files directly and restarting the application. No UI is provided for TOML file editing.

#### Admin lock and timeout

Admin can manually lock the staff panel at any time before stepping away from an unattended screen. On lock, the screen shows a minimal locked state with no data visible. A PIN prompt is required to resume. The lock holds the whole site in that browser, not only the staff panel: every page, the grid and its polls, and every booking action wait behind the locked screen (a fetch() action is answered with a JSON 401), until the PIN is entered or the admin logs out. A password login ends any lock left in the browser. Wrong PINs are counted in login_attempt (kind "unlock"): after `admin_unlock_max_failures` (5) within `login_cooldown_minutes` (15) the admin is logged out, and the unlock is refused until the window passes or the admin password is entered again, which clears the count. The count is in the database, so a copied session cookie does not reset it. On resume, admin returns to exactly the screen they were on when locked — this is important when stepping away mid-operation such as during a batch upload review.

The admin PIN is set in `secrets.toml` (`ADMIN_PIN`, a 6-digit numeric value). There is no UI to change it — it is updated by editing `secrets.toml` on the server and restarting the app.

On timeout due to inactivity, the same lock behaviour applies — the screen locks in place and admin resumes with PIN to the same screen. The inactivity timeout is a configurable parameter (`admin_inactivity_minutes` in system_settings.toml, 20). Scrolling and mouse-wheel movement count as activity, so reading a long review does not lock the panel mid-read. The PIN field masks the digits as they are typed (one dot per character), so the entry is not visible to onlookers; there is no control to reveal it.

**Abandoned upload operations:** a pending diff review (batch upload or member sync awaiting confirmation) survives the admin screen locking, and is still there after unlocking with the PIN. Until 20 August 2026 it was discarded on lock, which could not tell an abandoned review from one being read: the twenty-minute timer fired while a member sync was outstanding and deleted it silently, leaving the admin who had uploaded it with no explanation. Abandonment is decided by age instead — the daily task discards a review older than `pending_upload_retention_hours` (24). The source file is unchanged on admin's machine, so re-uploading is the only recovery step ever required.

### 9.8 Member Account Management

Member accounts are synchronised from the club's existing membership database rather than created manually or via self-registration.

#### Sync process

- Admin uploads a full member export CSV from the membership database — this includes all current, recently cancelled, and recently deceased members
- The system compares the incoming data against its own members table to identify what has changed, and produces a change report showing:
  - New members to be added
  - Reactivations — a member deactivated earlier who is back in a bookable category
  - Name changes
  - Email address changes
  - Card number changes
  - Members to be deactivated — i.e. a member who moves out of a bookable category. Recorded separately by reason: cancelled, deceased, or no longer eligible to book (a move to a known cannot-book category such as `FULL ON HOLD`)
  - Members absent from the file entirely — flagged as a possible truncated export (see truncation safeguard below)
  - Warnings — a bookable member with no card number, who cannot use the kiosk until one is assigned
  - Stewards who will lose steward status because their member record is being deactivated
  - The full list of each deactivated member's future bookings that will be cancelled or affected
- Admin reviews and validates the change report before committing
- **Confirm and apply** first asks "Would you like to print a report of the changes?". "Yes, print the report" prints the report and then applies the changes; "No print, just update" applies them without printing; "Go back" returns to the review with nothing applied. The print is the change report alone: the club name, the file name, when it was uploaded, and every section of the report in full. A **Print report** button beside Confirm and Cancel prints the same page without applying anything. The report is deleted on confirm, so these are the only two places it is printed from. Where the browser blocks the print window, a message says so and nothing is applied. The deactivation record (below) is the saved copy of the bookings cancelled
- A copy of the change report is saved on the server as a CSV file when the membership file is uploaded, whether the review is then confirmed, cancelled or blocked: `temp-delete-later/1week/member-update-YYYYMMDD-HHMMSS.csv`, one row per change with the member's email address on each, deleted after seven days by `tools/prune_temp.py`. Confirming the review adds a closing "Applied" row with the time and the summary; a file with no such row was not applied. It is for the developer and is not offered on the Members page
- The uploaded workbook or CSV file is not stored. The diff is held in the database between upload and confirmation, and is deleted on confirm, on cancel, or by the daily task after `pending_upload_retention_hours` (24)
- The name of each file applied is kept, with the time it was confirmed and a one-line summary of what it changed. The Members page shows the newest: "Last updated from Full_Data_04-10-2026.csv on 4 Oct 2026 at 10:15 — 2 added, 1 deactivated". A file with nothing to apply is not recorded, and the line keeps the last file that changed something. The line first appears with the first sync after 5 October 2026; files applied before then were not recorded
- Sync can be run at any time as membership changes occur

**File date check:** with `file_name_date_format` set (club setting, `[member_sync]`; Palmerston: `Full_Data_%d-%m-%Y`), the date in the uploaded file's name is the day it was downloaded, and the file is refused at upload with a message that starts "Nothing was changed" when that date is after today (the club's date), more than `file_max_age_days` (3) before today, or before the date in the name of the last file applied. A file with the same date as the last file applied is accepted only when it was downloaded after it: the upload form sends the file's last-modified time, which is kept with the record of the file applied (or, for a record without one, compared with when that file was applied). With no time sent, a same-date file is refused. A name without a date in the configured form is refused; a browser's " (1)" on a second copy is ignored. The check is made again at confirm, and a review whose file fails it then is discarded. Blank `file_name_date_format` means no check, for a club whose membership software names its files some other way.

**Truncation safeguard:** an active member who is absent from the uploaded file entirely (present in neither a bookable nor a cannot-book nor a deactivated category) usually indicates a truncated export rather than a genuine removal. When more than `max_absent_members` (club setting, `[member_sync]`, default 3) are absent alongside other changes, the sync is **blocked** — admin must re-run with a complete export. Up to that many may be absent alongside other changes, and if absence is the only kind of change in the file any number may be; in both cases admin may apply the file and those members are removed (treated as a cancellation). The safeguard concerns only members missing from the file. A member who is in the file with a cannot-book or deactivated category (`CANCELLED`, for example) is a deliberate change made in the membership database: it never blocks the sync, and is shown in the change report as a deactivation.

- A sync that includes a card number change stores the new number and leaves the member's password alone. A kiosk PIN equal to the new number is removed and reported on the confirm screen. See Section 9.1 for details.

#### Membership CSV format

The membership database exports a CSV file with all fields double-quoted — including numeric fields and empty fields. Every row including empty fields is quoted (e.g. `""`). The import code must handle this consistently.

The following fields are extracted from the CSV. All other columns are ignored. Columns are found by **position**, not by heading: the position of each is a setting (`column_person_id`, `column_forename`, `column_surname`, `column_email`, `column_member_number`, `column_membership_category` under `[member_sync]`), and the first `skip_rows` (1) rows are not read as members. The last of those rows is the heading row, and it is checked: the heading at each of the six positions must be the one named by the matching `heading_` setting (`heading_person_id` = "Person ID", `heading_forename` = "Forenames", `heading_surname` = "Surname", `heading_email` = "Email Address", `heading_member_number` = "Card No.", `heading_membership_category` = "Membership Category"), compared without regard to capitals or surrounding spaces. A file with a different heading at any of them is refused at upload with a message that starts "Nothing was changed". With one or two headings wrong it names each column, the heading expected and the heading found; with three or more it says the columns are not in the expected order and to download the file again. The full list is written to the application log in both cases. No other heading is looked at. With `skip_rows` = 0 there is no heading row and no check.

| CSV column | Maps to |
|---|---|
| `Person ID` | `person_id` |
| `Forenames` + `Surname` | `name` (concatenated as "Forename Surname") |
| `Email Address` | `email` |
| `Card No.` | `card_number` |
| `Membership Category` | determines booking eligibility and deactivation status |

#### Membership categories

The booking system classifies membership categories into three groups, configured in `club_settings.toml` under `[member_sync]`:

- **`can_book`** — members entitled to make bookings. Currently: `FULL`, `JUNIOR`, `LIFE`.
- **`deactivated`** — members whose records should be deactivated. Currently: `CANCELLED`, `DECEASED`. Recorded separately by reason.
- **`known_cannot_book`** — categories that cannot book but are expected and silently skipped. Currently: `FULL ON HOLD`, `PENDING`, `SOCIAL`, `SOCIAL ON HOLD`, `OTHER`, `STAFF`, and blank. A blank category is a known artefact of the membership management software — one blank row is always present in the export. This is expected and is not an anomaly.

Every category the export can carry must appear in exactly one of the three groups. A CSV containing any other value is **refused at upload**: the message names each unrecognised value and where in the file it appears, nothing is changed, and no diff is stored for review. The club decides which of the three groups the new category belongs to; whoever maintains the system adds it to that list in `club_settings.toml` and restarts the application; admin then uploads the same file again. Categories are matched uppercase and stripped of surrounding spaces, so a difference in spelling or punctuation is a different category: `FULL - ON HOLD` is not `FULL ON HOLD`.

The file is refused rather than the row skipped because the two possible meanings of a new category lead opposite ways — one leaves the member booking, the other cancels their bookings, scrubs their account and emails them. Which one applies is a club decision, so the sync waits for it. This matches the batch upload, where any row-level error rejects the whole file.

Cannot-book members are not imported into the booking system and do not appear in the change report. They are silently skipped.

**Reportable movements** are transitions out of the can-book group — a member moving to a cannot-book or deactivated category. These are deactivations (see below): the member's bookings are removed and recorded. Movements within the can-book group (e.g. `FULL` to `LIFE`) or within the cannot-book group are not reported.

A member who was previously cannot-book (and therefore never stored) and now appears as can-book is shown as a **new member**, not a category change — the system holds no prior record to compare against, and there are no bookings to act on, so this is harmless.

#### Member identifier

The club membership database assigns each person a stable unique internal person ID not known to the member. This is used as the linking key between the membership database and the booking system, ensuring correct matching even if other details such as email address or card number change. The person ID is stored as a text field in the booking system to remain compatible with any future membership database that may use non-numeric identifiers, even though the current system uses a numeric ID.

#### New member first login

Account exists in the system before the member first accesses it, created via membership database sync with no password set. The member activates it themselves from the login page ("First time? Activate your account", or the reset link — either form works, see Section 9.1): they enter their email address and membership number, the system emails a 6-digit code, and entering that code lets them set a password — followed immediately by the offer to set a kiosk PIN (see Section 9.1). Nothing is emailed to the member automatically at any point; an activation email is only ever sent in response to a request they make. The member can use the kiosk immediately using their card number without needing to activate their account (some members do not have personal devices or email addresses).

#### Member deactivation

Member deactivation is a hard delete of active participation — there is no soft delete or undo function. The safeguard against mistakes is that admin is shown full information before committing, sufficient to manually recreate any bookings if the deactivation turns out to be an error.

**Before committing a deactivation**, the system displays a full list of all future slots associated with the member in any capacity (future by session, as the member paths judge it: a session already played today, or inside the booking cutoff, is left as it is; a partner row on a booking already cancelled is withdrawn too, without notice) — as booker, as named partner, as opponent, as a rollup or ladder participant, or as a pool event participant. The member's heading shows the name and membership card number with the deactivation reason. Each slot is shown as a compact, clearly bordered block with these fields:

- **Slot** — date, session time, and rink on one line, with any double-session and provisional flags (e.g. `2026-06-03 9:30am Rink 4 (double, provisional)`). Booker slots, which are the ones being cancelled, are marked **SLOT CANCELLED**
- **Booking** — booking type, and for competitions the category and format (plus any competition detail)
- **Status** — provisional and/or late finish where applicable, otherwise confirmed
- **Booker** — the booking owner's name (so a member who is only a player still shows who booked the slot)
- **Other players** — named partners and joined participants
- **Opponents** — for competition slots
- **Provisional others** — the other slots in the provisional group, each as a slot line

On commit, where at least one deactivated member had future bookings, an HTML record of those members and their bookings is generated and offered behind a Download the record button on the Member accounts page (see Output format in Section 9.7); the file name carries a local-time timestamp (the club's timezone is set by `timezone` in club_settings.toml, default `Europe/London`; stored data remains in UTC). It is the only record from which cancelled bookings can be manually recreated if needed, so admin should keep it.

Admin confirms deactivation after reviewing the list. On confirmation:

- All future slots where the member is the booker are cancelled
- The member is removed from all rollup, ladder, and pool event slots they have joined — if removal triggers pool auto-deallocation it is noted in the confirmation report. (Rollups have no minimum; removing a player simply frees a space, which may reopen a full rollup for joining.)
- Named partner entries for this member are removed from other members' slots — those slot owners are notified that a named partner has been removed, and a competition booking that becomes incomplete is flagged in that notification
- Opponent entries for this member are removed from all competition slots. Opponent names are supplementary, so this removal is not separately notified or logged
- Email notification: co-participants and slot owners affected by a cancellation or partner removal are always notified. The deactivated member receives an advisory email when their reason is cancelled or no-longer-eligible, but **never when deceased** or moved to PENDING (an applicant not yet approved), and only if they have used the booking system — they activated their account, or have at some time booked or been named in a booking. A member who has done neither is sent nothing. Opponents named on the member's own cancelled bookings are notified of the cancellation
- Each cancelled booking and each participation withdrawal is written to the booking audit log, attributed to the admin actor
- Personal data (name, email, card number, password, kiosk PIN) is scrubbed from the membership record in line with GDPR retention policy
- Past slot records reference the member only by id, so scrubbing the membership record removes personal data from all historical slots automatically; only the anonymous person_id link remains. The member therefore no longer appears in any other member's recent-partners list
- Deactivation deliberately leaves past bookings alone — history is not rewritten — so a departed member remains a partner on every slot they played in. Wherever such a slot is displayed, they show as **Former member**: the name has been scrubbed and there is nothing else to present. They are omitted entirely from the "copy from existing booking" list, both as partner and as opponent, because a booking cannot name an inactive member and offering them there would produce a refusal the member could not act on

**Recovery from a mistaken deactivation:**

Deactivation cannot be undone by the system. If a member was deactivated in error, the correct recovery path is:

1. Correct the error in the source membership database if applicable
2. Re-run the CSV sync — the member's existing record is reactivated, matched on person_id, and its name, email address and card number are filled in again from the file. The sync reports it under Reactivations
3. Admin uses the downloaded HTML record to manually recreate any bookings that were cancelled. Any slots that have since been taken by other members are handled naturally — admin attempts to rebook and works around clashes in the normal way.

Because it is the same record, past slots the member played in show their name again. Nothing else comes back: the cancelled bookings stay cancelled, and the password and kiosk PIN were scrubbed, so the member activates the account again from the login page as a new member does. Steward status removed by the deactivation is not restored by the sync; admin grants it again.

#### GDPR

- The membership database is the system of record for GDPR compliance on personal data
- The booking system mirrors its retention policies
- The booking record refers to a member by the id of their row in the members table and holds no personal data of its own — once the row is scrubbed, the entry names nobody

### 9.9 My Bookings

A **Bookings** button in the site header opens the My Bookings panel, listing the logged-in member's upcoming non-cancelled bookings across all roles. On the kiosk the button is shown only when a member is identified, and is hidden when the kiosk returns to anonymous browse mode.

The list shows all future, non-cancelled slots where the member appears in any of the following roles. A booking leaves the list once its session has started, by the club's clock; the "Copy from existing booking" list keeps past bookings.

- **Booker** — the member created the booking
- **Player** — the member is named as a playing partner on another member's booking
- **Opponent** — the member is named as an opponent on another member's competition booking

Entries are shown in chronological order (earliest first). Each entry shows: date, a brief description (e.g. competition category/format or rollup label), session time, rink number, and "double session", "provisional" or "late finish" where they apply. Under it the people on the booking are listed as name chips — players with the booker first, then opponents — coloured blue for the booker, green for a player and amber for an opponent, with the member's own chip marked. The role is carried by that colour and position; it is not written out as a word. A pool event shows no rink and no names, since the rinks are capacity and the participants are on the card. The same layout is used for the "Copy from existing booking" list.

Where the booking type has an hour choice (Section 14.4), the entry says what the member's own part is. On a roll-up, "hour 1 only" or "hour 2 only, at 3:00pm" is added to the detail line when the member is so marked ("one hour only" for an older mark), and each marked name in the list of players carries "(h1)" or "(h2)" ("(1h)" for an older mark). On a ladder, whose entry lists nobody, the detail line gives the member's games as the list stands: "2 games as things stand", "1 game so far, in hour 1" (asked for two, has one), "1 game, in hour 1", or "1 game, in hour 2 at 5:00pm".

Tapping an entry closes the panel, takes the grid to the date of that booking, scrolls its card into view and flashes it. The booking detail panel is not opened; the member taps the card.

---

## 10. Booking Types and Rules

### Overview

Booking type behaviour is defined in booking_types.toml (see Section 14.4), which contains the full field definitions, valid values, and initial configuration for all booking types. A type's rules are changed by editing its entry in that file; changes take effect on the next application restart and apply to slots created from then on. Adding a new type is not configuration alone: the batch workbooks and the order they are offered in are a list in the code (`WORKBOOK_TYPES` in `app/staff/workbook.py`), and the grid's panel and the daily sheet branch on particular type keys.

The system supports ten booking types at launch: Competition, Match, League, Mixed Drive, Friendly Match, Other, Ladder, Rollup, Reserved, and Closed. Their purpose and member-facing behaviour is described in the Glossary (Section 3) and throughout Section 9.

### Pool Booking Model

Pool booking types (currently Ladder, Mixed Drive, and Friendly Match) share the following model:

- Admin loads one or more rink slots for the event in a single session through its batch workbook
- All rink slots for the same event in the same session form a pool — they share a single participant list and a combined capacity
- Members join the event pool, not a specific rink — the detail panel presents pool-level information regardless of which rink card was tapped
- Rinks and pairings are allocated by the organiser on the day; the booking system is not involved in that allocation
- `pool_member_joining` in booking_types.toml controls whether members can join via the system. When false, the cards display staff-supplied text and members cannot interact with them

**Pool parameters in booking_types.toml:**

| Parameter | Purpose |
|---|---|
| `pool_booking` | `true` enables the pool model for this type |
| `pool_member_joining` | `true` enables member joining via the system. Only Ladder has it at present |
| `pool_member_guests` | `true` lets a joining member sign up other members at the same time. No type has it at present |
| `pool_spare_rink_reserve` | Minimum number of free rinks that must remain in the session after an auto-allocation. Only evaluated when the system considers allocating a spare rink. |

**Auto-allocation** occurs after each join when the pool is at capacity for the current rink allocation. A free rink in the same session is randomly selected and a new slot record created (`auto_allocated = true`), provided the reserve condition is met.

**Auto-deallocation** occurs after each withdrawal when the pool fits within one fewer rink. The most recently auto-allocated rink is freed. Uploaded rinks are never auto-deallocated.

**When pool is full** and no auto-allocation is possible (no spare rinks or reserve condition not met), joining is denied: "Sorry, this event is full."

### Displacement

Displacement is not permitted. Nobody — member, steward or admin — can book over an existing slot; staff who need the rink cancel or move what is on it first. Exception: rink reallocation as described in Section 9.6.

---

## 11. Batch Upload

### Overview

Pre-scheduled slots — matches, drives, ladders, club events, closures and league fixtures — are loaded in batches. A batch is a named set of slots, updated throughout the season by uploading it again.

There are two routes, one for each kind of source data:

- **Batch workbooks** — for match, friendly_match, other, mixed_drive, ladder and closed. The system builds an Excel workbook from what it holds, admin edits it in Excel or LibreOffice and uploads it. One row may cover several rinks.
- **League CSV** — for league. The file comes from the league system. Each row is one fixture, and rinks are assigned randomly from free rinks at upload time.

All slots loaded by either route carry the batch_id of their batch. Member slots created directly have a null batch_id.

### Batch Record

Each batch has a record containing:

- **batch_id** — the batch's name: the sheet name for a workbook batch, the filename without `.csv` for a league batch. Unique across all types
- **csv_file_datetime** — holds the same value as uploaded_at when the batch is created, and is not used for anything. The name is historical
- **uploaded_at** — when an upload last changed the batch
- **removed_at** — null while active; set when an upload leaves the batch with no live slots, past or future, and cleared again if a later upload uses the same name

### Batch Workbooks (match, friendly_match, other, mixed_drive, ladder, closed)

**One workbook per booking type:** Club Matches (match), Friendly Matches (friendly_match), Other, Mixed Drive, Ladder and Closed. The booking type is the workbook's: there is no type column, and no type is chosen at upload. Each sheet is one batch, named after the sheet. A one-off fixture made on the grid is booked as Other by staff and belongs to no workbook.

**The system is the record.** A workbook is built fresh on every download, from the slots the system holds from today on — grid moves, edits and cancellations included. The system never edits a workbook it did not just build. Rows dated before today are not in a download, and a batch whose slots are all in the past has no sheet. Rinks the system auto-allocated to a pool event are not rows.

**What a download holds:**

- One sheet per batch, named after it, in alphabetical order, with one row per group of rinks that share a date, session, number of sessions and card text
- An empty sheet called **New**, for starting a batch
- A hidden sheet called **System** holding the booking type and the time the workbook was made, to the microsecond (UTC)
- Colouring (a colour scale down the dates, booked rinks filled), checks Excel makes as a cell is typed (rink cells take 1 only, session numbers within the longest day), and print settings (A4 landscape, one page wide, the heading row repeated, the sheet name at the top)

The file is named after the workbook and the local time, e.g. `Club Matches 2026-11-01 1930.xlsx`, and downloads wherever the browser puts downloads.

**Columns** (found by their heading in row 1, so their order does not matter):

| Heading | Slot field | Notes |
| ------- | ---------- | ----- |
| Date | date | A date cell, or text such as "Sat 14/11/26". Every row needs one |
| First Session | session_time | 1–N index into session_config for that date |
| No of Sessions | num_sessions | Whole number ≥ 1; blank = 1. The starting session plus this count must fit in the day. The one exception is a row overrunning by exactly one session, accepted as a late finish (§9.4); Closed rows are never accepted this way |
| 1 … N | rink_id | One column per rink. 1 = booked, blank = not. One slot record per booked rink |
| Category | line1 | Card line 1 |
| Competition | line2 | Card line 2 |
| Visitors | line3 | Card line 3 |
| Start Time | calendar_time | The time the club calendar shows, such as 10:00. Blank = the session's own time |
| On calendar | on_calendar | Yes = listed on the club calendar. Blank or No = not listed |

A text column appears only for a card line the type takes from the workbook (`line{N}_source = "text"` in booking_types.toml): all three for match, friendly_match and other, Category alone for mixed_drive, none for ladder and closed (their cards always show "Singles Ladder" and "Closed"). A column a type does not use is ignored if added. Text longer than the maximum card line length is cut short and reported as a warning in the review.

Start Time and On calendar appear for match, friendly_match and other, the types listed on the club calendar (below). A row holding nothing but On calendar is an empty row, so the column may be filled down past the bookings.

**Changing a workbook:**

- **Change a row** — edit it. A change of card text, number of sessions, Start Time or On calendar is a modification; a change of date, session or rink is a cancellation and an addition
- **Add a batch** — rename the New sheet, or a copy of another sheet, to the batch's name. The review shows it as a new batch
- **Remove a batch** — delete its sheet. Its slots from today on are cancelled, shown in the review first
- **Rename a batch** — rename its sheet. This reads as one batch removed and another added; the removed batch is applied first, so the new name may take the same rinks. Not for a pool type (Ladder, Mixed Drive, Friendly Matches): the old sheet's events read as gone, an upload never cancels a pool event, so they are conflicts and the upload is refused
- An upload need not include the New sheet. The next download carries a fresh one

**Refused at upload** — nothing is applied, and every reason is listed:

- A file that is not .xlsx (LibreOffice saves .xlsx when "Use Excel 2007-365!" is chosen), cannot be read, or has no System sheet
- A workbook made before the last upload of its type. It would put back what that upload changed; admin downloads a fresh workbook
- A New sheet with anything on it. Admin renames the sheet to the batch's name
- A sheet name Excel does not allow, two sheets of the same name, a name that differs from an existing batch only in capitals, or the name of a batch of another booking type
- A row error: no date or not a date, a session number outside the day, a run past the end of the day (other than a late finish), a rink cell holding anything but 1, no rink booked, a Start Time that is not a time, On calendar holding anything but Yes or No, or — for match and other — no card text
- Two rows anywhere in the workbook on the same rink at the same time, counting every session a multi-session row covers
- A sheet with rows but missing a heading the type needs

A row dated before today is left as it was and named as a warning in the review.

**Grid changes since the download.** For each batch it changes, the review lists what was done on the grid to that batch's slots after the workbook was made — moves, cancellations, reinstatements and edits, from the booking record. Confirming puts them back as the workbook has them. This is a warning and does not block. Changes made before the download are already in the workbook, so the "modified since upload" warnings of a single batch upload are not shown.

### League CSV (league)

Each row is one fixture. Rink assignment is not specified — it is assigned randomly from free rinks for each (date, session) group at upload time. The batch identity is the filename (without `.csv`). The league programme for a season is typically uploaded before the season begins, as one or more files covering all fixtures, so that all league slots are in the system before members start booking competition slots. There is no prescribed naming convention or file split; at Palmerston files are named by game type and session (e.g. `Winter 2025-26 (21) Tue 9.30am Mens Triples`). Re-uploading the same filename updates the existing batch in place.

**Columns (fixed order, no header row required):**

| Column | Field | Notes |
| ------ | ----- | ----- |
| 1 | League name | Card line 1, e.g. "Mens Triples" |
| 2 | Session time | Human-readable with period separator, e.g. "9.30am" or "1.00pm" |
| 3 | Date | DD/MM/YY or DD/MM/YYYY |
| 4 | Home team | Card line 2 |
| 5 | Away team | Card line 3 |

**Example row:** `"Mens Triples","9.30am","16/09/25","Hopefuls","Tricolour"`

All five fields are required. Any row with a blank league name, home team, away team, date, or session time causes the entire batch to be rejected. League name and session time may vary per row — they are not assumed to be consistent across a file.

**Rink assignment:** for each distinct (date, session) group in the upload, the system finds all rinks that are free at that slot, shuffles them randomly, and assigns one per fixture. A rink held only by a fixture this same upload is cancelling counts as free, so editing one fixture on a fully-booked league night goes through. If a group contains more fixtures than free rinks, the entire upload is rejected — a league match without a rink cannot be silently skipped. The conflict is reported clearly so the secretary can resolve it before re-uploading, either by freeing a rink or adjusting the fixture list.

**Identity key:** the full match description (date, session time, league name, home team, away team). Any change to any field on re-upload appears as a cancellation of the old record and creation of a new one — no in-place modification.

A league batch is removed by uploading a blank CSV file with the same filename: every slot from today on is cancelled, shown in the review first.

### Diff-Based Upload Process

Both routes use the same diff-based process. Each batch is compared with the slots it holds, to find only what has changed. Rows dated before today are ignored — matches already played are not affected by an upload.

**Workbook batches** use (date, session_time, rink_id) as the identity key. Changes to session count, card text and the two club calendar columns are modifications. Because a column a type does not use is never read, only the text a type actually shows can register as a change. Rinks the system auto-allocated to a pool event are left out of the comparison, so an unchanged pool sheet changes nothing. A sheet with no changes is listed as unchanged and is not touched.

**League** uses (date, session_time, league_name, home_team, away_team) as the identity key. Any change to any field appears as a cancellation + addition. Rinks are (re-)assigned randomly to new fixtures at upload time.

The upload process:

1. Admin uploads a workbook, or a league CSV
2. System reads and checks it. Any error rejects the whole upload with a message for each — no partial imports. Admin corrects the file and uploads again
3. System diffs each batch against the slots it holds. For a workbook: each changed sheet, and each batch of the type that has slots from today on but no sheet (a deleted sheet)
4. System assigns rinks to new league fixtures, and checks all new slots for conflicts with existing active bookings. Slots that a workbook's deleted sheets cancel count as free
5. System shows one review, with a part for each changed batch:
   - Slots/matches to be added (with assigned rinks for league)
   - Slots/matches to be cancelled
   - Slots to be modified (workbook batches only)
   - For a workbook, grid changes made since the download; for a league CSV, admin-modified slots in the batch
   - Any conflicts that must be resolved before the upload can proceed
   - Any non-fatal warnings (e.g. text truncation, a past-dated row)
6. Admin reviews and confirms or cancels
7. If conflicts exist the upload cannot proceed until they are resolved and the file is uploaded again
8. On confirm, all changes are applied in a single transaction — every batch of a workbook, or none. A database copy is taken first. For a workbook, deleted sheets are applied first; each batch's conflicts are checked again just before it is applied, and a workbook made before an upload of its type that was applied during the review is refused
9. **Rink reallocation in a batch upload.** A Match, Friendly Match or Other upload (a type that triggers reallocation and is not itself reallocation-allowed) may put a row on a rink held by a League, Mixed Drive or Ladder slot. Each date and session is judged on its own: the session must be outside the reallocation freeze, and must have at least as many free rinks as the upload fills in it — the moved slots vacate the rinks the upload needs, so no rink is counted for them. Rinks the same upload cancels count as free. A row in a session that fails either test is a conflict giving the reason, and blocks the whole upload. The review lists each session to be reallocated and the slots that move; on confirm the reallocation routine runs for each such session inside the same transaction, after the upload's cancellations and before its new slots, keeping clear every rink the upload fills in that session. A row landing on any other occupied rink is a conflict, as is any row of a type without both conditions. New league fixtures are given free rinks only: if a league gains a team and a session then has more fixtures than free rinks, the upload is rejected with a message naming the date, session and fixtures, and admin makes room on the grid (moving or cancelling what is there) before uploading again
10. **A batch upload never cancels a pool event.** An upload of a Mixed Drive, Friendly Match or Ladder workbook that leaves an event (its date and session) no rinks — rows removed, or the sheet deleted — is a conflict, whether or not anyone has signed up: the review names the event, its rinks and the number of players signed up, and the upload cannot proceed. Admin cancels the event in Slot Management, which notifies its players (Section 10), then uploads again; the cancelled event is no longer part of the batch, so the upload goes through. An upload that moves an event to different rinks, or changes how many it has, is not affected. When the last of a batch's events are cancelled this way, the batch has no sheet in the next download

When an upload cancels a pool batch's slots, any auto-allocated rink slots of the same event are cancelled with them in the same transaction. These are not rows of the batch, but are identified by their batch_id and `auto_allocated = true` flag.

### The Club Calendar

The Calendar page of the club website (palmerston-bowls.club) lists the club's matches and events from today on. The list is read from the booking system each time the page is opened, so it needs no upkeep.

**What it lists:** every live booking with on_calendar set, from today on. Bookings that share a date, start time and card text are one row, however many rinks they hold. Cancelled bookings, the second and later sessions of a multi-session booking, and rinks the system added to a pool event are left out. The rows are in date and time order.

**Columns:** Date, Time, Category, Competition, Visitors. Time is calendar_time, or the session time when that is blank. Category, Competition and Visitors are card lines 1, 2 and 3.

**Setting it:**

- Club Matches, Friendly Matches and Other workbooks: the On calendar and Start Time columns
- An Other booking made on the grid: staff tick "Show on the club calendar", with an optional start time, when booking it or under Edit text. Typed as 10:00, 1000 or 6:15pm; the kiosk keyboard has no colon
- On calendar is held on the primary slot. Every rink of a row in a workbook carries the same setting; on the grid it is set rink by rink, and one ticked rink lists the row

**How it reaches the website:** the page holds an empty placeholder, `<div id="club-calendar"></div>`, and one line loading `https://booking.palmerston-bowls.club/calendar.js`. That script is open to all, carries the rows in it and draws the table in the placeholder. It writes class names only (the table classes the page has always used, and cal-date, cal-time, cal-cat, cal-comp and cal-vis on the cells); the look, including the shorter layout on a phone, is the club website's stylesheet. A browser keeps a copy for up to five minutes. During a maintenance window the script is not served and the placeholder stays empty.

### Rink Reallocation Routine

There are two separate pieces of rink-assignment logic.

- **The reallocation routine** (Section 9.6) randomly reassigns all reallocation-allowed slots for a session across the available rinks. It runs when a competition is booked or edited onto a rink held by a reallocation-allowed slot, when staff Move a slot onto one, and when a Match, Friendly Match or Other upload puts a row on one (item 9 above). It treats all such slots alike, whichever batch they came from. Which booking types are reallocation-allowed is defined in booking_types.toml.
- **League rink assignment** (League CSV above) is its own shuffle of the free rinks, run at upload time for new fixtures only.

Apart from item 9, a conflict in any batch type blocks the upload until the workbook or file, or the grid, is changed.

---

## 12. Notifications

**Emails about what members do to bookings are held and combined.** A member arranging a match books two or three provisional dates within minutes and then confirms one, and each step would otherwise email the booker, every partner and every opponent — 24 emails for one triples match offered on three dates; a roll-up would email its organiser once for each player joining. So when a **member** makes, changes, confirms, joins, leaves, hands over or cancels a booking of any type, or an opponent is added or removed, the emails listed below for those events are not sent at the time. Each person is instead noted as needing to be told about that booking (`booking_notices`, Section 13), and gets **one** email once nothing of theirs has changed for `booking_email_quiet_minutes` (15), or after `booking_email_max_wait_minutes` (60) at the longest.

That email lists the bookings that have changed, each as it stands when the email is sent, not the steps that led there. It opens "Your Palmerston bookings as follows have been updated:" (the club's short name) and closes by pointing to My Bookings for the full schedule; it is not a list of all the person's bookings. Each booking is a heading line, its players once, and one line per date with time, rink and any late finish or double session. A competition match (identified by the booker and the competition's category and format) is one entry marked PROVISIONAL or CONFIRMED, with players and opponents and every date still on offer; a date whose players differ from the first is flagged. A roll-up or ladder line carries the person's one-hour or games choice. A booking made and cancelled again inside the quiet period sends nothing, as does joining and leaving inside it. A competition date the person has come off while staying on the others is flagged on its line. Where the players or opponents of a match were changed by somebody other than the reader, the entry ends "Changed by" and that member's name — any signed-in member may enter a match's opponents, so it can be someone not on the match; it is left off a new booking. A booking that has been cancelled, or that the person is no longer on, is listed as such with its dates — for someone who had already been told of it, or who joined it themselves and was then removed by the organiser; where a roll-up organiser removes a player the entry names the organiser and gives the reason entered. Everything waiting for one person goes in a single email.

Where staff cancel a booking or remove a player while a combined email about it is waiting, the staff email goes at once and the combined email leaves that cancellation or removal out; anything else waiting is still sent.

Sent at once, as listed below, and never held: anything staff do to a member's booking (booking it, a cancellation, move, edit or removal of a player) and all account emails. The provisional auto-cancel warnings come from the daily job and are not affected. Setting `booking_email_quiet_minutes = 0` switches holding off.

The layout, each marking and worked examples are in `docs/booking-emails.txt`.

There is no scheduler behind this. The grid polls every 30 seconds from the kiosk and from every open page, and a poll sends whatever is due, at most six emails at a time; the 05:01 daily job sends anything still waiting.

- Email confirmation to member when a slot is made
- Email confirmation to member when a booking is made on their behalf by staff (proxy booking)
- Named playing partners notified by email when added to a competition slot
- Member notified by email when added as an opponent on a competition booking
- Email confirmation to member on self-cancellation of a slot
- Named partners notified by email if a slot they are named in is cancelled
- Email notification to member if slot cancelled by staff — notification indicates which role performed the action
- Email notification to member if slot moved by staff — notification indicates which role performed the action (non-league moves only)
- Email notification to booker when a named partner withdraws from a slot
- Email notification to rollup booker when a member joins their slot
- Email notification to rollup booker when a joined member withdraws from their slot
- Email notification to a joined member if they are removed from a rollup by the booker, including the reason given
- Email notification to a member if a rollup they have joined is cancelled
- Email confirmation to a member when they join a pool event (when `pool_member_joining = true`). On a ladder it states the hour of their game and its start time; for "2 games" it says the first game is in hour 1 and that a second depends on how many people join
- Email confirmation to a member when they leave a pool event
- Email notification to all pool event participants if the event is cancelled by staff
- An email about a pool event gives its session and date and names no rink — a member joins the event, not a rink, and the event's rinks change as members join and leave
- Single consolidated email to member listing all slots cancelled when a provisional group is confirmed (one email covering all cancellations, not one per slot)
- Single consolidated email to member listing all slots cancelled when a provisional group is auto-cancelled (two days before its soonest session — see 9.3)
- Two warning emails to member, copied to admin, as a provisional group's auto-cancel approaches: one at the confirmation deadline and one two to four days before the soonest session (see 9.3). With `provisional_auto_cancel` false both still go, worded as reminders to confirm
- Email to the booker when staff remove a participant from their booking, naming the member of staff
- Email to a member when staff add them to a pool event, naming the member of staff
- Email to the new organiser when a roll-up is handed over to them
- Email confirmation to the booker when they edit a booking, and notification when staff edit it
- Email to the booker when an opponent is added to or removed from their competition booking by someone else; the email names who made the change
- Email to everyone else still named on a competition booking — the other partners and opponents — when its players or opponents change: an opponent added or removed by anyone, the booker editing the players or opponents, or a partner dropping out of a date. The person added or removed and the booker have their own emails above; whoever made the change is not emailed about it
- Email to everyone on a slot when staff reinstate it from the booking record
- Alert emails to the alert address — a failed backup, snapshot or daily job, a failed nightly recovery self-test, and a kiosk reachable from outside the club. These are sent only when something is wrong; a healthy day sends nothing
- On member deactivation: co-participants and slot owners affected by a cancellation or partner removal are always emailed; the deactivated member is sent an advisory email when cancelled or no-longer-eligible, provided they have used the booking system (activated, or ever booked or been named in a booking), but no email of any kind is sent to a member deactivated as deceased, nor to one moved to PENDING
- Email to chief steward when an evening fewer than `chief_steward_notice_days` days away starts or stops finishing late (see 9.4)

---

## 13. Data Model

### Tables

- **members:** id, person_id (from membership DB), name, email, password_hash, kiosk_pin_hash, card_number, active, deactivation_reason (cancelled/deceased), first_login_complete, password_reset_required, auth_token_hash, auth_token_expires_at
- **stewards:** id, member_id (FK to members), name, email, pin_hash, active, created_at
- **rinks:** id, number, name, active
- **session_config:** id, effective_from_date, session_times (comma-separated list of start times in 24hr numeric format e.g. "1000,1200,1400,1600,1800,2000")
- **competition_types:** id, category (e.g. "Mens National", "Ladies County"), format (e.g. "Triples", "2-Wood Pairs"), team_size, created_at, active
- **batches:** id, batch_id (sheet name, or league filename), csv_file_datetime, uploaded_at, removed_at
- **slot_groups:** id, description, status, expires_at, warnings_sent, created_by
- **slots:** id, member_id, rink_id, session_time, date, booking_type_key, booking_type_display_name, booking_type_background_colour, booking_type_text_colour, booking_type_partner_entry, booking_type_provisional_allowed, booking_type_joining_allowed, booking_type_has_owner, booking_type_member_create_allowed, booking_type_member_create_only_when_full, booking_type_can_trigger_reallocation, booking_type_reallocation_allowed, created_by_role, created_by_steward_id, line1, line2, line3, competition_category, competition_format, competition_details, booking_note, marker_name, on_calendar, calendar_time, status, late_finish_approval (set on a late finish, null otherwise), batch_id, slot_group_id, is_double_session, num_sessions, is_double_continuation, primary_slot_id, max_players, manually_closed, auto_allocated, created_at, cancelled_at, modified_at, modified_by, booking_type_hour_choice (none/one_hour/first_second), booker_hours (a roll-up booker's own one-hour mark, `first` or `second`, or `one` from before the hour was recorded; the booker is not a slot_partner)
- **slot_partners:** id, slot_id, member_id, partner_type (member/visitor), visitor_label, joined_at, withdrawn_at, removal_reason, hours (roll-up: `first` or `second` = that hour only, `one` = one hour only marked before the hour was recorded; ladder: `first` or `second` = one game in that hour; NULL = the whole session, which on a ladder is "2 games if space permits")
- **slot_opponents:** id, slot_id, member_id, added_by_member_id, added_at, removed_at
- **booking_audit:** id, timestamp, actor_member_id, actor_role (member/steward/admin/system), action (book/edit/confirm/cancel/move/join/leave/add_opponent/remove_opponent), slot_id, subject_member_id, detail
- **booking_notices:** id, recipient_id (FK to members), booker_id, category, fmt, slot_id, first_at, last_at, already_told, self_acted, gone_by_other, note, changed_by_id, staff_told_at — unique on (recipient_id, booker_id, category, fmt, slot_id). One row per person owed a combined email about a booking: a competition match (booker_id, category, fmt; slot_id 0) or one booking of any other type (slot_id; booker_id 0); deleted when it is sent (Section 12)
- **pending_uploads:** id, upload_type (member_sync/batch_upload), payload (JSON), created_at, filename, batch_name, batch_file_datetime
- **member_sync_records:** id, filename, applied_at, summary, file_modified_at
- **closed_week_map:** id, effective_from_date (unique), note, created_at, created_by
- **closed_week_cell:** id, map_id (FK to closed_week_map, cascade delete), weekday (0=Monday … 6=Sunday), session_time — unique on (map_id, weekday, session_time)
- **closed_week_exception:** id, date, session_time, note, created_at, created_by — unique on (date, session_time)
- **pin_attempt:** id, steward_id (nullable), ip, created_at, success
- **kiosk_pin_attempt:** id, member_id (nullable), ip, created_at, success
- **auth_code_attempt:** id, member_id (nullable), ip, created_at, success
- **login_attempt:** id, kind ("login" or "unlock"), member_id (nullable), is_admin, ip, subject (SHA-256 of the email typed, nullable), created_at, success

### Notes

- Sessions identified by numeric start time — no end time stored; no separate sessions lookup table required
- session_config uses effective dating — most recent record on or before a date determines applicable sessions. Records are immutable once created.
- booking_types is not a database table — booking type definitions and rules are loaded at startup from booking_types.toml (see Section 14.4). Rule fields governing slot behaviour are snapshotted onto the slot record at booking time so existing slots are unaffected by subsequent config changes.
- batch_id null for member slots, populated for CSV uploads
- slot_group_id links slots within a provisional group — null for all other slot types
- A multi-session booking is represented as N linked slot records. The primary slot has `is_double_session = true` and `num_sessions = N`. Each of the N−1 continuation slots has `is_double_continuation = true` and `primary_slot_id` set to the primary slot's id. `num_sessions` is null for member-created slots (which currently support two sessions only via `is_double_session`). Continuation slots store null for line1/2/3 in the database — at render time the display reads these fields from the primary slot. Cancelling the primary slot automatically cascades to cancel all linked continuation slots. A unique partial index on `(date, session_time, rink_id) WHERE cancelled_at IS NULL` enforces that no two active slot records can occupy the same rink and session at the same time.
- line1, line2, line3 carry the card display text. Populated from CSV columns for batch-uploaded types, or from booking fields for member-created types. Null when not applicable — whether and how these fields are used for a given booking type is defined in booking_types.toml.
- competition_category and competition_format populated for member-booked competition slots — copied from the competition_types lookup at booking time, not linked back. Null for all other types.
- competition_details is an optional free-text field entered by the member at booking time for competition slots (e.g. "Semi-final vs J Smith"). Shown in the booking detail panel only — not used for provisional group matching. Null for all other types.
- booking_note is an optional free-text note entered by the member at booking time (e.g. "Rescheduled League", "1 hour"). It is never shown as card text; the full text appears in the booking detail panel. For roll-up and reserved slots its presence is additionally flagged by a note badge on the grid card and a "See note" marker on the steward daily sheet. Null when no note was entered.
- marker_name is the marker's name for a singles competition booking, typed by the booker; NULL otherwise. On a double session it is held on the primary slot
- on_calendar (false by default) and calendar_time (NULL = the session time) say whether a booking is listed on the club website's calendar and at what time (Section 11, The Club Calendar). calendar_time is a number like session_time. Held on the primary slot only
- competition_types is populated at first run from `config/competition_types.csv`, which lists category, format, and team_size for each competition type. After that the table is authoritative and admin maintains it in the staff panel (Section 9.7), which can also download the current list as a CSV. `tools/sync_competition_types.py` applies an edited CSV to a populated database where a bulk change is wanted.
- slot_partners records named playing partners, members who joined via card tap, rollup participants, and pool event participants. partner_type distinguishes member partners (linked to a member record) from visitor entries (no member record). visitor_label stores the fixed text "Visitor" for visitor entries — it is not a name and cannot be confused with a member. joined_at timestamp distinguishes booking-time partners from later joiners. removal_reason stores the reason given by the booker when removing a rollup participant — null in all other cases. For pool events, slot_partner records are created against the first uploaded slot for the event as an implementation detail — the member is associated with the pool, not a specific rink. slot_partners rows are deleted by cascade when their parent slot record is deleted by the retention cleanup task — no orphaned partner records are retained.
- slot_opponents records named opponents for competition bookings. member_id is the opponent. added_by_member_id records who added the name (any member, for audit purposes only — no permission is enforced based on this field). removed_at is set when the opponent is removed; rows are kept for the audit trail rather than hard-deleted. The maximum number of active (non-removed) rows per slot is constrained by the competition format player count. slot_opponents rows for a slot are cascade-deleted when the slot record is deleted by the retention cleanup task.
- **auto_allocated** boolean, default false. True for rink slots automatically created by the pool auto-allocation logic when demand exceeds the uploaded rink allocation. Auto-allocated slots carry the same batch_id as their parent event. Auto-allocated slots are freed (cancelled) when pool size drops below the threshold for needing them. Uploaded rinks are never auto-deallocated. When a batch is removed, auto-allocated slots associated with that batch are cancelled in the same transaction.
- created_by_steward_id records the steward who created a proxy booking on behalf of a member. Null for member-created slots, admin-created slots, and batch-uploaded slots. Used for audit logging and notification attribution.
- max_players on the slots table holds the slot's own player cap, frozen when the slot is created, and is the only cap any later check consults. For a rollup it is the maximum the member chose at booking time (integer 2–8, inclusive of booker and any partners named then; a roll-up saved at 1 before the floor existed may keep it). For a reserved slot it is `rink_capacity` as it stood when the booking was made — the cap is the physical one, so it is snapshotted rather than re-read, and a booking already larger than a subsequently lowered `rink_capacity` keeps the size it has instead of becoming un-editable. A member may keep such a size on an edit but may not raise one past the current setting. Null for every other type. For pool types, max_players is defined in booking_types.toml and is per rink — total pool capacity = max_players × number of allocated rinks for the event.
- manually_closed boolean, default false, populated for rollup slots only. Derived closed state: manually_closed = true OR current player count >= max_players. Auto-reopens on player leaving if auto-closed; does not reopen if manually_closed = true.
- created_by_role records whether the slot was created by a member or staff — used for audit logging
- modified_at and modified_by track admin changes to batch slots for diff processing
- Historical slot records keep their reference to the member's row after its personal data is scrubbed; the row retains only its person_id — GDPR compliant audit trail
- card_number used for kiosk identification only — updated via CSV sync when replacement card issued
- kiosk_pin_hash stores the hashed kiosk PIN; null if no PIN set
- Stewards are stored in a separate stewards table, not as a role on the members table. A steward always has a corresponding member record (member_id FK). name and email are copied from the member at creation time. The stewards table holds no password: a steward signs in with their member login and the pin_hash is what elevates them. The admin account is not stored in the database — credentials live in secrets.toml.
- password_reset_required on members is no longer set by anything and is not read at login. It was set when a card number change was committed via member sync, and forced a new password at the next login; the column is kept to avoid a migration.
- auth_token_hash and auth_token_expires_at support both first-login activation and password reset using a shared one-time **6-digit code**, emailed to the member and typed into the site. Only one pending code per member at any time — requesting another overwrites the previous one, so only the newest code works, and a request arriving within the resend cooldown of the last one sends no email at all. There is no sent-at column: a code always expires a fixed hour after it was issued, so the expiry timestamp less that hour is the issue time, which is what the resend cooldown is measured from. The columns keep their auth_token_* names from the emailed-link mechanism this replaced (renaming them would mean altering the live members table for no behavioural gain), but what they store is the hash of a code. The hash is a slow password hash rather than a plain digest: a 6-digit code has only a million possibilities, unlike the high-entropy URL token the columns originally held.
- kiosk_pin_attempt records two different things, told apart by whether member_id is set. Rows with a member id are credential attempts: a failed one is a wrong PIN, throttled per member and per source IP. **Rows with no member id are not credential attempts at all** — they record that a card number was tried, whether it matched nobody (success false) or resolved to a member and returned their name with no PIN presented (success true). Both outcomes are counted together per source IP against `kiosk_card_probe_max_per_ip`, because both are informative to somebody walking a range of numbers: they are two stages of one attack, finding which numbers are in use and then harvesting the names. Without this, walking card numbers yielded the card-number-to-name map for the whole club at no cost and left no trace, and a member who has set no PIN can then be identified on the card number alone. Probes are deliberately not recorded as failures: keyed to the member that would let anyone put a member into cooldown by typing their card number, and keyed to the IP it would tell ordinary members they had made too many incorrect attempts. The check runs on every identify request rather than only those without a PIN, so that supplying a junk PIN with each guess cannot slip past both counters. The limit slows and exposes a sweep rather than preventing one — everything reaching the kiosk routes is already inside the club's own network address.
- pin_attempt, kiosk_pin_attempt, auth_code_attempt and login_attempt each record credential attempts — steward PIN, member kiosk PIN, emailed activation/reset code, and password login or admin unlock respectively — so that brute-force guessing can be throttled per subject and per source IP. login_attempt keeps its two kinds apart by the kind column, and every count filters on it. They are deliberately separate tables rather than one: the rows that matter most on each side (an unknown steward id, an unknown card number, no pending member) all carry a null subject id, so a shared table could not tell them apart when counting per-IP failures, and one flow's failures could push a shared club IP towards another flow's cooldown. All three are cooldown mechanisms, never lockouts — the windows expire on their own and a correct entry clears that subject's failures — so nobody can be locked out by someone else guessing. Rows are pruned by the daily task after pin_attempt_retention_days.
- closed_week_map and its cells define which sessions the club is **normally** shut for (see Section 5, Normally-Closed Sessions). The closures are derived at read time and never written to slots, so there are no slot records behind them and nothing to supersede when a real booking lands on a normally-closed session. Cells store what is CLOSED, and carry no rink — a session is shut because the building is shut, so it closes every rink. The map row is the parent of its cells because a map that closes nothing must be representable, and in a flat table zero cells could not be told from no map at all. weekday is stored 0–6 with Monday 0 to match Python's `date.weekday()`; the numbering is internal and is never shown — the staff panel, the seed file and the guides all use day names.
- closed_week_exception opens a single dated session that the map would otherwise close. Whole session, no rink, matching the map's own cells. One-off closures remain closed slots; one-off openings are these rows.
- team_size on competition_types is the total number of players in the team (1=Singles, 2=Pairs, 3=Triples, 4=Fours). Required partners = team_size − 1.
- warnings_sent on slot_groups is a JSON list of string markers for warning emails already dispatched, e.g. ["deadline", "pre_cancel"]. Prevents re-sending the same warning on subsequent daily task runs.
- booking_audit is a permanent record — it is not deleted by the slot retention cleanup task. actor_member_id has ON DELETE SET NULL so audit rows are retained even if the member record is later scrubbed. slot_id is a plain integer and not a foreign key, deliberately, so a row outlives the slot it names; because of that the slot's position — date, session and rink — opens the detail and is written as the row is created, so the row still says which booking it was about after the slot itself has been purged. The booking record adds that position when displaying an older row whose slot is still in the table, and never repeats one already stored.
- pending_uploads is a transient table holding at most one row per upload_type at any time. It stores the diff between upload and admin confirmation (for a workbook, one per changed sheet). The row is deleted on confirm or cancel, and otherwise by the daily task once it is older than `pending_upload_retention_hours` (24). It is NOT affected by the admin screen lock. `filename` is filled for both upload types; `batch_name` (the batch name, or for a workbook its title) and `batch_file_datetime` for batch uploads only.
- member_sync_records holds one row per membership file that changed something, written in the same transaction as the changes. It holds no member data and is never pruned.
- Operational parameters are defined in club_settings.toml and system_settings.toml (see Section 14.2 and 14.3). No system_settings table exists in the database.

---

## 14. System Configuration

The system uses four plain text configuration files, and a fifth on a development machine. The goal is to minimise assumptions in the code — anything that might reasonably change over the life of the system is externalised into a config file rather than hardcoded. All files are editable in any text editor and each contains comments explaining every parameter and its valid values.

The files are loaded in this order: `system_settings.toml`, `club_settings.toml`, `secrets.toml`, `booking_types.toml`, then `dev.toml` if present.

The application validates the files at startup and refuses to start if a value it checks is missing, of the wrong type, or outside its permitted range, reporting the specific problem. A duplicate key in any file stops the application at import, which takes the whole site down; `python3 tools/check_secrets.py` is run after every `secrets.toml` edit, before the Reload. Not everything is checked:

- Booking-type fields in `booking_types.toml` are checked for presence, and for a duplicate or missing `key`; a field of the wrong type starts cleanly
- Some `system_settings.toml` values are read with a built-in fallback and no check, among them `member_inactivity_minutes`, `pdf_snapshot_days_ahead`, `availability_poll_seconds` and `recent_partners_list_size`

### 14.1 secrets.toml

Holds credentials and security-sensitive values. **Never committed to version control.** Created manually on the server at deployment time from `secrets.toml.template`, which is held in the repository with placeholder values only.

Contains: the Flask secret key, the database path, the email provider with its key and sending address, the Backblaze B2 credentials, the admin login (name, email, password, PIN), the alert address, the chief steward's address, `ENVIRONMENT`, and where they apply `KIOSK_ALLOWED_IP`, `DEMO_MODE` and `INSECURE_COOKIES`.

`INSECURE_COOKIES` (default false) is the single switch for the `Secure` flag on the session cookie, the remember-me cookie and the kiosk device token. A plain-http instance, such as local development, sets it true. It is refused at startup when `ENVIRONMENT = "production"`.

The B2 application key must be created in the B2 console with read and write permissions only — delete permission must not be granted. This limits the damage from a compromised key to reading or overwriting backups; an attacker cannot destroy them. B2 Object Lock is enabled on the backup bucket with a retention period matching the backup window, providing a further layer of protection regardless of key permissions.

If the Flask secret key is compromised, generate a new one and restart — all active sessions are immediately invalidated but no booking data is lost. If the email password is compromised, change it at the provider and update this file.

See `secrets.toml.template` in the repository for the full template with field descriptions.

### 14.2 club_settings.toml

Controls operational parameters that the club admin may reasonably need to adjust — booking horizons, session cutoffs, freeze windows, provisional group rules, the roll-up reduction budget, whether late finishes are allowed, header colours, the membership categories, and similar. Held in version control. Editable by anyone comfortable with a plain text file.

The Board deferred every value in this file at launch, so the system went live on the values as committed. A value still marked TO BE CONFIRMED in a comment is one the club has not reviewed, not one that is unset.

See `club_settings.toml` in the repository for the full file with parameter descriptions and default values.

### 14.3 system_settings.toml

Controls technical and infrastructure parameters that should not need to change in normal operation — data retention periods, backup snapshot parameters, timeout values, and similar. Held in version control.

See `system_settings.toml` in the repository for the full file with parameter descriptions and default values.

### 14.4 booking_types.toml

Defines the booking types available in the system and the rules governing each. Held in version control. Changes take effect on the next application restart. A new type needs a new `[[booking_types]]` section and, for a batch-uploaded type, code changes as well — see Section 10.

The `key` field in each entry is the internal identifier stored on every slot record of that type. If a key is changed in the toml, any existing slot records carrying the old key will no longer match a known booking type — the system will be unable to look up the rules for those slots. A key should therefore only be changed when no live or recent slot records exist for that booking type, for example before go-live or after the slot retention period has cleared all historical records of that type.

**Snapshot principle:** when a slot is created, the booking type rules that govern its behaviour are copied onto the slot record. Existing slots are not affected when this file is changed — they carry their own snapshot of the rules that applied when they were booked. If a rule change causes existing slots to behave undesirably, the recovery procedure is to delete the affected slots and rebook them. The system makes no attempt to migrate existing records automatically.

**Card line appearance:** `line1_source`, `line2_source`, and `line3_source` control where each line's text comes from. Two further parameters per line control how the text is rendered. Like the colours, they are copied onto the slot when it is created and the grid renders from the slot's copy, so a change in the file restyles new cards only and leaves a mixed grid until the old slots have been played. `tools/resync_slot_appearance.py` rewrites the appearance of existing slots from the file where one look is wanted at once; it acts on the database of the machine it is run on.

- `line1_style` / `line2_style` / `line3_style` — space-separated style keywords applied as inline CSS to that card line. Valid keywords: `bold`, `italic`, `underline`, `uppercase`. Empty string means no extra styling. Keywords may be combined: `"bold italic"`. Note that `card-line1` is already bold by default via CSS; `line1_style = ""` is correct for most types unless additional decoration is needed.
- `line1_size` / `line2_size` / `line3_size` — font size for that line as any valid CSS font-size value (e.g. `"13px"`, `"0.85rem"`). Empty string inherits from the CSS class default (line1: 13px, lines 2–3: 12px).

**Hour choice:** `hour_choice` says whether a person on a slot of this type may say they are playing for part of the two-hour session. It is snapshotted onto the slot as `booking_type_hour_choice` like the other rules. The migration that introduced it set the snapshot on every slot not yet played from the file as it then stood, because ladder events are uploaded months ahead.

| Value | Meaning |
|---|---|
| `none` | Nobody is asked. Every type but the two below, Reserved included |
| `one_hour` | Roll-up. A person may be marked "playing one hour only" and says which hour — a label for the fee and the start time, counted nowhere (Section 9.3, Joining a rollup) |
| `first_second` | Ladder. Each joiner picks two games, one game in hour 1 or one game in hour 2; each hour holds half the places (Section 9.3, Joining a pool event) |

**Pool booking parameters** (only meaningful when `pool_booking = true`):

| Parameter | Type | Purpose |
|---|---|---|
| `pool_booking` | bool | Enables the pool model — members join an event pool rather than a specific rink |
| `pool_member_joining` | bool | `true`: members can join via the system; `false`: staff-managed only, card shows text only |
| `pool_member_guests` | bool | `true`: a joining member may sign up other members at the same time |
| `pool_spare_rink_reserve` | int | Minimum free rinks that must remain in the session after an auto-allocation (0 = no reserve required) |

When `pool_booking = false` these parameters are ignored. `pool_spare_rink_reserve` is only evaluated during auto-allocation — it has no effect when `pool_member_joining = false`.

See `booking_types.toml` in the repository for the full file with all ten booking types and field descriptions.

### 14.5 dev.toml

Present only on a development machine, never in production and never committed; its presence is what marks an instance as development. It overrides five settings — `database_url`, `email_provider`, `fake_today`, `log_level` and `base_url` — and switches on the `/dev` login shortcuts and the in-process daily jobs. With `database_url` and `email_provider` set in it, a local instance cannot touch the live database or send real email whatever `secrets.toml` says. `config/dev.toml.template` is the starting point.

---

## 15. Backup, Recovery, and Manual Fallback

### 15.1 Database Backup

A scheduled task on PythonAnywhere copies the SQLite database daily and pushes it to a dedicated club Backblaze B2 account. The B2 account is owned by the club, independent of the developer; its login is on the credentials card in the club's offline copy. B2's free allowance is 10 GB (October 2026). After eight weeks in service the account holds 170 files totalling 173 MB, against a live database of 2.4 MB; because everything in it is deleted after 30 or 14 days, the total follows the size of the database and not the age of the system, and is expected to stay well under 1 GB.

Three scheduled tasks run each night, all in UTC: the database backup at 03:00, the PDF snapshot at 03:30, and the daily jobs at 05:01.

- Daily backup pushed to B2 automatically at 03:00 UTC. A failed upload is retried, and a backup that only succeeded on a retry is reported
- The same task pushes a bundle of the code, so a recovery does not depend on GitHub
- The 05:01 task checks that the newest backup is under 24 hours old, and runs the recovery menu's self-test: it downloads the newest backup, checks that it opens and holds the club's members, and deletes the copy. It is a separate task from the backup so that each reports the other's silence
- Before a batch upload or a member sync is applied, a copy of the database is taken into `db/pre-change/` on the PythonAnywhere server (these copies are not sent to B2). They are what the recovery menu's "Undo an upload" goes back to. Each copy is kept for `pre_change_snapshot_retention_days` (30). There is also a cap on the number kept of each kind — member sync, and each batch type, counted separately — of `pre_change_snapshot_max_files_per_label` (50), oldest removed first
- Backups are retained on B2 for a configurable period (`db_backup_retention_days` in system_settings.toml, default: 30 days) using B2 lifecycle rules — older backups are deleted automatically without requiring any action from the scheduled task. 30 days provides a comfortable recovery window given that problems may not be noticed immediately in a club context, and storage cost on B2 is negligible for SQLite dumps of this size
- Alerts are sent to the alert address (`ALERT_EMAIL`, falling back to the admin address) only when something is wrong — a failed backup, a stale one, a failed self-test. A healthy night sends nothing
- The server's B2 key cannot delete, and Object Lock on the bucket keeps every backup for 30 days whatever key is used

### 15.2 Manual Fallback — Daily Snapshot PDFs

The 03:30 task renders the steward daily sheets and pushes two files to Backblaze B2:

- **The daily sheets** — one PDF holding the sheet for each of the next `pdf_snapshot_days_ahead` days (14), as the bookings stand at that moment
- **The today sheet** — one PDF holding today's sheet alone

Snapshots are retained on B2 for `pdf_snapshot_retention_days` (14) by a B2 lifecycle rule.

A snapshot reflects slots as they stood at 03:30 and does not include changes made after that.

If the snapshot task fails, an alert email is sent. Where the PDF library (weasyprint) is not installed on the host, the task logs that and skips, with no email of its own; the 05:01 task then finds the newest snapshot in B2 more than 24 hours old and sends the alert.

**Local copy on office PC:** a Windows Task Scheduler job runs a PowerShell script, `tools/office-pc/Download-DailySheets.ps1`, each morning. It needs nothing installed. It downloads the newest snapshots from B2 with a read-only key restricted to the snapshot folder, keeps the three newest daily-sheets files and the newest today sheet, and maintains two fixed names — "Daily Sheets (latest).pdf" and "Today Sheet.pdf" — behind desktop shortcuts. The **Today Sheet shortcut is the steward's normal way to print the morning's sheet**: no login and no booking system. With the internet down entirely, the office PC still holds the sheets for the next 14 days as they stood that morning. `docs/office-pc-steward-sheets-setup.txt` is the setup.

### 15.3 Recovery

Recovery is carried out on the server by the **recovery menu**, `recover.py`, run in a PythonAnywhere console. It uses Python's own libraries only, so it runs when the site does not. It has seven numbered choices, and the numbers are fixed: 1 Status, 2 Maintenance on, 3 Undo an upload (go back to a copy taken before a batch upload or member sync), 4 Restore a backup (bring one down from Backblaze and install it), 5 Recovery check, 6 Maintenance off, 7 Tidy up. Restoring upgrades the schema, reloads the web app and checks the public site. It never prints a line of `secrets.toml`. What it sets aside or discards is moved, not deleted, and pruned after `trash_retention_days` (7).

`docs/break-glass-recovery.txt` is the runbook, written for a deputy who is not a programmer, working with Claude beside them. It covers a broken site on the existing host. Where the host itself has gone, the deputy keeps the club on paper and the rebuild is `docs/deployment-pythonanywhere.txt`, section IF THIS IS A REBUILD, NOT A FIRST INSTALL.

The credentials a recovery needs are on a printed card kept offline by the club, with the hosting account's two-factor backup codes. They are held in no club password manager. `docs/break-glass-upkeep.txt` covers keeping the card and the runbook current.

### 15.4 Recovery Testing

The runbook is rehearsed once a year by a deputy, alone, on a practice PythonAnywhere account that holds a real backup and a read-only B2 key, so that a restore is carried out for real and nothing in the club's bucket can be written. `docs/building-recovery-rehearsal.txt` covers building the practice account and taking it down. `tools/verify_runbook.py` checks the runbook's commands and cross-references against the code.

### 15.5 Recovery Responsibilities

Recovery when the developer is unavailable falls to two deputies. Either can carry out the runbook alone.

### 15.6 Past Booking Deletion

Past slot records have little operational value once a session has passed. A scheduled task deletes slot records dated earlier than `slot_retention_days` days before today, together with their slot_partners and slot_opponents rows. The setting is in the `[data]` block of `system_settings.toml`.

**Palmerston's value is 400 days** — a year plus a month, so that a member can still reach last season's booking at about the same stage of the season. `slot_retention_days = 0` means never delete. This is the only scheduled job that destroys members' data, so it runs because the club chose a period. The number sets how far back "Copy from existing booking" can reach, since that list has no date floor of its own.

Deleting a slot does **not** scrub the associated member record. Scrubbing personal data (name, email, card number, password, kiosk PIN) belongs to member deactivation — see Section 9.8 — and happens when someone leaves the club, not when one of their bookings ages out. A past slot references its member by id alone, so scrubbing at deactivation is what removes personal data from historical slots; the anonymous `person_id` link is what remains.

As a second step in the same daily task run, any batch or slot group left with no slots at all is deleted. This cleans up batch upload history and spent provisional groups naturally without a separate retention period — each disappears once its last slot has aged out.

Three things are deliberately left alone. `booking_audit` is a permanent record and is never touched by this task (Section 15.7); its `slot_id` is a plain integer rather than a foreign key precisely so an audit row outlives the slot it describes. `member_sync_records` holds file names and times only and is never touched. The `closed_week_map`, `closed_week_cell` and `closed_week_exception` tables are also never touched: they hold no member data, and deleting a past map would silently rewrite what past dates resolve to, which is the one thing their immutability rule exists to prevent.

### 15.7 Logging and Audit Trails

Two separate logging mechanisms are maintained.

#### Booking audit log

All booking-related actions are recorded in a `booking_audit` database table. The audit log is retained independently of the slot retention policy — it is a permanent record and is not deleted by the slot cleanup task.

This is presented to users as the **Booking record** — the staff panel section, its heading, the CSV filename and the club guides all use that name. The database table, route and code keep the "audit" naming.

A batch upload writes audit rows for what it **destroys** and for nothing it creates: each slot it cancels, each continuation lost when a booking's session count is reduced, each auto-allocated pool rink it releases, and each pool participant it withdraws. Routine creates are deliberately not recorded — the Booking record exists to answer "what happened to this member's booking". The withdrawal rows matter most: a member's Ladder or Mixed Drive signup removed by a re-upload previously left no trace anywhere, was invisible to the reinstate tool, and a participant with no email address was told nothing at all.

Columns: id, timestamp, actor_member_id, actor_role (member/steward/admin/system), action (book/edit/confirm/cancel/move/join/leave/add_opponent/remove_opponent), slot_id, subject_member_id, detail (free-text field for additional context).

Staff (stewards and admin) can view and filter the booking record from the staff panel. The only filter is date range (from/to). The filtered view can be downloaded as a CSV file for analysis in a spreadsheet. No in-app reporting is provided — the CSV is the analysis tool.

Each row's slot number is interactive:

- **Active slot** — links directly to that booking in the grid, opening the booking detail panel.
- **Cancelled slot** — opens a modal showing the full slot details (date, session, rink, type, member, partners, opponents, etc.) with a "Reinstate on grid" button. Tapping this navigates to the grid with the reinstate flow pre-loaded so staff can pick a free rink. A cancelled rink of an uploaded pool event (Ladder, Mixed Drive, Friendly Match) opens the modal too, which says it cannot be reinstated and that the admin puts it back from the workbook, in place of the button. A competition slot is reinstated as confirmed, unless the member holds another booking still to come for the same competition: it is then provisional, as in Provisional group matching. It joins their open group, or forms a group with a lone provisional date; any confirmed booking for the competition reverts to provisional and joins the group, with a booking record entry against it, and the booker's reinstate email lists it and asks them to confirm a date. A group formed this way has no confirmation deadline, and a joined group's deadline is not changed (both as for a staff booking made for a member). A full group refuses the reinstate, and so does a reinstate whose number of sessions differs from the member's other bookings for the competition. A double reinstated into the last session of the day comes back as a late finish, and a late finish reinstated into an earlier session comes back as a double, as a staff move does. A double or late finish is never reinstated as a single: when its rink is booked in the following session, or the following session holds a clash for any of its players, the reinstate is refused, and so is one into the last session where late finishes are not allowed. Every session it will occupy is checked for player clashes.
- **Slot no longer in database** (aged out by retention) — shown as plain grey text; no action available.

#### System log

Application-level events are written to a daily log file using Python's standard `logging` module — `logs/app-YYYY-MM-DD.log`, one file per day, appended to and never renamed, because the app runs in several worker processes and rotation by renaming the live file loses records into the previous day's name. Files older than `log_retention_days` are deleted by the daily task. The system log records: application startup, background task execution (successes and failures), email send events (sent/failed, with the recipient masked to its first letter and its domain, `j***@example.com`), requests slower than `slow_request_log_seconds`, and unhandled exceptions. The system log is operational and is not exposed via the staff panel — it is read directly on the server when diagnosing issues. Times in it are UTC.

---

## 16. Future Enhancements

Ideas for further development are kept by the club's developer, outside this document. Anything built from them is described here once it is built.

---

## 17. Documentation

The documents that exist, all in `docs/`. The club's own documents are plain text; only the printed cards are Markdown.

### 17.1 For members

- The **Help** and **FAQ** pages inside the booking system, reached from the grid header
- `launch-getting-started.md` — the printed one-page leaflet: activating an account, setting a kiosk PIN, where to get help
- `launch-kiosk-card.md` — the printed card at the kiosk

### 17.2 For stewards

- `stewards-guide.txt` — the steward's actions on the grid and at the kiosk, PIN elevation, proxy bookings, the daily sheet
- `office-pc-steward-sheets-setup.txt` — the morning download of the steward sheets, which is also what the steward prints from when the booking system cannot be reached

### 17.3 For admin

- `admin-guide.txt` — batch upload, member sync and deactivation, steward management, competition types, the closed-week map
- `README.txt` — editing the club guides

### 17.4 For running the system

- `deployment-pythonanywhere.txt` — installing on the host, and rebuilding on a new one
- `maintenance.txt` — dependency and security updates, the monthly backup check, maintenance windows
- `booking-emails.txt` — the emails members get about bookings: which wait and are combined, when they go, how they read
- `email-provider-notes.txt` — the email provider in use, the two alternatives, and changing between them
- `kiosk-pi-build.txt`, `kiosk-resilience.txt`, `kiosk-mounting-spec.txt`, `kiosk-sdcard-windows.txt` — the kiosk
- `office-pc-project-copy.txt` — the office PC's read-only copy of these documents

The TOML files carry their own comments on every parameter; there is no separate configuration reference.

### 17.5 For recovery

- `break-glass-recovery.txt` — the runbook
- `deputy-orientation.txt` and `deputy-claude-briefing.md` — what a deputy is handed, and what they give Claude
- `credentials-card.md` — the card, as a template with no credentials in it
- `break-glass-upkeep.txt` — keeping the credentials, the card and the runbook current
- `annual-credential-check.txt` — the yearly check, by a deputy, that the club's offline copy can be reached and every login on the card works
- `building-recovery-rehearsal.txt` and the dated `break-glass-rehearsal-*.txt` — the annual rehearsal

### 17.6 History

`docs/history/` holds the build-era documents, kept as a record and not corrected. `project-history.md` there is the frozen record of the build phases and the decisions that shaped them.

---

## 18. Open Questions

The questions this section held before launch are answered:

- Email service: Postmark, in service. `email-provider-notes.txt` covers changing provider. DNS for the domain is edited at its DNS host
- Provisional booking rules: `confirmation_window_days = 3` and `min_days_before = 7`, in service
- Backup times: 03:00, 03:30 and 05:01 UTC (Section 15.1)
- Snapshot values: 14 days ahead, kept 14 days (Section 15.2)

Still open:

- Waiting list / reserves for pool events — required before Friendly Match can use `pool_member_joining = true`. To be scoped when the club is ready to move to system-based Friendly Match booking
- Whether the system stays on PythonAnywhere — open, not urgent, no date set. The database stays SQLite either way
- The club settings the Board deferred at launch (Section 14.2)

---

*This document is updated in the same commit as any change to the schema or to a member-facing flow.*
