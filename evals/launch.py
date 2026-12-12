"""Resolve the selectors used by the Bash eval launchers."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from importlib.util import find_spec

from evals.__main__ import Model, add_run_arguments, parse_model, run_matrix

FAMILIES = {
    "sonnet": "anthropic", "opus": "anthropic",
    "sol": "openai", "astra": "openai", "terra": "openai", "luna": "openai",
}
KEYS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


@dataclass(frozen=True)
class Family:
    """Represent a model family selection that needs a catalog lookup.

    Attributes:
        name: Supported family name, such as Sonnet or Sol.
        version: Numeric version components, or ``None`` for the newest version.
    """

    name: str
    version: tuple[int, ...] | None

    @property
    def provider(self) -> str:
        """Identify the provider that publishes the family.

        Returns:
            The runtime provider name used to query the model catalog.
        """
        return FAMILIES[self.name]


def parse_selector(value: str) -> Model | Family:
    """Interpret a Bash launcher's model selector.

    Args:
        value: Family with an optional dotted version, exact model ID, or replay.

    Returns:
        An explicit model or a family that needs a catalog lookup.

    Raises:
        argparse.ArgumentTypeError: The selector has no supported syntax.
    """
    value = value.strip()
    if re.fullmatch(r"claude-\S+", value):
        return Model("anthropic", value)
    if re.fullmatch(r"gpt-\S+", value):
        return Model("openai", value)
    if value == "replay" or re.fullmatch(r"\S+:\S+", value):
        return parse_model(value)

    parts = value.lower().split()
    if parts and parts[0] == "cli" and len(parts) <= 2:
        return Model("claude-cli", parts[1] if len(parts) == 2 else "sonnet")
    if parts and parts[0] in FAMILIES:
        if len(parts) == 1:
            return Family(parts[0], None)
        if len(parts) == 2 and re.fullmatch(r"\d+(?:\.\d+)*", parts[1]):
            return Family(parts[0], tuple(map(int, parts[1].split("."))))
    raise argparse.ArgumentTypeError(
        f"unknown model {value!r}. Use sonnet 5.5, sol, cli sonnet, or a model ID")


def select_model(family: Family, available: Iterable[str]) -> Model:
    """Select an exact or newest family release from the available model IDs.

    Args:
        family: Model family and optional requested version.
        available: IDs returned by the provider's model catalog.

    Returns:
        The selected model from the catalog.

    Raises:
        ValueError: No available ID matches the requested family and version.
    """
    name = family.name
    if family.provider == "anthropic":
        pattern = re.compile(rf"claude-{name}-(\d+(?:-\d{{1,7}})*?)(?:-(\d{{8}}))?")
        separator = "-"
    else:
        pattern = re.compile(rf"gpt-(\d+(?:\.\d+)*)-{name}(?:-(\d{{4}}-\d{{2}}-\d{{2}}))?")
        separator = "."

    candidates = []
    for model_id in available:
        match = pattern.fullmatch(model_id)
        if match:
            version_text, snapshot = match.groups()
            version = tuple(map(int, version_text.split(separator)))
            if family.version is None or version == family.version:
                # Prefer the standard ID for a version, then the newest dated snapshot.
                candidates.append((version, snapshot is None, snapshot or "", model_id))
    if not candidates:
        target = name if family.version is None else f"{name} {'.'.join(map(str, family.version))}"
        raise ValueError(f"No available model matches {target!r}. Pass an exact API model ID.")
    return Model(family.provider, max(candidates)[-1])


@cache
def available_ids(provider: str) -> tuple[str, ...]:
    """Read and cache the API models visible to the provider credentials.

    Args:
        provider: Anthropic or OpenAI runtime provider name.

    Returns:
        Model IDs from every page of the provider catalog.

    Raises:
        ValueError: The provider SDK could not load the catalog.
    """
    try:
        if provider == "anthropic":
            from anthropic import Anthropic

            client: Anthropic | OpenAI = Anthropic(timeout=20, max_retries=1)
        else:
            from openai import OpenAI

            client = OpenAI(timeout=20, max_retries=1)

        with client:
            return tuple(model.id for model in client.models.list())
    except Exception as exc:
        raise ValueError(
            f"Could not list {provider} models ({type(exc).__name__}). "
            "Check the API key and its model-list permissions, or pass an exact API model ID."
        ) from exc


def main(argv: list[str] | None = None) -> int:
    """Validate launcher arguments, then resolve models and run the matrix.

    Args:
        argv: Arguments excluding the program name. Defaults to the current command line.

    Returns:
        Zero when listing missing credential names, or the matrix exit status.

    Raises:
        ValueError: A selection is invalid. It is caught and reported through the parser, which
            exits with status 2.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    compare = "--compare" in argv
    parser = argparse.ArgumentParser(
        prog="compare-models.sh" if compare else "run-model.sh",
        description=("Compare two models. Defaults to the latest Sonnet and Sol." if compare else
                     "Evaluate one model, for example 'sonnet 5.5', sol, or replay."),
    )
    parser.add_argument("--compare", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--cli", action="store_true",
                        help="With --compare and no models, compare Sonnet and Opus through the "
                             "Claude CLI. No API key needed.")
    parser.add_argument("--required-keys", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("selectors", nargs="*", metavar="MODEL", help=(
        "Quote each versioned model name, for example 'sonnet 5.5' 'sol 6.2'." if compare else
        "Use a family name, a family and version, an exact API model ID, "
        "or 'cli sonnet' / 'cli opus' to run through the Claude CLI with no key."
    ))
    add_run_arguments(parser)
    args = parser.parse_intermixed_args(argv)
    if compare:
        names = args.selectors or (["cli sonnet", "cli opus"] if args.cli else ["sonnet", "sol"])
        if len(names) != 2:
            parser.error("provide two model selectors, quoting each name that contains spaces")
    else:
        if not args.selectors:
            parser.error("provide a model selector, for example sonnet 5.5 or sol")
        names = [" ".join(args.selectors)]

    try:
        selectors = [parse_selector(name) for name in names]
        if any(s.provider == "claude-cli" for s in selectors) and not shutil.which("claude"):
            raise ValueError("The claude command is not on PATH. Install Claude Code and log in.")
        providers = dict.fromkeys(s.provider for s in selectors if s.provider in KEYS)
        for provider in providers:
            if find_spec(provider) is None:
                raise ValueError(
                    f"Install {provider} with python -m pip install -r requirements-llm.txt"
                )
        if args.required_keys:
            keys = [KEYS[provider] for provider in providers if not os.environ.get(KEYS[provider])]
            sys.stdout.buffer.write(" ".join(keys).encode("ascii"))
            return 0
        models = [select_model(s, available_ids(s.provider)) if isinstance(s, Family) else s
                  for s in selectors]
        if compare and models[0] == models[1]:
            raise ValueError("Choose two distinct models to compare.")
    except (argparse.ArgumentTypeError, ValueError) as exc:
        parser.error(str(exc))

    print(f"Selected models: {', '.join(model.label for model in models)}", flush=True)
    return run_matrix(models, scenarios=args.scenario, repeat=args.repeat,
                      output_dir=args.output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
