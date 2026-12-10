"""Entry point for hosting services (PythonAnywhere, Render, gunicorn ...).

    gunicorn wsgi:app                      (Render / any Linux server)
    from wsgi import app as application    (PythonAnywhere WSGI file)
"""
import database

database.init_db()                          # creates / upgrades the database on start-up (safe to repeat)

from app import app  # noqa: E402,F401
