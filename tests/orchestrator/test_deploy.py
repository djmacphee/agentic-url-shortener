"""Tests for deployment: real processes behind the local deployer, plus the engine wiring."""

from __future__ import annotations

import asyncio
import subprocess
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from orchestrator.deploy import DeployOutcome, LocalDeployer, probe
from orchestrator.procflags import NO_WINDOW
from orchestrator.project import DeployConfig
from orchestrator.runtime import build_engine
from orchestrator.scenarios import build_baseline, load_scenario
from orchestrator.types import RunStatus, StageStatus

SERVER = textwrap.dedent('''
    """Tiny HTTP server whose behaviour is chosen by the file `behaviour` next to it."""
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    mode = Path("behaviour").read_text().strip()
    if mode == "crash":
        sys.exit(3)
    seen = [0]

    class H(BaseHTTPRequestHandler):
        """Answer 200, or 500 once `mode` says so."""
        def do_GET(self):
            """Count the request and answer it."""
            seen[0] += 1
            bad = mode == "fail" or (mode == "decay" and seen[0] > 6)
            self.send_response(500 if bad else 200)
            self.end_headers()
        def log_message(self, *a):
            """Stay quiet."""

    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
''')


def _config(**kw: object) -> DeployConfig:
    """Build a quick deploy config that runs the tiny test server."""
    base = {"start_command": "python server.py {port}", "canary_steps": (10, 50, 100),
            "probes_per_step": 10, "soak_probes": 10, "startup_timeout_s": 5}
    return DeployConfig(**{**base, **kw})  # type: ignore[arg-type]


