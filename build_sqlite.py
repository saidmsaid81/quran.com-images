#!/usr/bin/env python3
"""Build a lightweight SQLite database from quran.com-images MySQL dumps."""

import os
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SQL_DUMP = ROOT / "sql" / "02-database.sql"
SQL_PATCH = ROOT / "sql" / "03-basmallah-shaddah.sql"
DB_PATH = ROOT / "quran_glyphs.sqlite"

NEEDED_TABLES = {"glyph_type", "glyph", "glyph_page_line", "glyph_ayah"}

SCHEMA = """
DROP TABLE IF EXISTS glyph_type;
DROP TABLE IF EXISTS glyph;
DROP TABLE IF EXISTS glyph_page_line;
DROP TABLE IF EXISTS glyph_ayah;

CREATE TABLE glyph_type (
    glyph_type_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    parent_id INTEGER
);

CREATE TABLE glyph (
    glyph_id INTEGER PRIMARY KEY,
    font_file TEXT NOT NULL,
    glyph_code INTEGER NOT NULL,
    page_number INTEGER NOT NULL,
    glyph_type_id INTEGER,
    glyph_type_meta INTEGER,
    description TEXT
);

CREATE TABLE glyph_page_line (
    glyph_page_line_id INTEGER PRIMARY KEY,
    glyph_id INTEGER NOT NULL,
    page_number INTEGER NOT NULL,
    line_number INTEGER NOT NULL,
    position INTEGER NOT NULL,
    line_type TEXT
);

CREATE TABLE glyph_ayah (
    glyph_ayah_id INTEGER PRIMARY KEY,
    glyph_id INTEGER NOT NULL,
    sura_number INTEGER NOT NULL,
    ayah_number INTEGER NOT NULL,
    position INTEGER NOT NULL
);

CREATE INDEX idx_gpl_page ON glyph_page_line(page_number, line_number, position);
CREATE INDEX idx_ga_glyph ON glyph_ayah(glyph_id);
CREATE INDEX idx_glyph_type ON glyph(glyph_type_id);
"""


def main():
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)

    insert_re = re.compile(r"^INSERT INTO `([^`]+)` VALUES ")
    inserted = {t: 0 for t in NEEDED_TABLES}

    with SQL_DUMP.open("r", encoding="utf-8") as f:
        for line in f:
            m = insert_re.match(line)
            if not m:
                continue
            table = m.group(1)
            if table not in NEEDED_TABLES:
                continue
            # Convert MySQL escapes (\') to SQLite ('') if any exist in these tables
            stmt = line.replace("\\'", "''")
            conn.execute(stmt)
            inserted[table] += 1

    # Apply basmallah shaddah patch
    patch_sql = SQL_PATCH.read_text(encoding="utf-8")
    conn.executescript(patch_sql)
    conn.commit()

    for table in sorted(NEEDED_TABLES):
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"{table}: {count} rows")

    conn.close()
    print(f"Built {DB_PATH}")


if __name__ == "__main__":
    main()
