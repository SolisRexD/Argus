import json
import random
from argus.generators.indoor import generate
from argus.ir.io import save_world
from argus.observers.ovon import OVONEpisodeSpec, sample_ovon
from argus.oracles import Oracles
from argus.pcg.seeds import SeedTree


def test_cross_floor_ovon_episode(tmp_path):
    w, a, p = generate({"storeys": 2}, 11, "duplex_cross")
    save_world(w, tmp_path / "world", a, p)
    spec = OVONEpisodeSpec(n_episodes=10, cross_floor=True)
    episodes, _, _ = sample_ovon(w, Oracles(w, tmp_path / "world"), spec,
                                 SeedTree(19).stream("observer").derive("ovon"), 10)
    assert len(episodes) == 10
    assert any(e["start_floor"] != e["goal_floor"] for e in episodes)
    assert all(e["start_floor"] in ("storey_0", "storey_1") for e in episodes)
