"""Authentication, session, membership, and audit service (Stage 24).

Single home for identity operations so route handlers never implement
security logic themselves:

- user provisioning (bootstrap first owner, member add by admins);
- password verification (PBKDF2-HMAC-SHA256, constant-time, no enumeration);
- opaque server-side sessions (token hashes only, expiry, revocation);
- brute-force protection (per-email failure window → RateLimitedError);
- membership & role changes with last-owner protection;
- security audit events (operational metadata only — never credentials).

Error contract (mapped to HTTP by app/api/auth.py, never here):

- InvalidCredentialsError → 401, generic message for unknown email, wrong
  password, disabled account, expired/revoked session alike;
- RateLimitedError → 429;
- BootstrapClosedError → 403 (first owner already exists);
- OrganisationRequiredError / NotAMemberError → 403;
- LastOwnerError → 409 (refusing to leave an org ownerless).
"""

from __future__ import annotations

import logging
import secrets
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from app.auth.constants import MIN_PASSWORD_LENGTH, SESSION_TOKEN_BYTES
from app.auth.models import (
    AuthSession,
    MembershipStatus,
    Organisation,
    OrganisationMember,
    OrganisationStatus,
    Role,
    SecurityEvent,
    SecurityEventType,
    User,
    UserStatus,
    normalize_email,
)
from app.auth.passwords import hash_password, hash_token, verify_password
from app.repositories.auth_repositories import (
    AbstractAuthRepository,
    BootstrapConflictError,
    DuplicateUserError,
)

# Verified against when the email does not exist so a missing account costs
# the same PBKDF2 work as a real check (timing-attack hygiene).  Derived from
# the configured iteration count so the cost never diverges from real hashes.
_DUMMY_HASH_CACHE: dict[int, str] = {}
_DUMMY_HASH_LOCK = threading.Lock()

_BANNED_DETAIL_KEYS = ("password", "passwd", "token", "password_hash", "secret")
_BOOTSTRAP_LOCK = threading.Lock()

logger = logging.getLogger(__name__)


def _dummy_hash_for(iterations: int) -> str:
    with _DUMMY_HASH_LOCK:
        encoded = _DUMMY_HASH_CACHE.get(iterations)
        if encoded is None:
            encoded = hash_password("dummy-not-a-real-password", iterations=iterations)
            _DUMMY_HASH_CACHE[iterations] = encoded
        return encoded


class AuthError(Exception):
    """Base class for authentication/authorization failures."""


class InvalidCredentialsError(AuthError):
    """Generic login/session failure.  Message is intentionally uniform."""


class RateLimitedError(AuthError):
    """Too many recent failed logins for this identifier."""


class BootstrapClosedError(AuthError):
    """The first owner/organisation already exists."""


class OrganisationRequiredError(AuthError):
    """The user belongs to several organisations; one must be selected."""


class NotAMemberError(AuthError):
    """No active membership for this user/organisation pair."""


