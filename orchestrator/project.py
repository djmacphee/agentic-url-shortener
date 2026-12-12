"""Target-project configuration: what the pipeline builds, kept apart from how it builds it.

A project is a YAML file in `projects/`. It names the application's packages, the third-party
packages agents may import, and the project-specific text of the agent prompts. A scenario picks its
project with `project: <name>`; the default is the URL shortener.

A project can only *add* to the governance rules. The protected paths, secret scans and base
approval paths in `orchestrator/policy.py` always apply and cannot be switched off from here.

Conventions every project shares: Python code in top-level packages, pytest tests in `tests/`, and
documentation in `docs/` or `README.md`.
"""

from __future__ import annotations

import sys
from fnmatch import fnmatch
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from orchestrator.policy import PolicyConfig

PROJECT_DIR = Path(__file__).resolve().parents[1] / "projects"
DEFAULT_PROJECT = "shortener"

# Directories other stages own, so `implement` must not be given them as source packages.
RESERVED_PACKAGES = frozenset({"tests", "docs"})


class DeployConfig(BaseModel):
    """How a project is deployed and when a release counts as healthy.

    Attributes:
        start_command: Command that starts one instance. `{port}` is replaced with a free port,
            and a leading `python` means the orchestrator's own interpreter.
        probe_paths: HTTP paths probed on an instance, in rotation.
        startup_timeout_s: Seconds to wait for a new instance to answer its first probe.
        canary_steps: Percentages of probe traffic sent to the new version, in order. The last
            step is the full promotion.
        probes_per_step: Probe requests made at each canary step.
        soak_probes: Probe requests made against the new version after it has taken over.
        max_error_rate: Highest fraction of failed probes a step may have.
        max_p95_ms: Highest 95th-percentile probe latency, in milliseconds, a step may have.
        keep_releases: Release directories kept on disk per environment.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_command: str = "python -m uvicorn shortener.app:app --host 127.0.0.1 --port {port}"
    probe_paths: tuple[str, ...] = ("/healthz", "/readyz")
    startup_timeout_s: float = Field(default=30.0, gt=0)
    canary_steps: tuple[int, ...] = (10, 50, 100)
    probes_per_step: int = Field(default=20, ge=1)
    soak_probes: int = Field(default=20, ge=1)
    max_error_rate: float = Field(default=0.05, ge=0, le=1)
    max_p95_ms: float = Field(default=1000.0, gt=0)
    keep_releases: int = Field(default=3, ge=2)

    @field_validator("canary_steps")
    @classmethod
    def _check_steps(cls, steps: tuple[int, ...]) -> tuple[int, ...]:
        """Require canary steps that increase and end at 100 per cent.

        Args:
            steps: The configured percentages.

        Returns:
            The percentages, unchanged.

        Raises:
            ValueError: The steps are empty, not strictly increasing, or do not end at 100.
        """
        if not steps or steps[-1] != 100 or list(steps) != sorted(set(steps)) or steps[0] < 1:
            raise ValueError("canary_steps must increase from at least 1 and end at 100")
        return steps


class Project(BaseModel):
    """The system a run builds or changes.

    Attributes:
        name: Short identifier, also the YAML file stem.
        description: Noun phrase that completes "a delivery pipeline for ..." in every prompt.
        packages: Top-level Python packages holding the application code.
        allowed_packages: Import names of the third-party packages agents may use. They must be
            installed in the orchestrator's environment, because the tests run there.
        test_instructions: Project-specific guidance for the test agent.
        approval_paths: Extra glob patterns whose changes need human approval.
        deploy: How the project is deployed. The defaults suit the URL shortener.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    packages: tuple[str, ...] = Field(min_length=1)
    allowed_packages: tuple[str, ...] = ("pytest",)
    test_instructions: str = ""
    approval_paths: tuple[str, ...] = ()
    deploy: DeployConfig = Field(default_factory=DeployConfig)

    @field_validator("packages")
    @classmethod
    def _check_packages(cls, packages: tuple[str, ...]) -> tuple[str, ...]:
        """Reject package names that would widen what agents may change.

        Args:
            packages: The configured package names.

        Returns:
            The names, unchanged.

        Raises:
            ValueError: A name is not a plain identifier, or it is reserved, shadows the standard
                library or lies in a protected path.
        """
        for name in packages:
            if not name.isidentifier():
                raise ValueError(f"package {name!r} must be a top-level Python package name")
            if name in RESERVED_PACKAGES or name in sys.stdlib_module_names:
                raise ValueError(f"package name {name!r} is reserved")
            if any(fnmatch(f"{name}/x.py", pat) for pat in PolicyConfig().protected_paths):
                raise ValueError(f"package {name!r} is in a protected path")
        return packages

    @property
    def source_paths(self) -> tuple[str, ...]:
        """Return the path prefixes of the application code.

        Returns:
            One `<package>/` prefix per package.
        """
        return tuple(f"{p}/" for p in self.packages)

    def policy_config(self) -> PolicyConfig:
        """Build the policy rules for this project on top of the built-in ones.

        Returns:
            The base rules plus this project's packages, dependencies and approval paths.
        """
        base = PolicyConfig()
        return PolicyConfig(
            approval_paths=base.approval_paths + self.approval_paths,
            local_packages=base.local_packages | frozenset(self.packages),
            dependency_allowlist=base.dependency_allowlist | frozenset(self.allowed_packages),
        )


def load_project(name_or_path: str = DEFAULT_PROJECT) -> Project:
    """Load a project from a YAML file or from the project directory.

    Invalid settings propagate as pydantic's `ValidationError`.

    Args:
        name_or_path: Path to a YAML file, or a project name looked up as `projects/<name>.yaml`.

    Returns:
        The validated project.
    """
    path = Path(name_or_path)
    if not path.is_file():  # `shortener` is also a directory, so `exists` is not enough
        path = PROJECT_DIR / f"{name_or_path}.yaml"
    return Project.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
