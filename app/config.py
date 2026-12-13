from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment."""

    APP_DATABASE_URL: str  # required — no default to prevent silent weak-credential connections
    LOG_LEVEL: str = "INFO"
    # Keep explicit list for readable local-dev defaults. Tighten in deployed environments., read from env
    BACKEND_CORS_ORIGINS: list[str] = Field(default_factory=lambda: ["*"])

    ENVIRONMENT: str = ""

    # ── Clerk ─────────────────────────────────────────────────────────────────
    # "Frontend API" domain from Clerk Dashboard → API Keys
    # e.g. "happy-fox-42.clerk.accounts.dev"
    CLERK_FRONTEND_API: str = ""
    CLERK_SECRET_KEY: str = ""
    CLERK_WEBHOOK_SECRET: str = ""

    # Shared secret between Next.js webhook relay and this backend.
    # Generate: python -c "import secrets; print(secrets.token_hex(32))"
    INTERNAL_API_KEY: str = ""

    # ── STAC Catalog DB ───────────────────────────────────────────────────────
    # Write path — pgstac_ingest role (asyncpg, used by FastAPI)
    STAC_DATABASE_URL: str = ""
    # Read-only pool — pgstac_read role (asyncpg, used by FastAPI)
    STAC_READ_URL: str = ""
    # Sync psycopg2 DSN for pypgstac inside Celery workers (pgstac_ingest role).
    # Format: postgresql://pgstac_ingest:password@host:port/pgstac
    STAC_SYNC_DATABASE_URL: str = ""

    # ── Celery / Redis ────────────────────────────────────────────────────────
    # Sync psycopg2 connection for Celery workers (BYPASSRLS role).
    # Never use this URL in API-facing code paths.
    CELERY_DATABASE_URL: str = ""
    # Broker and result backend
    REDIS_URL: str = ""
    # ── Public reference layers (PMTiles in object storage) ──────────────────
    REFERENCE_TILES_BUCKET: str = "reference-tiles"
    # The platform organization: its admins manage every global resource (the public
    # reference catalog, its sources and styles). Empty: allowed only when
    # ENVIRONMENT=development (any org admin), refused otherwise.
    PLATFORM_ORG_ID: str = ""
    # Old name of PLATFORM_ORG_ID, still read when that is unset. Remove after one release.
    REFERENCE_LAYERS_ADMIN_ORG_ID: str = ""
    REFERENCE_LAYER_MAX_BYTES: int = 5 * 1024**3

    # Tile cache (separate Redis instance) for annotation vector tiles and titiler
    # raster tiles. Empty disables caching.
    TILE_CACHE_REDIS_URL: str = ""
    # Raster tiles of single items and segmentation masks: the item never changes and
    # every render option is in the URL, so they may stay until LRU eviction pushes them out.
    RASTER_TILE_CACHE_TTL_SECONDS: int = 7 * 24 * 3600
    # Collection and mosaic tiles change when items are ingested into the collection.
    RASTER_MOSAIC_TILE_CACHE_TTL_SECONDS: int = 600

    # ── Object storage (MinIO in dev, S3 in prod) ─────────────────────────────
    # Internal endpoint used by the API container and Celery workers
    AWS_ENDPOINT_URL: str = ""
    AWS_REGION: str = "us-east-1"
    # Credentials — mapped from MINIO_ROOT_USER/PASSWORD by docker-compose
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    # Path-style is required for MinIO; set to False for virtual-hosted AWS S3
    AWS_S3_FORCE_PATH_STYLE: bool = True
    # Bucket name prefix: full bucket = f"{S3_BUCKET_PREFIX}{org_id}"
    S3_BUCKET_PREFIX: str = "org-"
    # Public URL used in presigned URLs returned to browsers.
    # Must be reachable from the browser, not the container network.
    PUBLIC_MINIO_URL: str = ""

    # ── Internal service URLs ──────────────────────────────────────────────────
    # STAC FastAPI service (stac-fastapi-pgstac)
    STAC_API_URL: str = ""
    # TiTiler (titiler-pgstac) — internal Docker URL; never exposed to browsers
    TITILER_URL: str = ""
    # Martin vector tile server — internal Docker URL; never exposed to browsers.
    # All annotation tile requests are proxied through the FastAPI tile proxy
    # so the request can be authenticated and tenant-scoped.
    MARTIN_URL: str = "http://martin:3000"
    # geoops-service — GPU model-training/serving microservice (DINOv2 tier
    # today). Called from geoops.dino_tasks (train/eval) and, once a head is
    # registered, from ModelManager itself via the resulting ai_models row's
    # endpoint_url — this setting is only for the CPU orchestration side.
    GEOOPS_SERVICE_URL: str = "http://geoops-service:8000"
    GEOOPS_SERVICE_API_TOKEN: str = ""
    # Public-facing API base URL — used to rewrite TiTiler tile URLs in tilejson
    # responses so browsers call the tile proxy endpoint instead of titiler directly.
    # No trailing slash. Example: https://api.example.com
    PUBLIC_API_URL: str = ""
    # Other addresses browsers reach the API on (e.g. the public web proxy). A request that
    # arrives on one of them gets tile URLs for that address instead of PUBLIC_API_URL.
    PUBLIC_API_ALT_URLS: list[str] = Field(default_factory=list)
    MINIO_CORS_ALLOW_ORIGIN: str = ""


    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        extra="ignore",  # Ignore non-app keys injected by docker compose.
    )


settings = Settings()
