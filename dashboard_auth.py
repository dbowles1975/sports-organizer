"""Password verification and short-lived dashboard sessions."""
import getpass
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import deque
from http.cookies import CookieError, SimpleCookie


SESSION_AGE = 8 * 60 * 60


def password_digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)


class DashboardAuth:
    def __init__(self, username, password_hash):
        self.username = username.encode()
        self.credentials = None
        if username or password_hash:
            match = re.fullmatch(r"scrypt:([0-9a-f]{32}):([0-9a-f]{128})", password_hash)
            if not username or not match:
                raise ValueError("Set DASHBOARD_USERNAME and a valid DASHBOARD_PASSWORD_HASH together")
            self.credentials = tuple(bytes.fromhex(value) for value in match.groups())
        self.sessions = {}
        self.attempts = deque()
        self.lock = threading.Lock()

    def login(self, username, password):
        if not self.credentials:
            return 503, {"error": "Configure the dashboard username and password hash in the stack"}, None
        if not isinstance(username, str) or not isinstance(password, str) or len(password) > 1024:
            return 400, {"error": "Invalid sign-in form"}, None
        with self.lock:
            now = time.monotonic()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 8:
                return 429, {"error": "Too many attempts. Try again in a minute."}, None
            salt, digest = self.credentials
            valid = hmac.compare_digest(password_digest(password, salt), digest)
            if not (valid and hmac.compare_digest(username.encode(), self.username)):
                self.attempts.append(now)
                return 401, {"error": "Incorrect username or password"}, None
            self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
            if len(self.sessions) >= 128:
                self.sessions.pop(next(iter(self.sessions)))
            key, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.sessions[key] = csrf, now + SESSION_AGE
        return 200, {"csrf": csrf}, self.cookie(key, SESSION_AGE)

    @staticmethod
    def cookie(key, age):
        return f"__Host-so_session={key}; Path=/; Max-Age={age}; Secure; HttpOnly; SameSite=Strict"

    def session(self, raw_cookie):
        try:
            cookie = SimpleCookie(raw_cookie).get("__Host-so_session")
        except CookieError:
            return "", ""
        key = cookie.value if cookie else ""
        with self.lock:
            value = self.sessions.get(key)
            if value and value[1] > time.monotonic():
                return key, value[0]
        return "", ""

    def logout(self, key):
        with self.lock:
            self.sessions.pop(key, None)
        return self.cookie("", 0)


if __name__ == "__main__":
    password = getpass.getpass("Dashboard password: ")
    if len(password) < 12 or password != getpass.getpass("Confirm dashboard password: "):
        raise SystemExit("Use at least 12 characters and enter the same password twice.")
    salt = secrets.token_bytes(16)
    print(f"scrypt:{salt.hex()}:{password_digest(password, salt).hex()}")
