"""Incremental verification entry: fingerprint src/tests/configs; run pytest +
both M1 pipelines only when inputs changed; cache real results under verification/.
Usage: uv run python .agent-workbench/tools/verify.py [--force]
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from argus.utils import fingerprint, sha256_file  # noqa: E402

CACHE = ROOT / ".agent-workbench" / "verification" / "m1_cache.json"


def inputs_fp():
    files = {}
    for folder in ("src", "tests", "configs"):
        for p in sorted((ROOT / folder).rglob("*")):
            if p.is_file() and p.suffix in (".py", ".yaml", ".js", ".html"):
                files[p.relative_to(ROOT).as_posix()] = sha256_file(p)
    return fingerprint(files)


def main():
    force = "--force" in sys.argv
    fp = inputs_fp()
    if CACHE.is_file() and not force:
        cache = json.loads(CACHE.read_text("utf-8"))
        if cache.get("inputs") == fp and cache.get("passed"):
            print("verification cache valid; nothing changed since last green run")
            print(json.dumps({k: cache[k] for k in ("pytest", "pipelines")}, indent=2))
            return 0
    r = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ROOT, capture_output=True, text=True)
    tail = r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr[-500:]
    passed = r.returncode == 0
    pipelines = {}
    if passed:
        for name in ("road_demo", "roundabout_demo"):
            pr = subprocess.run([sys.executable, "-m", "argus.cli", "run",
                                 f"configs/pipelines/{name}.yaml"], cwd=ROOT,
                                capture_output=True, text=True)
            ok = pr.returncode == 0
            pipelines[name] = ok
            passed &= ok
            if not ok:
                print(pr.stdout[-2000:], pr.stderr[-2000:])
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps({"inputs": fp, "passed": passed, "pytest": tail,
                                 "pipelines": pipelines}, indent=2), "utf-8")
    print(tail)
    print("pipelines:", pipelines)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
