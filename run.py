"""
Entry point.

Run from the project root:
    python run.py          -> http://127.0.0.1:5000

Host / port can be overridden with HOST / PORT environment variables.
"""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_ENV", "development") != "production"
    app.run(host=host, port=port, debug=debug)
