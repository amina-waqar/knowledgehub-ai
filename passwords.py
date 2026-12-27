"""
Password rules and hashing.

Hashing: bcrypt only looks at the first 72 bytes of a password, so with plain
bcrypt two long passwords that share a prefix are the same password (the
installed bcrypt truncates silently; newer versions raise). New hashes therefore
use passlib's bcrypt_sha256, which hashes the whole password first. Hashes
already stored by plain bcrypt still verify. They are not rewritten on sign-in:
changing stored credentials is left to an explicit password change.

Rules apply when a password is chosen, never when one is checked, so existing
accounts are unaffected.
"""
from passlib.context import CryptContext

from config import settings

pwd_context = CryptContext(schemes=["bcrypt_sha256", "bcrypt"], default="bcrypt_sha256", deprecated=[])

# Checked for sign-in: long enough for any real password, short enough that a
# caller cannot make the server hash megabytes.
MAX_CHECKED_LENGTH = 1024

_COMMON = {
    "password", "password1", "password12", "password123", "passw0rd", "qwerty123", "qwertyuiop",
    "1234567890", "12345678910", "iloveyou12", "letmein123", "welcome123", "admin12345",
    "changeme123", "loglens123", "abc123456", "123456789a", "correcthorsebatterystaple",
}


# Very common bases that people extend with digits or symbols (password1234, Welcome!2024). Only a base
# followed by nothing but digits and symbols is refused, so a passphrase that merely contains a word is fine.
_COMMON_STEMS = {"password", "passw0rd", "qwerty", "qwertyuiop", "letmein", "welcome", "admin", "administrator",
                 "changeme", "iloveyou", "loglens", "abc", "monkey", "dragon", "football", "baseball", "master"}


def _is_common_stem(lowered: str) -> bool:
    stem = lowered.rstrip("0123456789!@#$%^&*._-+= ")
    if not stem:
        return len(lowered) >= 1 and lowered.strip("0123456789!@#$%^&*._-+= ") == ""  # digits and symbols only
    return stem in _COMMON_STEMS


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify(password: str, hashed: str) -> bool:
    if len(password) > MAX_CHECKED_LENGTH:
        return False
    try:
        return pwd_context.verify(password, hashed)
    except ValueError:
        return False


def requirements() -> list[str]:
    return [
        f"At least {settings.PASSWORD_MIN_LENGTH} characters (up to {settings.PASSWORD_MAX_LENGTH}).",
        "Not your username or the first part of your email address.",
        "Not a very common password or one repeated character.",
    ]


def problems(password: str, username: str = "", email: str = "") -> list[str]:
    found = []
    if len(password) < settings.PASSWORD_MIN_LENGTH:
        found.append(f"Use at least {settings.PASSWORD_MIN_LENGTH} characters.")
    if len(password) > settings.PASSWORD_MAX_LENGTH:
        found.append(f"Use at most {settings.PASSWORD_MAX_LENGTH} characters.")
    lowered = password.strip().lower()
    local = email.split("@", 1)[0].lower()
    if lowered and (lowered == username.strip().lower() or (local and lowered == local)):
        found.append("Do not use your username or email address as your password.")
    if lowered in _COMMON or _is_common_stem(lowered) or (password and len(set(password)) == 1):
        found.append("That password is too common. Choose something less guessable.")
    return found
