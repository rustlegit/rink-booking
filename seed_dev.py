#!/usr/bin/env python3
# seed_dev.py — populate the development database with test data.
#
# Run from the repo root with the venv active:
#   python seed_dev.py
#
# Safe to re-run: clears existing data first so the result is always
# the same regardless of prior state. Do not use against production.
#
# Reference date: 2026-02-15 (set fake_today in config/dev.toml to match).
#
# What this script creates:
#
#   Infrastructure
#     - rinks (count from club_settings.toml [club] num_rinks)
#     - 1 session config record (effective 2026-02-15, standard club sessions)
#
#   Accounts
#     - 1 steward system account (Pat Steward — in stewards table, not members)
#     - 4 members (M001-M004 — in members table)
#
#   Competition types
#     - Loaded from config/competition_types.csv
#
#   Batch-imported slots (staff-created, seeded directly rather than via CSV upload)
#     - Bramley batch: 4 match dates x 2 rinks (rinks 3 and 4), double-session
#
#   Member-created slots (cannot be produced by batch upload)
#     - 1 rollup: 2026-02-18, session 1400, rink 1. Owner M001, max 6.
#         Partners: M002 (named at booking), M003 (joined later).
#     - 1 reserved: 2026-02-18, session 1130, rink 2. Owner M002, "+2 friends",
#         description "Practice".
#     - Ladder pool batch: 2026-02-20, session 930, rinks 5 and 6.
#         Rink 5: 0 joined. Rink 6: 2 joined (M001, M004).
#     - 1 provisional group (2 competition slots, status open):
#         Slot A: 2026-02-20, session 1400, rink 7. Owner M003.
#         Slot B: 2026-02-22, session 1400, rink 7. Owner M003.

import csv
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import create_app
from app.competition_types import load_competition_csv
from app.models import (
    db, Member, Steward, Rink, SessionConfig, Batch, Slot, SlotPartner,
    SlotGroup, CompetitionType,
)

# ---------------------------------------------------------------------------
# Reference date: 2026-02-15
# All slot dates are expressed relative to this so the dataset makes sense
# when fake_today is set to 2026-02-15 in config/dev.toml.
# ---------------------------------------------------------------------------

REF = date(2026, 2, 15)

# ---------------------------------------------------------------------------
# Bramley match data — hardcoded here rather than re-parsed from the CSV.
# The CSV parser is built in Phase 4; this seed script provides representative
# data only. Dates are absolute — these fixtures don't move.
# ---------------------------------------------------------------------------

BRAMLEY_ROWS = [
    {"date": date(2026, 2, 21), "opponent": "Riverside"},
    {"date": date(2026, 2, 28), "opponent": "Five Rivers"},
    {"date": date(2026, 3,  7), "opponent": "East Dorset"},
    {"date": date(2026, 3, 14), "opponent": "Victory"},
]
BRAMLEY_RINKS        = [3, 4]
BRAMLEY_SESSION_TIME = 930
BRAMLEY_IS_DOUBLE    = True

# ---------------------------------------------------------------------------
# Booking type snapshots — values copied from booking_types.toml.
# These represent the state of config at seed time. Real slots copy these
# values at booking time via application code; the seed script does it
# manually because it bypasses the booking flow.
# ---------------------------------------------------------------------------

MATCH_SNAPSHOT = {
    "booking_type_key":                          "match",
    "booking_type_display_name":                 "Club Match",
    "booking_type_background_colour":            "magenta",
    "booking_type_border_colour":                "#a03070",
    "booking_type_line1_source":                 "text",
    "booking_type_line2_source":                 "text",
    "booking_type_line3_source":                 "text",
    "booking_type_line2_style":                  "bold",
    "booking_type_line2_size":                   "13px",
    "booking_type_text_colour":                  "white",
    "booking_type_partner_entry":                "none",
    "booking_type_provisional_allowed":          False,
    "booking_type_joining_allowed":              False,
    "booking_type_has_owner":                    True,
    "booking_type_member_create_allowed":        False,
    "booking_type_member_create_only_when_full": False,
    "booking_type_can_trigger_reallocation":     True,
    "booking_type_reallocation_allowed":         False,
}

