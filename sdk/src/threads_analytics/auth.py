"""Where the access token comes from, and how it is kept out of text."""

from __future__ import annotations

import os
import re
from typing import Protocol, runtime_checkable
from urllib.parse import quote, quote_plus

from pydantic import SecretStr

from .errors import TokenError

DEFAULT_TOKEN_VARIABLE = "THREADS_API_KEY"  # noqa: S105 - a variable name, not a token

_LONGEST_NAME = 64
"""Tokens are longer than this, and names of variables are not."""

_REDACTED = "[token]"
_TOKEN_PARAMETER = re.compile(r"((?:access|input)_token(?:=|%3D))[^&\s\"'<>\\]+", re.IGNORECASE)


@runtime_checkable
class TokenProvider(Protocol):
    """Supplies the token for each request. Implement this to use a secret manager."""

    def get_token(self) -> SecretStr: ...


class StaticToken:
    """A token passed in code."""

    def __init__(self, token: str | SecretStr) -> None:
        self._token = _checked(token, "The access token")

    def get_token(self) -> SecretStr:
        return self._token


class EnvToken:
    """A token read from an environment variable at the time of each request."""

    def __init__(self, variable: str = DEFAULT_TOKEN_VARIABLE) -> None:
        if len(variable) > _LONGEST_NAME:  # don't keep or repeat it
            raise TokenError(
                "The name of the environment variable is too long. If it is the token itself, "
                f"put the token in {DEFAULT_TOKEN_VARIABLE} instead."
            )
        self.variable = variable

    def get_token(self) -> SecretStr:
        value = SecretStr(os.environ.get(self.variable, ""))
        if not value.get_secret_value().strip():
            raise TokenError(f"The environment variable {self.variable} is not set.")
        return _checked(value, f"The token in {self.variable}")


def _checked(token: str | SecretStr, name: str) -> SecretStr:
    secret = token if isinstance(token, SecretStr) else SecretStr(token)
    cleaned = SecretStr(secret.get_secret_value().strip())
    if not cleaned.get_secret_value():
        raise TokenError(f"{name} is empty.")
    if not re.fullmatch(r"[\x21-\x7e]+", cleaned.get_secret_value()):
        raise TokenError(f"{name} contains spaces or characters that no token has.")
    return cleaned


def redact(text: str, token: SecretStr) -> str:
    """Remove the token, plain or URL-encoded, and any other token in a URL."""
    secret = token.get_secret_value()
    for form in {secret, quote(secret, safe=""), quote_plus(secret)}:
        text = text.replace(form, _REDACTED)
    return _TOKEN_PARAMETER.sub(rf"\1{_REDACTED}", text)
