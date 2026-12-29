"""Passwords: made, hashed and compared, with the standard library's scrypt."""
import base64
import hashlib
import hmac
import secrets
import threading

N, R, P = 2 ** 15, 8, 3           # about 32 MB and a third of a second each
MAX_MEMORY = 64 * 1024 * 1024     # with Python's own limit, scrypt refuses these parameters
SALT_BYTES, KEY_BYTES = 16, 32
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # without the ones that look alike

_one_at_a_time = threading.Lock()   # so that hashing never takes more than one CPU and 32 MB


def temporary():
    """A new password for someone who will choose their own: 16 characters in groups, about 79 bits."""
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(4))


def hashed(password):
    """What to store: scrypt$n$r$p$salt$key. The parameters stay with it, so they can be raised for new ones."""
    salt = secrets.token_bytes(SALT_BYTES)
    return "$".join(["scrypt", str(N), str(R), str(P), _text(salt), _text(_key(password, salt, N, R, P))])


def matches(password, stored):
    """Whether this is the password that hashed() was given."""
    _, n, r, p, salt, key = stored.split("$")
    return hmac.compare_digest(_key(password, base64.b64decode(salt), int(n), int(r), int(p)), base64.b64decode(key))


def _key(password, salt, n, r, p):
    with _one_at_a_time:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=MAX_MEMORY, dklen=KEY_BYTES)


def _text(raw):
    return base64.b64encode(raw).decode()
