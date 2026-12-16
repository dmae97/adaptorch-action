"""Retired BYOK provider-credential boundary (fail-closed) and safe error text."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

BYOK_REMOVED_REASON: Final = "byok_removed"
BYOK_REMOVED_DETAIL: Final = (
    "byok_removed: Per-request Bring-Your-Own-Key (BYOK) provider credentials are disabled. "
    "Omit provider inputs; use keyless local PESCO-LITE mode or hosted AdaptOrch runs with api-key only."
)


@dataclass(frozen=True, slots=True)
class ProviderCredential:
    """Retired DTO retained only for type compatibility; instantiation fails closed."""

    provider: str
    model: str
    api_key: str = field(repr=False)
    auth_type: str | None = None
    account_id: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        raise ValueError(BYOK_REMOVED_DETAIL)

    @property
    def headers(self) -> Mapping[str, str]:
        raise ValueError(BYOK_REMOVED_DETAIL)


def sanitize_error(value: str, secrets: tuple[str, ...], limit: int) -> str:
    """Redact non-empty credentials before removing controls and truncating."""
    ordered_secrets = sorted({s for s in secrets if s}, key=len, reverse=True)
    redacted = value
    for secret in ordered_secrets:
        redacted = redacted.replace(secret, "[redacted]")
    printable = "".join(char if char.isprintable() else " " for char in redacted)
    for secret in ordered_secrets:
        printable = printable.replace(secret, "[redacted]")
    return printable[:limit]
