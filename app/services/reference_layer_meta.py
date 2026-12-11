"""What each public reference layer contains, and the style a user may set on it.

``LAYER_META`` is the descriptor the UI reads, loaded from
scripts/reference_layers/catalog_seed.yaml: geometry type, the attributes in the tiles
(label, unit, kind) and which numeric attribute can weight a heatmap. A new layer needs one
manifest entry and no UI change. ``default_weight`` is the heatmap weight used until a user picks one. ``density`` names the point tileset (one point per polygon,
built by scripts/reference_layers/recipes/) that draws the heatmap; layers without
it only have the box style.
"""

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator


def _a(name: str, label: str, kind: str = "text", unit: str | None = None, weight: bool = False,
       max: float | None = None) -> dict:
    # max: the weight that draws at full strength (log scale). Heatmap clusters add weights up,
    # so it is set for the sum seen zoomed out, not for one feature.
    return {"name": name, "label": label, "kind": kind, "unit": unit, "weight": weight, "max": max}


MANIFEST = Path(__file__).resolve().parents[2] / "scripts" / "reference_layers" / "catalog_seed.yaml"
_LAYERS: dict[str, dict] = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["layers"]

LAYER_META: dict[str, dict] = {
    name: {**layer["descriptor"], "attributes": [_a(**a) for a in layer["descriptor"]["attributes"]]}
    for name, layer in _LAYERS.items()
}

LAYER_STYLES: dict[str, dict] = {name: layer["style"] for name, layer in _LAYERS.items()}


# Point tilesets that draw the heatmaps. Served by Martin, never listed as layers of their own.
DENSITY_SOURCES: tuple[str, ...] = tuple(m["density"] for m in LAYER_META.values() if "density" in m)


class Heatmap(BaseModel):
    radius: int = Field(18, ge=4, le=60)
    weight: str | None = None  # attribute name; None counts every polygon as 1

    model_config = {"extra": "forbid"}


class LayerStyle(BaseModel):
    """Only the fields the user set are stored; omitted fields fall back to the UI default."""

    colour: str | None = None
    opacity: float | None = Field(None, ge=0, le=1)
    mode: Literal["boxes", "heatmap"] | None = None
    heatmap: Heatmap | None = None

    model_config = {"extra": "forbid"}

    @field_validator("colour")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"#[0-9a-fA-F]{6}", v):
            raise ValueError("colour must look like #c0392b")
        return v


def check_style_for_layer(name: str, style: LayerStyle) -> None:
    """Raise ValueError when the style asks for something this layer cannot do."""
    meta = LAYER_META[name]
    if style.mode == "heatmap" and "density" not in meta:
        raise ValueError(f"{name} has no heatmap tiles")
    weight = style.heatmap.weight if style.heatmap else None
    if weight is not None and weight not in {a["name"] for a in meta["attributes"] if a["weight"]}:
        raise ValueError(f"{weight} cannot weight a heatmap on {name}")