ROLLUP_SNAPSHOT = {
    "booking_type_key":                          "rollup",
    "booking_type_display_name":                 "Roll-up",
    "booking_type_background_colour":            "soft_yellow",
    "booking_type_border_colour":                "#d4c060",
    "booking_type_line1_source":                 "type_name",
    "booking_type_line2_source":                 "booker_name",
    "booking_type_line3_source":                 "none",
    "booking_type_text_colour":                  "black",
    "booking_type_partner_entry":                "optional",
    "booking_type_provisional_allowed":          False,
    "booking_type_joining_allowed":              True,
    "booking_type_has_owner":                    True,
    "booking_type_member_create_allowed":        True,
    "booking_type_member_create_only_when_full": False,
    "booking_type_can_trigger_reallocation":     False,
    "booking_type_reallocation_allowed":         False,
}

RESERVED_SNAPSHOT = {
    "booking_type_key":                          "reserved",
    "booking_type_display_name":                 "Reserved",
    "booking_type_background_colour":            "soft_yellow",
    "booking_type_border_colour":                "#d4c060",
    "booking_type_line1_source":                 "type_name",
    "booking_type_line2_source":                 "booker_name",
    "booking_type_line3_source":                 "booking_note",
    "booking_type_text_colour":                  "black",
    "booking_type_partner_entry":                "optional",
    "booking_type_provisional_allowed":          False,
    "booking_type_joining_allowed":              False,
    "booking_type_has_owner":                    True,
    "booking_type_member_create_allowed":        True,
    "booking_type_member_create_only_when_full": False,
    "booking_type_can_trigger_reallocation":     False,
    "booking_type_reallocation_allowed":         False,
}

LADDER_SNAPSHOT = {
    "booking_type_key":                          "ladder",
    "booking_type_display_name":                 "Ladder",
    "booking_type_background_colour":            "amber",
    "booking_type_border_colour":                "#c87400",
    "booking_type_line1_source":                 "type_name",
    "booking_type_line2_source":                 "pool_count",
    "booking_type_line3_source":                 "none",
    "booking_type_text_colour":                  "black",
    "booking_type_partner_entry":                "none",
    "booking_type_provisional_allowed":          False,
    "booking_type_joining_allowed":              False,
    "booking_type_has_owner":                    False,
    "booking_type_member_create_allowed":        False,
    "booking_type_member_create_only_when_full": False,
    "booking_type_can_trigger_reallocation":     False,
    "booking_type_reallocation_allowed":         False,
}

