"""Domain extension schemas. M1 implements road_network/1.0 (RFC-0001 §5.4)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]


class ExtModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Lane(ExtModel):
    id: str
    centerline: list[Vec3]
    width_m: float = Field(gt=0)
    speed_limit_mps: float = Field(gt=0)
    type: Literal["driving"] = "driving"
    successors: list[str] = []
    predecessors: list[str] = []
    left_neighbor: str | None = None
    right_neighbor: str | None = None
    junction: str | None = None
    turn_direction: Literal["straight", "left", "right"] | None = None
    node_refs: list[str] = []

    @model_validator(mode="after")
    def _pts(self):
        if len(self.centerline) < 2:
            raise ValueError(f"lane {self.id}: centerline needs >= 2 points")
        return self


class Roundabout(ExtModel):
    center: Vec2
    radius_m: float = Field(gt=0)
    entries: list[str] = []


class Junction(ExtModel):
    id: str
    kind: Literal["cross", "tee", "roundabout", "straight"]
    polygon: list[Vec2]
    roundabout: Roundabout | None = None


class Marking(ExtModel):
    kind: Literal["solid", "dashed", "crosswalk", "stop_line"]
    polyline: list[Vec2]
    node_ref: str | None = None


class RoadObject(ExtModel):
    node_ref: str
    static: bool = True


class SignLight(ExtModel):
    node_ref: str
    regulatory: str | None = None


class Lanelet2Info(ExtModel):
    projector: str = "LocalCartesianUTM"
    hints: dict = {}


class RoadNetwork(ExtModel):
    schema_version: Literal["road_network/1.0"] = "road_network/1.0"
    lanes: list[Lane]
    junctions: list[Junction] = []
    curbs: list[str] = []
    sidewalks: list[str] = []
    markings: list[Marking] = []
    signs_lights: list[SignLight] = []
    obstacles: list[RoadObject] = []
    lanelet2: Lanelet2Info = Lanelet2Info()

    @model_validator(mode="after")
    def _refs(self):
        ids = [l.id for l in self.lanes]
        if len(ids) != len(set(ids)):
            raise ValueError("lane ids must be unique")
        idset = set(ids)
        jset = {j.id for j in self.junctions}
        for l in self.lanes:
            for s in l.successors + l.predecessors:
                if s not in idset:
                    raise ValueError(f"lane {l.id}: unknown successor/predecessor {s}")
            if l.junction is not None and l.junction not in jset:
                raise ValueError(f"lane {l.id}: unknown junction {l.junction}")
            for nb in (l.left_neighbor, l.right_neighbor):
                if nb is not None and nb not in idset:
                    raise ValueError(f"lane {l.id}: unknown neighbor {nb}")
        return self

    def lane(self, lane_id: str) -> Lane:
        for l in self.lanes:
            if l.id == lane_id:
                return l
        raise KeyError(lane_id)

class TerrainFeature(ExtModel):
    kind: Literal["slope", "stairs", "stepping_stones", "gap", "rubble", "undulation"]
    params: dict = {}
    node_refs: list[str] = []


class FrictionZone(ExtModel):
    label: str
    polygon: list[Vec2]
    mu: float = Field(gt=0)
    stiffness_n_per_m: float | None = None
    node_ref: str | None = None


class TerrainTask(ExtModel):
    task_id: str
    start: Vec3
    goal: Vec3
    path_len_m: float
    level: int
    path: list[Vec3] = []


class TerrainField(ExtModel):
    schema_version: Literal["terrain_field/1.0"] = "terrain_field/1.0"
    base: dict
    layout: str = "grid"
    patch_dag: list[dict] = []
    features: list[TerrainFeature] = []
    friction_zones: list[FrictionZone] = []
    difficulty: dict = {}
    spawn_zones: list[list[Vec2]] = []
    tasks: list[TerrainTask] = []

class Storey(ExtModel):
    storey_id: str
    z_floor: float
    z_ceil: float
    rooms: list[str] = []


class Room(ExtModel):
    room_id: str
    kind: str
    floor_id: str
    polygon: list[Vec2]
    z_floor: float
    z_ceil: float


class Opening(ExtModel):
    kind: Literal["door", "window"] = "door"
    wall_id: str
    center: Vec2
    width_m: float
    height_m: float
    swing_poly: list[Vec2] = []


class Portal(ExtModel):
    from_floor: str
    to_floor: str
    x: float
    y: float
    z: float
    kind: Literal["stairs", "door", "ramp"] = "stairs"


class IndoorLayout(ExtModel):
    schema_version: Literal["indoor_layout/1.0"] = "indoor_layout/1.0"
    storeys: list[Storey]
    rooms: list[Room]
    openings: list[Opening] = []
    portals: list[Portal] = []
    wall_lines: list[dict] = []


class UrbanParcel(ExtModel):
    parcel_id: str
    block_id: str
    polygon: list[Vec2]
    land_use: Literal["building", "green", "mixed"] = "mixed"


class BuildingLot(ExtModel):
    lot_id: str
    parcel_id: str
    polygon: list[Vec2]
    podium_node: str
    tower_node: str
    height_m: float = Field(gt=0)


class RoofSurface(ExtModel):
    node_ref: str
    socket: str = "top_surface"
    polygon: list[Vec2]
    z: float


class CityBlock(ExtModel):
    block_id: str
    polygon: list[Vec2]
    parcel_ids: list[str] = []


class UrbanBlock(ExtModel):
    schema_version: Literal["urban_block/1.0"] = "urban_block/1.0"
    blocks: list[CityBlock]
    parcels: list[UrbanParcel]
    building_lots: list[BuildingLot] = []
    roof_surfaces: list[RoofSurface] = []
