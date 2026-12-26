from __future__ import annotations

import getpass
import hmac
import threading
import time
from collections import deque
from dataclasses import dataclass

from werkzeug.security import check_password_hash, generate_password_hash

MAX_FAILED_ATTEMPTS = 6
WINDOW_SECONDS = 300  # 5 minutos


@dataclass(frozen=True)
class AuthConfig:
    enabled: bool
    username: str
    password_hash: str


class LoginRateLimiter:
    """Rate limiter simples em memória contra força bruta na tela de login."""

    def __init__(self, max_attempts: int = MAX_FAILED_ATTEMPTS, window_seconds: int = WINDOW_SECONDS) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures.setdefault(key, deque())
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def is_blocked(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            return len(self._prune(key, now)) >= self.max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune(key, now).append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def hash_password(plain_password: str) -> str:
    return generate_password_hash(plain_password, method="pbkdf2:sha256:600000")


def verify_credentials(cfg: AuthConfig, provided_user: str, provided_password: str) -> bool:
    if not cfg.enabled:
        return True
    user_ok = hmac.compare_digest(provided_user.strip(), cfg.username)
    pass_ok = check_password_hash(cfg.password_hash, provided_password or "")
    return user_ok and pass_ok


if __name__ == "__main__":
    print("Gerador de hash PBKDF2-SHA256 para APP_AUTH_PASSWORD_HASH (AWS)")
    pwd = getpass.getpass("Digite a senha desejada: ")
    confirm = getpass.getpass("Confirme a senha: ")
    if not pwd or pwd != confirm:
        raise SystemExit("As senhas não conferem ou estão vazias.")
    print("\nCole o valor abaixo no terraform.tfvars (app_auth_password_hash):\n")
    print(hash_password(pwd))
