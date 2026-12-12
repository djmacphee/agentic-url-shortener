"""Verify shell launcher model and credential selection with local fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals import launch
from evals.__main__ import Model


def test_compare_selects_latest_versions_from_provider_catalogs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Comparison selects stable versions numerically and forwards run options."""
    catalogs = {
        "anthropic": ["claude-sonnet-5-9", "claude-sonnet-5-10", "claude-opus-6"],
        "openai": ["gpt-6.2-sol", "gpt-6.10-sol-2026-11-04", "gpt-6.10-sol-2026-12-01",
                   "gpt-7.0-sol-preview", "gpt-7.0-astra"],
    }
    monkeypatch.setattr(launch, "find_spec", lambda _: True)
    monkeypatch.setattr(launch, "available_ids", catalogs.__getitem__)

    def run_matrix(
        models: list[Model], *, scenarios: list[str], repeat: int, output_dir: Path,
    ) -> int:
        """Assert the comparison forwards model and run options to the matrix."""
        assert models == [Model("anthropic", "claude-sonnet-5-10"),
                          Model("openai", "gpt-6.10-sol-2026-12-01")]
        assert scenarios == ["brownfield"] and repeat == 2 and output_dir == tmp_path
        return 1

    monkeypatch.setattr(launch, "run_matrix", run_matrix)
    assert launch.main(["--compare", "--scenario", "brownfield", "--repeat", "2",
                        "--output-dir", str(tmp_path)]) == 1


def test_versioned_and_exact_selectors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A requested version is honored, and a full model ID bypasses discovery."""
    monkeypatch.setattr(launch, "find_spec", lambda _: True)
    catalogs_checked = []
    resolved = []

    def available_ids(provider: str) -> list[str]:
        """Record which catalog was queried and return fixed model IDs."""
        catalogs_checked.append(provider)
        return ["claude-sonnet-5-5-20261001", "claude-sonnet-5-5", "claude-sonnet-5-6"]

    def run_matrix(models: list[Model], **kwargs: object) -> int:
        """Capture the models selected by the CLI without running the engine."""
        resolved.extend(models)
        return 0

    monkeypatch.setattr(launch, "available_ids", available_ids)
    monkeypatch.setattr(launch, "run_matrix", run_matrix)
    assert launch.main(["sonnet", "5.5"]) == 0
    assert launch.main(["openai:gpt-6.2-sol"]) == 0
    assert catalogs_checked == ["anthropic"]
    assert resolved == [Model("anthropic", "claude-sonnet-5-5"), Model("openai", "gpt-6.2-sol")]


def test_key_requirements_only_include_missing_selected_providers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The launchers request credentials only for selected providers with missing keys."""
    monkeypatch.setattr(launch, "find_spec", lambda _: True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    assert launch.main(["--required-keys", "--compare"]) == 0
    assert capsys.readouterr().out == "OPENAI_API_KEY"
    assert launch.main(["--required-keys", "sol"]) == 0
    assert capsys.readouterr().out == "OPENAI_API_KEY"
    assert launch.main(["--required-keys", "replay"]) == 0
    assert capsys.readouterr().out == ""


def test_unavailable_requested_version_fails_instead_of_falling_back() -> None:
    """An unavailable pinned family version raises a selection error."""
    with pytest.raises(ValueError, match=r"sonnet 5\.5"):
        launch.select_model(launch.Family("sonnet", (5, 5)), ["claude-sonnet-5-6"])


def test_cli_selectors_need_no_keys_or_catalog(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """`cli` selectors and `--compare --cli` pick Claude CLI models without credentials."""
    monkeypatch.setattr(launch.shutil, "which", lambda _: "claude")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    resolved: list[Model] = []

    def run_matrix(models: list[Model], **kwargs: object) -> int:
        """Capture the models selected by the CLI without running the engine."""
        resolved.extend(models)
        return 0

    monkeypatch.setattr(launch, "run_matrix", run_matrix)
    assert launch.main(["cli", "opus"]) == 0
    assert launch.main(["--compare", "--cli"]) == 0
    assert resolved == [Model("claude-cli", "opus"), Model("claude-cli", "sonnet"),
                        Model("claude-cli", "opus")]
    capsys.readouterr()
    assert launch.main(["--required-keys", "--compare", "--cli"]) == 0
    assert capsys.readouterr().out == ""
