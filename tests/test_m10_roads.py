"""M10 road-return and bridge-assembly contracts."""
import numpy as np

from argus.pcg.road_assembly import circular_fillet


def test_circular_fillet_is_tangent_and_adaptively_sampled():
    pts = circular_fillet((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), 4.0, step=0.25)
    assert len(pts) >= 20
    # Tangency points lie on the two arm rays and preserve the requested
    # radius from the inferred circle centre.
    assert abs(pts[0, 1]) < 1e-6
    assert abs(pts[-1, 0]) < 1e-6
    ds = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    assert ds.max() <= 0.31
    # The quarter-return is smooth and has no duplicate vertices.
    assert np.all(ds > 1e-6)


def test_circular_fillet_degenerate_arms_returns_safe_segment():
    pts = circular_fillet((2.0, 3.0), (0.0, 0.0), (1.0, 0.0), 2.0)
    assert pts.shape == (2, 2)
    assert np.isfinite(pts).all()
