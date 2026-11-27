# Rink booking for an indoor bowls club

A web booking system for an indoor bowls club. Members see which rinks are free and book them from a phone, tablet or computer at home, or from a touch-screen kiosk at the club. Stewards book for others and print a daily sheet, and admin loads the club's fixtures in batches.

It was built for Palmerston Indoor Bowls Club, where it has run for the whole membership since August 2026. It is free for any club to use, under the GNU General Public License.

## About this page

This is a GitHub repository: the place where the system's files are kept and shared. You do not need a GitHub account to read this description. The list of files and folders above this text is the system itself, and the files ending `.md` and `.txt` are documents you can open and read in the browser.

The next three sections need no technical knowledge. Everything after "For the technical reader" is detail for the person who sets the system up, and for their AI assistant.

## No outside support: an AI assistant instead

- There is no company behind this system and no paid support. Palmerston does not offer help to other clubs. A question can be raised as an issue on this page, but no reply is promised.
- A club that takes it on looks after it itself, through a member working with an AI assistant. The assistant takes the place of a professional developer: it reads the system's files, explains them in plain English, and works out with that member what to do.
- Palmerston's system was built this way, by a club member with Claude Code, and is looked after the same way.

## What it means for your club

### What it costs

- **Running costs:** about £22 a month at Palmerston for the system itself — £12 for the email service that sends members their login codes and booking emails, and £10 for the hosting company that runs the website. The off-site backups are free at a club's volume.
- **An AI assistant:** a Claude Pro plan, about £15 to £18 a month, for the member who looks after the system.
- **In all:** about £40 a month.
- **The kiosk:** about £750 to £1,000, once. Palmerston's cost £741: a touch screen, a small Raspberry Pi computer behind it, a desk pole, and cables.
- **A web address:** a club with its own website can use a subdomain, as Palmerston uses `booking.palmerston-bowls.club`. A club without one buys a domain, usually £10 to £20 a year.
- **Already assumed:** a Windows PC at the club and ordinary internet and wi-fi.

### Whether you need the kiosk

The system works without it. At Palmerston, one active member in five does all their booking at the kiosk, and the kiosk is used many times a day just to look at the day's bookings. A club without a booking point in the clubhouse needs another way for those members to book, such as a volunteer at a desk.

### Who it needs

- **One person to set it up and look after it, working with an AI assistant**, comfortable with a computer and willing to follow instructions carefully. They do not need to be a programmer. The next section helps them decide.
- **A second person able to take over**, so the club is not dependent on one member.
- **Someone to run it day to day:** loading the fixtures each season and the members list from the club's membership records, and appointing stewards. This is done in the web browser and needs no technical skill.
- **Stewards**, who can book for members and print the daily sheet.

### What it holds about members

Members' names, email addresses, membership numbers and their bookings, on the hosting company's servers. Passwords and PINs are stored encrypted, not as written. It takes no payments.

### Is it right for your club?

Section 2A of `docs/requirements-document.md` describes what the system does and which of Palmerston's ways of running bookings are built into it. Most of those are settings a club can change. A few are built into the program itself, and section 2A says which.

## Could you look after it?

### What the work is

- **Setting it up:** creating accounts with a hosting company, an email service and a backup store; filling in a settings file; pasting commands that the AI assistant gives you into a window on the hosting company's website. This is done once.
- **Looking after it:** a check each month that the backups are working, and updates to the software it uses a few times a year, each a short session with the AI assistant.

### Doing it with an AI assistant

The AI assistant is what makes this possible for someone who is not a programmer. The system was built with Claude Code, Anthropic's AI assistant for working with software, and its documents are written to be worked through with it. Claude Code runs on Windows or Mac and needs a paid Claude plan; Pro, about £15 to £18 a month, is easily enough: the whole system was built on it, which is far more work than looking after it. You describe what you want in plain English, it reads the system's files, explains what it is doing and asks before it changes anything. Other AI assistants may cope as well, but Claude Code is the one this system has used.

### Trying it first

The best test of whether you can look after the system is to get a trial copy running on your own computer with the AI assistant's help. It costs nothing beyond the Claude plan, touches nothing outside your computer, sends no email and can be deleted afterwards. The real setup is the same kind of work.

To start, install Claude Code, open it in an empty folder, and type:

> Download github.com/rustlegit/rink-booking into this folder, read its README.md, and set up the trial copy described in "Trying it on your own computer", explaining each step as you go. I use Windows and I am not a programmer.

When it is running, the trial copy has made-up members and bookings, and a page that logs you straight in as a member, a steward or the admin, so you can try every part of it.

## For the technical reader

The sections from here on are the detail, written for someone used to text files in a Mac or Windows and typing on a command line, using an AI assistant for detailed guidance. You don't need to know computer code i.e. Python, Javascript, etc. and you can ask the AI assistant to explain in plain English what any of the detail below is.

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

- `docs/requirements-document.md` — every behaviour, and section 2A for a club deciding whether to use it.
- `docs/admin-guide.txt` and `docs/stewards-guide.txt` — Palmerston's guides for its admin and its stewards.
- `docs/booking-emails.txt` — the emails members get, and when they go.

Members have no written guide. Their help is the Help and FAQ pages on the site itself.

## Contributing

This repository is a copy. The system is developed in a private repository, and a new snapshot is published here from time to time as a single commit.

- **Issues are welcome:** a bug report, a question, or a suggestion.
- **Pull requests are welcome too, but they are not merged here.** A change that is accepted is applied to the private repository by hand, checked against Palmerston's live system, and appears here in the next snapshot. The pull request is then closed with a note saying so, and the snapshot's commit credits you as a co-author.
- Not every change will be taken. The test is whether it suits Palmerston's live system and whether it can be looked after for the long term. A change that differs between clubs is best made as a setting.
- Changes you make for your own club need not come back here at all but they are very welcome when they do.

## Licence

GPL-3.0-or-later. The full text is in `LICENSE`.
