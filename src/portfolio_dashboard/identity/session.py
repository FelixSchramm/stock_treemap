"""Contracts for verified identities and provider-backed sessions."""

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """Issuer and subject authenticated by the adapter for its configured product.

    Email verification is separate from authentication of the principal.
    The web host decides permissions and any association with existing data.
    """

    issuer: str = field(repr=False)
    subject: str = field(repr=False)
    product_key: str
    email_verified: bool
    # Profile text for the owner's decision only: it is user-controlled and never identifies an account.
    email: str = field(default="", repr=False, compare=False)
    name: str = field(default="", repr=False, compare=False)


class SessionOperations(Protocol):
    """Provider session operations bound to one configured product and project."""

    def create_session(self, id_token: str, /) -> str | None:
        """Exchange a valid, recent token with verified email for an opaque session value.

        :param id_token: Provider token submitted for server-side verification.
        :return: Session value or None if the provider rejects the token.
        """
        ...

    def verify_session(self, session_value: str, /) -> VerifiedIdentity | None:
        """Return identity only after validating the session for this product and project.

        :param session_value: Opaque value extracted by the host from its session cookie.
        :return: Authenticated identity or None if the session cannot be verified.
        """
        ...
