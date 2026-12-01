"""Password hashing with Argon2 (via pwdlib).

We never store a password, only a slow, salted hash of it. Argon2 is the current recommendation
(winner of the Password Hashing Competition, and OWASP's first choice): it is deliberately slow
and memory-hungry, so guessing passwords from a stolen database costs an attacker a lot.

The hash string carries its own salt and settings ("$argon2id$v=19$m=65536,t=3,p=4$..."), so
when the recommended settings change, `verify_and_update` hands back a new hash to store.
"""

from pwdlib import PasswordHash

_hasher = PasswordHash.recommended()

# A real hash of a random string, checked against when the username doesn't exist, so a wrong
# username takes as long as a wrong password. Otherwise response time would tell an attacker
# which usernames are real.
_DUMMY_HASH = _hasher.hash("not-a-real-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if password_hash is None:
        _hasher.verify(password, _DUMMY_HASH)
        return False
    return _hasher.verify(password, password_hash)
