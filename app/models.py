# models.py — SQLAlchemy ORM models for the rink booking system
#
# All tables are defined here. The booking_types table does NOT exist in the
# database — booking type rules are loaded from booking_types.toml at startup
# and snapshotted onto the slot record at booking time.
#
# Foreign key enforcement for SQLite is enabled at the application factory level
# via an event listener — it is not handled here.

import secrets
from datetime import datetime, timezone, timedelta

from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from sqlalchemy import Index, text
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

# Code validity window for account activation and password reset codes.
AUTH_CODE_EXPIRY_HOURS = 1


class Member(UserMixin, db.Model):
    __tablename__ = "members"

    id = db.Column(db.Integer, primary_key=True)

    # Stable identifier from the membership database — stored as text to remain
    # compatible with any future membership database that may use non-numeric IDs.
    person_id = db.Column(db.String, nullable=False, unique=True)

    # Personal data fields — scrubbed on deactivation; only person_id is retained.
    name = db.Column(db.String, nullable=True)   # Null only after deactivation scrubbing — must be non-null for active members
    email = db.Column(db.String, nullable=True)

    password_hash = db.Column(db.String, nullable=True)   # Null until member sets password on first login
    kiosk_pin_hash = db.Column(db.String, nullable=True)  # Null if member has not set a kiosk PIN

    # Membership card number — used for kiosk identification only.
    # Updated via CSV sync when a replacement card is issued.
    card_number = db.Column(db.String, nullable=False)

    active = db.Column(db.Boolean, nullable=False, default=True)

    # deactivation_reason: "cancelled", "deceased", or null if still active.
    deactivation_reason = db.Column(db.String, nullable=True)

    # False until the member completes their first login flow (password set,
    # kiosk PIN offer presented).
    first_login_complete = db.Column(db.Boolean, nullable=False, default=False)

    # Set when a card number change is committed via member sync. The member
    # must set a new password on next login before they can proceed.
    password_reset_required = db.Column(db.Boolean, nullable=False, default=False)

    # One-time 6-digit CODE for account activation and password reset.
    # The columns keep their auth_token_* names from the emailed-link era they
    # were built for — renaming them would mean an ALTER on the live members
    # table for no behavioural gain — but what they hold now is the hash of an
    # emailed code, not of a URL token. See generate_auth_code() below.
    # Both flows share these two columns — only one pending code per member at
    # any time, and a new request overwrites any previous code.
    auth_token_hash = db.Column(db.String, nullable=True)
    auth_token_expires_at = db.Column(db.DateTime, nullable=True)  # UTC

    # Relationships
    slots = db.relationship("Slot", foreign_keys="Slot.member_id", back_populates="member")
    slot_partners = db.relationship("SlotPartner", foreign_keys="SlotPartner.member_id", back_populates="member")
    slot_opponents = db.relationship("SlotOpponent", foreign_keys="SlotOpponent.member_id", back_populates="member")

    def __repr__(self):
        return f"<Member {self.id} {self.name}>"

    # ------------------------------------------------------------------
    # Password helpers
    # ------------------------------------------------------------------

    def set_password(self, password):
        """Hash and store a new password."""
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        """Return True if the supplied password matches the stored hash."""
        if self.password_hash is None:
            return False
        return check_password_hash(self.password_hash, password)

    def set_kiosk_pin(self, pin):
        self.kiosk_pin_hash = generate_password_hash(pin)

    def check_kiosk_pin(self, pin):
        if self.kiosk_pin_hash is None:
            return False
        return check_password_hash(self.kiosk_pin_hash, pin)

    # ------------------------------------------------------------------
    # Auth code helpers (used for both activation and password reset)
    # ------------------------------------------------------------------

    def generate_auth_code(self):
        """Generate a one-time 6-digit code, store its hash, and return the raw code.

        The raw code is emailed to the member, who types it into the enter-code
        page — replacing the emailed link, which Outlook was seen disabling for
        mail it had junked. Only a hash is stored, and unlike the high-entropy
        URL token this replaced, a 6-digit code has only a million possibilities,
        so it gets the same deliberately slow password hash as the kiosk and
        steward PINs — a database read must not make the live code recoverable.
        Overwrites any previous code: only the newest code is ever valid.
        Returns the raw code string — caller must use it immediately.
        """
        raw_code = f"{secrets.randbelow(1_000_000):06d}"
        self.auth_token_hash = generate_password_hash(raw_code)
        self.auth_token_expires_at = datetime.now(timezone.utc) + timedelta(hours=AUTH_CODE_EXPIRY_HOURS)
        return raw_code

    def verify_auth_code(self, raw_code):
        """Return True if the code is valid, unused, and not expired.

        Does not consume the code — call clear_auth_code() after use.
        """
        if self.auth_token_hash is None or self.auth_token_expires_at is None:
            return False
        expires = self.auth_token_expires_at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expires:
            return False
        return check_password_hash(self.auth_token_hash, raw_code)

    def auth_code_sent_within(self, minutes):
        """Return True if a live code was issued to this member less than
        `minutes` ago — the test for suppressing a duplicate email when the
        request form is posted again.

        There is no separate sent-at column: a code always expires
        AUTH_CODE_EXPIRY_HOURS after it was issued, so the issue time is the
        expiry less that. An expired or already-consumed code returns False,
        which is what lets a member who genuinely lost the email get another.
        """
        if self.auth_token_hash is None or self.auth_token_expires_at is None:
            return False
        expires = self.auth_token_expires_at.replace(tzinfo=timezone.utc)
        sent_at = expires - timedelta(hours=AUTH_CODE_EXPIRY_HOURS)
        now = datetime.now(timezone.utc)
        return sent_at <= now < sent_at + timedelta(minutes=minutes)

    def clear_auth_code(self):
        """Consume the code — called immediately after successful verification."""
        self.auth_token_hash = None
        self.auth_token_expires_at = None

    def get_id(self):
        # The login identity, signed into the session and the remember-me cookie.
        # person_id, not the row id: a restore frees the row ids of members added
        # since that backup, and the next member sync hands them to other people,
        # so a cookie keyed on the row id signs in as whoever holds it now.
        # person_id is the membership database's own number for the person.
        return f"person:{self.person_id}"

    @property
    def is_active(self):
        # UserMixin answers True whatever the column says. login_user() refuses
        # an inactive user; load_user() in app/__init__.py refuses one as well.
        return self.active

    is_staff = False
    is_admin = False


    @property
    def display_name(self):
        """What to show wherever this member's name reaches a screen.

        Deactivation scrubs `name` to NULL, and it deliberately leaves PAST
        bookings alone — history is not rewritten — so a departed member stays
        named on every slot they ever played in. Without this, those places
        render the string "null": the client escapes with String(s), and a past
        grid card, a booking list or a panel would print it to a member.
        """
        return self.name or "Former member"


