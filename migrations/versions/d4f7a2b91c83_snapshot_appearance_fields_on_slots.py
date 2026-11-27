"""snapshot appearance fields on slots

Add line_source / line_style / line_size / border_colour columns to slots so
that the rink-card appearance is frozen at slot creation time and a later
change to booking_types.toml cannot retroactively alter existing slots.

Existing rows are backfilled from the snapshot of booking_types.toml below.

Revision ID: d4f7a2b91c83
Revises: 3b6d91d8dd9a
Create Date: 2026-05-31

"""
from alembic import op
import sqlalchemy as sa


revision = 'd4f7a2b91c83'
down_revision = '3b6d91d8dd9a'
branch_labels = None
depends_on = None


# Snapshot of booking_types.toml appearance values at the time this migration
# was authored. Backfill is reproducible and independent of future TOML edits.
APPEARANCE = {
    "competition":    ("#669999", "category",  "format",       "booker_name",  "",       "bold", "",  "",     "13px", ""),
    "match":          ("#a03070", "text",      "text",         "text",         "",       "bold", "",  "",     "13px", ""),
    "league":         ("#669999", "text",      "text",         "text",         "italic", "",     "",  "",     "",     ""),
    "mixed_drive":    ("#5a2a8a", "text",      "none",         "none",         "",       "",     "",  "",     "",     ""),
    "friendly_match": ("#a03070", "text",      "text",         "none",         "",       "",     "",  "",     "",     ""),
    "other":          ("#a03070", "text",      "text",         "text",         "",       "",     "",  "",     "",     ""),
    "ladder":         ("#c87400", "type_name", "pool_count",   "none",         "",       "",     "",  "",     "",     ""),
    "rollup":         ("#d4c060", "type_name", "booker_name",  "none",         "",       "",     "",  "",     "",     ""),
    "reserved":       ("#d4c060", "type_name", "booker_name",  "booking_note", "",       "",     "",  "",     "",     ""),
    "closed":         ("#cccccc", "type_name", "none",         "none",         "",       "",     "",  "",     "",     ""),
}

# (column name, default for unknown booking_type_key)
COLUMNS = [
    ("booking_type_border_colour", "#666"),
    ("booking_type_line1_source",  "type_name"),
    ("booking_type_line2_source",  "none"),
    ("booking_type_line3_source",  "none"),
    ("booking_type_line1_style",   ""),
    ("booking_type_line2_style",   ""),
    ("booking_type_line3_style",   ""),
    ("booking_type_line1_size",    ""),
    ("booking_type_line2_size",    ""),
    ("booking_type_line3_size",    ""),
]


def upgrade():
    bind = op.get_bind()
    existing = {row[1] for row in bind.execute(sa.text("PRAGMA table_info('slots')")).fetchall()}
    for col, default in COLUMNS:
        if col not in existing:
            op.execute(
                f"ALTER TABLE slots ADD COLUMN {col} VARCHAR NOT NULL DEFAULT '{default}'"
            )

    col_names = [c for c, _ in COLUMNS]
    update_sql = sa.text(
        f"UPDATE slots SET {', '.join(f'{c} = :{c}' for c in col_names)} "
        f"WHERE booking_type_key = :key"
    )
    for key, vals in APPEARANCE.items():
        params = dict(zip(col_names, vals))
        params["key"] = key
        bind.execute(update_sql, params)


def downgrade():
    with op.batch_alter_table('slots') as batch:
        for col, _ in COLUMNS:
            batch.drop_column(col)
