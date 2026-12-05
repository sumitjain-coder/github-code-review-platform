"""
DATABASE SETUP
---------------
This creates the single shared "db" object that our models.py file
and app.py will both use. Keeping this separate avoids a common
Flask/SQLAlchemy tangle called "circular imports."
"""

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text

db = SQLAlchemy()


def ensure_schema():
    """
    db.create_all() only creates MISSING tables; it never adds columns to
    tables that already exist. Phase 7a added reviews.scope_json, so we add
    it here if an older database doesn't have it yet. Real projects use a
    migration tool (Alembic / Flask-Migrate) for this. Call inside an app context.
    """
    existing = {col["name"] for col in inspect(db.engine).get_columns("reviews")}
    if "scope_json" not in existing:
        with db.engine.begin() as connection:
            connection.execute(text("ALTER TABLE reviews ADD COLUMN scope_json TEXT NULL"))
        print(">> Database updated: added column reviews.scope_json")
