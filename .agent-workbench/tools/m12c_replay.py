"""Replay frozen M12-B observations through C1 rules without inferring or inventing RGB."""
import json
from pathlib import Path

from argus.qa.sim2real import LIMITS, frame_failures, pair_failures, summarize, view_regime
from argus.utils import sha256_file


def replay():
    path = Path(".agent-workbench/verification/m12b_sim2real_baseline.json")
    prior = json.loads(path.read_text("utf8"))
    assert prior["limits"] == LIMITS
    for module in ("models", "geometry", "perception"):
        file = f"src/argus/qa/sim2real_{module}.py"
        assert sha256_file(file) == prior["code_sha256"][file]
    clean, attacks = {}, {}
    for name, clip in prior["episodes"].items():
        groups = {}
        for frame in clip["frames"]:
            assert not frame_failures(frame, frame, promote=True)
            groups.setdefault(view_regime(frame["kind"]), []).append(frame)
        assert all(not pair_failures(p, p) for p in clip["pairs"])
        clean[name] = dict(
            source_fingerprint=clip["source_fingerprint"], summary=clip["summary"],
            regimes={k: dict(frame_indices=[f["frame_idx"] for f in fs], **summarize(fs))
                     for k, fs in groups.items()})
    for name, trial in prior["negatives"].items():
        hits = frame_failures(trial["source"], trial["edited"], promote=True)
        for pair in trial["adjacent_pairs"]:
            ref = prior["episodes"][trial["episode"]]["pairs"][pair["start"]]
            hits.extend(pair_failures(ref, pair))
        assert set(trial["required_failures"]) <= set(hits)
        attacks[name] = sorted(set(hits))
    assert len(attacks) == 5
    return dict(method="Replay of stored M12-B judge outputs, no new neural inference",
                source_sha256=sha256_file(path), limits_identical=True, judge_code_identical=True,
                limits=LIMITS, models=prior["models"], episodes=clean, negatives_rejected=attacks)


if __name__ == "__main__":
    data = replay()
    dest = Path("build/m12c/replay.json")
    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_text(json.dumps(data, indent=2), "utf8")
    for name in ("drive", "town"):
        before = data["episodes"][name]["regimes"]["street"]
        print(name, before["frame_indices"], before["miou"], before["per_class_iou"])
