"""Shared Flask extensions (single instances, imported everywhere)."""
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
