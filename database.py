"""
DATABASE SETUP
---------------
This creates the single shared "db" object that our models.py file
and app.py will both use. Keeping this separate avoids a common
Flask/SQLAlchemy tangle called "circular imports."
"""

import logging

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text

db = SQLAlchemy()
log = logging.getLogger("veriflow.database")


def ensure_schema():
    """
    db.create_all() only creates MISSING tables; it never adds columns to
    tables that already exist. Phases 7a/7b added reviews.scope_json and
    reviews.impact_json, so we add them here if an older database lacks them. Real projects use a
    migration tool (Alembic / Flask-Migrate) for this. Call inside an app context.
    """
    new_columns = {"scope_json": "TEXT NULL", "impact_json": "TEXT NULL"}
    existing = {col["name"] for col in inspect(db.engine).get_columns("reviews")}
    for column, definition in new_columns.items():
        if column not in existing:
            with db.engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE reviews ADD COLUMN {column} {definition}"))
            log.info("database updated: added column reviews.%s", column)
