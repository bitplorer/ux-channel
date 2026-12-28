"""Production refuses a secret that can be guessed, and says how to make a good one."""
from __future__ import annotations

import secrets

import pytest

from ux_channel import ChannelConfig
from ux_channel.host.config import weak_secret

GUESSABLE = {
    "one letter": "a" * 48,
    "few letters": "aaaaaaaabbbbbbbbccccccccddddddddeeeeeeee",
    "a word again and again": "change-me" * 5,
    "cut off in the middle": ("change-me-" * 5)[:47],
    "a long pattern twice": "0123456789abcdefghijklmnopqrs" * 2,
    "too short": "Zr8-kQ2vX_1mB7tLw5",
}


@pytest.mark.parametrize("secret", GUESSABLE.values(), ids=GUESSABLE)
def test_production_refuses_a_guessable_secret(secret):
    with pytest.raises(ValueError, match=r"secrets\.token_urlsafe\(48\)") as refused:
        ChannelConfig.production(secret, allow_memory_stores=True)
    assert secret not in str(refused.value)


@pytest.mark.parametrize("secret", GUESSABLE.values(), ids=GUESSABLE)
def test_development_takes_it(secret):
    assert ChannelConfig.development(secret).secret == secret


@pytest.mark.parametrize("cek", ["off", "adapt"])
def test_production_does_not_keep_a_guessable_one_valid(cek):
    new, old, weak = secrets.token_urlsafe(48), secrets.token_urlsafe(48), "a" * 48
    make = lambda *previous: ChannelConfig.production(  # noqa: E731
        new, cek=cek, allow_memory_stores=True, previous_secrets=previous
    )
    assert make(old).previous_secrets == (old,)
    with pytest.raises(ValueError, match="previous_secrets.*take it out") as refused:
        make(old, weak)
    assert weak not in str(refused.value) and old not in str(refused.value)


def test_random_secrets_pass():
    for _ in range(2000):
        for secret in (secrets.token_urlsafe(24), secrets.token_urlsafe(48), secrets.token_hex(16), secrets.token_hex(48)):
            assert not weak_secret(secret), secret


def test_first_and_last_letter_may_be_the_same():
    secret = "Zr8-kQ2vX_1mB7tLw5cN9pYd3hJf6gSZ"
    assert len(secret) == 32 and not weak_secret(secret)