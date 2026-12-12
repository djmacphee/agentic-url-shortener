"""Deployment: staging, canary release, promotion and automatic rollback.

The deployer runs a merged revision as a real process, checks it, and only then lets it take over.
Each environment keeps a `current.json` pointer, which stands in for a load balancer's target. A
release goes through these steps:

    1. extract the revision with `git archive` and start it on its own port;
    2. wait for it to answer a health probe, or abandon it;
    3. canary: at each step send that share of probe traffic to the new version and compare its
       error rate and p95 latency with the configured limits (production only);
    4. promote: point `current.json` at the new version, keeping the old one running;
    5. soak: probe the new version once more as the live one;
    6. on success stop the old version. On any failure stop the new one and leave the old one
       live, which is the rollback.

Probes are synthetic requests made by the orchestrator, not real user traffic. A deployment to
real infrastructure would replace `LocalDeployer` with one that talks to its router.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orchestrator.procflags import NO_WINDOW
from orchestrator.project import DeployConfig
from orchestrator.runners import scrubbed_env

ENVIRONMENTS = ("staging", "production")


@dataclass(frozen=True)
class Instance:
    """One running copy of a release.

    Attributes:
        env: Environment the instance belongs to.
        sha: Git revision the instance runs.
        port: Local port it listens on.
        pid: Operating-system process id.
        path: Directory holding the extracted release.
    """

    env: str
    sha: str
    port: int
    pid: int
    path: str

    @property
    def url(self) -> str:
        """Return the instance's base URL.

        Returns:
            The `http://127.0.0.1:<port>` address.
        """
        return f"http://127.0.0.1:{self.port}"


@dataclass(frozen=True)
class ProbeStats:
    """The result of a batch of probe requests.

    Attributes:
        requests: Number of requests made.
        errors: Number that failed (a non-2xx status, a timeout or a refused connection).
        p95_ms: 95th-percentile latency in milliseconds.
    """

    requests: int
    errors: int
    p95_ms: float

    @property
    def error_rate(self) -> float:
        """Return the fraction of requests that failed.

        Returns:
            Errors divided by requests, or 0 when there were no requests.
        """
        return self.errors / self.requests if self.requests else 0.0


@dataclass
class DeployOutcome:
    """What a deployment did, in a form fit for the audit log.

    Attributes:
        env: Environment deployed to.
        sha: Revision deployed.
        previous: Revision that was live before, or None for a first deployment.
        outcome: `promoted` or `rolled_back`.
        steps: One entry per check made, with its numbers and whether it passed.
        reason: Why the release was rolled back, empty when it was promoted.
    """

    env: str
    sha: str
    previous: str | None
    outcome: str = "promoted"
    steps: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""

    @property
    def promoted(self) -> bool:
        """Report whether the new version is now live.

        Returns:
            True when the outcome is `promoted`.
        """
        return self.outcome == "promoted"

    def to_dict(self) -> dict[str, Any]:
        """Convert the outcome to a plain dict with a one-line summary.

        Returns:
            The fields plus a `summary` string.
        """
        verb = "promoted" if self.promoted else f"rolled back ({self.reason})"
        return {**asdict(self), "summary": f"{self.env}: {self.sha[:8]} {verb}"}


def probe(base_url: str, paths: tuple[str, ...], count: int, timeout_s: float = 3.0) -> ProbeStats:
    """Send probe requests to an instance, cycling through the paths.

    Args:
        base_url: Instance address without a trailing slash.
        paths: Paths to request in rotation.
        count: Number of requests to make.
        timeout_s: Per-request timeout in seconds.

    Returns:
        The request count, the number that failed and the p95 latency.
    """
    latencies: list[float] = []
    errors = 0
    for i in range(count):
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(  # noqa: S310 - the base URL is always http://127.0.0.1
                    base_url + paths[i % len(paths)], timeout=timeout_s) as resp:
                errors += 0 if 200 <= resp.status < 300 else 1
        except (urllib.error.URLError, OSError):
            errors += 1
        latencies.append((time.perf_counter() - start) * 1000)
    latencies.sort()
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    return ProbeStats(count, errors, round(p95, 1))


def free_port() -> int:
    """Find a TCP port that is free on the loopback interface.

    Returns:
        The port number.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stop_pid(pid: int) -> None:
    """Stop a process and its children, ignoring one that has already gone.

    Args:
        pid: Process id to stop.
    """
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],  # noqa: S603, S607
                       capture_output=True, check=False, creationflags=NO_WINDOW)
        return
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, 15)


