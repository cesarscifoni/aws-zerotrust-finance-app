from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from waitress import serve

from app import DEFAULT_DATA_DIR, app


def configure_silent_logging() -> None:
    """No modo --noconsole (Windows GUI), sys.stdout/stderr são None; redireciona para app.log."""
    if sys.stdout is None or sys.stderr is None:
        log_path = Path(DEFAULT_DATA_DIR) / "app.log"
        try:
            log_file = log_path.open("w", encoding="utf-8", buffering=1)
            if sys.stdout is None:
                sys.stdout = log_file
            if sys.stderr is None:
                sys.stderr = log_file
        except OSError:
            pass


def find_running_instance(preferred: int = 5000, max_tries: int = 6) -> str | None:
    """Evita abrir instâncias duplicadas se o app já estiver rodando em segundo plano."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in range(preferred, preferred + max_tries):
        url = f"http://127.0.0.1:{port}"
        try:
            with opener.open(f"{url}/api/health", timeout=0.25) as resp:
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if payload.get("app") == "controle-financeiro":
                        return url
        except Exception:
            continue
    return None


def find_available_port(preferred: int = 5000, max_tries: int = 30) -> int:
    for port in range(preferred, preferred + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def open_browser_later(url: str) -> None:
    time.sleep(0.75)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main() -> None:
    configure_silent_logging()

    # Se já existe uma instância aberta em segundo plano, apenas abre no navegador e encerra
    existing_url = find_running_instance(5000)
    if existing_url:
        try:
            webbrowser.open(existing_url)
        except Exception:
            pass
        return

    host = "127.0.0.1"
    port = find_available_port(5000)
    url = f"http://{host}:{port}"

    app.config["ENABLE_SHUTDOWN"] = True

    print("=" * 64)
    print("  CONTROLE FINANCEIRO LOCAL (PORTÁTIL)")
    print("=" * 64)
    print(f"  Endereço local : {url}")
    print(f"  Pasta de dados : {DEFAULT_DATA_DIR}")
    print("  Segurança      : Somente 127.0.0.1 (invisível na rede)")
    print("  Modo silencioso: Sem janela de CMD (encerre pelo botão no app)")
    print("=" * 64)

    threading.Thread(target=open_browser_later, args=(url,), daemon=True).start()
    serve(app, host=host, port=port, threads=4)


if __name__ == "__main__":
    main()
