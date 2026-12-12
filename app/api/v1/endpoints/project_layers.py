"""A project's links to public reference layers, each with the project's own style and filter.

The global layer (reference.layers) and its tiles are never changed, so two projects can
draw the same layer differently and the tiles stay shared and cacheable. The UI resolves
the style as map_layers.style_override, then this link's style_override, then the
layer's default_style. Filters run in the browser for the same reason.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session, require_org_role
from app.core.exceptions import not_found
from app.models.project_layer import ProjectLayer
from app.models.reference_layer import ReferenceLayer
from app.models.user import User
from app.schemas.reference_layer import ProjectLayerRead, ProjectLayerUpsert
from app.services.project_service import ProjectService
from app.services.reference_layer_meta import LayerDescriptor, check_style

router = APIRouter(prefix="/projects/{project_id}/reference-layers", tags=["reference-layers"])


async def _published_layer(db: AsyncSession, name: str) -> ReferenceLayer:
    layer = (
        await db.execute(
            select(ReferenceLayer).where(
                ReferenceLayer.name == name,
                ReferenceLayer.status == "ready",
                ReferenceLayer.is_active.is_(True),
                ReferenceLayer.density_of.is_(None),
            )
        )
    ).scalar_one_or_none()
    if layer is None:
        raise not_found("Reference layer")
    return layer


async def _has_density(db: AsyncSession, layer: ReferenceLayer) -> bool:
    found = await db.scalar(
        select(ReferenceLayer.id).where(
            ReferenceLayer.density_of == layer.id,
            ReferenceLayer.status == "ready",
            ReferenceLayer.is_active.is_(True),
        )
    )
    return found is not None


def _check_filter(name: str, descriptor: dict, flt: dict) -> None:
    """A filter is {attribute: [allowed values]} or {attribute: {"min": a, "max": b}}."""
    known = {a.name for a in LayerDescriptor.model_validate(descriptor).attributes}
    for attr, rule in flt.items():
        if attr not in known:
            raise HTTPException(status_code=422, detail=f"{name} has no attribute {attr}")
        if isinstance(rule, list):
            continue
        if not isinstance(rule, dict) or not rule or set(rule) - {"min", "max"}:
            raise HTTPException(
                status_code=422, detail=f"Filter on {attr} must be a list of values or {{min, max}}"
            )


def _read(link: ProjectLayer, name: str) -> ProjectLayerRead:
    return ProjectLayerRead(
        project_id=link.project_id,
        reference_layer_id=link.reference_layer_id,
        name=name,
        style_override=link.style_override or {},
        filter=link.filter,
        added_at=link.added_at,
        updated_at=link.updated_at,
    )


@router.get("", response_model=list[ProjectLayerRead])
async def list_project_layers(
    project_id: UUID,
    org_id: UUID = Depends(require_org_role("org:viewer")),
    db: AsyncSession = Depends(get_session),
):
    """The public layers this project uses, with its style override and filter for each."""
    await ProjectService(db).get_project(project_id, organization_id=org_id)
    rows = await db.execute(
        select(ProjectLayer, ReferenceLayer.name)
        .join(ReferenceLayer, ReferenceLayer.id == ProjectLayer.reference_layer_id)
        .where(ProjectLayer.project_id == project_id)
        .order_by(ReferenceLayer.title)
    )
    return [_read(link, name) for link, name in rows.all()]


@router.put("/{name}", response_model=ProjectLayerRead)
async def put_project_layer(
    project_id: UUID,
    name: str,
    payload: ProjectLayerUpsert,
    org_id: UUID = Depends(require_org_role("org:member")),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    """Add a public layer to the project, or replace its style override and/or filter.

    Send only the style fields to override; `{}` goes back to the layer's default look.
    """
    await ProjectService(db).get_project(project_id, organization_id=org_id)
    layer = await _published_layer(db, name)
    values: dict = {}
    if payload.style_override is not None:
        try:
            check_style(name, layer.descriptor or {}, await _has_density(db, layer), payload.style_override)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        values["style_override"] = payload.style_override.model_dump(exclude_unset=True)
    if "filter" in payload.model_fields_set:
        if payload.filter:
            _check_filter(name, layer.descriptor or {}, payload.filter)
        values["filter"] = payload.filter or None

    stmt = pg_insert(ProjectLayer.__table__).values(
        project_id=project_id, reference_layer_id=layer.id, added_by=user.id, **values
    )
    stmt = (
        stmt.on_conflict_do_update(
            index_elements=["project_id", "reference_layer_id"],
            set_={**{k: stmt.excluded[k] for k in values}, "updated_at": func.now()},
        )
        if values
        else stmt.on_conflict_do_nothing()
    )
    await db.execute(stmt)
    await db.commit()
    link = (
        await db.execute(
            select(ProjectLayer).where(
                ProjectLayer.project_id == project_id, ProjectLayer.reference_layer_id == layer.id
            )
        )
    ).scalar_one()
    await db.refresh(link)
    return _read(link, name)


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project_layer(
    project_id: UUID,
    name: str,
    org_id: UUID = Depends(require_org_role("org:member")),
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Remove the layer from the project (its style and filter go with it)."""
    await ProjectService(db).get_project(project_id, organization_id=org_id)
    layer_id = await db.scalar(select(ReferenceLayer.id).where(ReferenceLayer.name == name))
    if layer_id is None:
        raise not_found("Reference layer")
    link = await db.get(ProjectLayer, (project_id, layer_id))
    if link is None:
        raise not_found("Project reference layer")
    await db.delete(link)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
