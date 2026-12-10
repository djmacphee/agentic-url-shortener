"""Scenario definitions (YAML) and workspace baselines.

A scenario provides the requirement text, the starting codebase (baseline), scripted human inputs
for unattended demos, scripted stakeholder events (requirement amendments), and injected faults that
exercise the recovery paths.

Baselines:
  empty                 greenfield: an empty repository
  reference             the reference shortener in this repo (shortener/ and tests/shortener/)
  reference+<seed>      the reference with a seeded defect applied (brownfield bug fixing)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCENARIO_DIR = REPO_ROOT / "scenarios"
RECORDED_DIR = SCENARIO_DIR / "recorded"

# Seeded defects: (path, exact text to replace, replacement)
SEEDS: dict[str, list[tuple[str, str, str]]] = {
    # A refactor "for atomicity" dropped the counter update. Stats then report total_clicks=0
    # while the daily breakdown shows clicks. The test that would have caught it was weakened
    # in the same change, which is why it shipped.
    "click_counter_bug": [
        ("shortener/services/links.py",
         """    session.add(Click(link_id=link.id, referrer=(referrer or None), user_agent=user_agent))
    session.execute(
        update(Link).where(Link.id == link.id).values(click_count=Link.click_count + 1)
    )
    session.commit()""",
         """    session.add(Click(link_id=link.id, referrer=(referrer or None), user_agent=user_agent))
    session.commit()"""),
        ("tests/shortener/test_api.py",
         """    stats = client.get(f"/links/{code}/stats").json()
    assert stats["total_clicks"] == 3
""",
         """    stats = client.get(f"/links/{code}/stats").json()
"""),
    ],
}


@dataclass
class Scenario:
    id: str
    title: str
    kind: str
    requirement: str
    baseline: str = "empty"
    human_inputs: dict[str, str] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    faults: list[dict[str, Any]] = field(default_factory=list)
    demonstrates: list[str] = field(default_factory=list)


def load_scenario(name_or_path: str) -> Scenario:
    path = Path(name_or_path)
    if not path.exists():
        path = SCENARIO_DIR / f"{name_or_path}.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Scenario(**data)


def list_scenarios() -> list[str]:
    return sorted(p.stem for p in SCENARIO_DIR.glob("*.yaml"))


def reference_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for root in ("shortener", "tests/shortener"):
        for p in sorted((REPO_ROOT / root).rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            files[p.relative_to(REPO_ROOT).as_posix()] = p.read_text(encoding="utf-8")
    files["tests/__init__.py"] = ""
    return files


def build_baseline(spec: str) -> dict[str, str]:
    if spec == "empty":
        return {}
    base, _, seed = spec.partition("+")
    if base != "reference":
        raise ValueError(f"unknown baseline {spec!r}")
    files = reference_files()
    if seed:
        for path, old, new in SEEDS[seed]:
            if files[path].count(old) != 1:
                raise ValueError(f"seed {seed!r} does not apply cleanly to {path}")
            files[path] = files[path].replace(old, new)
    return files
