"""Pipeline: ingest a messy data pack into the SQLite store, and erase a person from it.

Only this package may read `people.full_name` and `raw_records.raw_text` (SPEC section 5).
"""
