"""halo desktop app: a thin PyQt6 client over halo.

Every change goes through the `halo` command itself, so locking, validation
and safety checks live in one place; reads call halo's own code in-process
(see core.py). Mutating commands run one at a time.
"""



def _version():
    """halo's version, defined once in the halo package."""
    try:
        from .core import core
        if core() is not None:
            import halo
            return halo.VERSION
    except Exception:
        pass
    return "?"


__version__ = _version()
