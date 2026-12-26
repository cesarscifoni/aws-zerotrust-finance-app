from __future__ import annotations

import os

from waitress import serve

from app import create_app

application = create_app()

if __name__ == "__main__":
    host = os.environ.get("BIND_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "5000"))
    threads = int(os.environ.get("WAITRESS_THREADS", "4"))
    serve(application, host=host, port=port, threads=threads)