class LocalDeployer:
    """Deploy revisions as local processes, blue/green, with a canary and automatic rollback.

    Args:
        root: Directory holding every environment: `<root>/<env>/releases/<sha>`, the data file,
            `current.json` and `ledger.jsonl`.
        config: The project's deployment settings.

    Attributes:
        root: Directory holding every environment.
        config: The project's deployment settings.
    """

    def __init__(self, root: Path, config: DeployConfig) -> None:
        self.root = root
        self.config = config

    def current(self, env: str) -> Instance | None:
        """Return the live instance of an environment.

        Args:
            env: Environment name.

        Returns:
            The instance named by `current.json`, or None when nothing is deployed or the
            recorded instance no longer answers.
        """
        pointer = self.root / env / "current.json"
        if not pointer.exists():
            return None
        inst = Instance(**json.loads(pointer.read_text(encoding="utf-8")))
        return inst if probe(inst.url, ("/",), 1).requests and self._alive(inst) else None

    def deploy(self, env: str, repo: Path, sha: str, *, run_id: str, canary: bool) -> DeployOutcome:
        """Release a revision to an environment, rolling back if it misbehaves.

        Args:
            env: Environment name, `staging` or `production`.
            repo: Git repository holding the revision.
            sha: Revision to deploy.
            run_id: Run that asked for the deployment, recorded in the ledger.
            canary: Whether to step traffic up in stages. Without it the new version gets one
                round of probes at full traffic.

        Returns:
            The outcome. `promoted` means the new version is live. `rolled_back` means the
            previous version, if any, is still live.

        Raises:
            ValueError: `env` is not a known environment.
        """
        if env not in ENVIRONMENTS:
            raise ValueError(f"unknown environment {env!r}")
        previous = self.current(env)
        out = DeployOutcome(env, sha, previous.sha if previous else None)
        new: Instance | None = None
        try:
            new = self._start(env, repo, sha)
            out.steps.append({"step": "start", "port": new.port, "passed": True})
            steps = self.config.canary_steps if canary and previous else (100,)
            for pct in steps:
                self._canary_step(out, new, previous, pct)
            self._point_at(new)
            self._soak(out, new)
            if previous and previous.sha != new.sha:
                stop_pid(previous.pid)
        except _Unhealthy as exc:
            out.outcome, out.reason = "rolled_back", str(exc)
            if new:
                stop_pid(new.pid)
            if previous:
                self._point_at(previous)
        self._ledger(env, run_id, out)
        self._prune(env)
        return out

    def stop_all(self) -> None:
        """Stop every instance this deployer has started, for test clean-up and teardown."""
        for env in ENVIRONMENTS:
            pids = self.root / env / "pids"
            if pids.exists():
                for line in pids.read_text(encoding="utf-8").split():
                    stop_pid(int(line))
                pids.unlink()

    def _alive(self, inst: Instance) -> bool:
        """Check that an instance answers its first probe path.

        Args:
            inst: The instance to check.

        Returns:
            True when the probe succeeded.
        """
        return probe(inst.url, self.config.probe_paths[:1], 1).errors == 0

    def _start(self, env: str, repo: Path, sha: str) -> Instance:
        """Extract a revision, start it and wait until it is healthy.

        Args:
            env: Environment name.
            repo: Git repository holding the revision.
            sha: Revision to start.

        Returns:
            The running instance.

        Raises:
            _Unhealthy: The process exited or never answered a probe within the timeout.
        """
        release = self.root / env / "releases" / sha
        if release.exists():
            shutil.rmtree(release)
        release.mkdir(parents=True)
        archive = subprocess.run(["git", "archive", "--format=tar", sha], cwd=repo,  # noqa: S603, S607
                                 capture_output=True, check=True,
                                 creationflags=NO_WINDOW).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(release, filter="data")  # noqa: S202 - our own archive, data filter
        port = free_port()
        env_vars = scrubbed_env(release)
        env_vars.update({"DATABASE_URL": f"sqlite:///{(self.root / env / 'data.db').as_posix()}",
                         "BASE_URL": f"http://127.0.0.1:{port}"})
        argv = shlex.split(self.config.start_command.replace("{port}", str(port)))
        if argv and argv[0] == "python":
            argv[0] = sys.executable
        # CREATE_NEW_PROCESS_GROUP exists only on Windows, so look it up by name to type-check on
        # Linux. Use a hidden console (NO_WINDOW), not DETACHED_PROCESS: the venv's python.exe
        # starts the real interpreter as a child, and with no console at all that child opens
        # its own window.
        win_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | NO_WINDOW
        flags: dict[str, Any] = ({"creationflags": win_flags} if os.name == "nt"
                                 else {"start_new_session": True})
        with (release / "server.log").open("wb") as log:
            proc = subprocess.Popen(argv, cwd=release, env=env_vars, stdout=log,  # noqa: S603
                                    stderr=subprocess.STDOUT, **flags)
        with (self.root / env / "pids").open("a", encoding="utf-8") as pids:
            pids.write(f"{proc.pid}\n")
        inst = Instance(env, sha, port, proc.pid, str(release))
        deadline = time.monotonic() + self.config.startup_timeout_s
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise _Unhealthy(f"process exited with code {proc.returncode} on start")
            if self._alive(inst):
                return inst
            time.sleep(0.2)
        stop_pid(proc.pid)
        raise _Unhealthy(f"no healthy response within {self.config.startup_timeout_s:g}s")

    def _canary_step(self, out: DeployOutcome, new: Instance, old: Instance | None,
                     pct: int) -> None:
        """Send one step's share of probe traffic to the new version and judge it.

        Args:
            out: Outcome to record the step in.
            new: The version being released.
            old: The live version, which takes the rest of the traffic, or None.
            pct: Percentage of probe traffic to send to the new version.

        A failing step raises `_Unhealthy` (through `_judge`), which `deploy` turns into a rollback.
        """
        cfg = self.config
        n_new = max(1, round(cfg.probes_per_step * pct / 100))
        stats = probe(new.url, cfg.probe_paths, n_new)
        step: dict[str, Any] = {"step": f"canary {pct}%", "requests": stats.requests,
                                "error_rate": round(stats.error_rate, 3), "p95_ms": stats.p95_ms}
        if old and pct < 100:
            base = probe(old.url, cfg.probe_paths, cfg.probes_per_step - n_new)
            step["baseline_error_rate"] = round(base.error_rate, 3)
        self._judge(out, step, stats)

    def _soak(self, out: DeployOutcome, new: Instance) -> None:
        """Probe the new version after it has taken over, to catch a late failure.

        Args:
            out: Outcome to record the step in.
            new: The version that is now live.

        A failing check raises `_Unhealthy` (through `_judge`), which `deploy` turns into a
        rollback.
        """
        stats = probe(new.url, self.config.probe_paths, self.config.soak_probes)
        self._judge(out, {"step": "soak (live)", "requests": stats.requests,
                          "error_rate": round(stats.error_rate, 3), "p95_ms": stats.p95_ms}, stats)

    def _judge(self, out: DeployOutcome, step: dict[str, Any], stats: ProbeStats) -> None:
        """Record a step and fail it when it is over a limit.

        Args:
            out: Outcome to record the step in.
            step: The step's description and numbers.
            stats: The probe result to judge.

        Raises:
            _Unhealthy: The error rate or the p95 latency is over its limit.
        """
        cfg = self.config
        problems = []
        if stats.error_rate > cfg.max_error_rate:
            problems.append(f"error rate {stats.error_rate:.0%} > {cfg.max_error_rate:.0%}")
        if stats.p95_ms > cfg.max_p95_ms:
            problems.append(f"p95 {stats.p95_ms:g}ms > {cfg.max_p95_ms:g}ms")
        out.steps.append({**step, "passed": not problems})
        if problems:
            raise _Unhealthy(f"{step['step']}: {'; '.join(problems)}")

    def _point_at(self, inst: Instance) -> None:
        """Make an instance the live one by rewriting `current.json`.

        Args:
            inst: The instance to route traffic to.
        """
        pointer = self.root / inst.env / "current.json"
        tmp = pointer.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(inst)), encoding="utf-8")
        tmp.replace(pointer)

    def _ledger(self, env: str, run_id: str, out: DeployOutcome) -> None:
        """Append the outcome to the environment's deployment history.

        Args:
            env: Environment name.
            run_id: Run that asked for the deployment.
            out: The outcome to record.
        """
        entry = {"at": datetime.now(UTC).isoformat(), "run_id": run_id, "sha": out.sha,
                 "previous": out.previous, "outcome": out.outcome, "reason": out.reason}
        with (self.root / env / "ledger.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def _prune(self, env: str) -> None:
        """Delete the oldest release directories beyond the configured number.

        Args:
            env: Environment name.
        """
        releases = sorted((self.root / env / "releases").iterdir(), key=lambda p: p.stat().st_mtime)
        live = self.current(env)
        for old in releases[:-self.config.keep_releases]:
            if not live or old.name != live.sha:
                shutil.rmtree(old, ignore_errors=True)


class _Unhealthy(Exception):
    """Raised inside a deployment when the new version fails a check, to trigger rollback."""
