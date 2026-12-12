"""FastAPI dependency chain for auth, DB session, and RLS.

Dependency order for protected endpoints:

  Request
    └── ClerkAuthMiddleware          (validates JWT → request.state.clerk_claims)
          └── get_session            (opens AsyncSession, sets RLS context)
                └── get_current_user (upserts User from claims, returns ORM object)
                      └── require_role("org:admin")   (optional role guard)
"""

import uuid
from collections.abc import AsyncGenerator

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import AsyncSessionLocal
from app.middleware.rls import set_rls_context
from app.models.user import User


async def get_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """Open a transactional AsyncSession and set RLS context before yielding."""
    async with AsyncSessionLocal() as session:
        await set_rls_context(session, request)
        yield session


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    """Upsert the calling user + org membership from Clerk JWT claims and return the ORM object.

    Everything is done in a single transaction (T1) so that:
    - The SELECT sees the just-upserted user row without needing a second transaction.
    - The membership upsert is atomic with the user upsert.
    - Only one commit() is issued, avoiding the problem where an earlier commit() ends T1
      and leaves the RLS session variables (set via set_config(..., false)) visible but
      temporarily detached from the new transaction.
    """
    claims = request.state.clerk_claims
    clerk_id: str = claims["sub"]
    email: str = claims.get("email", "")
    name: str = claims.get("name", "")

    # 1. Upsert user (INSERT ... ON CONFLICT DO UPDATE)
    await session.execute(
        pg_insert(User.__table__)
        .values(id=uuid.uuid4(), clerk_id=clerk_id, email=email, name=name)
        .on_conflict_do_update(
            index_elements=["clerk_id"],
            set_={"email": email, "name": name},
        )
    )

    # 2. Fetch user in the same transaction (visible because asyncpg reads uncommitted
    #    writes within the same connection/transaction).
    result = await session.execute(select(User).where(User.clerk_id == clerk_id))
    user = result.scalar_one()

    # 3. Upsert org membership if we have an org context.
    org_uuid_str: str = getattr(request.state, "org_uuid", "")
    if org_uuid_str:
        from app.models.organization_member import OrganizationMember  # avoid circular import

        role = _resolve_role(claims)
        await session.execute(
            pg_insert(OrganizationMember.__table__)
            .values(
                user_id=user.id,
                organization_id=uuid.UUID(org_uuid_str),
                role=role,
            )
            .on_conflict_do_update(
                index_elements=["user_id", "organization_id"],
                set_={"role": role},
            )
        )

    # 4. Single commit — flushes user upsert + membership upsert together.
    await session.commit()

    return user


async def get_current_org_id(
    request: Request,
    session: AsyncSession = Depends(get_session),  # noqa: ARG001 — ensures RLS is set first
) -> uuid.UUID | None:
    """Return the internal org UUID resolved by set_rls_context, or None."""
    org_uuid: str = getattr(request.state, "org_uuid", "")
    if not org_uuid:
        return None
    return uuid.UUID(org_uuid)


_ROLE_RANK = {"org:viewer": 0, "org:member": 1, "org:admin": 2}
_CLERK_ROLE_MAP = {"admin": "org:admin", "member": "org:member", "viewer": "org:viewer"}


def _resolve_role(claims: dict) -> str:
    """Normalize Clerk JWT role from v1 (org_role) or v2 (o.rol) format."""
    raw = claims.get("org_role") or claims.get("o", {}).get("rol", "")
    if raw.startswith("org:"):
        return raw
    return _CLERK_ROLE_MAP.get(raw, "org:viewer")


async def get_current_role(request: Request) -> str:
    return _resolve_role(request.state.clerk_claims)


def require_role(min_role: str):
    """Dependency factory — raises 403 if the caller's role is below min_role."""

    async def _check(request: Request):
        role = _resolve_role(request.state.clerk_claims)
        if _ROLE_RANK.get(role, 0) < _ROLE_RANK.get(min_role, 0):
            raise HTTPException(status_code=403, detail="Insufficient permissions")

    return _check


def require_org_role(min_role: str):
    """Dependency factory — enforces org context + role and returns org_id."""

    async def _check(
        request: Request,
        org_id: uuid.UUID | None = Depends(get_current_org_id),
    ) -> uuid.UUID:
        if org_id is None:
            raise HTTPException(status_code=403, detail="Organization context required")
        role = _resolve_role(request.state.clerk_claims)
        if _ROLE_RANK.get(role, 0) < _ROLE_RANK.get(min_role, 0):
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return org_id

    return _check


def platform_org_id() -> str:
    """The configured platform organization id, lowercased ('' when unset)."""
    return (settings.PLATFORM_ORG_ID or settings.REFERENCE_LAYERS_ADMIN_ORG_ID).strip().lower()


async def require_platform_admin(
    org_id: uuid.UUID = Depends(require_org_role("org:admin")),
) -> uuid.UUID:
    """Admins of the platform organization only: global resources are visible to every tenant."""
    configured = platform_org_id()
    if configured:
        if str(org_id) != configured:
            raise HTTPException(status_code=403, detail="Only the platform organization can manage global resources")
    elif settings.ENVIRONMENT != "development":
        raise HTTPException(status_code=403, detail="Global resource management is disabled: set PLATFORM_ORG_ID")
    return org_id
