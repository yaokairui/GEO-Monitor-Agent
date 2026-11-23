"""Versioned target-brand alias matching for discovery metrics."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from core.evaluator import answer_body

_UNKNOWN_VERSION = "unknown"
_WORD_BOUNDARY = re.compile(r"[A-Za-z0-9_]")


@dataclass(frozen=True, slots=True)
class BrandAliasSet:
    """An immutable, explicitly versioned alias snapshot for one brand."""

    brand_id: str
    version: str
    aliases: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.brand_id, str) or not self.brand_id.strip():
            raise ValueError("brand_id must be a non-empty string")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("alias version must be a non-empty string")
        if self.version.strip().casefold() == _UNKNOWN_VERSION:
            raise ValueError("unknown is not a usable alias version")
        if isinstance(self.aliases, (str, bytes)) or not isinstance(
            self.aliases, Sequence
        ):
            raise TypeError("aliases must be a sequence of non-empty strings")

        normalized: list[str] = []
        seen: set[str] = set()
        for alias in self.aliases:
            if not isinstance(alias, str):
                raise TypeError("aliases must contain only strings")
            if not alias.strip():
                raise ValueError("aliases must be a sequence of non-empty strings")
            value = unicodedata.normalize("NFC", alias.strip())
            identity = value.casefold()
            if identity not in seen:
                normalized.append(value)
                seen.add(identity)
        if not normalized:
            raise ValueError("at least one alias is required")

        object.__setattr__(self, "brand_id", self.brand_id.strip())
        object.__setattr__(self, "version", self.version.strip())
        object.__setattr__(self, "aliases", tuple(normalized))


def matches_brand_mention(
    text: str | None,
    alias_set: BrandAliasSet,
    *,
    brand_id: str,
    alias_version: str,
) -> bool:
    """Match only this brand's aliases in the answer body.

    ASCII-letter aliases are case-insensitive and must not be embedded in a
    larger ASCII letter, digit, or underscore token. Chinese aliases use
    literal substring matching.
    """
    if not isinstance(alias_set, BrandAliasSet):
        raise TypeError("alias_set must be a versioned BrandAliasSet")
    if brand_id != alias_set.brand_id or alias_version != alias_set.version:
        raise ValueError(
            "alias snapshot does not match the requested brand and version"
        )

    body = unicodedata.normalize("NFC", answer_body(text))
    if not body:
        return False

    for alias in alias_set.aliases:
        if not any(char.isascii() and char.isalpha() for char in alias):
            if alias in body:
                return True
            continue

        prefix = r"(?<![A-Za-z0-9_])" if _WORD_BOUNDARY.search(alias[0]) else ""
        suffix = r"(?![A-Za-z0-9_])" if _WORD_BOUNDARY.search(alias[-1]) else ""
        pattern = re.compile(prefix + re.escape(alias) + suffix, re.IGNORECASE)
        if pattern.search(body):
            return True
    return False
