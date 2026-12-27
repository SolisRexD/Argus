"""Shared contracts for the five-layer causal PCG pipeline.

The contracts in this module are domain-neutral. Coordinates are always Argus IR
coordinates: right-handed ENU, Z-up, metres, with angles in radians unless a
field name ends in ``_deg``. Polygon rings are closed implicitly and stored in
counter-clockwise order when they describe a filled region.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from shapely.geometry.base import BaseGeometry

from ..ir.core import Vec2, Vec3
from ..ir.geometry import sample_heightfield
from .spline_road import RoadEdgeSpec


class CausalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ZoneType(StrEnum):
    """Functional zone labels shared by site planning and grammar layers."""

    CORE_ORDERED = "core_ordered"
    WATERFRONT = "waterfront"
    TERRACED_SLOPE = "terraced_slope"
    WILD_RIDGE = "wild_ridge"


class SiteProfile(CausalModel):
    """Site-independent planning parameters and hard geometric thresholds."""

    site_id: str = "site"
    extent_m: float = Field(gt=0)
    center_xy: Vec2 = (0.0, 0.0)
    grid_resolution_m: float = Field(default=2.0, gt=0)
    core_slope_max: float = Field(default=0.035, ge=0)
    waterfront_slope_max: float = Field(default=0.08, ge=0)
    terraced_slope_max: float = Field(default=0.22, ge=0)
    lake_fraction: float = Field(default=0.12, ge=0, lt=0.8)
    core_fraction: float = Field(default=0.28, ge=0, lt=1)
    entrance_count: int = Field(default=2, ge=1, le=16)
    seed_namespace: str = "causal_site"

    @model_validator(mode="after")
    def _valid(self):
        if self.grid_resolution_m > self.extent_m / 4:
            raise ValueError("grid_resolution_m must resolve at least four cells across the site")
        if self.core_fraction + self.lake_fraction >= 0.95:
            raise ValueError("core_fraction + lake_fraction leaves no transition/ridge area")
        return self


class SiteZone(CausalModel):
    """A deterministic zone polygon and its terrain statistics."""

    zone_id: str
    zone_type: ZoneType
    polygon: list[Vec2] = Field(min_length=3)
    area_m2: float = Field(ge=0)
    mean_slope: float = Field(ge=0)
    elevation_m: float
    axis_yaw: float = 0.0
    anchor_ids: list[str] = []


class SitePlan(CausalModel):
    """L1 output consumed by hybrid roads, grammar, and vignette placement."""

    schema_version: Literal["causal_site_plan/1.0"] = "causal_site_plan/1.0"
    site_id: str
    extent_m: float = Field(gt=0)
    bounds_min: Vec2
    bounds_max: Vec2
    zones: list[SiteZone] = Field(min_length=1)
    main_axis_origin: Vec2
    main_axis_yaw: float
    entrance_anchors: list[Vec3] = Field(min_length=1)
    lake_basins: list[list[Vec2]] = []
    provenance: dict = {}

    def zones_of(self, zone_type: ZoneType) -> list[SiteZone]:
        return [z for z in self.zones if z.zone_type == zone_type]


class DistrictParcel(CausalModel):
    """A closed walkable/buildable district parcel extracted from a road graph."""

    parcel_id: str
    polygon: list[Vec2] = Field(min_length=3)
    zone_type: ZoneType
    fronting_yaw: float
    fronting_edge: tuple[Vec2, Vec2] | None = None
    fronting_road_id: str | None = None
    on_main_axis: bool = False
    road_keepout: list[list[Vec2]] = []
    elevation_m: float = 0.0
    buildable: bool = True
    area_m2: float = Field(ge=0)


class HybridNode(CausalModel):
    node_id: str
    xy: Vec2
    zone_type: ZoneType
    kind: Literal["junction", "entry", "port"] = "junction"


class HybridEdge(CausalModel):
    edge_id: str
    u: str
    v: str
    control_points: list[Vec2] = Field(min_length=2)
    road_class: Literal[
        "boulevard", "core_street", "arterial", "terraced_lane", "narrow_alley"
    ]
    length_m: float = Field(gt=0)
    fronting_yaw: float | None = None
    hazards: list[Literal["speed_hump", "pothole", "washboard"]] = []


class HybridGraph(CausalModel):
    """L2 planar graph with explicit order classes and causal hazards."""

    schema_version: Literal["causal_hybrid_graph/1.0"] = "causal_hybrid_graph/1.0"
    nodes: list[HybridNode] = Field(min_length=1)
    edges: list[HybridEdge] = Field(min_length=1)
    parcels: list[DistrictParcel] = []
    main_axis_edge_ids: list[str] = []

    @model_validator(mode="after")
    def _refs_and_unique(self):
        node_ids = {n.node_id for n in self.nodes}
        if len(node_ids) != len(self.nodes):
            raise ValueError("hybrid node ids must be unique")
        edge_ids = [e.edge_id for e in self.edges]
        if len(edge_ids) != len(set(edge_ids)):
            raise ValueError("hybrid edge ids must be unique")
        for edge in self.edges:
            if edge.u not in node_ids or edge.v not in node_ids or edge.u == edge.v:
                raise ValueError(f"edge {edge.edge_id} references invalid endpoints")
        if any(eid not in set(edge_ids) for eid in self.main_axis_edge_ids):
            raise ValueError("main_axis_edge_ids must reference graph edges")
        return self


class VignetteAnchor(CausalModel):
    """A semantic placement anchor emitted by L3 and consumed by L4."""

    anchor_id: str
    kind: Literal[
        "building_entry", "parking_bay", "plaza_edge", "slope_woodland",
        "roadwork", "ecology_cluster"
    ]
    t: Vec3
    yaw: float
    zone_type: ZoneType
    parent_ref: str | None = None
    footprint_m: Vec2 = (1.0, 1.0)
    keepout_m: float = Field(default=0.0, ge=0)
    tags: list[str] = []
    provenance: dict = {}


# M6 is an optional extension, not additional defaults on serialized M5 graphs.
@dataclass
class BiomeGrid:
    """Pre-construction fields, [south→north, west→east], slope as a ratio."""

    origin: Vec2
    dx: float
    elevation: np.ndarray
    slope: np.ndarray
    water_dist: np.ndarray
    moisture: np.ndarray
    catchment: np.ndarray

    layers = ("elevation", "slope", "water_dist", "moisture", "catchment")

    def __post_init__(self):
        if self.dx <= 0 or self.elevation.ndim != 2 or min(self.elevation.shape) < 2:
            raise ValueError("invalid biome raster extent")
        for name in self.layers:
            a = getattr(self, name)
            if a.shape != self.elevation.shape or not np.isfinite(a).all():
                raise ValueError(f"invalid biome raster: {name}")

    @property
    def bounds(self) -> tuple[Vec2, Vec2]:
        x, y = self.origin
        rows, cols = self.elevation.shape
        return self.origin, (x + self.dx * (cols - 1), y + self.dx * (rows - 1))

    def sample(self, name: str, x, y):
        return sample_heightfield(getattr(self, name), *self.origin, self.dx, self.dx, x, y)

    def publish(self, attachments: dict) -> dict:
        paths = {key: f"attachments/biome/{key}.npy" for key in self.layers}
        for name, path in paths.items():
            attachments[path] = getattr(self, name).astype(np.float32)
        return {"origin": self.origin, "dx": self.dx, "layers": paths}


@dataclass
class HydrologyField:
    """Downstream XYZ polylines with water levels, full widths, and wet footprint."""

    grid: BiomeGrid
    main: list[Vec3]
    width_m: float
    water: BaseGeometry
    tributaries: list[list[Vec3]] = field(default_factory=list)
    tributary_widths_m: list[float] = field(default_factory=list)
    lakes: list[list[Vec2]] = field(default_factory=list)
    floodplain_m: float = 0.0
    wavelength_m: float = 0.0
    # Four-channel terrain material weights, co-registered with grid.elevation.
    splatmap: np.ndarray | None = None
    splat_channels: tuple[str, ...] = (
        "meadow_grass", "forest_floor", "wet_bank_pebble", "steep_rock"
    )

    def eval(self, x, y):
        return self.grid.sample("elevation", x, y)

    def eval_scalar(self, x, y) -> float:
        return float(self.eval(x, y))

    def publish(self, attachments: dict) -> dict:
        grid = self.grid.publish(attachments)
        result = dict(grid=grid, main=self.main, width_m=self.width_m,
                      tributaries=self.tributaries, tributary_widths_m=self.tributary_widths_m,
                      lakes=self.lakes, floodplain_m=self.floodplain_m, wavelength_m=self.wavelength_m,
                      water=self.water.__geo_interface__)
        if self.splatmap is not None:
            if self.splatmap.ndim != 3 or self.splatmap.shape[-1] != 4:
                raise ValueError("splatmap must be HxWx4")
            weights = np.asarray(self.splatmap, dtype=np.float32)
            if not np.isfinite(weights).all() or np.any(weights < -1e-6):
                raise ValueError("splatmap contains invalid weights")
            sums = weights.sum(axis=-1)
            if not np.allclose(sums, 1.0, atol=2e-4):
                raise ValueError("splatmap channels must sum to one")
            path = "attachments/biome/splatmap.f32.npy"
            attachments[path] = weights
            result["splatmap_file"] = path
            result["splat_channels"] = list(self.splat_channels)
        return result


class BridgeSpan(CausalModel):
    """Wet crossing on an edge, centre in XY, full span including abutments."""

    edge_id: str
    center: Vec2
    length_m: float = Field(gt=0)
    water_z: float
    clearance_m: float = Field(default=1.9, ge=1.5)


@dataclass
class TensorEdge(RoadEdgeSpec):
    is_bridge: bool = False
    source: str = "major"


@dataclass
class TensorGraph:
    nodes: dict[str, Vec2]
    edges: list[TensorEdge]
    core: Vec2
    axis_yaw: float
    gateways: list[Vec2] = field(default_factory=list)
    bridges: list[BridgeSpan] = field(default_factory=list)
    blocks: dict[str, list[Vec2]] = field(default_factory=dict)

    def publish(self) -> dict:
        return dict(nodes=self.nodes, edges=[asdict(e) for e in self.edges],
                    core=self.core, axis_yaw=self.axis_yaw, gateways=self.gateways,
                    bridges=[b.model_dump(mode="json") for b in self.bridges], blocks=self.blocks)


class LotParcel(CausalModel):
    """One independent principal volume, never individual roof parts or wings."""

    lot_id: str
    block_id: str
    edge_id: str
    polygon: list[Vec2] = Field(min_length=3)
    fronting_yaw: float
    frontage_m: float = Field(gt=0)
    depth_m: float = Field(gt=0)
    setback_m: float = Field(ge=0)
    street_width_m: float = Field(gt=0)
    building_id: str
    height_m: float = Field(gt=0)
    roof: Literal["gable", "hip", "stepped"]
    kind: str
