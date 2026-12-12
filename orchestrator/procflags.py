"""Process-creation flags shared by every place that launches a child process."""
from __future__ import annotations

import subprocess

# On Windows, a console program started from a process with no console of its own opens a new
# console window. CREATE_NO_WINDOW suppresses it. It does not exist off Windows, so it is 0 there,
# which `creationflags` accepts as "no flags".
NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
