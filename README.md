# Rink booking for an indoor bowls club

A web booking system for an indoor bowls club. It was built for Palmerston Indoor Bowls Club and has run for the whole membership since August 2026. Members see which rinks are free and book them from a phone, tablet or computer at home, or from a touch-screen kiosk at the club. Stewards book for others and print a daily sheet, and admin loads the club's fixtures in batches.

It was built by one of the club's members using an AI coding assistant. Another club could adopt it the same way, without professional support, given the right circumstances, which this document and the committee overview set out. That is why it is offered free here for any club to use, under the GNU General Public License.

**For a club committee reader:**  Look at the pictures under [What it looks like](#what-it-looks-like) just below, then read [`docs/committee-overview.txt`](docs/committee-overview.txt) instead of the rest of this document. It covers what members see, what it costs, who it needs and how Palmerston changed over, and it can be printed or emailed.

**This document is for the member who would set the system up and look after it.** You do not need to be a programmer. You do not need a GitHub account to read it, either: GitHub is where the system's files are kept and shared, the list of files and folders above this text is the system itself, and the files ending `.md` and `.txt` are documents you can open in the browser.

## What it looks like

These pictures are of a copy of Palmerston's system in which every member, club and team has an invented name.

### On a computer

One day's bookings: the rinks down the side, the sessions across the top, a colour for each kind of booking. A member taps a free rink to book it.

![The booking grid for one day](docs/screenshots/grid.png)

Booking a competition. The member chooses the competition, then the other players by name.

![Booking a competition](docs/screenshots/booking-a-competition.png)

Joining a roll-up that another member has booked.

![Joining a roll-up](docs/screenshots/joining-a-roll-up.png)

Every booking the member is involved in, with the partners and opponents.

![The member's list of bookings](docs/screenshots/my-bookings.png)

### On a phone

On a phone the grid scrolls both ways, with the rink numbers kept on the left and the sessions along the top.

<p>
<img src="docs/screenshots/phone-grid.png" alt="The booking grid on a phone" width="32%">
<img src="docs/screenshots/phone-my-bookings.png" alt="The member's list of bookings on a phone" width="32%">
<img src="docs/screenshots/phone-booking-a-competition.png" alt="Booking a competition on a phone" width="32%">
</p>

### At the club's kiosk

At the club, members book at a touch screen, signing in with their membership card number. The kiosk has its own on-screen keyboard, and two members can join a roll-up together.

![Two members joining a roll-up at the kiosk](docs/screenshots/kiosk-joining.png)

![The kiosk's on-screen keyboard](docs/screenshots/kiosk-keyboard.png)

### For stewards and the administrator

The staff panel. Here the administrator loads the club's fixtures from spreadsheet workbooks.

![The staff panel](docs/screenshots/staff-panel.png)

The daily sheet a steward prints for each day: who is on each rink in each session, with rows at the foot for each session's takings.

![The steward's daily sheet](docs/screenshots/daily-sheet.png)

## No outside support

- There is no company behind this system and no paid support. Palmerston does not offer help to other clubs. A question can be raised as an issue on this page, but no reply is promised.
- You look after it with an AI assistant in place of a professional developer. It reads the system's files, explains them in plain English, and works out with you what to do.
- Palmerston's system is looked after the same way.

## Could you look after it?

### What the work is

- **Setting it up, once:** creating accounts with a hosting company, an email service and a backup store; filling in a settings file; pasting commands that the AI assistant gives you into a window on the hosting company's website.
- **Looking after it:** a check each month that the backups are working, and updates to the software it uses a few times a year, each a short session with the AI assistant.
- **A second member able to take over**, so the club does not depend on you alone. Day-to-day running, such as the fixtures, the members list and the stewards, is a separate club administrator's job, not yours.

### The AI assistant

The system was built with Claude Code, Anthropic's AI assistant for working with software, and its documents are written to be worked through with it. Claude Code runs on Windows or Mac and needs a paid Claude plan; Pro is easily enough, since the whole system was built on it. You describe what you want in plain English, it reads the system's files, explains what it is doing and asks before it changes anything. Other AI assistants may cope as well, but Claude Code is the one this system has used.

### Trying it first

The best test of whether you can look after the system is to get a trial copy running on your own computer with the AI assistant's help. It touches nothing outside your computer, sends no email and can be deleted afterwards. The real setup is the same kind of work.

This document assumes you work with Claude Code as your AI assistant. To begin you need a Claude Pro plan, or a higher one, from [claude.ai](https://claude.ai).

#### Installing Claude Code

On Windows, open PowerShell from the Start menu. To install Claude Code, paste:

```
irm https://claude.ai/install.ps1 | iex
```

On a Mac, open Terminal, which is in Applications, then Utilities. To install Claude Code, paste:

```
curl -fsSL https://claude.ai/install.sh | bash
```

When it has finished, close the window and open a new one.

#### Starting it in a project folder

To make an empty project folder called `rink-booking` in your Documents folder and move into it, paste on Windows:

```
mkdir $HOME\Documents\rink-booking; cd $HOME\Documents\rink-booking
```

or on a Mac:

```
mkdir ~/Documents/rink-booking && cd ~/Documents/rink-booking
```

To start Claude Code, type:

```
claude
```

The first time, it opens your web browser to sign in to your Claude account.

#### Talking to Claude

- You type questions and instructions in plain English, and Claude answers in plain English.
- Ask it to explain anything you do not understand. You are not expected to understand the technical parts of this document.
- Claude asks before it changes anything on your computer, and you answer in the same window.

#### Your first instruction

Type or paste this into the window. It is your first instruction to Claude. On a Mac, change "Windows" to "a Mac".

> Download github.com/rustlegit/rink-booking into this folder, read its README.md, and set up the trial copy described in "Trying it on your own computer", explaining each step as you go. I use Windows and I am not a programmer.

When it is running, the trial copy has made-up members and bookings, and a page that logs you straight in as a member, a steward or the admin, so you can try every part of it.

### Whether it fits your club

The system follows Palmerston's way of running bookings. Section 2A of [`docs/requirements-document.md`](docs/requirements-document.md) lists each of Palmerston's practices and says which are settings a club can change. Try the trial copy with that section beside you.

## The detail

The rest of this document is the detail you and the AI assistant work through. It assumes you can edit a text file and paste a command into a window. It does not assume you can read program code: ask the assistant to explain any part of it in plain English.

## What it runs on

- Python 3.12, Flask and SQLite. The whole database is one file.
- Vanilla JavaScript and Bootstrap in the browser, with no framework and nothing to build.
- At Palmerston it is hosted on PythonAnywhere. Any host that runs a Python web application will do.
- Email goes through a transactional email provider (Postmark, Brevo or SendGrid), chosen in `config/secrets.toml`.
- The nightly backup and the daily-sheet PDFs go to a Backblaze B2 bucket.
- PDFs are drawn by WeasyPrint, which needs the Pango library on the host. PythonAnywhere already has it.

## Palmerston's settings are included

The settings files ship as Palmerston's own working configuration, as a worked example:

- `config/club_settings.toml` holds the club's name, booking policy and provisional booking rules.
- `config/booking_types.toml` holds the rules and colours of the ten booking types.
- `config/competition_types.csv` holds the club's competitions. It is read once, when a new database is set up, and after that they are edited in the staff panel.
- `config/system_settings.toml` holds technical values such as timeouts and retention.

Change these to suit your club. Most settings are explained in a comment above them.

Credentials go in `config/secrets.toml`, made from `config/secrets.toml.template`. That file is never committed.

## Trying it on your own computer

These steps give a local copy with demo members and bookings, sending no email. They are written for Linux or macOS. On Windows the commands differ slightly and the AI assistant adapts them.

To install, from the project folder paste:

```bash
python3.12 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp config/secrets.toml.template config/secrets.toml
cp config/dev.toml.template config/dev.toml
```

In `config/secrets.toml`, set these values and leave the rest as they are:

- `SECRET_KEY` — a long random string. `python3 -c "import secrets; print(secrets.token_hex(32))"` makes one.
- `DATABASE_URL` — `"sqlite:////full/path/to/the/project/db/rink.db"` (four slashes before an absolute path).
- `EMAIL_PROVIDER` — `"debug"`, which prints each email in the terminal and sends nothing.
- `ADMIN_NAME`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` — any values.
- `ADMIN_PIN` — any six digits.
- `ENVIRONMENT` — `"development"`.
- `INSECURE_COOKIES` — `true`, because a local copy is served over plain http.

To create the database and fill it with demo data, paste:

```bash
mkdir -p db
flask --app rink_booking db upgrade
python seed_dev.py
```

To start it, paste:

```bash
flask --app rink_booking run --debug
```

Then open `http://localhost:5000/dev/` in a browser. That page logs you straight in as admin, as a steward, or as a demo member. It exists only while `config/dev.toml` is present, and a live site never has that file.

## Setting it up for real

- Use a host that serves the site over https, and give it its own address, such as `booking.yourclub.org`.
- Fill in every value in `config/secrets.toml`, using the comments in the template. The application refuses to start while a required value is missing.
- To check the file for mistakes, paste: `python3 tools/check_secrets.py`
- To create the database and load the rinks, session times and competition types, paste:

```bash
flask --app rink_booking db upgrade
python setup_production.py
```

- The three scheduled jobs are `run_backup.py` (the nightly database backup), `run_snapshot.py` (the daily-sheet PDFs) and `run_daily_tasks.py` (provisional expiry, the held booking emails, pruning and health checks). Each file's header gives the time it runs at Palmerston.
- Members come from the club's membership database as a CSV export, loaded in the staff panel. Section 9.8 of the requirements document describes the file.

## Documents included

- `docs/committee-overview.txt` — for a club committee deciding whether to look into the system.
- `docs/requirements-document.md` — every behaviour, and section 2A for a club deciding whether to use it.
- `docs/admin-guide.txt` and `docs/stewards-guide.txt` — Palmerston's guides for its admin and its stewards.
- `docs/booking-emails.txt` — the emails members get, and when they go.

Members have no written guide. Their help is the Help and FAQ pages on the site itself.

## Contributing

This repository is a copy. The system is developed in a private repository, and a new snapshot is published here from time to time as a single commit.

- **Issues are welcome:** a bug report, a question, or a suggestion.
- **Pull requests are welcome too, but they are not merged here.** A change that is accepted is applied to the private repository by hand, checked against Palmerston's live system, and appears here in the next snapshot. The pull request is then closed with a note saying so, and the snapshot's commit credits you as a co-author.
- Not every change will be taken. The test is whether it suits Palmerston's live system and whether it can be looked after for the long term. A change that differs between clubs is best made as a setting.
- Changes you make for your own club need not come back here at all, but they are very welcome when they do.

## Licence

GPL-3.0-or-later. The full text is in `LICENSE`.