COMPETITION_SNAPSHOT = {
    "booking_type_key":                          "competition",
    "booking_type_display_name":                 "Competition",
    "booking_type_background_colour":            "sky_blue",
    "booking_type_border_colour":                "#669999",
    "booking_type_line1_source":                 "category",
    "booking_type_line2_source":                 "format",
    "booking_type_line3_source":                 "booker_name",
    "booking_type_line2_style":                  "bold",
    "booking_type_line2_size":                   "13px",
    "booking_type_text_colour":                  "white",
    "booking_type_partner_entry":                "required",
    "booking_type_provisional_allowed":          True,
    "booking_type_joining_allowed":              False,
    "booking_type_has_owner":                    True,
    "booking_type_member_create_allowed":        True,
    "booking_type_member_create_only_when_full": False,
    "booking_type_can_trigger_reallocation":     True,
    "booking_type_reallocation_allowed":         False,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Clear
# ---------------------------------------------------------------------------

def clear_data():
    """Delete all rows from all tables in dependency order."""
    db.session.execute(db.text("DELETE FROM booking_audit"))
    db.session.execute(db.text("DELETE FROM slot_opponents"))
    db.session.execute(db.text("DELETE FROM slot_partners"))
    db.session.execute(db.text("DELETE FROM slots"))
    db.session.execute(db.text("DELETE FROM slot_groups"))
    db.session.execute(db.text("DELETE FROM pending_uploads"))
    db.session.execute(db.text("DELETE FROM batches"))
    db.session.execute(db.text("DELETE FROM competition_types"))
    db.session.execute(db.text("DELETE FROM session_config"))
    db.session.execute(db.text("DELETE FROM stewards"))
    db.session.execute(db.text("DELETE FROM members"))
    db.session.execute(db.text("DELETE FROM rinks"))
    db.session.commit()
    print("Cleared existing data.")


# ---------------------------------------------------------------------------
# Infrastructure
# ---------------------------------------------------------------------------

def seed_rinks(num_rinks):
    rinks = [Rink(number=n, active=True) for n in range(1, num_rinks + 1)]
    db.session.add_all(rinks)
    db.session.commit()
    print(f"Created {len(rinks)} rinks.")
    return {r.number: r for r in rinks}


def seed_session_config(cfg):
    times = cfg["SETTINGS"]["session_times"]["times"]
    times_str = ",".join(str(t) for t in sorted(times))
    sc = SessionConfig(
        effective_from_date=date(2026, 2, 15),
        session_times=times_str,
    )
    db.session.add(sc)
    db.session.commit()
    print(f"Created session config: {times_str}")


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

def seed_steward(members):
    """Create a steward linked to a seeded member. Requires members to be committed first."""
    now = _now()
    # Find the member to promote to steward
    member = next((m for m in members if m.person_id == "M099"), None)
    if not member:
        print("Steward member M099 not found — skipping steward.")
        return None
    steward = Steward(
        member_id=member.id,
        name=member.name,
        email=member.email,
        active=True,
        created_at=now,
    )
    steward.set_pin("1234")
    db.session.add(steward)
    db.session.commit()
    print("Created 1 steward.")
    return steward


def seed_members():
    members = [
        Member(
            person_id="M001",
            name="Alice Green",
            email="alice@example.com",
            card_number="7001",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M002",
            name="Bob White",
            email="bob@example.com",
            card_number="7002",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M003",
            name="Carol Black",
            email="carol@example.com",
            card_number="7003",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M004",
            name="David Brown",
            email="david@example.com",
            card_number="7004",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M005",
            name="Edith Surname05",
            email="edith@example.com",
            card_number="7005",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M006",
            name="Fred Surname06",
            email="fred@example.com",
            card_number="7006",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M007",
            name="Grace Surname07",
            email="grace@example.com",
            card_number="7007",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M008",
            name="Harold Surname08",
            email="harold@example.com",
            card_number="7008",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M009",
            name="Imogen Surname09",
            email="imogen@example.com",
            card_number="7009",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M010",
            name="Jack Surname10",
            email="jack@example.com",
            card_number="7010",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M011",
            name="Kirsty Surname11",
            email="kirsty@example.com",
            card_number="7011",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M012",
            name="Liam Surname12",
            email="liam@example.com",
            card_number="7012",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M013",
            name="Mary Surname13",
            email="mary@example.com",
            card_number="7013",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M014",
            name="Nigel Surname14",
            email="nigel@example.com",
            card_number="7014",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M015",
            name="Olive Surname15",
            email="olive@example.com",
            card_number="7015",
            active=True,
            first_login_complete=True,
        ),
        Member(
            person_id="M016",
            name="Peter Surname16",
            email="peter@example.com",
            card_number="7016",
            active=True,
            first_login_complete=True,
        ),
        # M099 is the member who holds steward status in the dev seed.
        Member(
            person_id="M099",
            name="Pat Steward",
            email="pat@example.com",
            card_number="7099",
            active=True,
            first_login_complete=True,
        ),
    ]
    db.session.add_all(members)
    for m in members:
        m.set_password("devpass123")
    db.session.commit()
    print(f"Created {len(members)} members.")
    return {m.person_id: m for m in members}


# ---------------------------------------------------------------------------
# Competition types
# ---------------------------------------------------------------------------

def seed_competition_types():
    now = _now()
    rows = load_competition_csv()
    types = [
        CompetitionType(
            category=r["category"], format=r["format"], team_size=r["team_size"],
            sessions_required=r["sessions_required"], note=r["note"],
            created_at=now, active=True,
        )
        for r in rows
    ]
    db.session.add_all(types)
    db.session.commit()
    print(f"Created {len(types)} competition types.")


# ---------------------------------------------------------------------------
# Batch-imported slots: Bramley matches
# ---------------------------------------------------------------------------

def seed_bramley_batch(rinks):
    now = _now()
    batch = Batch(
        batch_id="Bramley",
        csv_file_datetime=datetime(2026, 2, 15, 9, 0, 0),
        uploaded_at=now,
        removed_at=None,
    )
    db.session.add(batch)
    db.session.flush()  # Populate batch.id before creating slots.

    # Session times for the reference date — second session after 930 is 1130.
    BRAMLEY_CONTINUATION_TIME = 1130

    slot_count = 0
    for row in BRAMLEY_ROWS:
        for rink_number in BRAMLEY_RINKS:
            primary = Slot(
                member_id=None,
                rink_id=rinks[rink_number].id,
                session_time=BRAMLEY_SESSION_TIME,
                date=row["date"],
                **MATCH_SNAPSHOT,
                created_by_role="staff",
                created_at=now,
                line1="County Mens",
                line2="Bramley Bowl",
                line3=row["opponent"],
                status="confirmed",
                is_double_session=True,
                num_sessions=2,
                is_double_continuation=False,
                batch_id=batch.id,
            )
            db.session.add(primary)
            db.session.flush()

            db.session.add(Slot(
                member_id=None,
                rink_id=rinks[rink_number].id,
                session_time=BRAMLEY_CONTINUATION_TIME,
                date=row["date"],
                **MATCH_SNAPSHOT,
                created_by_role="staff",
                created_at=now,
                line1=None,
                line2=None,
                line3=None,
                status="confirmed",
                is_double_session=False,
                is_double_continuation=True,
                primary_slot_id=primary.id,
                batch_id=batch.id,
            ))
            slot_count += 2

    db.session.commit()
    print(f"Created batch '{batch.batch_id}' with {slot_count} slots ({slot_count // 2} double-session pairs).")


# ---------------------------------------------------------------------------
# Member-created slots
# ---------------------------------------------------------------------------

def seed_member_slots(members, rinks):
    now = _now()

    # --- Rollup: 2026-02-18, 2pm, rink 1 ---
    # Owner: Alice. Max 6. Named partner Bob at booking; Carol joined later.
    rollup = Slot(
        member_id=members["M001"].id,
        rink_id=rinks[1].id,
        session_time=1400,
        date=date(2026, 2, 18),
        **ROLLUP_SNAPSHOT,
        created_by_role="member",
        created_at=now,
        status="confirmed",
        is_double_session=False,
        max_players=6,
        manually_closed=False,
    )
    db.session.add(rollup)
    db.session.flush()

    # Bob named at booking time (same timestamp as slot).
    db.session.add(SlotPartner(
        slot_id=rollup.id,
        member_id=members["M002"].id,
        partner_type="member",
        joined_at=now,
    ))
    # Carol joined later (slightly later timestamp to show the distinction).
    later = datetime(2026, 2, 15, 14, 30, 0, tzinfo=timezone.utc)
    db.session.add(SlotPartner(
        slot_id=rollup.id,
        member_id=members["M003"].id,
        partner_type="member",
        joined_at=later,
    ))

    db.session.commit()
    print("Created rollup slot with 2 partners.")

    # --- Reserved: 2026-02-18, 11:30am, rink 2 ---
    # Owner: Bob. Description "Practice". Informal "+2" not stored as partners
    # (partner_entry = optional means named partners are not required).
    reserved = Slot(
        member_id=members["M002"].id,
        rink_id=rinks[2].id,
        session_time=1130,
        date=date(2026, 2, 18),
        **RESERVED_SNAPSHOT,
        created_by_role="member",
        created_at=now,
        status="confirmed",
        is_double_session=False,
        line3="Practice",
    )
    db.session.add(reserved)
    db.session.commit()
    print("Created reserved slot.")

    # --- Ladder pool: 2026-02-20, 9:30am, rinks 5 and 6 ---
    # Staff-uploaded pool: 2 rinks, capacity 8 (4 per rink).
    # All participants are stored on the anchor slot (lowest id = rink 5).
    ladder_batch = Batch(
        batch_id="Ladder-Feb2026",
        csv_file_datetime=datetime(2026, 2, 15, 10, 0, 0),
        uploaded_at=now,
        removed_at=None,
    )
    db.session.add(ladder_batch)
    db.session.flush()

    ladder_anchor = Slot(
        member_id=None,
        rink_id=rinks[5].id,
        session_time=930,
        date=date(2026, 2, 20),
        **LADDER_SNAPSHOT,
        created_by_role="staff",
        created_at=now,
        status="confirmed",
        is_double_session=False,
        batch_id=ladder_batch.id,
        auto_allocated=False,
    )
    db.session.add(ladder_anchor)

    ladder_slot2 = Slot(
        member_id=None,
        rink_id=rinks[6].id,
        session_time=930,
        date=date(2026, 2, 20),
        **LADDER_SNAPSHOT,
        created_by_role="staff",
        created_at=now,
        status="confirmed",
        is_double_session=False,
        batch_id=ladder_batch.id,
        auto_allocated=False,
    )
    db.session.add(ladder_slot2)
    db.session.flush()

    # 2 participants stored on anchor slot
    db.session.add(SlotPartner(
        slot_id=ladder_anchor.id,
        member_id=members["M001"].id,
        partner_type="member",
        joined_at=now,
    ))
    db.session.add(SlotPartner(
        slot_id=ladder_anchor.id,
        member_id=members["M004"].id,
        partner_type="member",
        joined_at=now,
    ))

    db.session.commit()
    print("Created ladder pool batch (2 rinks, 2 participants).")

    # --- Provisional group: Carol, 2 competition slots across adjacent dates ---
    # Slot A: 2026-02-20, 2pm, rink 7. Slot B: 2026-02-22, 2pm, rink 7.
    # Carol intends to confirm one and release the other.
    group = SlotGroup(
        description="Club Mens Singles semi-final",
        status="open",
        expires_at=datetime(2026, 2, 19, 18, 0, 0, tzinfo=timezone.utc),
        created_by=members["M003"].id,
    )
    db.session.add(group)
    db.session.flush()

    for slot_date in [date(2026, 2, 20), date(2026, 2, 22)]:
        db.session.add(Slot(
            member_id=members["M003"].id,
            rink_id=rinks[7].id,
            session_time=1400,
            date=slot_date,
            **COMPETITION_SNAPSHOT,
            created_by_role="member",
            created_at=now,
            status="provisional",
            is_double_session=False,
            competition_category="Club Mens",
            competition_format="Singles",
            slot_group_id=group.id,
        ))

    db.session.commit()
    print("Created provisional group with 2 competition slots.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    app = create_app()
    with app.app_context():
        cfg = app.config["APP_CONFIG"]
        clear_data()
        rinks = seed_rinks(cfg["NUM_RINKS"])
        seed_session_config(cfg)
        members = seed_members()
        seed_steward(list(members.values()))
        seed_competition_types()
        seed_bramley_batch(rinks)
        seed_member_slots(members, rinks)
        print("Seed complete.")


if __name__ == "__main__":
    main()
