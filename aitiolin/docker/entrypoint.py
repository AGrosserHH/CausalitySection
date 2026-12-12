"""Container start-up for the aitiolin backend.

Usage: entrypoint.py serve            apply migrations, then run the API server (default)
       entrypoint.py purge            remove expired sessions once an hour
       entrypoint.py manage <args>    run one manage.py command, for example
                                      "manage recover_locks --workers-stopped"

Written in Python rather than shell so a Windows checkout with CRLF line endings
still starts inside the Linux container.
"""
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

data_dir = Path(os.environ.get("AITIOLIN_DATA_DIR", "/data"))
data_dir.mkdir(parents=True, exist_ok=True)

if not os.environ.get("DJANGO_SECRET_KEY"):
    # One key per installation: generated on first start and kept with the data, so it
    # is never baked into the image or shared between installations. settings.py reads
    # this file, so the server and any manage.py command use the same key.
    key_file = data_dir / "secret_key"
    if not key_file.exists() or not key_file.read_text().strip():
        key_file.write_text(secrets.token_urlsafe(64))
        key_file.chmod(0o600)

role = sys.argv[1] if len(sys.argv) > 1 else "serve"

if role == "manage":
    os.execvp(sys.executable, [sys.executable, "manage.py", *sys.argv[2:]])

if role == "purge":
    # Expired sessions lose API access immediately; this removes their files and rows.
    while True:
        subprocess.run([sys.executable, "manage.py", "purge_sessions"], check=False)
        time.sleep(3600)

if role != "serve":
    sys.exit(f"Unknown role {role!r}; use 'serve', 'purge' or 'manage <command>'.")

subprocess.run([sys.executable, "manage.py", "migrate", "--noinput"], check=True)
# One process with threads, like the development server: analyses share the SQLite
# database and the workspace locks. The long timeout covers robustness runs.
os.execvp("gunicorn", [
    "gunicorn", "causal_project.wsgi:application",
    "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "--timeout", "600",
])
