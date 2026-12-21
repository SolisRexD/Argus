import pytest

from argus.datasets import export_world
from argus.generators.road import generate
from argus.ir.io import save_world


@pytest.fixture(scope="session")
def world_pkg(tmp_path_factory):
    d = tmp_path_factory.mktemp("argus_world")
    w, a, p = generate({"kind": "cross"}, 42, "w001")
    save_world(w, d / "world", a, p)
    return w, d / "world"


@pytest.fixture(scope="session")
def dataset_dir(world_pkg, tmp_path_factory):
    w, wd = world_pkg
    out = tmp_path_factory.mktemp("argus_ds") / "ds"
    export_world(w, wd, out)
    return out
