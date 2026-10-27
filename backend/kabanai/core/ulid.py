"""ULID primary keys, stored as TEXT (docs/03-notes).

26 Crockford-base32 characters: 48 bits of millisecond timestamp followed by
80 random bits, so text ordering matches creation order.
"""

from __future__ import annotations

import os
import time

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID_LENGTH = 26
TIMESTAMP_BYTES = 6
RANDOM_BYTES = 10
NANOSECONDS_PER_MILLISECOND = 10**6


def encode(value: int, length: int = ULID_LENGTH) -> str:
    chars: list[str] = []
    for _ in range(length):
        chars.append(CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_ulid() -> str:
    stamp = time.time_ns() // NANOSECONDS_PER_MILLISECOND
    payload = stamp.to_bytes(TIMESTAMP_BYTES, "big") + os.urandom(RANDOM_BYTES)
    return encode(int.from_bytes(payload, "big"), ULID_LENGTH)