class Steward(db.Model):
    """Steward role granted by admin to a club member. Not a login identity —
    members with this record see the PIN chip and can elevate privileges."""
    __tablename__ = "stewards"

    id = db.Column(db.Integer, primary_key=True)

    # The member who holds steward status. Nullable only for legacy seed records.
    member_id = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=True)
    member = db.relationship("Member", foreign_keys=[member_id])

    # Name/email copied from the member at creation time.
    name = db.Column(db.String, nullable=False)
    email = db.Column(db.String, nullable=True)

    pin_hash = db.Column(db.String, nullable=True)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False)

    def __repr__(self):
        return f"<Steward {self.id} {self.name}>"

    def set_pin(self, pin):
        self.pin_hash = generate_password_hash(pin)

    def check_pin(self, pin):
        if self.pin_hash is None:
            return False
        return check_password_hash(self.pin_hash, pin)


class AdminUser(UserMixin):
    """Represents the single admin account. Not stored in the database —
    credentials live in secrets.toml."""

    def __init__(self, name, email):
        self.name = name
        self.email = email

    def get_id(self):
        return "admin"

    @property
    def is_active(self):
        return True

    is_admin = True
    is_staff = True


class GuestUser:
    """Anonymous user for unauthenticated kiosk browse mode."""
    is_authenticated = False
    is_anonymous     = True
    is_active        = False
    is_staff         = False
    is_admin         = False
    name             = ""
    id               = None

    def get_id(self):
        return None


class BookingNotice(db.Model):
    """A person who is owed one combined email about a booking.

    Written instead of an immediate email when a member makes or changes a
    booking, and deleted when the combined email goes — see app/digest.py. The
    row holds no booking details, because the email is written from how things
    stand when it is sent.

    What it is about is one of two things. A competition match: the booker with
    the competition's category and format, slot_id 0 — the dates offered for a
    match are several bookings and belong in one paragraph. Or one booking of
    any other type: slot_id, with booker_id 0 and category and fmt empty.
    """
    __tablename__ = "booking_notices"
    __table_args__ = (
        db.UniqueConstraint("recipient_id", "booker_id", "category", "fmt", "slot_id",
                            name="uq_booking_notice_subject"),
    )

    id = db.Column(db.Integer, primary_key=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=False)
    booker_id = db.Column(db.Integer, nullable=False, default=0)
    category = db.Column(db.String, nullable=False, default="")
    fmt = db.Column(db.String, nullable=False, default="")
    slot_id = db.Column(db.Integer, nullable=False, default=0)

    # The first change this person has not been told about, and the latest.
    first_at = db.Column(db.DateTime, nullable=False)
    last_at = db.Column(db.DateTime, nullable=False)

    # Whether they were already on it before first_at, and so have been emailed
    # about it. It decides whether a booking that has since gone is worth an
    # email ("cancelled") or was never heard of and needs none.
    already_told = db.Column(db.Boolean, nullable=False, default=False)

    # The person put themselves on it in this sitting, and so knows of it with
    # no email; and somebody else has since made a change that left them off it.
    # Both together are also worth an email: they joined, and were taken off.
    self_acted = db.Column(db.Boolean, nullable=False, default=False)
    gone_by_other = db.Column(db.Boolean, nullable=False, default=False)

    # A sentence only the moment of the change can supply — who removed a
    # player from a roll-up and the reason given. The latest wins.
    note = db.Column(db.String, nullable=True)

    # The member who last changed the players or opponents of a competition
    # match in this sitting, when that was not the recipient — the email's
    # "Changed by" line. Any signed-in member may enter a match's opponents, so
    # this can be somebody who is not on it.
    changed_by_id = db.Column(db.Integer, nullable=True)

    # When staff last emailed this person about it, at once, while this notice
    # was waiting. A cancellation or removal no later than this has been told
    # already and is left out of the combined email.
    staff_told_at = db.Column(db.DateTime, nullable=True)


