"""Observer / task specs (RFC-0002 §4). Aerial overlap defaults follow surveying
practice (decision #6): survey 0.80/0.70, mask_sparse 0.60/0.50."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .constraints import ConstraintUnion

AERIAL_PRESETS = {"survey": (0.80, 0.70), "mask_sparse": (0.60, 0.50)}


class ObserverSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    sensor_id: str = "cam_front"
    constraints: list[ConstraintUnion] = []


class StreetViewSpec(ObserverSpec):
    kind: str = "streetview"
    lane_ids: list[str] | None = None
    s_range: tuple[float, float] = (0.05, 0.95)
    lateral_frac: float = 0.6          # fraction of half lane width
    height_agl: tuple[float, float] = (1.5, 2.5)
    pitch_deg: tuple[float, float] = (-12.0, 4.0)
    yaw_jitter_deg: float = 8.0
    targets: list[dict] = Field(default_factory=lambda: [{"target_class": "building", "min_pixel_fraction": 0.02}])


class TrajectoryVideoSpec(ObserverSpec):
    """Fixed cadence, constant speed along one directed lane, in SI units."""
    kind: Literal["trajectory_video"] = "trajectory_video"
    lane_id: str | None = None
    start_s_m: float | None = Field(None, ge=0)
    fps: int = Field(12, ge=12, le=15)
    speed_mps: float = Field(6., ge=1., le=15.)
    camera_height_m: float = Field(1.85, ge=1., le=3.)
    pitch_deg: float = Field(-5., ge=-20., le=5.)


class AerialSpec(ObserverSpec):
    kind: str = "aerial"
    preset: str = "survey"
    gsd_m: float = 0.05
    overlap_forward: float | None = None
    overlap_side: float | None = None
    pitch_deg: float = -90.0
    roof_margin_m: float = 5.0
    region: list[tuple[float, float]] | None = None

    def overlaps(self) -> tuple[float, float]:
        if self.overlap_forward is not None and self.overlap_side is not None:
            return self.overlap_forward, self.overlap_side
        return AERIAL_PRESETS[self.preset]


class RobotTaskSpec(ObserverSpec):
    kind: str = "robot_task"
    level: int = Field(default=3, ge=1, le=5)
    n_tasks: int = 4
    robot_radius_m: float = 0.35
    min_path_m: float = 8.0
    max_path_m: float = 60.0

    def slope_max_deg(self) -> float:
        return {1: 10.0, 2: 18.0, 3: 26.0, 4: 33.0, 5: 40.0}[self.level]
