"""WorldSpec v1 Core IR (Pydantic v2). Engine-agnostic; SI metres; RH Z-up ENU."""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]  # wxyz


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class GeneratorInfo(StrictModel):
    name: str
    version: str
    seed: int
    params_hash: str


class Meta(StrictModel):
    id: str
    name: str
    units: Literal["m"] = "m"
    handedness: Literal["right"] = "right"
    up_axis: Literal["Z"] = "Z"
    world_frame: Literal["ENU"] = "ENU"
    generator: GeneratorInfo


class WGS84Point(StrictModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    alt_m: float = 0.0


class Georef(StrictModel):
    origin_wgs84: WGS84Point
    utm_zone: int = Field(ge=1, le=60)
    utm_north: bool = True
    epsg: int
    projector: str = "LocalCartesianUTM"


class OntologyClass(StrictModel):
    id: str
    stencil: int = Field(ge=1, le=249)
    color: tuple[int, int, int]
    parent: str | None = None

    @field_validator("color")
    @classmethod
    def _color_range(cls, v):
        if any(not 0 <= c <= 255 for c in v):
            raise ValueError("color channels must be 0..255")
        return v


class Ontology(StrictModel):
    classes: list[OntologyClass]

    @model_validator(mode="after")
    def _unique(self):
        for key in ("id", "stencil", "color"):
            vals = [getattr(c, key) for c in self.classes]
            if len(vals) != len(set(vals)):
                raise ValueError(f"ontology {key} values must be unique")
        return self

    def by_id(self) -> dict[str, OntologyClass]:
        return {c.id: c for c in self.classes}


class Transform(StrictModel):
    t: Vec3 = (0.0, 0.0, 0.0)
    r_quat: Quat = (1.0, 0.0, 0.0, 0.0)
    s: Vec3 = (1.0, 1.0, 1.0)


class PrimitiveGeom(StrictModel):
    kind: Literal["primitive"] = "primitive"
    shape: Literal["box", "cylinder", "prism"]
    size: Vec3 | None = None          # box: full extents, centred on node origin
    radius: float | None = None       # cylinder: centred on node origin
    height: float | None = None       # cylinder height / prism extrusion
    polygon: list[Vec2] | None = None  # prism: CCW outer ring in local XY, base z=0
    holes: list[list[Vec2]] = []       # prism holes (e.g. closed curb rings)

    @model_validator(mode="after")
    def _shape_fields(self):
        if self.shape == "box":
            if self.size is None or any(v <= 0 for v in self.size):
                raise ValueError("box requires positive size")
        elif self.shape == "cylinder":
            if not self.radius or not self.height or self.radius <= 0 or self.height <= 0:
                raise ValueError("cylinder requires positive radius and height")
        else:
            if not self.polygon or len(self.polygon) < 3 or not self.height or self.height <= 0:
                raise ValueError("prism requires polygon (>=3 pts) and positive height")
        return self


class HeightfieldGeom(StrictModel):
    kind: Literal["heightfield"] = "heightfield"
    file: str                    # attachments/*.f32.npy, row-major [rows, cols]
    size: tuple[float, float]    # metres (sx, sy), centred on node local origin
    rows: int = Field(ge=2)
    cols: int = Field(ge=2)
    # Optional M10 terrain material weights. The attachment is an HxWx4
    # float32 array whose channels are named by ``splat_channels`` and sum to 1.
    # Keeping these fields optional preserves worldspec/1.1 readers.
    splatmap_file: str | None = None
    splat_channels: tuple[str, ...] = (
        "meadow_grass", "forest_floor", "wet_bank_pebble", "steep_rock"
    )

    @model_validator(mode="after")
    def _splat_contract(self):
        if self.splatmap_file is not None and len(self.splat_channels) != 4:
            raise ValueError("heightfield splatmap requires exactly four channels")
        if len(set(self.splat_channels)) != len(self.splat_channels):
            raise ValueError("heightfield splat channels must be unique")
        return self


class MeshGeom(StrictModel):
    kind: Literal["mesh"] = "mesh"
    file: str                                 # attachments/*.obj (RH Z-up metres, v + vn + f)
    bounds_min: Vec3 | None = None            # optional cached local AABB min
    bounds_max: Vec3 | None = None            # optional cached local AABB max
    footprint: list[Vec2] | None = None       # optional 2D local XY polygon for fast spatial queries


class AssetGeom(StrictModel):
    kind: Literal["asset"] = "asset"
    asset_id: str


Geometry = Annotated[
    Union[PrimitiveGeom, HeightfieldGeom, MeshGeom, AssetGeom],
    Field(discriminator="kind"),
]


class Semantic(StrictModel):
    cls: str = Field(alias="class")
    instance_id: int = Field(ge=1)
    open_vocab: list[str] = []
    attributes: dict = {}
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Physics(StrictModel):
    body: Literal["static", "dynamic", "kinematic"] = "static"
    collision: Literal["box", "convex_hull", "none"] = "convex_hull"
    friction: float = Field(default=0.8, ge=0)
    restitution: float = Field(default=0.0, ge=0)


class Socket(StrictModel):
    name: str
    t: Vec3 = (0.0, 0.0, 0.0)
    r_quat: Quat = (1.0, 0.0, 0.0, 0.0)
    kind: Literal["attach", "support", "grasp", "portal"] = "attach"
    polygon: list[Vec2] | None = None


class Light(StrictModel):
    id: str
    kind: Literal["directional", "point", "area"] = "directional"
    t: Vec3 = (0.0, 0.0, 10.0)
    r_quat: Quat = (1.0, 0.0, 0.0, 0.0)
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    energy: float = 4.0
    size: float | None = None


class Environment(StrictModel):
    sky: tuple[float, float, float] | None = (0.5, 0.7, 0.9)
    ambient: float = 0.6
    lights: list[Light] = []
    hdri_asset_id: str | None = None
    sun_azimuth_deg: float = 140.0
    sun_elevation_deg: float = 45.0


class Node(StrictModel):
    id: str
    parent: str = "root"
    transform: Transform = Transform()
    geometry: Geometry | None = None
    semantic: Semantic | None = None
    physics: Physics | None = None
    material: str | None = None
    tags: list[str] = []
    sockets: list[Socket] = []
    affordances: dict = {}


class AssetRef(StrictModel):
    asset_id: str
    root_var: str | None = None       # e.g. ARTLIBRARY_ROOT (decision 2026-12-22 #4)
    rel_path: str | None = None
    content_hash: str | None = None
    fallback: Geometry | None = None
    mesh_rel_path: str | None = None
    dimensions_m: Vec3 | None = None
    pivot_offset: Vec3 = (0.0, 0.0, 0.0)
    front_axis: str = "+X"
    # Optional structured ArtLibrary inference.  Engines may ignore this
    # metadata, while binders and grounding QA use it to reject cross-domain
    # assets and choose a support contract.
    pcg: dict = {}


class Material(StrictModel):
    id: str
    base_color: tuple[float, float, float] = (0.5, 0.5, 0.5)
    roughness: float = 0.9
    textures: dict[str, str] = {}
    metallic: float = Field(default=0.0, ge=0.0, le=1.0)
    uv_scale_m: tuple[float, float] = (1.0, 1.0)
    pbr_asset_id: str | None = None


class CameraIntrinsics(StrictModel):
    model: Literal["pinhole"] = "pinhole"
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    fx: float
    fy: float
    cx: float
    cy: float


class Sensor(StrictModel):
    id: str
    kind: Literal["camera"] = "camera"
    rate_hz: float = 10.0
    intrinsics: CameraIntrinsics
    mount_node: str
    mount_t: Vec3 = (0.0, 0.0, 0.0)
    mount_r_quat: Quat = (1.0, 0.0, 0.0, 0.0)
    streams: list[str] = ["rgb", "depth", "semantic", "instance"]


class Waypoint(StrictModel):
    t_s: float = Field(ge=0)
    t: Vec3
    r_quat: Quat = (1.0, 0.0, 0.0, 0.0)
    speed_mps: float = 0.0


class Trajectory(StrictModel):
    id: str
    kind: Literal["polyline"] = "polyline"
    waypoints: list[Waypoint]


class WorldSpec(StrictModel):
    schema_version: Literal["worldspec/1.0", "worldspec/1.1"] = "worldspec/1.1"
    meta: Meta
    georef: Georef | None = None
    ontology: Ontology
    assets: list[AssetRef] = []
    materials: list[Material] = []
    nodes: list[Node]
    sensors: list[Sensor] = []
    trajectories: list[Trajectory] = []
    extensions: dict[str, Any] = {}
    environment: Environment | None = None

    @model_validator(mode="after")
    def _consistency(self):
        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("node ids must be unique")
        idset = set(ids) | {"root"}
        onto = self.ontology.by_id()
        inst: set[int] = set()
        for n in self.nodes:
            if n.parent not in idset:
                raise ValueError(f"node {n.id}: unknown parent {n.parent}")
            if n.geometry is not None and n.semantic is None:
                raise ValueError(f"node {n.id}: visible geometry requires semantic label")
            if n.semantic is not None:
                if n.semantic.cls not in onto:
                    raise ValueError(f"node {n.id}: semantic class {n.semantic.cls!r} not in ontology")
                if n.semantic.instance_id in inst:
                    raise ValueError(f"node {n.id}: duplicate instance_id {n.semantic.instance_id}")
                inst.add(n.semantic.instance_id)
        return self

    def node(self, node_id: str) -> Node:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def road_network(self):
        from .extensions import RoadNetwork
        if "road_network" not in self.extensions:
            raise KeyError("world has no road_network extension")
        return RoadNetwork.model_validate(self.extensions["road_network"])

    def world_pose(self, node: Node) -> tuple[np.ndarray, np.ndarray]:
        """Compose parent chain -> (translation, wxyz quat). Scale kept local."""
        from ..utils import quat_mul, quat_to_matrix
        t = np.array(node.transform.t, float)
        q = np.array(node.transform.r_quat, float)
        cur = node
        while cur.parent != "root":
            p = self.node(cur.parent)
            pt = np.array(p.transform.t, float)
            pq = np.array(p.transform.r_quat, float)
            ps = np.array(p.transform.s, float)
            t = pt + quat_to_matrix(pq) @ (ps * t)
            q = quat_mul(pq, q)
            cur = p
        return t, q