class LastOwnerError(AuthError):
    """Refusing an operation that would leave an organisation ownerless."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AuthService:
    """Identity boundary.  All timestamps come from the injected clock."""

    def __init__(
        self,
        auth_repository: AbstractAuthRepository,
        *,
        clock: Optional[Callable[[], datetime]] = None,
        session_ttl_seconds: int = 86400,
        pbkdf2_iterations: int = 600000,
        rate_limit_max_attempts: int = 5,
        rate_limit_window_seconds: int = 900,
        session_retention_days: int = 30,
        security_event_retention_days: int = 365,
    ) -> None:
        self._repo = auth_repository
        self._clock = clock or _utcnow
        self._session_ttl = timedelta(seconds=session_ttl_seconds)
        self._pbkdf2_iterations = pbkdf2_iterations
        self._rate_limit_max = rate_limit_max_attempts
        self._rate_limit_window = timedelta(seconds=rate_limit_window_seconds)
        # Bounded retention for identity-adjacent rows that otherwise grow
        # without limit: sessions are pruned once expired/revoked beyond the
        # retention window; security events once older than theirs.
        self._session_retention = timedelta(days=session_retention_days)
        self._security_event_retention = timedelta(days=security_event_retention_days)

    # ------------------------------------------------------------------
    # audit
    # ------------------------------------------------------------------
    def _log_event(
        self,
        event_type: SecurityEventType,
        *,
        user_id: Optional[str] = None,
        organisation_id: Optional[str] = None,
        detail: Optional[dict] = None,
    ) -> SecurityEvent:
        safe = dict(detail or {})
        for key in safe:
            lowered = key.lower()
            if any(banned in lowered for banned in _BANNED_DETAIL_KEYS):
                raise ValueError(f"refusing to audit credential material under key '{key}'")
        self._prune_security_events()
        return self._repo.record_event(
            SecurityEvent(
                event_id=str(uuid.uuid4()),
                occurred_at=self._clock(),
                event_type=event_type,
                user_id=user_id,
                organisation_id=organisation_id,
                detail=safe,
            )
        )

    # ------------------------------------------------------------------
    # bootstrap — the ONLY open user-creation path
    # ------------------------------------------------------------------
    def bootstrap_first_organisation(
        self, *, organisation_name: str, slug: str, admin_email: str, password: str
    ) -> tuple[User, Organisation, str]:
        """Create the very first organisation + owner + session.

        Open only while NO users exist.  There is no default password and no
        hardcoded admin: the deployer chooses the first credential.
        """
        self._require_password_strength(password)
        with _BOOTSTRAP_LOCK:
            now = self._clock()
            user = User(
                user_id=str(uuid.uuid4()), email=admin_email,
                password_hash=hash_password(password, iterations=self._pbkdf2_iterations),
                status=UserStatus.ACTIVE, created_at=now, updated_at=now,
            )
            organisation = Organisation(
                organisation_id=str(uuid.uuid4()), name=organisation_name,
                slug=slug, status=OrganisationStatus.ACTIVE,
                created_at=now, updated_at=now,
            )
            member = OrganisationMember(
                member_id=str(uuid.uuid4()), organisation_id=organisation.organisation_id,
                user_id=user.user_id, role=Role.OWNER,
                status=MembershipStatus.ACTIVE, created_at=now, updated_at=now,
            )
            token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
            session = AuthSession(
                session_id=str(uuid.uuid4()), token_hash=hash_token(token),
                user_id=user.user_id, created_at=now,
                expires_at=now + self._session_ttl,
            )
            events = [
                SecurityEvent(
                    event_id=str(uuid.uuid4()), occurred_at=now,
                    event_type=SecurityEventType.ORG_CREATED, user_id=user.user_id,
                    organisation_id=organisation.organisation_id,
                    detail={"slug": organisation.slug},
                ),
                SecurityEvent(
                    event_id=str(uuid.uuid4()), occurred_at=now,
                    event_type=SecurityEventType.MEMBER_ADDED, user_id=user.user_id,
                    organisation_id=organisation.organisation_id,
                    detail={"role": Role.OWNER.value, "via": "bootstrap"},
                ),
                SecurityEvent(
                    event_id=str(uuid.uuid4()), occurred_at=now,
                    event_type=SecurityEventType.LOGIN_SUCCESS, user_id=user.user_id,
                    organisation_id=organisation.organisation_id,
                    detail={"via": "bootstrap"},
                ),
            ]
            try:
                self._repo.bootstrap_state(
                    user=user, organisation=organisation, member=member,
                    session=session, events=events,
                )
            except BootstrapConflictError as exc:
                raise BootstrapClosedError(str(exc)) from exc
            except DuplicateUserError as exc:
                raise BootstrapClosedError("bootstrap is closed") from exc
            return user, organisation, token

    # ------------------------------------------------------------------
    # organisation + member provisioning (authenticated paths)
    # ------------------------------------------------------------------
    def create_organisation(
        self, creator_user_id: str, *, name: str, slug: str
    ) -> Organisation:
        creator = self._require_active_user(creator_user_id)
        now = self._clock()
        organisation = self._repo.create_organisation(
            Organisation(
                organisation_id=str(uuid.uuid4()), name=name, slug=slug,
                status=OrganisationStatus.ACTIVE, created_at=now, updated_at=now,
            )
        )
        self._repo.add_member(
            OrganisationMember(
                member_id=str(uuid.uuid4()), organisation_id=organisation.organisation_id,
                user_id=creator.user_id, role=Role.OWNER,
                status=MembershipStatus.ACTIVE, created_at=now, updated_at=now,
            )
        )
        self._log_event(SecurityEventType.ORG_CREATED, user_id=creator.user_id,
                        organisation_id=organisation.organisation_id,
                        detail={"slug": organisation.slug})
        return organisation

    def provision_member(
        self,
        *,
        organisation_id: str,
        email: str,
        role: Role,
        password: Optional[str] = None,
    ) -> tuple[User, bool]:
        """Add an existing user to an org, or create the user then add them.

        Returns (user, created).  A new user requires a password meeting the
        strength rule; an existing user's credential is never changed here.
        """
        organisation = self._repo.get_organisation(organisation_id)
        if organisation is None:
            raise KeyError(organisation_id)
        now = self._clock()
        user = self._repo.get_user_by_email(email)
        created = False
        if user is None:
            if password is None:
                raise ValueError("password is required to create a new user")
            self._require_password_strength(password)
            user = self._repo.create_user(
                User(
                    user_id=str(uuid.uuid4()), email=email,
                    password_hash=hash_password(password, iterations=self._pbkdf2_iterations),
                    status=UserStatus.ACTIVE, created_at=now, updated_at=now,
                )
            )
            created = True
        self._repo.add_member(
            OrganisationMember(
                member_id=str(uuid.uuid4()), organisation_id=organisation_id,
                user_id=user.user_id, role=role,
                status=MembershipStatus.ACTIVE, created_at=now, updated_at=now,
            )
        )
        self._log_event(SecurityEventType.MEMBER_ADDED,
                        user_id=user.user_id, organisation_id=organisation_id,
                        detail={"role": role.value, "created_user": created})
        return user, created

    def change_member_role(
        self, *, organisation_id: str, acting_user_id: str,
        target_user_id: str, role: Role,
    ) -> OrganisationMember:
        acting = self._require_active_membership(organisation_id, acting_user_id)
        if role == Role.OWNER and acting.role != Role.OWNER:
            raise NotAMemberError("only an OWNER may grant the OWNER role")
        target = self._require_active_membership(organisation_id, target_user_id)
        if target.role == Role.OWNER:
            if acting.role != Role.OWNER:
                raise NotAMemberError("only an OWNER may change an OWNER's role")
            if role != Role.OWNER:
                self._ensure_not_last_owner(organisation_id, target_user_id)
        updated = self._repo.set_member_role(organisation_id, target_user_id, role)
        self._log_event(SecurityEventType.ROLE_CHANGED, user_id=target_user_id,
                        organisation_id=organisation_id,
                        detail={"from": target.role.value, "to": role.value,
                                "by": acting_user_id})
        return updated

    def remove_member(
        self, *, organisation_id: str, acting_user_id: str, target_user_id: str
    ) -> OrganisationMember:
        acting = self._require_active_membership(organisation_id, acting_user_id)
        target = self._require_active_membership(organisation_id, target_user_id)
        if target.role == Role.OWNER:
            if acting.role != Role.OWNER:
                raise NotAMemberError("only an OWNER may remove an OWNER")
            self._ensure_not_last_owner(organisation_id, target_user_id)
        removed = self._repo.remove_member(organisation_id, target_user_id)
        self._log_event(SecurityEventType.MEMBER_REMOVED, user_id=target_user_id,
                        organisation_id=organisation_id, detail={"by": acting_user_id})
        return removed

    def _require_owner_scope(
        self, *, acting_organisation_id: str, acting_user_id: str, target_user_id: str
    ) -> User:
        """Resolve a globally-keyed user only through an active org membership.

        Disabling/enable a user revokes sessions globally, so the acting OWNER
        must prove the target belongs to *their* organisation and that no
        organisation would be left without an active OWNER.
        """
        acting = self._require_active_membership(acting_organisation_id, acting_user_id)
        if acting.role != Role.OWNER:
            raise NotAMemberError("only an OWNER may disable or enable users")
        self._require_active_membership(acting_organisation_id, target_user_id)
        target = self._repo.get_user_by_id(target_user_id)
        if target is None:
            raise KeyError(target_user_id)
        return target

    def disable_user(
        self, *, acting_organisation_id: str, acting_user_id: str, target_user_id: str
    ) -> User:
        target = self._require_owner_scope(
            acting_organisation_id=acting_organisation_id,
            acting_user_id=acting_user_id,
            target_user_id=target_user_id,
        )
        for membership in self._repo.list_memberships_by_user(target_user_id, active_only=True):
            if membership.role == Role.OWNER:
                self._ensure_not_last_owner(membership.organisation_id, target_user_id)
        now = self._clock()
        updated = target.model_copy(update={"status": UserStatus.DISABLED, "updated_at": now})
        self._repo.update_user(updated)
        self._repo.revoke_sessions_for_user(target_user_id)
        self._log_event(
            SecurityEventType.USER_DISABLED, user_id=target_user_id,
            organisation_id=acting_organisation_id, detail={"by": acting_user_id},
        )
        return updated

    def enable_user(
        self, *, acting_organisation_id: str, acting_user_id: str, target_user_id: str
    ) -> User:
        target = self._require_owner_scope(
            acting_organisation_id=acting_organisation_id,
            acting_user_id=acting_user_id,
            target_user_id=target_user_id,
        )
        updated = target.model_copy(
            update={"status": UserStatus.ACTIVE, "updated_at": self._clock()}
        )
        self._repo.update_user(updated)
        self._log_event(
            SecurityEventType.USER_ENABLED, user_id=target_user_id,
            organisation_id=acting_organisation_id, detail={"by": acting_user_id},
        )
        return updated

    # ------------------------------------------------------------------
    # authentication
    # ------------------------------------------------------------------
    def authenticate(
        self, email: str, password: str, *, client_ip: Optional[str] = None
    ) -> tuple[User, str]:
        """Verify credentials and issue a session token.

        Every failure — unknown email, wrong password, disabled account,
        rate-limited identifier — records an attempt.  Throttling applies both
        per email and per client IP (so spraying distinct unknown emails
        cannot exhaust PBKDF2 CPU).  The error message is uniform so callers
        cannot distinguish "email exists" from "password incorrect".
        """
        normalized = normalize_email(email)
        now = self._clock()
        window_start = now - self._rate_limit_window
        ip_limit = self._rate_limit_max * 20
        if client_ip and self._repo.count_recent_failures_by_ip(window_start, client_ip) >= ip_limit:
            self._repo.record_login_attempt(normalized, success=False, ip=client_ip)
            raise RateLimitedError("too many login attempts; try again later")
        if self._repo.count_recent_failures(normalized, window_start) >= self._rate_limit_max:
            self._repo.record_login_attempt(normalized, success=False, ip=client_ip)
            raise RateLimitedError("too many login attempts; try again later")
        user = self._repo.get_user_by_email(normalized)
        if user is None:
            verify_password(password, _dummy_hash_for(self._pbkdf2_iterations))
            self._repo.record_login_attempt(normalized, success=False, ip=client_ip)
            self._log_event(SecurityEventType.LOGIN_FAILURE, detail={"reason": "unknown"})
            raise InvalidCredentialsError("invalid email or password")
        ok = user.status == UserStatus.ACTIVE and verify_password(password, user.password_hash)
        if not ok:
            self._repo.record_login_attempt(normalized, success=False, ip=client_ip)
            self._log_event(
                SecurityEventType.LOGIN_FAILURE, user_id=user.user_id,
                detail={"reason": "disabled" if user.status != UserStatus.ACTIVE else "bad_password"},
            )
            raise InvalidCredentialsError("invalid email or password")
        self._repo.record_login_attempt(normalized, success=True, ip=client_ip)
        token = self._issue_session(user.user_id, now)
        self._log_event(SecurityEventType.LOGIN_SUCCESS, user_id=user.user_id)
        return user, token

    def validate_token(self, token: str) -> tuple[User, AuthSession]:
        """Resolve a bearer token to its user, or raise InvalidCredentialsError."""
        session = self._repo.get_session_by_token_hash(hash_token(token)) if token else None
        if session is None or session.revoked_at is not None:
            raise InvalidCredentialsError("invalid or expired session")
        if session.expires_at is not None and session.expires_at <= self._clock():
            raise InvalidCredentialsError("invalid or expired session")
        user = self._repo.get_user_by_id(session.user_id)
        if user is None or user.status != UserStatus.ACTIVE:
            raise InvalidCredentialsError("invalid or expired session")
        return user, session

    def logout(self, token: str) -> None:
        """Revoke the session behind a token.  Idempotent: unknown tokens are
        accepted silently so logout never oracles session validity."""
        session = self._repo.get_session_by_token_hash(hash_token(token)) if token else None
        if session is None:
            return
        self._repo.revoke_session(session.session_id)
        self._log_event(SecurityEventType.LOGOUT, user_id=session.user_id)

    # ------------------------------------------------------------------
    # read helpers for route modules (never reach into the repository)
    # ------------------------------------------------------------------
    def get_organisation(self, organisation_id: str) -> Optional[Organisation]:
        return self._repo.get_organisation(organisation_id)

    def get_user_by_id(self, user_id: str) -> Optional[User]:
        return self._repo.get_user_by_id(user_id)

    def get_user_by_email(self, email: str) -> Optional[User]:
        return self._repo.get_user_by_email(email)

    def get_membership(
        self, organisation_id: str, user_id: str
    ) -> Optional[OrganisationMember]:
        return self._repo.get_membership(organisation_id, user_id)

    def list_members(self, organisation_id: str) -> list[OrganisationMember]:
        return self._repo.list_memberships_by_org(organisation_id, active_only=False)

    def rename_organisation(
        self, organisation_id: str, name: str
    ) -> Organisation:
        """Rename an organisation through the service boundary.

        Permission (ORG_MANAGE on the path organisation) is enforced by the
        route dependency; this method owns validation, the write, and the
        audit event so route handlers never mutate identity rows directly.
        """
        if not name or not name.strip():
            raise ValueError("organisation name must not be blank")
        organisation = self._repo.get_organisation(organisation_id)
        if organisation is None:
            raise KeyError(organisation_id)
        updated = organisation.model_copy(
            update={"name": name.strip(), "updated_at": self._clock()}
        )
        result = self._repo.update_organisation(updated)
        self._log_event(
            SecurityEventType.ORG_RENAMED,
            organisation_id=organisation_id,
        )
        return result

    # ------------------------------------------------------------------
    # membership resolution
    # ------------------------------------------------------------------
    def active_memberships(self, user_id: str) -> list[OrganisationMember]:
        return self._repo.list_memberships_by_user(user_id, active_only=True)

    def resolve_organisation(
        self, user: User, requested_organisation_id: Optional[str]
    ) -> tuple[Organisation, Role]:
        """Map (user, optional client-supplied org) to an authorized scope.

        A client-supplied organisation_id is NEVER trusted: it must match an
        ACTIVE membership, otherwise NotAMemberError.  Without a selection,
        a single membership wins; zero or several require explicit selection.
        """
        memberships = self.active_memberships(user.user_id)
        if requested_organisation_id is not None:
            for membership in memberships:
                if membership.organisation_id == requested_organisation_id:
                    organisation = self._repo.get_organisation(requested_organisation_id)
                    if organisation is None or organisation.status.value != "ACTIVE":
                        # Suspended/missing organisations share the generic
                        # refusal so status is never oracleable.
                        raise NotAMemberError("no access to the requested organisation")
                    return organisation, membership.role
            raise NotAMemberError("no access to the requested organisation")
        if len(memberships) == 1:
            membership = memberships[0]
            organisation = self._repo.get_organisation(membership.organisation_id)
            if organisation is None or organisation.status.value != "ACTIVE":
                raise NotAMemberError("no access to the requested organisation")
            return organisation, membership.role
        if not memberships:
            raise NotAMemberError("user has no organisation membership")
        raise OrganisationRequiredError(
            "user belongs to several organisations; select one via X-Organisation-ID"
        )

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    # -- retention -------------------------------------------------------
    def _prune_sessions(self) -> None:
        """Delete expired/revoked sessions past the retention window.

        Best-effort by design: a retention failure must never break login,
        so errors are logged by type only and swallowed.
        """
        try:
            self._repo.prune_sessions(self._clock() - self._session_retention)
        except Exception as exc:  # retention must never break authentication
            logger.warning("session retention prune failed: %s", type(exc).__name__)

    def _prune_security_events(self) -> None:
        try:
            self._repo.prune_security_events(
                self._clock() - self._security_event_retention
            )
        except Exception as exc:  # retention must never break auditing
            logger.warning("security-event retention prune failed: %s", type(exc).__name__)

    def _issue_session(self, user_id: str, now: datetime) -> str:
        self._prune_sessions()
        token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
        self._repo.create_session(
            AuthSession(
                session_id=str(uuid.uuid4()), token_hash=hash_token(token),
                user_id=user_id, created_at=now, expires_at=now + self._session_ttl,
            )
        )
        return token

    def _require_password_strength(self, password: str) -> None:
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")

    def _require_active_user(self, user_id: str) -> User:
        user = self._repo.get_user_by_id(user_id)
        if user is None or user.status != UserStatus.ACTIVE:
            raise NotAMemberError("user is not available")
        return user

    def _require_active_membership(
        self, organisation_id: str, user_id: str
    ) -> OrganisationMember:
        from app.auth.models import MembershipStatus

        membership = self._repo.get_membership(organisation_id, user_id)
        if membership is None or membership.status != MembershipStatus.ACTIVE:
            raise NotAMemberError("no active membership in this organisation")
        return membership

    def _ensure_not_last_owner(self, organisation_id: str, exclude_user_id: str) -> None:
        remaining_owners = [
            m for m in self._repo.list_memberships_by_org(organisation_id, active_only=True)
            if m.role == Role.OWNER and m.user_id != exclude_user_id
        ]
        if not remaining_owners:
            raise LastOwnerError("cannot remove the last OWNER of an organisation")
