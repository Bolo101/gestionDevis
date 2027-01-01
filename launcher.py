"""Point d'entrée de la version exécutable (Windows portable)."""

import os
import threading
import urllib.request
import webbrowser

from waitress import serve

from app import app
from db import DB_PATH, init_db

PORT = int(os.environ.get("PORT", "8765"))
URL = f"http://127.0.0.1:{PORT}"


def deja_lancee():
    try:
        with urllib.request.urlopen(f"{URL}/healthz", timeout=1) as reponse:
            return reponse.read() == b"ok"
    except OSError:
        return False


def main():
    if deja_lancee():
        webbrowser.open(URL)
        return
    init_db()
    print(f"Gestion Devis : {URL}")
    print(f"Base de données : {DB_PATH}")
    print("Fermez cette fenêtre pour arrêter l'application.")
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(1.0, webbrowser.open, args=(URL,)).start()
    serve(app, host="127.0.0.1", port=PORT, threads=4)


if __name__ == "__main__":
    main()