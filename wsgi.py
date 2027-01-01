"""Point d'entrée WSGI (gunicorn) : initialise la base puis expose l'application."""

from app import app  # noqa: F401  (exposé à gunicorn)
from db import init_db

init_db()