def _commit(repo: Path, mode: str) -> str:
    """Commit the tiny server with the given behaviour and return the commit SHA."""
    (repo / "server.py").write_text(SERVER, encoding="utf-8")
    (repo / "behaviour").write_text(mode, encoding="utf-8")
    for cmd in (["add", "-A"], ["commit", "-q", "--allow-empty", "-m", mode]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *cmd], cwd=repo,
                       check=True, capture_output=True, creationflags=NO_WINDOW)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                          capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Return an empty git repository to commit test servers into."""
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True,
                   creationflags=NO_WINDOW)
    return path


@pytest.fixture
def deployer(tmp_path: Path) -> Iterator[LocalDeployer]:
    """Return a local deployer, stopping every process it started afterwards."""
    dep = LocalDeployer(tmp_path / "deployments", _config())
    yield dep
    dep.stop_all()


def _serving(dep: LocalDeployer, sha: str) -> bool:
    """Report whether production is live on the given revision and answering."""
    live = dep.current("production")
    return bool(live and live.sha == sha and probe(live.url, ("/",), 1).errors == 0)


def test_first_deploy_then_canary_upgrade_stops_the_old_version(
        repo: Path, deployer: LocalDeployer) -> None:
    """A good release is promoted through every canary step and the old version is stopped."""
    v1 = _commit(repo, "ok")
    first = deployer.deploy("production", repo, v1, run_id="r1", canary=True)
    assert first.promoted and first.previous is None
    old = deployer.current("production")
    v2 = _commit(repo, "ok")
    second = deployer.deploy("production", repo, v2, run_id="r2", canary=True)
    assert second.promoted and second.previous == v1
    assert [s["step"] for s in second.steps] == [
        "start", "canary 10%", "canary 50%", "canary 100%", "soak (live)"]
    assert _serving(deployer, v2)
    assert old is not None and probe(old.url, ("/",), 1).errors == 1  # old version is stopped


def test_failing_canary_rolls_back_and_leaves_the_old_version_live(
        repo: Path, deployer: LocalDeployer) -> None:
    """A release that fails its canary is never promoted, and the old version keeps serving."""
    v1 = _commit(repo, "ok")
    assert deployer.deploy("production", repo, v1, run_id="r1", canary=True).promoted
    bad = _commit(repo, "decay")  # healthy at start, then failing under the 50% canary step
    out = deployer.deploy("production", repo, bad, run_id="r2", canary=True)
    assert out.outcome == "rolled_back" and "canary 50%" in out.reason
    assert _serving(deployer, v1)
    ledger = (deployer.root / "production" / "ledger.jsonl").read_text().splitlines()
    assert '"rolled_back"' in ledger[-1]


def test_version_that_fails_after_promotion_is_rolled_back(tmp_path: Path, repo: Path) -> None:
    """A release that passes the canary but fails while live is rolled back by the soak check."""
    deployer = LocalDeployer(tmp_path / "soak", _config(probes_per_step=3))
    try:
        v1 = _commit(repo, "ok")
        assert deployer.deploy("production", repo, v1, run_id="r1", canary=True).promoted
        decaying = _commit(repo, "decay")
        out = deployer.deploy("production", repo, decaying, run_id="r2", canary=False)
        assert out.outcome == "rolled_back" and "soak" in out.reason
        assert _serving(deployer, v1)
    finally:
        deployer.stop_all()


def test_unhealthy_start_is_never_promoted(repo: Path, deployer: LocalDeployer) -> None:
    """A release that answers every probe with an error is abandoned at start."""
    v1 = _commit(repo, "ok")
    assert deployer.deploy("production", repo, v1, run_id="r1", canary=True).promoted
    out = deployer.deploy("production", repo, _commit(repo, "fail"), run_id="r2", canary=True)
    assert out.outcome == "rolled_back" and "no healthy response" in out.reason
    assert _serving(deployer, v1)


def test_crash_on_start_is_rolled_back(repo: Path, deployer: LocalDeployer) -> None:
    """A release whose process exits on start is abandoned without touching the live one."""
    v1 = _commit(repo, "ok")
    assert deployer.deploy("production", repo, v1, run_id="r1", canary=True).promoted
    out = deployer.deploy("production", repo, _commit(repo, "crash"), run_id="r2", canary=True)
    assert out.outcome == "rolled_back" and "exited" in out.reason
    assert _serving(deployer, v1)


def test_unknown_environment_is_rejected(repo: Path, deployer: LocalDeployer) -> None:
    """Only staging and production exist."""
    with pytest.raises(ValueError, match="unknown environment"):
        deployer.deploy("prod", repo, _commit(repo, "ok"), run_id="r", canary=True)


@pytest.mark.parametrize("steps", [(), (10, 50), (50, 10, 100), (0, 100)])
def test_canary_steps_must_increase_and_end_at_100(steps: tuple[int, ...]) -> None:
    """Malformed canary plans are rejected when the project is loaded."""
    with pytest.raises(ValueError, match="canary_steps"):
        DeployConfig(canary_steps=steps)


class _FakeDeployer:
    """Deployer stand-in that reports a fixed outcome per environment."""

    def __init__(self, fail_env: str | None) -> None:
        """Remember which environment should fail its release."""
        self.fail_env = fail_env
        self.calls: list[tuple[str, bool]] = []

    def deploy(self, env: str, repo: Path, sha: str, *, run_id: str, canary: bool) -> DeployOutcome:
        """Record the call and report a promotion, or a rollback for the failing environment."""
        self.calls.append((env, canary))
        out = DeployOutcome(env, sha, None)
        if env == self.fail_env:
            out.outcome, out.reason = "rolled_back", "canary 10%: error rate 40% > 5%"
        return out


def _run(tmp_path: Path, deployer: object, **kw: object):
    """Run the greenfield scenario with deployment on, using the given deployer."""
    scenario = load_scenario("greenfield")
    engine, state = build_engine(scenario, root=tmp_path, backoff_scale=0,
                                 options={"deploy": True}, deployer_factory=lambda _: deployer,
                                 **kw)  # type: ignore[arg-type]
    engine.create_run("run", scenario.id, scenario.requirement,
                      baseline=build_baseline(scenario.baseline))
    return asyncio.run(engine.run("run")), state


def test_deploy_stages_run_after_merge_with_canary_only_in_production(tmp_path: Path) -> None:
    """With --deploy a merged run goes to staging, waits for approval, then canaries production."""
    fake = _FakeDeployer(fail_env=None)
    status, state = _run(tmp_path, fake)
    assert status == RunStatus.SUCCEEDED
    assert fake.calls == [("staging", False), ("production", True)]
    assert state.stage("run", "deploy_approval").status == StageStatus.SUCCEEDED


def test_failed_production_canary_fails_the_run_after_rolling_back(tmp_path: Path) -> None:
    """A rolled-back production release fails the run, with the reason on the stage."""
    status, state = _run(tmp_path, _FakeDeployer(fail_env="production"))
    assert status == RunStatus.FAILED
    stage = state.stage("run", "deploy_production")
    assert stage.status == StageStatus.FAILED and "rolled back" in (stage.error or "")
    assert state.stage("run", "merge").status == StageStatus.SUCCEEDED  # the merge stands


def test_failed_staging_stops_before_production_approval(tmp_path: Path) -> None:
    """A staging failure means nobody is asked to approve a production release."""
    fake = _FakeDeployer(fail_env="staging")
    status, state = _run(tmp_path, fake)
    assert status == RunStatus.FAILED
    assert fake.calls == [("staging", False)]
    assert state.stage("run", "deploy_approval").status == StageStatus.PENDING


def test_deploy_is_off_by_default(tmp_path: Path) -> None:
    """Without --deploy the deploy stages are skipped and nothing is deployed."""
    scenario = load_scenario("greenfield")
    fake = _FakeDeployer(fail_env=None)
    engine, state = build_engine(scenario, root=tmp_path, backoff_scale=0,
                                 deployer_factory=lambda _: fake)  # type: ignore[arg-type]
    engine.create_run("run", scenario.id, scenario.requirement,
                      baseline=build_baseline(scenario.baseline))
    assert asyncio.run(engine.run("run")) == RunStatus.SUCCEEDED
    assert fake.calls == []
    assert state.stage("run", "deploy_production").status == StageStatus.SKIPPED


def test_real_shortener_is_deployed_and_serves_traffic(tmp_path: Path) -> None:
    """The merged greenfield service is started for real in staging and production."""
    config = DeployConfig(probes_per_step=6, soak_probes=6, canary_steps=(50, 100))
    made: list[LocalDeployer] = []

    def factory(root: Path) -> LocalDeployer:
        """Build a local deployer and keep it so the test can stop its processes."""
        made.append(LocalDeployer(root, config))
        return made[-1]

    try:
        status, _ = _run_real(tmp_path, factory)
        assert status == RunStatus.SUCCEEDED
        live = made[-1].current("production")
        assert live is not None and probe(live.url, ("/healthz", "/readyz"), 4).errors == 0
    finally:
        for dep in made:
            dep.stop_all()


def _run_real(tmp_path: Path, factory):
    """Run the greenfield scenario with deployment on and the given deployer factory."""
    scenario = load_scenario("greenfield")
    engine, state = build_engine(scenario, root=tmp_path, backoff_scale=0,
                                 options={"deploy": True}, deployer_factory=factory)
    engine.create_run("run", scenario.id, scenario.requirement,
                      baseline=build_baseline(scenario.baseline))
    return asyncio.run(engine.run("run")), state