class PendingUpload(db.Model):
    __tablename__ = "pending_uploads"

    id = db.Column(db.Integer, primary_key=True)

    # "member_sync" or "batch_upload"
    upload_type = db.Column(db.String, nullable=False)

    # JSON-serialised payload — the parsed CSV rows and diff for member_sync;
    # the parsed batch data for batch_upload.
    payload = db.Column(db.Text, nullable=False)

    # When the upload was initiated — shown in the UI so admin knows how old
    # a pending review is. Also used to identify abandoned rows for cleanup.
    created_at = db.Column(db.DateTime, nullable=False)

    # The original filename. For batch uploads also the batch name and the file
    # datetime parsed from the filename; those two are null for member_sync.
    filename = db.Column(db.String, nullable=True)
    batch_name = db.Column(db.String, nullable=True)
    batch_file_datetime = db.Column(db.DateTime, nullable=True)

    # Uniqueness: one pending row per upload type — only admin can upload.
    __table_args__ = (
        db.UniqueConstraint("upload_type", name="uq_pending_upload_type"),
    )

    def __repr__(self):
        return f"<PendingUpload type={self.upload_type}>"


class MemberSyncRecord(db.Model):
    # One row per membership file applied, written at confirm. The Members page
    # shows the newest: which file the member accounts were last updated from,
    # and when. A file with nothing to apply writes no row. Holds no member data
    # and is never pruned.
    __tablename__ = "member_sync_records"

    id = db.Column(db.Integer, primary_key=True)

    # The uploaded file's name as the browser sent it, e.g. "Full_Data_04-10-2026.csv".
    filename = db.Column(db.String, nullable=False)

    # When the sync was confirmed (UTC).
    applied_at = db.Column(db.DateTime, nullable=False)

    # When the file was downloaded — its last-modified time as the browser
    # reported it (UTC). Tells two files with the same date in the name apart
    # ([member_sync] file_name_date_format). NULL when the browser did not send
    # it, and on every record before 1 Nov 2026.
    file_modified_at = db.Column(db.DateTime, nullable=True)

    # What the sync did, e.g. "2 added, 1 deactivated".
    summary = db.Column(db.String, nullable=True)

    def __repr__(self):
        return f"<MemberSyncRecord {self.filename} {self.applied_at}>"


class Rink(db.Model):
    __tablename__ = "rinks"

    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, nullable=False, unique=True)
    name = db.Column(db.String, nullable=True)   # Optional display name e.g. "Championship Rink"
    active = db.Column(db.Boolean, nullable=False, default=True)

    # Relationships
    slots = db.relationship("Slot", back_populates="rink")

    def __repr__(self):
        return f"<Rink {self.number}>"


class SessionConfig(db.Model):
    __tablename__ = "session_config"

    id = db.Column(db.Integer, primary_key=True)

    # The date from which this set of session times applies.
    # Records are immutable once created — admin can only add or delete.
    effective_from_date = db.Column(db.Date, nullable=False, unique=True)

    # Comma-separated numeric session start times, e.g. "930,1130,1400,1600,1815".
    # Stored as a string to avoid a separate junction table for a simple ordered list.
    session_times = db.Column(db.String, nullable=False)

    def __repr__(self):
        return f"<SessionConfig from={self.effective_from_date}>"


class Batch(db.Model):
    __tablename__ = "batches"

    id = db.Column(db.Integer, primary_key=True)

    # Human-readable identifier from the CSV filename, e.g. "Bramley".
    batch_id = db.Column(db.String, nullable=False, unique=True)

    # Datetime embedded in the CSV filename — used for diff processing to detect
    # whether an incoming file is newer than the batch already in the database.
    csv_file_datetime = db.Column(db.DateTime, nullable=False)

    uploaded_at = db.Column(db.DateTime, nullable=False)

    # Populated when batch is removed. Slots belonging to a removed batch are
    # cancelled but the batch record is retained for audit purposes.
    removed_at = db.Column(db.DateTime, nullable=True)

    # Relationships
    slots = db.relationship("Slot", back_populates="batch")

    def __repr__(self):
        return f"<Batch {self.batch_id}>"


class SlotGroup(db.Model):
    __tablename__ = "slot_groups"

    id = db.Column(db.Integer, primary_key=True)

    # Free-text description set by the member when creating the provisional group.
    description = db.Column(db.String, nullable=True)

    # status: "open" (awaiting confirmation), "confirmed" (one slot confirmed,
    # others cancelled), "expired" (expiry passed without confirmation),
    # "dissolved" (the last live slot was cancelled before any was confirmed).
    # "expired" and "dissolved" are deliberately distinct: a steward reading slot
    # management can tell "you let the deadline pass" from "the club declined your
    # last date", and only the second carries an apology.
    status = db.Column(db.String, nullable=False, default="open")

    # UTC datetime after which the group expires if not confirmed.
    # None means no expiry — used for groups created via staff proxy booking.
    expires_at = db.Column(db.DateTime, nullable=True)

    # JSON list of warning thresholds (days-before-expiry) already sent,
    # e.g. [3, 1]. Prevents the hourly task from re-sending the same warning.
    warnings_sent = db.Column(db.JSON, nullable=True)

    created_by = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=False)

    # Relationships
    slots = db.relationship("Slot", back_populates="slot_group")

    def __repr__(self):
        return f"<SlotGroup {self.id} status={self.status}>"


