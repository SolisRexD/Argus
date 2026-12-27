import numpy as np
import pytest

from argus.ir.core import HeightfieldGeom
from argus.pcg.hydrology import build_hydrology


def _cfg():
    return {"extent_m": 240, "river_width_m": 10, "relief_m": 24,
            "tributaries": 2, "lake": True, "m10": True}


def test_splatmap_is_normalized_and_has_four_named_channels():
    field = build_hydrology(_cfg(), 17)
    assert field.splatmap.shape[-1] == 4
    assert np.isfinite(field.splatmap).all()
    assert np.all(field.splatmap >= 0)
    assert np.allclose(field.splatmap.sum(axis=-1), 1.0, atol=2e-5)
    out = {}
    published = field.publish(out)
    assert published["splat_channels"] == ["meadow_grass", "forest_floor",
                                             "wet_bank_pebble", "steep_rock"]
    assert out[published["splatmap_file"]].dtype == np.float32


def test_terrain_and_splatmap_are_seed_deterministic_and_nonflat():
    a = build_hydrology(_cfg(), 99)
    b = build_hydrology(_cfg(), 99)
    c = build_hydrology(_cfg(), 100)
    np.testing.assert_array_equal(a.grid.elevation, b.grid.elevation)
    np.testing.assert_array_equal(a.splatmap, b.splatmap)
    assert not np.array_equal(a.grid.elevation, c.grid.elevation)
    assert float(np.ptp(a.grid.elevation)) > 5.0
    # Multiple channels must carry meaningful mass in a large site.
    assert np.all(a.splatmap.mean(axis=(0, 1)) > 0.01)


def test_heightfield_splat_contract_rejects_bad_channel_count():
    with pytest.raises(ValueError):
        HeightfieldGeom(file="h.npy", size=(10, 10), rows=2, cols=2,
                        splatmap_file="s.npy", splat_channels=("grass",))
