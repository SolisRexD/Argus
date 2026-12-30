import numpy as np

from argus.pcg.seeds import SeedTree
from argus.pcg.stochastic import beta, dirichlet_multinomial, inhomogeneous_poisson, lognormal, neyman_scott, truncated_normal, zipf_choice
from argus.qa.statistics import anti_periodicity, clark_evans_index, distribution_summary, normalized_entropy

def test_seed_tree_and_point_processes_are_deterministic():
    tree = SeedTree(42)
    f = lambda x, y: 0.08 + 0.02 * np.asarray(x) / 20
    a = inhomogeneous_poisson(f, (0, 20, 0, 20), tree, max_intensity=.12)
    b = inhomogeneous_poisson(f, (0, 20, 0, 20), tree, max_intensity=.12)
    assert np.array_equal(a, b)
    c = neyman_scott(.025, 5, 1.2, (0, 20, 0, 20), tree, hard_core=.05)
    assert c.ndim == 2 and c.shape[1] == 2 and np.all((c >= 0) & (c <= 20))

def test_probability_families_have_expected_support_and_spread():
    normal = truncated_normal(0, 1, -1, 1, 100, 7)
    assert np.all((normal >= -1) & (normal <= 1))
    assert np.all(lognormal(0, .2, 100, 7) > 0)
    values = beta(2, 5, 100, 7)
    assert np.all((values >= 0) & (values <= 1))
    counts = dirichlet_multinomial([1, 2, 3], 40, size=20, seed=7)
    assert counts.shape == (20, 3) and np.all(counts.sum(axis=1) == 40)
    choices = zipf_choice(tuple("abcdef"), 1.25, size=300, seed=7)
    assert len(set(choices.tolist())) >= 4

def test_statistics_reject_periodic_rotation_and_detect_cluster_shape():
    periodic = ["a", "b", "c"] * 30
    randomish = np.random.default_rng(7).choice(list("abcdef"), 90)
    assert not anti_periodicity(periodic, threshold=.65)
    assert anti_periodicity(randomish, threshold=.65)
    assert normalized_entropy(randomish) > .8
    clustered = neyman_scott(.04, 8, .7, (0, 30, 0, 30), 99)
    assert clark_evans_index(clustered, (0, 30, 0, 30)) < .85
    summary = distribution_summary(np.arange(20))
    assert summary["count"] == 20 and summary["std"] > 0
