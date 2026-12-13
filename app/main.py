
import logging
import time
from contextlib import asynccontextmanager
from uuid import uuid4
import httpx
import redis.asyncio as aioredis

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.config import settings
from app.core import public_url
from app.core.logging import configure_logging
from app.middleware.clerk_auth import ClerkAuthMiddleware
from app.models.organization_member import OrganizationMember

configure_logging(settings.LOG_LEVEL)
logger = logging.getLogger(__name__)

if settings.ENVIRONMENT != "development":
    if not settings.BACKEND_CORS_ORIGINS or "*" in settings.BACKEND_CORS_ORIGINS:
        raise RuntimeError(
            "BACKEND_CORS_ORIGINS must be an explicit allowlist in non-development environments."
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # In development, seed a dev org and user so the hardcoded dev claims in
    # ClerkAuthMiddleware resolve correctly without a real Clerk account.
    
    if settings.ENVIRONMENT == "development":
        try:
            await _seed_dev_fixtures()
        except Exception:
            logger.warning("dev_seed_failed database not ready", exc_info=True)

    # Short timeouts: a slow or missing tile cache must not slow tile delivery.
    tile_cache = (
        aioredis.from_url(
            settings.TILE_CACHE_REDIS_URL,
            socket_timeout=0.2,
            socket_connect_timeout=0.2,
        )
        if settings.TILE_CACHE_REDIS_URL
        else None
    )
    app.state.tile_cache = tile_cache

    async with httpx.AsyncClient(
        base_url=settings.MARTIN_URL,
        timeout=30.0,
    ) as martin_client:
        app.state.martin_client = martin_client
        try:
            yield
        finally:
            if tile_cache is not None:
                await tile_cache.aclose()


async def _seed_dev_fixtures() -> None:
    """Upsert the dev org and dev user referenced by the dev claim bypass."""
    import uuid

    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from app.db.session import AsyncSessionLocal
    from app.models.organization import Organization
    from app.models.user import User

    dev_org_clerk_id = "org_dev"
    dev_user_clerk_id = "user_dev"

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                pg_insert(Organization.__table__)
                .values(
                    id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
                    clerk_org_id=dev_org_clerk_id,
                    name="Dev Organization",
                    slug="dev-organization",
                )
                .on_conflict_do_nothing(index_elements=["clerk_org_id"])
            )
            await session.execute(
                pg_insert(User.__table__)
                .values(
                    id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
                    clerk_id=dev_user_clerk_id,
                    email="dev@localhost",
                    name="Dev User",
                )
                .on_conflict_do_nothing(index_elements=["clerk_id"])
            )

            # Upsert membership (dev user is admin of dev org)
            await session.execute(
                pg_insert(OrganizationMember.__table__)
                .values(
                    organization_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
                    user_id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
                    role="admin",  # or "member" – admin is highest
                )
                .on_conflict_do_nothing(index_elements=["organization_id", "user_id"])
            )


app = FastAPI(title="GeoTalos API", lifespan=lifespan)

# Middleware stack — Starlette processes add_middleware in reverse insertion order,
# so the LAST add_middleware call becomes the OUTERMOST layer.
# Desired chain: CORS (outermost) → ClerkAuth → route handler
# This ensures CORS headers are present even on 401 responses from ClerkAuth,
# preventing "TypeError: Failed to fetch" in the browser when auth fails.
app.add_middleware(ClerkAuthMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    # allow_origins=[
    #     "http://34.229.129.135:4173",
    #     "http://localhost:3000",
    #     "http://lovelace.deac.wfu.edu:2024"
    # ],
    # allow_origins = ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)



@app.middleware("http")
async def public_base_url_middleware(request: Request, call_next):
    # Tile URLs in responses use the address this browser reached the API on (see
    # app/core/public_url.py). The public proxy keeps the Host header and sets X-Forwarded-Proto.
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    token = public_url.set_from_request(scheme, request.headers.get("host"))
    try:
        return await call_next(request)
    finally:
        public_url.reset(token)


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id", str(uuid4()))
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "request_failed method=%s path=%s request_id=%s",
            request.method,
            request.url.path,
            request_id,
        )
        raise
    latency_ms = (time.perf_counter() - start) * 1000
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request method=%s path=%s status_code=%s latency_ms=%.2f request_id=%s",
        request.method,
        request.url.path,
        response.status_code,
        latency_ms,
        request_id,
    )
    return response


app.include_router(api_router, prefix="/api/v1")
