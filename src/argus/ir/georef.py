"""Georeferencing: ENU <-> WGS84 <-> UTM, LocalCartesianUTM map frame, convergence.

Conventions (locked with Autoware / Gazebo sources, see DECISIONS.md):
- IR world frame: true ENU at georef origin, metres.
- Autoware map frame ("local_x/local_y"): exact UTM minus origin UTM
  (== lanelet2 UtmProjector(useOffset=true), projector_type LocalCartesianUTM).
- Gazebo world frame for georeferenced worlds: aligned with that map frame.
  ENU->map is a conformal map k*Rz(alpha); alpha equals the UTM meridian
  convergence at the origin. SDF spherical_coordinates/heading_deg = alpha
  (angle rotating world +X away from true east, east->north positive).
"""
from __future__ import annotations

import math

import numpy as np
from pyproj import Proj, Transformer

PRESETS = {
    "generic": dict(lat=31.2304, lon=121.4737, alt_m=4.0, utm_zone=51, utm_north=True, epsg=32651),
    "nwpu_changan": dict(lat=34.03141101072658, lon=108.75914732708789, alt_m=0.0,
                         utm_zone=49, utm_north=True, epsg=32649),
}


class GeoRef:
    """Projection helper built from an IR Georef model (or preset dict)."""

    def __init__(self, georef):
        if hasattr(georef, "model_dump"):
            g = georef.model_dump()
            self.lat = g["origin_wgs84"]["lat"]
            self.lon = g["origin_wgs84"]["lon"]
            self.alt = g["origin_wgs84"]["alt_m"]
            self.epsg = g["epsg"]
            self.zone = g["utm_zone"]
            self.north = g["utm_north"]
            self.projector = g["projector"]
        else:
            g = dict(georef)
            self.lat, self.lon, self.alt = g["lat"], g["lon"], g.get("alt_m", 0.0)
            self.epsg, self.zone, self.north = g["epsg"], g["utm_zone"], g.get("utm_north", True)
            self.projector = g.get("projector", "LocalCartesianUTM")
        topo = f"+lat_0={self.lat!r} +lon_0={self.lon!r} +h_0={self.alt!r} +ellps=WGS84"
        self._enu2ll = Transformer.from_pipeline(
            f"+proj=pipeline +step +inv +proj=topocentric {topo} +step +inv +proj=cart +ellps=WGS84")
        self._ll2enu = Transformer.from_pipeline(
            f"+proj=pipeline +step +proj=cart +ellps=WGS84 +step +proj=topocentric {topo}")
        self._ll2utm = Transformer.from_crs("EPSG:4326", f"EPSG:{self.epsg}", always_xy=True)
        self._utm2ll = Transformer.from_crs(f"EPSG:{self.epsg}", "EPSG:4326", always_xy=True)
        self.origin_utm = self._ll2utm.transform(self.lon, self.lat)
        f = Proj(f"EPSG:{self.epsg}").get_factors(self.lon, self.lat)
        self.convergence_deg = float(f.meridian_convergence)
        self.point_scale = float(f.tissot_semimajor)  # conformal: isotropic point scale k
        # Exact affine ENU->map frame from two basis probes (curvature residual
        # over a 100 m test site is sub-millimetre; QA locks tolerance 5 mm).
        pe = np.array(self.enu_to_local(100.0, 0.0, 0.0)[:2]) / 100.0
        pn = np.array(self.enu_to_local(0.0, 100.0, 0.0)[:2]) / 100.0
        self._m2 = np.column_stack([pe, pn])
        # coordinate rotation ENU->map frame (== PROJ meridian convergence here)
        self.frame_rotation_deg = math.degrees(math.atan2(self._m2[1, 0], self._m2[0, 0]))
        # SDF heading_deg = angle from true East to world +X (gz-math docs),
        # i.e. the FRAME rotation = negative of the coordinate rotation.
        # Empirically locked by NavSat probe (WSL gz 8.15): +1.254532 matches
        # truth to ~5 mm; -1.254532 drifts ~2.2 m at 50 m.
        self.heading_deg = -self.frame_rotation_deg

    @classmethod
    def from_preset(cls, name: str) -> "GeoRef":
        if name not in PRESETS:
            raise KeyError(f"unknown georef preset {name!r}; available: {sorted(PRESETS)}")
        return cls(PRESETS[name])

    def enu_to_wgs84(self, e, n, u=0.0):
        e = np.asarray(e, float); n = np.asarray(n, float)
        u = np.broadcast_to(np.asarray(u, float), e.shape)
        lon, lat, h = self._enu2ll.transform(e, n, u)
        return lat, lon, h

    def wgs84_to_enu(self, lat, lon, h=0.0):
        lat = np.asarray(lat, float); lon = np.asarray(lon, float)
        h = np.broadcast_to(np.asarray(h, float), lat.shape)
        e, n, u = self._ll2enu.transform(lon, lat, h)
        return e, n, u

    def enu_to_utm(self, e: float, n: float, u: float = 0.0):
        lat, lon, _ = self.enu_to_wgs84(e, n, u)
        return self._ll2utm.transform(lon, lat)

    def utm_to_enu(self, easting: float, northing: float, u: float = 0.0):
        lon, lat = self._utm2ll.transform(easting, northing)
        return self.wgs84_to_enu(lat, lon, u)

    def enu_to_local(self, e, n, u=0.0):
        """Autoware LocalCartesianUTM map frame: exact UTM minus origin UTM."""
        e = np.asarray(e, float); n = np.asarray(n, float)
        x, y = self.enu_to_utm(e, n, u)
        return x - self.origin_utm[0], y - self.origin_utm[1], u

    def local_to_enu(self, x, y, u=0.0):
        x = np.asarray(x, float); y = np.asarray(y, float)
        return self.utm_to_enu(x + self.origin_utm[0], y + self.origin_utm[1], u)

    def map_frame_matrix(self) -> np.ndarray:
        """3x3 affine ENU->Gazebo/map frame (k*Rz(alpha) in XY, z untouched)."""
        m = np.eye(3)
        m[:2, :2] = self._m2
        return m

    def projector_info(self) -> dict:
        return {
            "projector_type": self.projector,
            "vertical_datum": "WGS84",
            "map_origin": {"latitude": self.lat, "longitude": self.lon, "altitude": self.alt},
        }