class CompetitionType(db.Model):
    __tablename__ = "competition_types"

    id = db.Column(db.Integer, primary_key=True)

    # e.g. "Mens Club", "Mens County"
    category = db.Column(db.String, nullable=False)

    # e.g. "Singles", "Pairs", "Triples", "Fours"
    format = db.Column(db.String, nullable=False)

    # Total players in the team: 1=Singles, 2=Pairs, 3=Triples, 4=Fours.
    # Required partners = team_size - 1.
    team_size = db.Column(db.Integer, nullable=False, default=1)

    # How many sessions this competition is played over.
    #   1 = one session      — the double-session control is hidden
    #   2 = two sessions     — the double-session control is forced on and locked
    #   0 = the member chooses. This is a real answer, not "unknown": many
    #       competitions are one session up to the quarter-final and two for the
    #       semi-final and final, and the system cannot know the stage. The member
    #       is asked, with nothing preselected, and cannot book until they answer.
    sessions_required = db.Column(db.Integer, nullable=False, default=0)

    # Short free text shown in the booking panel, e.g. "One session to the
    # quarter-final; two for the semi-final and final." Members frequently do not
    # read the competition rules and ask someone who is guessing.
    note = db.Column(db.String, nullable=False, default="")

    created_at = db.Column(db.DateTime, nullable=False)

    active = db.Column(db.Boolean, nullable=False, default=True)

    def __repr__(self):
        return f"<CompetitionType {self.category} / {self.format}>"


