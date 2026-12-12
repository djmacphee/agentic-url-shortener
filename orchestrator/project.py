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
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    packages: tuple[str, ...] = Field(min_length=1)
    allowed_packages: tuple[str, ...] = ("pytest",)
    test_instructions: str = ""
    approval_paths: tuple[str, ...] = ()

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
