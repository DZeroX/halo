"""halo desktop app: a thin PyQt6 client over the `halo` CLI.

Every change goes through `halo` itself, so locking, validation and safety
checks live in one place. The GUI reads state with `--json` and runs
mutating commands one at a time.
"""

__version__ = "2.0"