class Slot(db.Model):
    __tablename__ = "slots"

    id = db.Column(db.Integer, primary_key=True)

    # --- Location ---
    rink_id = db.Column(db.Integer, db.ForeignKey("rinks.id"), nullable=False)
    session_time = db.Column(db.Integer, nullable=False)  # Numeric start time, e.g. 1400
    date = db.Column(db.Date, nullable=False)

    # --- Booking type snapshot ---
    # Values copied from booking_types.toml at booking time. Stored on the slot
    # so that TOML changes do not retroactively alter existing bookings.
    booking_type_key = db.Column(db.String, nullable=False)
    booking_type_display_name = db.Column(db.String, nullable=False)
    booking_type_background_colour = db.Column(db.String, nullable=False)
    booking_type_text_colour = db.Column(db.String, nullable=False)
    booking_type_partner_entry = db.Column(db.String, nullable=False)
    booking_type_provisional_allowed = db.Column(db.Boolean, nullable=False)
    booking_type_joining_allowed = db.Column(db.Boolean, nullable=False)
    booking_type_has_owner = db.Column(db.Boolean, nullable=False)
    booking_type_member_create_allowed = db.Column(db.Boolean, nullable=False)
    booking_type_member_create_only_when_full = db.Column(db.Boolean, nullable=False)
    booking_type_can_trigger_reallocation = db.Column(db.Boolean, nullable=False)
    booking_type_reallocation_allowed = db.Column(db.Boolean, nullable=False)

    # Whether a person on this slot may say they are playing for part of the
    # session: "none" | "one_hour" (roll-up: a "1 hour only" mark, nothing is
    # counted per hour) | "first_second" (ladder: first hour, second hour or
    # either, each hour holding half the pool). See app/hours.py.
    booking_type_hour_choice = db.Column(db.String, nullable=False, default="none", server_default="none")

    # Appearance snapshot — frozen at slot creation time so TOML changes to
    # booking_types appearance do not retroactively re-style existing cards.
    # Line source values: "type_name" | "category" | "format" | "booker_name"
    # | "text" | "booking_note" | "pool_count" | "none".
    booking_type_border_colour = db.Column(db.String, nullable=False)
    booking_type_line1_source  = db.Column(db.String, nullable=False)
    booking_type_line2_source  = db.Column(db.String, nullable=False)
    booking_type_line3_source  = db.Column(db.String, nullable=False)
    booking_type_line1_style   = db.Column(db.String, nullable=False, default="")
    booking_type_line2_style   = db.Column(db.String, nullable=False, default="")
    booking_type_line3_style   = db.Column(db.String, nullable=False, default="")
    booking_type_line1_size    = db.Column(db.String, nullable=False, default="")
    booking_type_line2_size    = db.Column(db.String, nullable=False, default="")
    booking_type_line3_size    = db.Column(db.String, nullable=False, default="")

    # --- Ownership and audit ---
    # Null for ownerless types (ladder, blocked).
    member_id = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=True)

    # "member" or "staff"
    created_by_role = db.Column(db.String, nullable=False)

    # Null for member-created slots and admin-created slots.
    # Populated when a steward creates or proxies a slot.
    created_by_steward_id = db.Column(db.Integer, db.ForeignKey("stewards.id"), nullable=True)

    created_at = db.Column(db.DateTime, nullable=False)
    cancelled_at = db.Column(db.DateTime, nullable=True)

    # modified_at and modified_by track staff changes to batch slots for diff processing.
    # modified_by is null when admin made the change (admin has no DB record).
    modified_at = db.Column(db.DateTime, nullable=True)
    modified_by = db.Column(db.Integer, db.ForeignKey("stewards.id"), nullable=True)

    # --- Slot content ---
    # Three display lines shown on the rink card. Populated from CSV columns at
    # batch upload time, or entered by staff/member at booking time.
    # Null when not applicable to the booking type.
    line1 = db.Column(db.String, nullable=True)
    line2 = db.Column(db.String, nullable=True)
    line3 = db.Column(db.String, nullable=True)

    # The club website's calendar (app/calendar.py). on_calendar: the booking is
    # listed there. calendar_time: the start time shown, as a number like
    # session_time (930 = 9:30 am); null means the session time. Set from the
    # workbook's On calendar and Start Time columns, or by staff on an Other
    # booking. Held on the primary slot of a multi-session booking only.
    on_calendar   = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    calendar_time = db.Column(db.Integer, nullable=True)

    # Populated for competition slots — copied from the competition_types lookup at
    # booking time, not linked back. Null for all other types.
    competition_category = db.Column(db.String, nullable=True)  # e.g. "National", "County"
    competition_format = db.Column(db.String, nullable=True)    # e.g. "Mens Singles", "O60 Mens Triples"

    # Free-text detail entered by the member at booking time for competition slots.
    # e.g. "Semi-final vs J Smith". Null for all other types.
    competition_details = db.Column(db.String, nullable=True)

    # Optional note entered by the member at booking time for reserved slots.
    # Shown on card line 3. e.g. "Rescheduled League". Null for all other types.
    booking_note = db.Column(db.String, nullable=True)

    # Singles competition only: the marker's name as the booker typed it. Free
    # text, because a marker need not be a member. Per booking and never copied
    # across a provisional group — a marker is arranged for one date. On a
    # double session it is held on the primary slot.
    marker_name = db.Column(db.String, nullable=True)

    # status: "confirmed", "provisional", or "cancelled"
    status = db.Column(db.String, nullable=False, default="confirmed")

    # late_finish_approval: set (to LATE_FINISH) on a late finish — a double session
    # starting in the last session of the day (a member competition, or a batch row
    # overrunning by one session); null otherwise. The column name is historical.
    # See app/booking/late_finish.py.
    late_finish_approval = db.Column(db.String, nullable=True)

    # Foreign key into the batches table. Null for member-created slots.
    batch_id = db.Column(db.Integer, db.ForeignKey("batches.id"), nullable=True)

    # Links provisional group slots — null for all other slot types.
    slot_group_id = db.Column(db.Integer, db.ForeignKey("slot_groups.id"), nullable=True)

    # True on the primary record of a multi-session booking (2 or more sessions).
    is_double_session = db.Column(db.Boolean, nullable=False, default=False)

    # Total number of consecutive sessions this booking spans. Set on the primary
    # slot record only. 1 = single session, 2 = spans two sessions, etc.
    # Null for member-created slots (where is_double_session carries the flag).
    num_sessions = db.Column(db.Integer, nullable=True)

    # True on continuation records (sessions 2..N of a multi-session booking).
    # These records exist solely to occupy the rink/session in the DB so conflict
    # detection and the unique index work uniformly. All booking details live on
    # the primary record.
    is_double_continuation = db.Column(db.Boolean, nullable=False, default=False)

    # FK to the primary slot for continuation records. Null for all other slots.
    primary_slot_id = db.Column(db.Integer, db.ForeignKey("slots.id"), nullable=True)

    # The slot's OWN cap, frozen when it was created, and the only cap any later
    # check may consult (Snapshot Principle). Roll-up stores the maximum the
    # member chose; Reserved stores rink_capacity as it stood at the time.
    # Null for every other type, and on Reserved slots created before this was
    # snapshotted — the backfill migration fills those in, so a null there means
    # a cancelled slot or one older than the migration. A stored value may
    # legitimately exceed today's rink_capacity: a booking is not made invalid by
    # a later change to the club setting.
    max_players = db.Column(db.Integer, nullable=True)

    # The booker's own hour choice. The booker is not a SlotPartner, so it cannot
    # live there with everyone else's. Null = whole session; "first" / "second" =
    # that hour only; "one" = one hour only, marked before the hour was asked.
    booker_hours = db.Column(db.String, nullable=True)

    # Rollup only: True if the booker has manually closed the slot.
    # Derived closed state: manually_closed = True OR current player count >= max_players.
    manually_closed = db.Column(db.Boolean, nullable=False, default=False)

    # Pool booking: True when this slot was created automatically by the pool
    # auto-allocation logic (not uploaded by staff). Auto-allocated slots may be
    # freed by auto-deallocation; uploaded slots are never cancelled this way.
    auto_allocated = db.Column(db.Boolean, nullable=False, default=False)

    # Relationships
    member = db.relationship("Member", foreign_keys=[member_id], back_populates="slots")
    rink = db.relationship("Rink", back_populates="slots")
    batch = db.relationship("Batch", back_populates="slots")
    slot_group = db.relationship("SlotGroup", back_populates="slots")
    partners = db.relationship("SlotPartner", back_populates="slot")
    opponents = db.relationship("SlotOpponent", back_populates="slot")

    __table_args__ = (
        # Prevent two active slots occupying the same rink in the same session.
        # Cancelled slots (cancelled_at IS NOT NULL) are excluded so a rink can
        # be rebooked after cancellation.
        Index(
            "uq_active_slot",
            "date", "session_time", "rink_id",
            unique=True,
            sqlite_where=text("cancelled_at IS NULL"),
            postgresql_where=text("cancelled_at IS NULL"),
        ),
    )

    def __repr__(self):
        return f"<Slot {self.id} {self.booking_type_key} {self.date} session {self.session_time} rink {self.rink_id}>"


