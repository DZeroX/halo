"""Where halo keeps things, and the effective settings.

Settings resolve exactly as they always have: built-in defaults, then
slots.conf, then config.env, then any HALO_* variable in the environment,
which wins (so `HALO_PORT=8081 halo ...` works for one command).
"""

from __future__ import annotations

import os
import re
from functools import cached_property
from typing import Any

from . import VERSION, envfile, jsonfmt
from .output import Out

# HALO_* variables that are flags or internal, never settings.
NOT_SETTINGS = {"HALO_VERSION", "HALO_JSON", "HALO_YES", "HALO_QUIET", "HALO_STREAM",
                "HALO_LOCK_HELD", "HALO_ENV_KEYS"}

# Built-in defaults, applied before slots.conf and config.env are read.
DEFAULTS = {
    "HALO_PORT": "8080",
    "HALO_GTT_GIB": "",
    "HALO_CTX_HEAVY": "131072",
    "HALO_CTX_FAST": "65536",
    "HALO_IDLE_TTL": "900",
    "HALO_MTP": "1",
    "HALO_UBATCH": "",
    "HALO_CACHE_RAM": "",
    "HALO_SLOT_PARAMS": "1",
    "HALO_QUANT_BUDGET_GIB": "",
    "HALO_QUANT_CEILING": "UD-Q5_K_XL",
}


def nproc() -> int:
    """As coreutils' nproc: OMP_NUM_THREADS when set, else the CPUs this
    process may use; capped by OMP_THREAD_LIMIT."""
    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 16
    omp = os.environ.get("OMP_NUM_THREADS", "").split(",")[0].strip()
    if omp.isdigit() and int(omp) > 0:
        n = int(omp)
    limit = os.environ.get("OMP_THREAD_LIMIT", "").strip()
    if limit.isdigit() and int(limit) > 0:
        n = min(n, int(limit))
    return n



def catalog_shape_ok(d: Any) -> bool:
    """A catalog document with slots and models (what halo needs to run)."""
    return isinstance(d, dict) and truthy(d.get("slots")) and truthy(d.get("models"))

