# Coding standard

This is the standard every change to this repository must meet. Rules marked **[enforced]**
are checked in CI by `make lint` and fail the build. The rest are checked in review.

The standard has one aim: a reader who has never seen a module can use it correctly from its
documentation and signatures alone, and a reviewer can tell from the code what it is meant to do.

## 1. Documentation

### 1.1 Every definition has a docstring [enforced]

Every module, class, function and method has a docstring. That includes private (`_name`)
definitions, nested functions, test modules, test functions and fixtures. The only exemption
is `__init__`: its arguments are documented in the class docstring (rule 1.4).

`scripts/check_docstrings.py` enforces 100 % coverage. Ruff's `D` rules enforce layout, and
`pydoclint` checks that the sections agree with the signatures.

### 1.2 Style: Google, PEP 257 layout [enforced]

Docstrings use the [Google style](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings),
because it reads well as plain text and every current documentation tool (pdoc, Sphinx with
napoleon, mkdocstrings, Doxygen's Python input filter) can parse it.

```python
def create_link(session: Session, payload: LinkCreate, settings: Settings) -> Link:
    """Create a short link, or return the existing one for a repeated idempotent request.

    The target URL is validated before anything is written. A random code is drawn until an
    unused one is found, up to MAX_CODE_ATTEMPTS times.

    Args:
        session: Open database session. The function commits it.
        payload: The validated request body.
        settings: Service settings (URL length limit, blocked hosts).

    Returns:
        The new link, or the link created earlier with the same idempotency key.

    Raises:
        AliasTakenError: The requested custom alias is already in use.
        UnsafeURLError: The target URL is not an allowed http(s) address.
    """
```

Layout rules:

- The first line is a one-sentence summary in the imperative mood ("Return …", "Create …",
  not "Returns …" or "This function …"), ending with a full stop, fitting on one line.
- If there is more to say, a blank line follows the summary, then the description.
- Describe *what* the definition does and *what the caller must know*: preconditions, side
  effects (writes to disk, commits a session, calls the network), thread-safety, and
  invariants. Do not restate the code line by line.
- Types belong in the type hints, not in the docstring.

### 1.3 Sections for functions and methods [enforced outside `tests/`]

| Section    | Required when                                                     |
|------------|-------------------------------------------------------------------|
| `Args:`    | The function takes any parameter other than `self` / `cls`.       |
| `Returns:` | It returns something other than `None`.                           |
| `Yields:`  | It is a generator or a `@contextmanager`.                         |
| `Raises:`  | It raises an exception on purpose (`raise` in its body). List each exception class and the condition. |

`Raises:` lists only exceptions raised in the function's own body (pydoclint checks this).
An exception that passes through from a callee and that callers are expected to handle is
named in the description instead: "Errors from `git` propagate as `PermanentError`."

### 1.4 Classes

The class docstring says what an instance represents and how it is meant to be used. It has:

- `Args:` for the constructor's parameters, when the class defines `__init__`.
- `Attributes:` for the public attributes: every field of a dataclass, Pydantic model or
  SQLAlchemy model, and every public attribute set in `__init__`.

Exception classes say when they are raised. Enum classes say what the enum models; each
member that is not self-explanatory has a comment.

### 1.5 Modules

Every module starts with a docstring: a one-line summary, then what the module is for, its
main entry points, and anything a reader needs before reading the code (design choices,
invariants, the order things happen in). Packages (`__init__.py`) say what the package
contains.

### 1.6 Tests

Test modules say what unit or behaviour they cover. Each test function has a one-line
summary stating the behaviour it proves, phrased as a fact:

```python
def test_expired_link_returns_410(client):
    """An expired link answers 410 Gone instead of redirecting."""
```

Fixtures say what they provide. Tests do not need `Args:` / `Returns:` sections. Pytest
modules outside `tests/` (such as `evals/service_contract.py`) follow the same rules.

### 1.7 Comments

- Comments explain *why*, not *what*. A comment that repeats the code is deleted.
- `TODO` and `FIXME` carry an owner or a ticket: `# TODO(djmacphee): …`.
- No commented-out code. Version control keeps old code.

### 1.8 Generated API reference

The API reference is generated from the docstrings with [pdoc](https://pdoc.dev):

```
make docs        # writes HTML to build/docs/
```

pdoc needs no configuration and understands Google-style sections. If a richer site is
wanted later, mkdocstrings and Sphinx (napoleon) read the same docstrings unchanged. Doxygen
can read them too through a Python input filter, but it is the weakest of the four for
Python and is not recommended.

## 2. Types [enforced]

- Every function and method has complete type hints on parameters and return value,
  including `-> None`.
- `from __future__ import annotations` at the top of every module.
- Prefer `collections.abc` types (`Iterator`, `Mapping`) and built-in generics (`list[str]`,
  `X | None`) over `typing` aliases.
- `Any` needs a reason in a comment. `# type: ignore` needs the error code and a reason:
  `# type: ignore[arg-type]  # pydantic stub is wrong`.
- `mypy` runs on `orchestrator`, `agents` and `shortener`. The target is `--strict` on
  every package, `dashboard` included; new modules should already pass it.

## 3. Naming and layout

- PEP 8 names: `snake_case` functions and variables, `PascalCase` classes,
  `UPPER_SNAKE_CASE` module constants, `_leading_underscore` for anything not part of the
  module's public interface.
- Names say what a thing is, not its type: `pending_approvals`, not `list1` or `data`.
  One-letter names only for indices and comprehension variables in a short scope.
- Line length 100 **[enforced]**; imports sorted by Ruff **[enforced]**.
- Functions do one thing. Aim for under 50 lines and a cyclomatic complexity under 10
  (Ruff `C901` can report it once enabled). A longer function needs a reason in review.
- Public names a module exports are listed in `__all__` when the module is imported by
  another package.

## 4. Errors

- Raise the most specific exception that fits. The orchestrator's taxonomy
  (`TransientError`, `PermanentError`, `GateFailure`) decides how the engine recovers, so
  choose it deliberately.
- Never `except Exception:` without re-raising or logging the exception and the reason it
  is safe to continue. Never a bare `except:`.
- Error messages name the thing that failed and the value that caused it.
- Validate input at the boundary (API request models, CLI arguments, YAML loading); inner
  code may trust validated data.

## 5. Security [enforced by Ruff `S` where possible]

- No secrets in code, fixtures, logs or exceptions. Configuration comes from the
  environment (`.env.example` documents every variable).
- Subprocesses use a fixed argument list, never `shell=True`.
- SQL goes through SQLAlchemy or parameterised `sqlite3` queries, never string formatting.
- Outbound URLs and file paths from users are validated before use.

## 6. Tests

- Every change that alters behaviour comes with a test that fails without it.
- Tests are independent: no shared mutable state, no order dependence, no network.
- One behaviour per test; the test name and docstring say which.
- `pytest --cov` coverage must not fall. New modules aim for 90 % line coverage.

## 7. Logging

- Use `logging.getLogger(__name__)`; no `print` outside CLI output.
- Log events with context (run id, stage id), at the right level: `DEBUG` for detail,
  `INFO` for state changes, `WARNING` for recovered problems, `ERROR` for failures.

## 8. Commits and review

- One logical change per commit, message in the imperative ("Add …", "Fix …"), with a
  conventional prefix (`feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:`).
- Every change to `main` goes through a pull request that passes CI and has one approving
  review from a code owner.
- Reviewers check the non-enforced rules in this document.

## 9. Enforcement summary

| Check                         | Tool                           | Where           |
|-------------------------------|--------------------------------|-----------------|
| Docstring present everywhere  | `scripts/check_docstrings.py`  | `make lint`, CI |
| Docstring layout (Google)     | Ruff `D` rules                 | `make lint`, CI |
| Sections match signatures     | `pydoclint`                    | `make lint`, CI |
| Style, imports, security      | Ruff `E F I B UP S SIM`        | `make lint`, CI |
| Types                         | mypy                           | `make lint`, CI |
| Behaviour                     | pytest with coverage           | `make test`, CI |