class SlotPartner(db.Model):
    __tablename__ = "slot_partners"

    id = db.Column(db.Integer, primary_key=True)

    slot_id = db.Column(db.Integer, db.ForeignKey("slots.id"), nullable=False)

    # Null for visitor entries — visitors have no member record.
    member_id = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=True)

    # partner_type: "member" or "visitor"
    # "visitor" entries have no member_id. visitor_label stores the fixed text
    # "Visitor" — it is not a name and cannot be confused with a member record.
    partner_type = db.Column(db.String, nullable=False)
    visitor_label = db.Column(db.String, nullable=True)  # Null for member partners

    # joined_at distinguishes booking-time partners (same timestamp as slot created_at)
    # from members who joined later via card tap.
    joined_at = db.Column(db.DateTime, nullable=False)

    # Null while still in the slot; populated when the partner withdraws or is removed.
    withdrawn_at = db.Column(db.DateTime, nullable=True)

    # For rollup removals: the reason given by the booker. Null in all other cases.
    removal_reason = db.Column(db.String, nullable=True)

    # The part of the session this person plays. Null = the whole session (or, on
    # a ladder, either hour). "first" / "second" = that hour only, on a roll-up
    # or a ladder; "one" = one hour only on a roll-up, marked before the hour was
    # asked. See app/hours.py.
    hours = db.Column(db.String, nullable=True)

    # Relationships
    slot = db.relationship("Slot", back_populates="partners")
    member = db.relationship("Member", foreign_keys=[member_id], back_populates="slot_partners")

    __table_args__ = (
        # A member can appear at most once as an active partner on a slot. Partial
        # so a member who withdrew (withdrawn_at set) may re-join, and so visitor
        # rows (member_id NULL) — which are legitimately repeatable — are exempt.
        # Backstops the double-tap on Join: without it, two racing requests both
        # pass the "already in this event?" read and insert the member twice.
        Index(
            "uq_active_slot_partner",
            "slot_id", "member_id",
            unique=True,
            sqlite_where=text("withdrawn_at IS NULL AND member_id IS NOT NULL"),
            postgresql_where=text("withdrawn_at IS NULL AND member_id IS NOT NULL"),
        ),
    )

    def __repr__(self):
        return f"<SlotPartner slot={self.slot_id} member={self.member_id} type={self.partner_type}>"


class SlotOpponent(db.Model):
    __tablename__ = "slot_opponents"

    id = db.Column(db.Integer, primary_key=True)

    slot_id = db.Column(db.Integer, db.ForeignKey("slots.id"), nullable=False)
    member_id = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=False)

    # Records who performed the action — stored for audit; no permission is enforced.
    # Null when added by staff with no associated member record (e.g. admin).
    added_by_member_id = db.Column(db.Integer, db.ForeignKey("members.id"), nullable=True)

    added_at = db.Column(db.DateTime, nullable=False)

    # Null while still on the slot; set when the opponent is removed.
    # Rows are kept (soft-deleted) for audit purposes rather than hard-deleted.
    removed_at = db.Column(db.DateTime, nullable=True)

    # Relationships
    slot = db.relationship("Slot", back_populates="opponents")
    member = db.relationship("Member", foreign_keys=[member_id], back_populates="slot_opponents")
    added_by = db.relationship("Member", foreign_keys=[added_by_member_id])

    def __repr__(self):
        return f"<SlotOpponent slot={self.slot_id} member={self.member_id}>"