class Halo:
    """One invocation's view of the world: paths, settings, catalog."""

    def __init__(self, flags: dict[str, bool], environ: dict[str, str] | None = None):
        env = dict(os.environ if environ is None else environ)
        self.environ = env
        self.version = VERSION
        self.json = flags.get("json", False) or env.get("HALO_JSON") == "1"
        self.yes = flags.get("yes", False) or env.get("HALO_YES") == "1"
        self.quiet = flags.get("quiet", False) or env.get("HALO_QUIET") == "1"
        self.out = Out(self.json, self.quiet)
        self.argv_text = ""

        self.self_path = env.get("HALO_SELF") or os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", "halo"))
        self.home_dir = os.path.dirname(self.self_path)
        home = env.get("HOME", os.path.expanduser("~"))
        xdg_config = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        xdg_data = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
        self.home = home
        self.config_dir = os.path.join(xdg_config, "halo")
        self.config_file = os.path.join(self.config_dir, "config.env")
        self.slots_file = os.path.join(self.config_dir, "slots.conf")
        self.swap_config = os.path.join(self.config_dir, "llama-swap.yaml")
        self.catalog_file = os.path.join(self.config_dir, "models.json")
        self.user_catalog = os.path.join(self.config_dir, "models.user.json")
        self.resolved_file = os.path.join(self.config_dir, "resolved.json")
        self.apikeys_file = os.path.join(self.config_dir, "apikeys.env")
        # The same keys, one per line, for the model servers' --api-key-file.
        self.upstream_keys_file = os.path.join(self.config_dir, "upstream.keys")
        # The keys halo read from apikeys.env, as plain NAME=value lines for
        # the service's EnvironmentFile: systemd never parses the hand-edited file.
        self.router_env_file = os.path.join(self.config_dir, "router.env")
        self.lock_file = os.path.join(self.config_dir, ".halo.lock")
        self.resolver = os.path.join(self.home_dir, "halo-resolve")
        self.metrics = os.path.join(self.home_dir, "halo-metrics")
        self.shipped_catalog = os.path.join(self.home_dir, "models.json")
        if not os.path.isfile(self.catalog_file) and os.path.isfile(self.shipped_catalog):
            self.catalog_file = self.shipped_catalog
        self.data_dir = os.path.join(xdg_data, "halo")
        self.build_dir = os.path.join(self.data_dir, "llama.cpp")
        self.bin_dir = os.path.join(self.data_dir, "bin")
        self.model_dir = os.path.join(self.data_dir, "models")
        # sd-server's own folders (scripts, previews, its model catalog), kept
        # out of $HOME, where it would otherwise put them.
        self.sd_work_dir = os.path.join(self.data_dir, "sd-server")
        self.unit_dir = os.path.join(xdg_config, "systemd", "user")
        self.service = "halo-swap.service"
        self.bench_history = os.path.join(self.data_dir, "bench.jsonl")
        self.telemetry_db = os.path.join(self.data_dir, "telemetry.sqlite")

        self.env_keys = {k for k in env if k.startswith("HALO_")}
        self.vars = self._load_vars(env)
        self.gtt_gib = self._detect_gtt()
        self._finish_vars(self.vars)
        # What the files said, to tell this command's own changes apart from
        # changes another halo made while this one waited for the lock.
        self._vars_loaded = dict(self.vars)

    def _finish_vars(self, v: dict[str, str]) -> None:
        """Defaults that depend on the files (and the machine), set after reading them."""
        if not v.get("HALO_MEMORY_MAX"):
            v["HALO_MEMORY_MAX"] = "%dG" % (self.gtt_gib + 4)
        if not v.get("HALO_CTX_SIZES"):
            v["HALO_CTX_SIZES"] = "32768 65536 131072 262144"

    def reload_vars(self) -> None:
        """Read slots.conf and config.env again (after taking the lock): what
        another command wrote meanwhile is kept, and only the settings this
        command already changed in memory stay as this command set them. The
        catalog and resolved.json are read again too."""
        fresh = self._load_vars(self.environ)
        self._finish_vars(fresh)
        merged = dict(fresh)
        old = self._vars_loaded
        for k in set(old) | set(self.vars):
            if self.vars.get(k) != old.get(k) or (k in self.vars) != (k in old):
                if k in self.vars:
                    merged[k] = self.vars[k]
                else:
                    merged.pop(k, None)
        self.vars = merged
        self._vars_loaded = fresh
        self.invalidate()

    def invalidate(self) -> None:
        """Forget what was read from the catalog, resolved.json and the disk,
        after a command changed them."""
        for k in ("catalog", "user_catalog_data", "slots", "models_by_id", "resolved", "_path_cache"):
            self.__dict__.pop(k, None)

    # -- settings -----------------------------------------------------------------
    def _load_vars(self, env: dict[str, str]) -> dict[str, str]:
        v: dict[str, str] = {}
        # Variables bash would have seen from the environment.
        for k, val in env.items():
            if k.startswith(("HALO_", "SLOT_", "SPEC_")):
                v[k] = val
        for k, d in DEFAULTS.items():
            if not v.get(k):
                v[k] = d
        if not v.get("HALO_THREADS"):
            v["HALO_THREADS"] = str(nproc())
        for k, val in envfile.read(self.slots_file) + envfile.read(self.config_file):
            v[k] = val
        # The environment wins over both files.
        for k in env:
            if k.startswith("HALO_") and k not in NOT_SETTINGS:
                v[k] = env[k]
        return v

    def var(self, name: str, default: str = "") -> str:
        """${NAME:-default}"""
        return self.vars.get(name) or default

    def var_set(self, name: str) -> bool:
        """${NAME+x}: set at all, even empty."""
        return name in self.vars

    def _detect_gtt(self) -> int:
        g = self.vars.get("HALO_GTT_GIB", "")
        if g:
            if g.isdigit():
                return int(g)
            import sys
            sys.stderr.write("warning: HALO_GTT_GIB=%s is not a whole number of GiB; detecting it instead\n" % g)
        try:
            with open("/sys/module/ttm/parameters/pages_limit") as fh:
                pages = int(fh.read().strip() or 0)
            if pages > 0:
                return pages * 4 // 1024 // 1024
        except (OSError, ValueError):
            pass
        try:
            with open("/proc/meminfo") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        return int(int(line.split()[1]) / 1024 / 1024 / 2)
        except (OSError, ValueError):
            pass
        return 0

    # -- catalog ------------------------------------------------------------------
    @cached_property
    def catalog(self) -> dict[str, Any] | None:
        """The shipped catalog merged with models.user.json: a user entry with
        the same id replaces the shipped one in place; user slots are added."""
        try:
            with open(self.catalog_file) as fh:
                base = jsonfmt.load(fh)
        except (OSError, ValueError):
            return None
        try:
            if os.path.getsize(self.user_catalog) > 0:
                with open(self.user_catalog) as fh:
                    user = jsonfmt.load(fh)
                return merge_catalog(base, user)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return base

    @cached_property
    def user_catalog_data(self) -> dict[str, Any] | None:
        try:
            if os.path.getsize(self.user_catalog) > 0:
                with open(self.user_catalog) as fh:
                    return jsonfmt.load(fh)
        except (OSError, ValueError):
            pass
        return None

    @cached_property
    def slots(self) -> list[str]:
        cat = self.catalog
        names = []
        if isinstance(cat, dict) and isinstance(cat.get("slots"), dict):
            names = list(cat["slots"])
        return names or ["coder", "fast", "reason"]

    @cached_property
    def models_by_id(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        cat = self.catalog or {}
        for m in cat.get("models") or []:
            if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"] not in out:
                out[m["id"]] = m
        return out

    def catalog_slot(self, slot: str) -> dict[str, Any]:
        s = ((self.catalog or {}).get("slots") or {}).get(slot)
        return s if isinstance(s, dict) else {}

    def require_catalog(self) -> None:
        o = self.out
        if not os.path.isfile(self.catalog_file):
            raise o.die("no catalog found. Run: halo setup")
        try:
            with open(self.catalog_file) as fh:
                data = jsonfmt.load(fh)
        except ValueError:
            raise o.die("%s is not valid JSON" % self.catalog_file) from None
        if not catalog_shape_ok(data):
            raise o.die("%s is missing .slots or .models" % self.catalog_file)

    # -- resolved.json ---------------------------------------------------------------
    @cached_property
    def resolved(self) -> dict[str, Any] | None:
        """None when the file is missing or not JSON (the bash `jq` calls then
        printed nothing)."""
        return jsonfmt.load_file(self.resolved_file)

    def resolved_entry(self, model_id: str) -> dict[str, Any]:
        r = self.resolved
        if isinstance(r, dict):
            e = r.get(model_id)
            if isinstance(e, dict):
                return e
        return {}


def truthy(v: Any) -> bool:
    """jq truthiness: only null and false are false."""
    return v is not None and v is not False


def merge_catalog(base: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    models: list[Any] = []
    index: dict[Any, int] = {}
    for m in list(base.get("models") or []) + list(user.get("models") or []):
        mid = m.get("id") if isinstance(m, dict) else None
        if mid in index:
            models[index[mid]] = m
        else:
            index[mid] = len(models)
            models.append(m)
    out["models"] = models
    slots = dict(base.get("slots") or {})
    slots.update(user.get("slots") or {})
    out["slots"] = slots
    return out


SLOT_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")  # used with fullmatch
