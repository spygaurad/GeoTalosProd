"""What a public reference layer contains, how it is drawn by default, and the style a
project may set on it.

All of it is data in the registry (reference.layers.descriptor / default_style), seeded
from scripts/reference_layers/catalog_seed.yaml and edited by platform admins. These
models validate it on the way in.

``LayerDescriptor`` is what the UI reads: geometry type, the attributes in the tiles
(label, unit, kind) and which numeric attribute can weight a heatmap. ``default_weight``
is the heatmap weight used until a user picks one; ``count_max`` is the number of
features per heatmap cluster drawn at full strength when counting.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def _check_hex(v: str | None) -> str | None:
    if v is not None and not _HEX.fullmatch(v):
        raise ValueError("colour must look like #c0392b")
    return v


class LayerAttribute(BaseModel):
    name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    kind: Literal["text", "category", "number", "date"] = "text"
    unit: str | None = None
    weight: bool = Field(False, description="Can weight a heatmap")
    max: float | None = Field(None, description="Value drawn at full strength in a weighted heatmap")

    model_config = {"extra": "forbid"}


class LayerDescriptor(BaseModel):
    geometry: Literal["point", "line", "polygon"] | None = None
    attributes: list[LayerAttribute] = []
    default_weight: str | None = None
    count_max: int | None = Field(None, gt=0)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def _weight_is_an_attribute(self) -> "LayerDescriptor":
        if self.default_weight is not None and self.default_weight not in self.weights():
            raise ValueError(f"default_weight {self.default_weight} is not an attribute with weight: true")
        return self

    def weights(self) -> set[str]:
        return {a.name for a in self.attributes if a.weight}


class StyleRule(BaseModel):
    """Applied to features whose ``field`` equals ``equals``, or does not match ``not_match``."""

    field: str = Field(min_length=1)
    equals: str | float | None = None
    not_match: str | None = None
    colour: str | None = None
    weight: float | None = Field(None, ge=0)
    label: str | None = None

    model_config = {"extra": "forbid"}

    @field_validator("colour")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        return _check_hex(v)

    @model_validator(mode="after")
    def _one_test(self) -> "StyleRule":
        if (self.equals is None) == (self.not_match is None):
            raise ValueError("a rule needs exactly one of equals or not_match")
        if self.not_match is not None:
            try:
                re.compile(self.not_match)
            except re.error as exc:
                raise ValueError(f"not_match is not a valid pattern: {exc}") from exc
        return self


class DefaultStyle(BaseModel):
    """How a layer is drawn until a project or map overrides it."""

    colour: str
    weight: float = Field(1, ge=0)
    opacity: float | None = Field(None, ge=0, le=1, description="Line opacity")
    fill: bool = False
    fill_opacity: float | None = Field(None, ge=0, le=1)
    radius: float | None = Field(None, ge=0, description="Point radius")
    label: str | None = Field(None, description="Legend name of colour, for layers with colour rules")
    rules: list[StyleRule] = []

    model_config = {"extra": "forbid"}

    @field_validator("colour")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        return _check_hex(v)


class Heatmap(BaseModel):
    radius: int = Field(18, ge=4, le=60)
    weight: str | None = None  # attribute name; None counts every polygon as 1

    model_config = {"extra": "forbid"}


class LayerStyle(BaseModel):
    """A user's override. Only the fields the user set are stored; omitted fields fall
    back to the next level (project, then the layer's default style)."""

    colour: str | None = None
    opacity: float | None = Field(None, ge=0, le=1)
    mode: Literal["boxes", "heatmap"] | None = None
    heatmap: Heatmap | None = None

    model_config = {"extra": "forbid"}

    @field_validator("colour")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        return _check_hex(v)


def check_style(name: str, descriptor: dict, has_density: bool, style: LayerStyle) -> None:
    """Raise ValueError when the style asks for something this layer cannot do."""
    if style.mode == "heatmap" and not has_density:
        raise ValueError(f"{name} has no heatmap tiles")
    weight = style.heatmap.weight if style.heatmap else None
    if weight is not None and weight not in LayerDescriptor.model_validate(descriptor).weights():
        raise ValueError(f"{weight} cannot weight a heatmap on {name}")