class BookingAudit(db.Model):
    """Permanent audit log of all booking-related actions."""
    __tablename__ = "booking_audit"

    id                = db.Column(db.Integer, primary_key=True)
    timestamp         = db.Column(db.DateTime, nullable=False)
    actor_member_id   = db.Column(db.Integer, db.ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
    actor_role        = db.Column(db.String(20), nullable=False)   # member/steward/admin/system
    action            = db.Column(db.String(30), nullable=False)   # book/edit/confirm/cancel/move/join/leave/add_opponent/remove_opponent
    slot_id           = db.Column(db.Integer, nullable=True)
    subject_member_id = db.Column(db.Integer, db.ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
    detail            = db.Column(db.String, nullable=True)

    actor   = db.relationship("Member", foreign_keys=[actor_member_id])
    subject = db.relationship("Member", foreign_keys=[subject_member_id])

    def __repr__(self):
        return f"<BookingAudit id={self.id} action={self.action} slot={self.slot_id}>"


class PinAttempt(db.Model):
    """Every steward PIN verification attempt, successful or not.

    Exists to throttle brute-force guessing of the 6-digit PIN, which is the
    entire credential on the kiosk path (no username). The counter must live in
    the database, not the session (an attacker simply discards the cookie) and
    not in memory (PythonAnywhere runs multiple workers, and a reload would
    reset it). Doubles as the audit trail for PIN use.

    steward_id is nullable: an attempt naming a steward that does not exist is
    still worth counting against the source IP.
    """
    __tablename__ = "pin_attempt"

    id         = db.Column(db.Integer, primary_key=True)
    steward_id = db.Column(db.Integer, db.ForeignKey("stewards.id", ondelete="SET NULL"), nullable=True)
    ip         = db.Column(db.String(45), nullable=True)   # 45 = max IPv6 text length
    created_at = db.Column(db.DateTime, nullable=False)    # UTC, written as aware (house convention)
    success    = db.Column(db.Boolean, nullable=False, default=False)

    __table_args__ = (
        db.Index("ix_pin_attempt_steward_created", "steward_id", "created_at"),
        db.Index("ix_pin_attempt_ip_created", "ip", "created_at"),
    )

    def __repr__(self):
        return f"<PinAttempt id={self.id} steward={self.steward_id} success={self.success}>"


class KioskPinAttempt(db.Model):
    """Every /kiosk/identify attempt that failed to identify somebody, plus the
    successes, for the same reason PinAttempt exists: the member's 6-digit kiosk
    PIN is the entire credential once a card number is known, and card numbers
    are printed on the membership card.

    Kept in a separate table from pin_attempt rather than sharing it with a
    nullable member_id, because the rows that matter most on both sides — an
    unknown steward id and an unknown card number — would both carry a NULL id
    and so could not be told apart when counting per-IP failures. Sharing would
    let a member mistyping their PIN push the club's one public IP towards the
    steward cooldown, taking out steward elevation for everyone.

    member_id is nullable: an attempt naming a card number that does not exist
    is still worth counting against the source IP, since walking card numbers
    through step 1 returns member names.

    🔑 member_id decides which attack a row belongs to, and the two are counted
    separately:
      member_id SET  -> about a member. success False is a wrong PIN, counted by
                        _kiosk_pin_failures_since() per member and per IP.
      member_id NULL -> about a card number, not a member. Both outcomes are
                        card probes, counted together by
                        _kiosk_card_probes_since(): success False is a number
                        that matched nobody, success True is one that resolved
                        and returned a name with no PIN presented.

    Probes are deliberately NOT failures. Counting them as failures would let
    anyone put a member into cooldown by typing their card number five times,
    and it would tell ordinary members they had made too many incorrect attempts
    when they had made none.
    """
    __tablename__ = "kiosk_pin_attempt"

    id         = db.Column(db.Integer, primary_key=True)
    member_id  = db.Column(db.Integer, db.ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
    ip         = db.Column(db.String(45), nullable=True)   # 45 = max IPv6 text length
    created_at = db.Column(db.DateTime, nullable=False)    # UTC, written as aware (house convention)
    success    = db.Column(db.Boolean, nullable=False, default=False)

    __table_args__ = (
        db.Index("ix_kiosk_pin_attempt_member_created", "member_id", "created_at"),
        db.Index("ix_kiosk_pin_attempt_ip_created", "ip", "created_at"),
    )

    def __repr__(self):
        return f"<KioskPinAttempt id={self.id} member={self.member_id} success={self.success}>"


class AuthCodeAttempt(db.Model):
    """Every activation/reset code entry attempt on /auth/enter-code, successful
    or not — the third sibling of PinAttempt and KioskPinAttempt, for the same
    reason: the 6-digit code is the entire emailed credential, so guesses must
    be counted in the database and throttled.

    Kept in its own table rather than sharing one of the others, for the reason
    KioskPinAttempt documents: per-IP failure counts must not cross-contaminate,
    or a member fumbling an activation code from the club's one public IP could
    push that IP towards the kiosk or steward cooldown.

    member_id is nullable: an attempt with no pending member in the session
    (stale session, or probing) is still worth counting against the source IP.
    """
    __tablename__ = "auth_code_attempt"

    id         = db.Column(db.Integer, primary_key=True)
    member_id  = db.Column(db.Integer, db.ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
    ip         = db.Column(db.String(45), nullable=True)   # 45 = max IPv6 text length
    created_at = db.Column(db.DateTime, nullable=False)    # UTC, written as aware (house convention)
    success    = db.Column(db.Boolean, nullable=False, default=False)

    __table_args__ = (
        db.Index("ix_auth_code_attempt_member_created", "member_id", "created_at"),
        db.Index("ix_auth_code_attempt_ip_created", "ip", "created_at"),
    )

    def __repr__(self):
        return f"<AuthCodeAttempt id={self.id} member={self.member_id} success={self.success}>"


class LoginAttempt(db.Model):
    """Every password login on /auth/login and every admin PIN entry on
    /staff/unlock, successful or not — the fourth sibling of the attempt
    tables, so that the password and the admin PIN are throttled the way the
    other credentials are.

    kind is "login" or "unlock", and every count filters on it: a member
    mistyping a password from the club's one IP must not count towards anything
    else. Its own table for the same reason as the other three.

    member_id is the member the login named, if any; is_admin is True when the
    email typed was the admin's (and on every unlock row). subject is a SHA-256
    of the email typed, member or not: the login limit counts failures per
    subject and source IP together, so guesses from one address never hold the
    owner out from another, and an unknown email cools down like a member's.
    """
    __tablename__ = "login_attempt"

    id         = db.Column(db.Integer, primary_key=True)
    kind       = db.Column(db.String(10), nullable=False)
    member_id  = db.Column(db.Integer, db.ForeignKey("members.id", ondelete="SET NULL"), nullable=True)
    is_admin   = db.Column(db.Boolean, nullable=False, default=False)
    ip         = db.Column(db.String(45), nullable=True)   # 45 = max IPv6 text length
    subject    = db.Column(db.String(64), nullable=True)   # sha256 hex of the email typed
    created_at = db.Column(db.DateTime, nullable=False)    # UTC, written as aware (house convention)
    success    = db.Column(db.Boolean, nullable=False, default=False)

    __table_args__ = (
        db.Index("ix_login_attempt_member_created", "member_id", "created_at"),
        db.Index("ix_login_attempt_kind_ip_created", "kind", "ip", "created_at"),
        db.Index("ix_login_attempt_kind_admin_created", "kind", "is_admin", "created_at"),
        db.Index("ix_login_attempt_kind_subject_ip_created", "kind", "subject", "ip", "created_at"),
    )

    def __repr__(self):
        return f"<LoginAttempt id={self.id} kind={self.kind} member={self.member_id} admin={self.is_admin} success={self.success}>"


class ClosedWeekMap(db.Model):
    """One dated shape of the club's normal week — which sessions are normally shut.

    The closures it describes are DERIVED, never written to slots: the grid shows
    Closed wherever the map in force matches, no exception opens the session, and
    no real slot occupies the cell. Nothing is materialised, so a batch upload
    that places a Friendly Match on a normally-shut Sunday needs no conflict
    logic — the slot simply exists and the slot always wins.

    A TIMELINE, in the SessionConfig idiom (models.py:268): a map governs every
    date from effective_from_date until the day before the next map starts, or
    indefinitely if nothing follows it. No types, no end dates, no precedence
    layer. A Christmas shutdown is therefore two maps — the shutdown shape, then
    the normal shape again in January.

    Maps that have already started are immutable (Edit and Delete are confined
    to future-dated ones), so last month's daily sheet reprints as it was and
    "change the week from here on" has one mechanism: add a map dated today.

    A map with NO cells closes nothing, which is exactly the map staged after a
    shutdown — and the reason this is a parent row rather than a flat table, where
    zero cells would be indistinguishable from no map at all.
    """
    __tablename__ = "closed_week_map"

    id = db.Column(db.Integer, primary_key=True)

    # The date from which this shape applies. Unique: two maps cannot start on
    # the same day, or "the latest one to have started" has no answer.
    effective_from_date = db.Column(db.Date, nullable=False, unique=True)

    # Optional label for the staff panel list, e.g. "Winter week", "Christmas shutdown".
    note = db.Column(db.String, nullable=False, default="")

    created_at = db.Column(db.DateTime, nullable=False)     # UTC, written as aware (house convention)
    created_by = db.Column(db.String, nullable=True)        # "admin" or a steward's name — no FK, admin has no record

    cells = db.relationship(
        "ClosedWeekCell",
        back_populates="map",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def __repr__(self):
        return f"<ClosedWeekMap from={self.effective_from_date} cells={len(self.cells)}>"


class ClosedWeekCell(db.Model):
    """One normally-CLOSED cell of a map: a weekday and a session time.

    Stores what is closed, not what is open — a map's cells are the closures.
    No rink: a session is shut because the building is shut and nobody is on
    duty, which is a property of the session, so it closes all eight rinks.

    weekday is 0-6 with Monday 0, matching date.weekday() so no conversion is
    ever needed. The numbering is INTERNAL: the staff panel grid, the seed file
    keys and the steward's guide all use day names.
    """
    __tablename__ = "closed_week_cell"

    id = db.Column(db.Integer, primary_key=True)
    map_id = db.Column(
        db.Integer,
        db.ForeignKey("closed_week_map.id", ondelete="CASCADE"),
        nullable=False,
    )

    weekday = db.Column(db.Integer, nullable=False)         # 0 = Monday ... 6 = Sunday
    session_time = db.Column(db.Integer, nullable=False)    # numeric start time, as Slot.session_time

    map = db.relationship("ClosedWeekMap", back_populates="cells")

    __table_args__ = (
        db.UniqueConstraint("map_id", "weekday", "session_time", name="uq_closed_week_cell"),
        db.Index("ix_closed_week_cell_map_weekday", "map_id", "weekday"),
    )

    def __repr__(self):
        return f"<ClosedWeekCell map={self.map_id} wd={self.weekday} st={self.session_time}>"


class ClosedWeekException(db.Model):
    """One dated session that the map would close but which is OPEN for booking.

    Sunday afternoon is normally shut; the club decides to open it for one week
    and members should be able to book roll-ups on any rink. That cannot be a
    slot — a closure materialises as a row, but an OPENING is the absence of one
    and there is nothing that can be written into slots meaning "free". Nor can
    it be a map: a map is a weekly shape, so opening one Sunday would open every
    following Sunday.

    The two mechanisms deliberately run one way each: one-off CLOSURES are closed
    slots (what the closed batch shrinks to), one-off OPENINGS are these rows. So
    there is never a question of which of the two shut a given cell.

    Whole session, not per rink, matching the map's own rink-less cells.

    Empty until Stage 5 of the build: it ships in the map's migration because a
    schema change on PythonAnywhere costs a maintenance window, and this way the
    feature is a code-only deploy when it is built.
    """
    __tablename__ = "closed_week_exception"

    id = db.Column(db.Integer, primary_key=True)

    date = db.Column(db.Date, nullable=False)
    session_time = db.Column(db.Integer, nullable=False)    # numeric start time, as Slot.session_time

    note = db.Column(db.String, nullable=False, default="")

    created_at = db.Column(db.DateTime, nullable=False)     # UTC, written as aware (house convention)
    created_by = db.Column(db.String, nullable=True)        # "admin" or a steward's name — no FK, admin has no record

    __table_args__ = (
        db.UniqueConstraint("date", "session_time", name="uq_closed_week_exception"),
        db.Index("ix_closed_week_exception_date", "date"),
    )

    def __repr__(self):
        return f"<ClosedWeekException {self.date} {self.session_time}>"
