"""Building and installing the stack (setup, update, the whisper.cpp and
stable-diffusion.cpp builds), and the read-only checks (doctor, tune).

Nothing here uses sudo or writes outside $HOME; system-level suggestions
are printed for you to run yourself.
"""

from __future__ import annotations

import contextlib
import filecmp
import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time

from . import jsonfmt, upstream
from . import slots as S
from .context import Halo
from .files import atomic_write
from .swapconfig import write_swap_config
from .views import hf_cli


def which(h: Halo, name: str) -> str | None:
    return shutil.which(name, path=h.environ.get("PATH"))


def run(argv: list[str], **kw) -> int:
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        return subprocess.run(argv, **kw).returncode
    except OSError:
        return 127


def git_env() -> dict[str, str]:
    """The environment for halo's git calls: without the variables that point
    git at another repository (a git hook, a worktree shell), so `git -C dir`
    reads dir's own. Config passed in (GIT_CONFIG_*) stays; git() pins the
    work tree so it cannot relocate a fetch or reset."""
    # Only what relocates the repository: config passed this way (a proxy, a
    # mirror) is the user's and stays, for every git call alike.
    drop = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX")
    return {k: v for k, v in os.environ.items() if k not in drop}


CLONE_ERRORS: dict[str, str] = {}      # folder -> why git could not say (for messages)


def _own_git_dir(d: str) -> str:
    """d/.git when it is a real directory (not a symlink): the plain clone
    halo makes. Anything else is not d's own to fetch and reset in: a
    symlink or gitfile can lead into another repository, and a linked
    worktree or submodule shares objects, refs and the shallow file with
    its main repository, which `fetch --depth 1` would turn shallow."""
    g = os.path.join(d, ".git")
    return g if os.path.isdir(g) and not os.path.islink(g) else ""


def is_clone(d: str) -> bool | None:
    """Whether d is a git repository of its own: True, False, or None when
    git cannot say (not installed, a folder owned by another user, a stalled
    mount; the reason goes to CLONE_ERRORS). The repository git opens must
    be d's own: an empty or broken d/.git
    inside another repository (dotfiles kept in git) makes git open that
    other one, and fetch and reset --hard must never reach it. Only a real
    d/.git directory counts (see _own_git_dir). Asking for the repository,
    not the work tree, keeps core.bare out of the answer."""
    try:
        os.lstat(os.path.join(d, ".git"))
    except (FileNotFoundError, NotADirectoryError):
        return False                     # no .git, or d is not a folder at all
    except OSError as e:                 # cannot even look: a permissions problem, not a foreign folder
        CLONE_ERRORS[d] = str(e)
        return None
    if not _own_git_dir(d):
        return False                     # a .git that is not a real directory: never d's own
    env = git_env()
    env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.abspath(d))
    env["LC_ALL"] = "C"                  # git's messages are read below: untranslated
    try:
        r = subprocess.run(["git", "-C", d, "rev-parse", "--absolute-git-dir"],
                           stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        CLONE_ERRORS[d] = str(e)
        return None
    out = r.stdout.decode("utf-8", "surrogateescape")
    err = r.stderr.decode("utf-8", "replace")
    if r.returncode != 0:
        if "not a git repository" in err:
            return False
        lines = err.splitlines()
        reason = ([ln for ln in lines if ln.startswith("fatal:")] or [ln for ln in lines if ln.startswith("error:")]
                  or [ln for ln in lines if ln.strip()] or ["git failed"])[0]
        CLONE_ERRORS[d] = reason
        return None
    found = out[:-1] if out.endswith("\n") else out     # only git's own line end
    own = _own_git_dir(d)
    try:
        return bool(own) and os.path.samefile(found, own)
    except OSError:
        return False


def _has_content(d: str) -> bool:
    try:
        return os.path.isdir(d) and bool(os.listdir(d))
    except OSError:
        return True                      # unreadable: certainly not usable as a clone


_UNASKED = object()


def not_a_clone(d: str, state: bool | object | None = _UNASKED) -> bool:
    """d exists with content but is definitely not a clone of its own:
    never fetch, reset or clone into it. state: is_clone's answer if already
    asked (None there means git could not say, which is not 'foreign');
    leave it out to ask now."""
    if state is _UNASKED:
        state = is_clone(d)
    return state is False and _has_content(d)


def foreign_message(d: str, then: str = "try again") -> str:
    """Why halo will not use d, for setup, update and rollback alike; then:
    the next step after moving it away."""
    g = os.path.join(d, ".git")
    links = os.path.isdir(g) and os.path.islink(g)          # a symlink to a repository
    if not links and os.path.isfile(g):
        try:
            with open(g, "rb") as fh:
                links = fh.read(8) == b"gitdir: "                # a worktree or submodule's gitfile
        except OSError:
            pass
    if links:
        return ("%s is a worktree, submodule or linked checkout; halo needs a plain clone of its own there "
                "(its shallow fetch would change the repository it links to). Move it away, then %s" % (d, then))
    return "%s is not a git clone of its own; move it away, then %s" % (d, then)


def not_a_folder_message(d: str, then: str = "try again") -> str:
    if os.path.islink(d):
        try:
            os.stat(d)
            what = "a symlink to something that is not a folder"
        except (FileNotFoundError, NotADirectoryError):
            what = "a broken symlink"
        except OSError as e:
            what = "a symlink halo cannot follow (%s)" % e.strerror
    else:
        what = "a file, not a folder"
    return "%s is %s; move it away, then %s" % (d, what, then)


def clone_check(d: str, die, state: bool | str | None = "ask") -> bool:
    """For setup and update: True to update the clone in d, False to clone
    afresh; die(msg) when d is something else or git cannot say. state:
    is_clone's answer when the caller already asked."""
    if state == "ask":
        state = is_clone(d)              # asked once: every branch below uses this answer
    if state is None:
        raise die("git cannot read %s: %s" % (d, CLONE_ERRORS.get(d, "unknown error")))
    if not_a_clone(d, state):
        raise die(foreign_message(d))
    if os.path.lexists(d) and not os.path.isdir(d):
        raise die(not_a_folder_message(d))
    return state


def capture(argv: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                           env=git_env() if argv[:1] == ["git"] else None)
        return r.returncode, r.stdout
    except OSError:
        return 127, ""


def git(*args: str) -> int:
    """git with git_env, and for `-C dir` calls an explicit --work-tree, so
    no passed-in config (core.worktree, core.bare) moves where fetch and
    reset --hard write."""
    if len(args) >= 2 and args[0] == "-C":
        # Absolute: git reads a relative --work-tree from inside -C's folder.
        args = ("-C", args[1], "--work-tree", os.path.abspath(args[1]), *args[2:])
    return run(["git", *args], env=git_env())


# -- setup ---------------------------------------------------------------------------

def check_deps(h: Halo) -> None:
    o = h.out
    o.say("Checking dependencies")
    pkg_of = {"cmake": "cmake", "ninja": "ninja", "git": "git", "glslc": "shaderc",
              "vulkaninfo": "vulkan-tools", "python3": "python", "cc": "base-devel"}
    missing = []
    for tool in ("cmake", "ninja", "git", "glslc", "vulkaninfo", "python3", "cc"):
        if which(h, tool):
            o.ok(tool)
        else:
            o.bad(tool)
            missing.append(pkg_of[tool])
    o.say("Checking build headers")
    for pkg, f in (("spirv-headers", "/usr/include/spirv/unified1/spirv.h"),
                   ("vulkan-headers", "/usr/include/vulkan/vulkan.h")):
        if os.path.exists(f):
            o.ok(pkg)
        else:
            o.bad("%s (no %s)" % (pkg, f))
            missing.append(pkg)
    if glob.glob("/usr/lib/cmake/SPIRV-Tools*") or glob.glob("/usr/share/cmake/SPIRV-Tools*") or which(h, "spirv-val"):
        o.ok("spirv-tools")
    else:
        o.bad("spirv-tools")
        missing.append("spirv-tools")
    if which(h, "ccache"):
        o.ok("ccache (rebuilds will reuse cached objects)")
    else:
        o.warn("ccache not installed - recommended")
        o.note("The first build takes ~10 minutes either way, but every later")
        o.note("'halo update' drops to well under a minute with it.")
        o.note("  sudo pacman -S ccache")
    cli = hf_cli(h)
    if not cli:
        o.warn("no Hugging Face CLI (needed to download models)")
        o.note("halo can install it into its own venv, touching nothing system-wide:")
        o.note("  halo setup --with-hf")
        o.note("or do it yourself:  pipx install huggingface_hub")
    else:
        o.ok(cli)
    if missing:
        o.blank()
        o.warn("Missing packages. Run this yourself when you are ready:")
        pkgs = sorted(set(missing), key=lambda p: p.encode())
        o.write("\n    sudo pacman -S --needed %s \n\n" % " ".join(pkgs))
        raise o.die("cannot continue without the tools above")


def prune_catalog_backups(h: Halo, keep: int = 3) -> None:
    """Keep the newest catalog backups (models.json.<stamp>.bak), as install.sh
    does: every update that changed the catalog used to add one more."""
    d = os.path.dirname(h.catalog_file)
    try:
        names = sorted((n for n in os.listdir(d) if re.fullmatch(r"models\.json\.[0-9]{8}-[0-9]{6}\.bak", n)), reverse=True)
    except OSError:
        return
    for n in names[keep:]:
        try:
            os.unlink(os.path.join(d, n))
        except OSError:
            pass


def install_catalog(h: Halo) -> None:
    o = h.out
    source = os.path.join(h.home_dir, "models.json")
    os.makedirs(h.config_dir, exist_ok=True)
    h.catalog_file = os.path.join(h.config_dir, "models.json")
    if not os.path.isfile(source):
        o.warn("models.json not found beside halo")
        return
    if os.path.isfile(h.catalog_file):
        if filecmp.cmp(source, h.catalog_file, shallow=False):
            o.ok("catalog up to date")
        else:
            backup = "%s.%s.bak" % (h.catalog_file, time.strftime("%Y%m%d-%H%M%S"))
            shutil.copyfile(h.catalog_file, backup)
            shutil.copyfile(source, h.catalog_file)
            h.invalidate()
            o.ok("catalog updated (previous saved as %s)" % os.path.basename(backup))
            o.note("If you had edits, diff them back in from that file.")
            prune_catalog_backups(h)
    else:
        shutil.copyfile(source, h.catalog_file)
        h.invalidate()
        o.ok("installed catalog to %s" % h.catalog_file)


class BuildFailed(Exception):
    """An optional part (whisper.cpp, stable-diffusion.cpp, the hf venv) did not
    install. Nothing is printed yet: setup reports it as an error, update as a
    warning that keeps what was installed."""


def setup_hf_venv(h: Halo) -> None:
    try:
        install_hf_venv(h)
    except BuildFailed as e:
        raise h.out.die(str(e)) from None


def install_hf_venv(h: Halo) -> None:
    o = h.out
    o.say("Installing the Hugging Face CLI into a private venv")
    os.makedirs(h.data_dir, exist_ok=True)
    venv = os.path.join(h.data_dir, "venv")
    if not os.access(os.path.join(venv, "bin", "python"), os.X_OK):
        if run(["python3", "-m", "venv", venv]) != 0:
            raise BuildFailed("could not create a venv; check that python3 -m venv works")
    pip = os.path.join(venv, "bin", "pip")
    if run([pip, "install", "--quiet", "--upgrade", "pip"]) != 0:
        o.warn("could not upgrade pip; continuing")
    version = upstream.pin(h, "huggingface_hub").get("version")
    spec = "huggingface_hub==%s" % version if version else "huggingface_hub"
    if run([pip, "install", "--quiet", spec]) != 0:
        raise BuildFailed("could not install %s" % spec)
    cli = hf_cli(h)
    if cli:
        o.ok("installed at %s" % cli)
    else:
        raise BuildFailed("venv created but no hf binary found in it")


def _read_installed_file(h: Halo) -> str:
    """llama.cpp.installed's commit, as written ('' if missing or invalid)."""
    try:
        with open(os.path.join(h.data_dir, "llama.cpp.installed")) as fh:
            sha = fh.readline().strip().lower()
    except OSError:
        return ""
    return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else ""


def llama_installed_sha(h: Halo) -> str:
    """The commit the last install was built from, for rollback and update's
    rollback target: llama.cpp.installed even with llama-server gone (a
    rollback rebuilds from source), else halo's record or, for an install
    from before either was kept, the clone's HEAD (both with llama-server)."""
    sha = _read_installed_file(h) or installed_llama_commit(h)
    if not sha and os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK) and is_clone(h.build_dir) is True:
        sha = head_sha(h.build_dir)
    return sha


def head_sha(d: str) -> str:
    rc, out = capture(["git", "-C", d, "rev-parse", "HEAD"])
    return out.strip() if rc == 0 else ""


def ccache_flag(h: Halo) -> str:
    return "ON" if which(h, "ccache") else "OFF"


LLAMA_CPP_UPSTREAM = "https://github.com/ggml-org/llama.cpp"


def llama_build_number(h: Halo) -> str:
    """The release number (bNNNNN) of the checked-out llama.cpp commit.

    A shallow clone makes llama.cpp count its build as 1, and its server
    then downloads the web UI assets of release "b1", which no longer
    match: the build fails. The release tag for the commit gives the right
    number. Asked of the clone's origin first, then of upstream."""
    sha = head_sha(h.build_dir)
    if not sha:
        return ""
    _rc, origin = capture(["git", "-C", h.build_dir, "remote", "get-url", "origin"])
    # HALO_LLAMA_CPP_UPSTREAM= (empty) keeps this to the clone's own origin.
    upstream = h.environ.get("HALO_LLAMA_CPP_UPSTREAM", LLAMA_CPP_UPSTREAM)
    for remote in dict.fromkeys([origin.strip(), upstream]):
        if not remote:
            continue
        rc, out = capture(["git", "ls-remote", "--tags", remote])
        if rc != 0:
            continue
        for line in out.splitlines():
            ref_sha, _, ref = line.partition("\t")
            m = re.fullmatch(r"refs/tags/b([0-9]+)(\^\{\})?", ref)
            if m and ref_sha == sha:
                return m.group(1)
    return ""


# The llama.cpp binaries halo installs. llama-cli is not one of them: halo
# never runs it, and an old build's copy is removed on the next install.
LLAMA_BINS = ("llama-server", "llama-bench")

# Shared libraries a ggml-based build makes itself. An installed binary that
# needs one of them works only while the build tree it came from is intact.
BUILD_TREE_LIB = re.compile(r"lib(llama|ggml|mtmd|whisper|stable-diffusion)\b.*\.so(\..*)?")


def build_tree_deps(h: Halo, binary: str, tree: str) -> list[str]:
    """Why `binary` is not self-contained: libraries it needs from the build
    (NEEDED libllama*.so, libggml*.so, ...) or a RUNPATH/RPATH into the build
    tree. Empty when it is self-contained, is not an ELF file (readelf
    fails), or readelf is not installed (nothing can be checked then)."""
    readelf = which(h, "readelf")
    if not readelf:
        return []
    rc, out = capture([readelf, "-d", binary])
    if rc != 0:
        return []
    real_tree = os.path.realpath(tree)
    found = []
    for line in out.splitlines():
        m = re.search(r"\((NEEDED|RUNPATH|RPATH)\)[^\[]*\[(.*)\]", line)
        if not m:
            continue
        kind, value = m.groups()
        if kind == "NEEDED":
            if BUILD_TREE_LIB.fullmatch(value):
                found.append(value)
            continue
        for p in value.split(":"):
            if not p:
                continue
            rp = os.path.realpath(p) if p.startswith("/") else ""
            if p.startswith("$ORIGIN") or (rp and (rp == real_tree or rp.startswith(real_tree + "/"))):
                found.append("%s %s" % (kind, p))
    return found


def remove_stale_llama_cli(h: Halo) -> None:
    """An old halo installed llama-cli too: a shared-library stub that loads
    its libraries from the build tree, which newer builds no longer provide,
    so it no longer runs. halo does not use it."""
    p = os.path.join(h.bin_dir, "llama-cli")
    if os.path.lexists(p):
        try:
            os.unlink(p)
        except OSError:
            return
        h.out.note("removed the old llama-cli from %s (halo does not use it)" % h.bin_dir)


def write_sha(path: str, sha: str) -> None:
    atomic_write(path, sha + "\n", mode=0o644)


def untouched_note(h: Halo, b: str, msg: str) -> None:
    """The 'binaries untouched' note, unless the installed llama-server is an
    older shared build that loads its libraries from this build tree."""
    server = os.path.join(h.bin_dir, "llama-server")
    if not os.access(server, os.X_OK):
        return                           # no binaries there to be untouched
    if build_tree_deps(h, server, h.build_dir):
        h.out.warn("your installed llama-server is an older shared build that loads its libraries from %s," % b)
        h.out.note("so this build may have changed them. The next build that installs replaces it with")
        h.out.note("self-contained binaries.")
    else:
        h.out.note(msg)


def build_llama_cpp(h: Halo, previous: str = "") -> None:
    """Configure, build and install llama.cpp from the checked-out source.
    The installed binaries are statically linked copies, so nothing a later
    build does to the build tree reaches them. When the installed commit
    moves on from `previous`, `previous` becomes the rollback target."""
    o = h.out
    b = os.path.join(h.build_dir, "build-vulkan")
    number = llama_build_number(h)
    # -U drops a number an earlier build left in the CMake cache.
    extra = ["-DLLAMA_BUILD_NUMBER=%s" % number] if number else ["-ULLAMA_BUILD_NUMBER"]
    # BUILD_SHARED_LIBS is passed every time, so the cache of an older shared
    # build is switched over too.
    if run(["cmake", "-S", h.build_dir, "-B", b, "-DCMAKE_BUILD_TYPE=Release", "-DGGML_VULKAN=ON",
            "-DBUILD_SHARED_LIBS=OFF", "-DGGML_CCACHE=%s" % ccache_flag(h), *extra, "-GNinja"]) != 0:
        raise o.die("cmake configure failed")
    if run(["cmake", "--build", b, "-j", h.var("HALO_THREADS")]) != 0:
        o.bad("build failed")
        if previous:
            untouched_note(h, b, "Your previous binaries in %s are untouched and still work." % h.bin_dir)
            o.note("To pin the source back to the last commit that built:")
            o.note("  git -C %s reset --hard %s" % (h.build_dir, previous))
        raise o.die("llama.cpp did not build")
    # The new build must take every flag the router config uses, or every
    # model would fail to load after the swap; keep the working binaries.
    missing = upstream.missing_server_flags(h, os.path.join(b, "bin", "llama-server"))
    if missing:
        o.bad("the new llama-server does not accept: %s" % " ".join(missing))
        untouched_note(h, b, "Your binaries in %s are untouched and still work." % h.bin_dir)
        if previous:
            o.note("To pin the source back:  git -C %s reset --hard %s" % (h.build_dir, previous))
        raise o.die("not installing a llama.cpp build the router config cannot use")
    # The installed copies must not load anything from the build tree, or the
    # next build (even one halo then refuses) changes the running server.
    for name in LLAMA_BINS:
        deps = build_tree_deps(h, os.path.join(b, "bin", name), h.build_dir)
        if deps:
            o.bad("the new %s needs files from the build tree: %s" % (name, ", ".join(deps)))
            o.note("halo builds with -DBUILD_SHARED_LIBS=OFF; check %s" % os.path.join(b, "CMakeCache.txt"))
            raise o.die("not installing a llama.cpp build that is not self-contained")
    for name in LLAMA_BINS:
        install_bin(os.path.join(b, "bin", name), os.path.join(h.bin_dir, name))
    remove_stale_llama_cli(h)
    sha = head_sha(h.build_dir)
    if not sha:
        # New binaries whose commit cannot be read: no older record may be
        # reported for them, and what they replaced is still the rollback target.
        _drop_record(h, "llama.cpp.installed")
        upstream.record(h, "llama.cpp", {"commit": ""})
        if previous:
            write_sha(os.path.join(h.data_dir, "last-known-good.sha"), previous)
    if sha:
        write_sha(os.path.join(h.data_dir, "llama.cpp.installed"), sha)
        upstream.record(h, "llama.cpp", {"commit": sha})
        # Only a build that installed moves the rollback target: a failed or
        # refused one leaves it where it was.
        if previous and previous != sha:
            write_sha(os.path.join(h.data_dir, "last-known-good.sha"), previous)
    o.ok("binaries installed into %s" % h.bin_dir)


def install_bin(src: str, dst: str) -> None:
    """install -m 0755: copy, never symlink into a build tree a failed build
    could leave half-written."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".halo-new"
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dst)


def _drop_record(h: Halo, name: str) -> None:
    try:
        os.unlink(os.path.join(h.data_dir, name))
    except FileNotFoundError:
        pass
    except OSError as e:
        h.out.warn("could not remove %s of the earlier install: %s" % (name, e))


def setup_llama_cpp(h: Halo, update: bool = False) -> None:
    """setup: a fresh clone, or an existing one nothing was installed from
    yet, goes to the tested pin; an installed one moves to the newest commit.
    update: always the newest commit."""
    o = h.out
    o.say("Building llama.cpp with the Vulkan backend")
    for d in (h.data_dir, h.bin_dir, h.model_dir):
        os.makedirs(d, exist_ok=True)
    previous = ""
    repo = h.var("HALO_LLAMA_CPP_REPO", "https://github.com/ggml-org/llama.cpp")
    # setup with llama-server gone starts over at the tested pin.
    fresh = not update and not os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK)
    # What this build moves on from, whether or not the clone is still there.
    previous = "" if fresh else llama_installed_sha(h)
    if clone_check(h.build_dir, o.die):
        if not fetch_newest(h.build_dir):
            raise o.die(fetch_failure(h.build_dir, "llama.cpp source"))
        if git("-C", h.build_dir, "reset", "--hard", "FETCH_HEAD") != 0:
            raise o.die("could not update the source tree")
        if fresh:
            # As a fresh clone: setup installs the tested commit first.
            # The configured origin, as llama_pin_status reads it.
            checkout_pin(h, "llama.cpp", h.build_dir, clone_origin(h.build_dir) or repo)
    else:
        if git("clone", "--depth", "1", "--", repo, h.build_dir) != 0:
            raise o.die(clone_failure(repo, "llama.cpp"))
        if fresh:
            # A fresh install starts at the tested commit; an update, or a
            # re-clone of an installed one, stays at the newest.
            checkout_pin(h, "llama.cpp", h.build_dir, repo)
    build_llama_cpp(h, previous)
    if fresh:
        # setup with no llama-server built anew: an older rollback target
        # belongs to an install that no longer exists. An install whose commit
        # is merely unknown keeps its target. A failed build never gets here,
        # so both records stay as they were for a rollback.
        _drop_record(h, "last-known-good.sha")


def checkout_pin(h: Halo, name: str, d: str, repo: str) -> None:
    """A fresh clone goes to the tested commit from upstream.lock.json, when
    it is the repository that pin is for (a repo you point halo at with
    HALO_*_REPO is followed as is)."""
    o = h.out
    p = upstream.pin(h, name)
    commit = p.get("commit") or ""
    if not commit or not same_repo(p.get("repo") or "", repo):
        return
    if git("-C", d, "fetch", "--depth", "1", "origin", commit) != 0 or git("-C", d, "reset", "--hard", commit) != 0:
        o.warn("could not check out the tested %s commit %s; building the newest instead" % (name, commit[:12]))
        return
    o.note("%s at the tested commit %s (upstream.lock.json)" % (name, commit[:12]))


SWAP_API = "https://api.github.com/repos/mostlygeek/llama-swap/releases/latest"


def fetch(url: str, timeout: float | None = None) -> bytes:
    import urllib.request  # here, not at the top: halo state imports this module and should not pay for it
    req = urllib.request.Request(url, headers={"User-Agent": "halo"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def setup_llama_swap(h: Halo, force: bool = False) -> None:
    """Install llama-swap: the tested release from upstream.lock.json on a
    fresh setup, the newest on update. The download is checked against its
    sha256, and a new binary must accept the current router config before
    it replaces the old one."""
    o = h.out
    o.say("Installing llama-swap")
    dst = os.path.join(h.bin_dir, "llama-swap")
    if os.access(dst, os.X_OK) and not force:
        o.ok("already installed")
        return
    api = h.var("HALO_LLAMA_SWAP_API", "")
    p = upstream.pin(h, "llama-swap")
    url = digest = tag = ""
    if not force and not api and p.get("url"):
        url, digest, tag = p["url"], p.get("sha256") or "", p.get("tag") or ""
    else:
        try:
            rel = jsonfmt.loads(fetch(api or SWAP_API).decode())
            tag = rel.get("tag_name") or ""
            for a in rel.get("assets") or []:
                u = a.get("browser_download_url") or ""
                if re.search(r"linux.?amd64.*\.(tar\.gz|tgz)$", u, re.I):
                    url = u
                    d = a.get("digest") or ""
                    digest = d[len("sha256:"):] if d.startswith("sha256:") else ""
                    break
        except Exception:
            url = ""
    if not url:
        o.warn("could not resolve a llama-swap release asset")
        o.note("GitHub may be rate-limiting you. Download the linux_amd64 build from")
        o.note("https://github.com/mostlygeek/llama-swap/releases and place the")
        o.note("binary at %s" % dst)
        return
    with tempfile.TemporaryDirectory() as tmp:
        archive = os.path.join(tmp, "llama-swap.tar.gz")
        try:
            with open(archive, "wb") as fh:
                fh.write(fetch(url))
        except Exception as e:
            raise o.die("could not download llama-swap from %s: %s" % (url, e)) from None
        if digest:
            got = upstream.sha256_file(archive)
            if got != digest:
                raise o.die("llama-swap download does not match its published sha256 (got %s, expected %s); "
                            "not installing it" % (got[:16], digest[:16]))
        try:
            with tarfile.open(archive) as tf:
                tf.extractall(tmp, filter="data")
        except Exception as e:
            raise o.die("could not extract llama-swap archive: %s" % e) from None
        found = ""
        for root, _dirs, names in os.walk(tmp):
            if "llama-swap" in names and os.path.isfile(os.path.join(root, "llama-swap")):
                found = os.path.join(root, "llama-swap")
                break
        if not found:
            raise o.die("llama-swap binary not found in archive")
        os.chmod(found, 0o755)
        if os.access(dst, os.X_OK) and os.path.isfile(h.swap_config) and upstream.supports_validate(found):
            ok, msg = upstream.swap_validates(found, h.swap_config)
            if not ok:
                o.bad("the new llama-swap rejects the router config: %s" % (msg.splitlines()[-1] if msg else "?"))
                raise o.die("kept the installed llama-swap")
        install_bin(found, dst)
    upstream.record(h, "llama-swap", {"tag": tag, "url": url, "sha256": digest or None})
    o.ok("installed llama-swap")


def build_aux(h: Halo, name: str, repo_var: str, default_repo: str, target: str, cmake_flags: list[str],
              submodules: bool) -> None:
    o = h.out
    d = os.path.join(h.data_dir, name)
    os.makedirs(h.data_dir, exist_ok=True)
    os.makedirs(h.bin_dir, exist_ok=True)
    # Like llama.cpp: only a first install (no binary yet) takes the tested
    # commit; an installed one, cloned or re-cloned, goes to the newest.
    # A binary halo has no sign of building (handed over with setup
    # --whisper-only / --sd-only) counts as a first install too.
    owner, state = aux_ownership(h, name, target)
    pinned = owner != "halo"
    if clone_check(d, BuildFailed, state):
        if not fetch_newest(d):
            raise BuildFailed(fetch_failure(d, name))
        if git("-C", d, "reset", "--hard", "FETCH_HEAD") != 0:
            raise BuildFailed("could not update %s" % name)
        if pinned:
            checkout_pin(h, name, d, clone_origin(d) or h.var(repo_var, default_repo))
        if submodules and git("-C", d, "submodule", "update", "--init", "--depth", "1", "--recursive") != 0:
            raise BuildFailed("could not update its submodules")
    else:
        extra = ["--recurse-submodules", "--shallow-submodules"] if submodules else []
        repo = h.var(repo_var, default_repo)
        if git("clone", "--depth", "1", *extra, "--", repo, d) != 0:
            raise BuildFailed(clone_failure(repo, name))
        if pinned:
            checkout_pin(h, name, d, repo)
        if pinned and submodules and same_repo(upstream.pin(h, name).get("repo") or "", repo):
            if git("-C", d, "submodule", "update", "--init", "--depth", "1", "--recursive") != 0:
                raise BuildFailed("could not check out its submodules for the tested commit")
    b = os.path.join(d, "build-vulkan")
    if run(["cmake", "-S", d, "-B", b, "-DCMAKE_BUILD_TYPE=Release", *cmake_flags,
            "-DGGML_CCACHE=%s" % ccache_flag(h), *(["-DBUILD_SHARED_LIBS=OFF", "-DWHISPER_BUILD_EXAMPLES=ON",
                                                    "-DWHISPER_BUILD_TESTS=OFF"] if name == "whisper.cpp" else []),
            "-GNinja"]) != 0:
        raise BuildFailed("%s cmake configure failed" % name)
    if run(["cmake", "--build", b, "-j", h.var("HALO_THREADS"), "--target", target]) != 0:
        raise BuildFailed("%s did not build" % name)
    deps = build_tree_deps(h, os.path.join(b, "bin", target), d)
    if deps:
        raise BuildFailed("the new %s needs files from its build tree (%s); not installed" % (target, ", ".join(deps)))
    install_bin(os.path.join(b, "bin", target), os.path.join(h.bin_dir, target))
    sha = head_sha(d)
    if sha:
        upstream.record(h, name, {"commit": sha})
    o.ok("%s installed into %s" % (target, h.bin_dir))


def build_whisper(h: Halo) -> None:
    h.out.say("Building whisper.cpp with the Vulkan backend (for speech-to-text slots)")
    build_aux(h, "whisper.cpp", "HALO_WHISPER_REPO", "https://github.com/ggml-org/whisper.cpp", "whisper-server",
              ["-DGGML_VULKAN=ON"], False)


def build_sd(h: Halo) -> None:
    h.out.say("Building stable-diffusion.cpp with the Vulkan backend (for image and video slots)")
    build_aux(h, "stable-diffusion.cpp", "HALO_SD_REPO", "https://github.com/leejet/stable-diffusion.cpp", "sd-server",
              ["-DSD_VULKAN=ON"], True)


def setup_whisper(h: Halo) -> None:
    try:
        build_whisper(h)
    except BuildFailed as e:
        raise h.out.die(str(e)) from None


def setup_sd(h: Halo) -> None:
    try:
        build_sd(h)
    except BuildFailed as e:
        raise h.out.die(str(e)) from None


def cmd_setup(h: Halo, args: list[str]) -> None:
    from .service import setup_service
    o = h.out
    with_hf = False
    whisper = sd = swarm = 0
    for a in args:
        if a == "--with-hf":
            with_hf = True
        elif a == "--with-whisper":
            whisper = 1
        elif a == "--whisper-only":
            whisper = 2
        elif a == "--with-sd":
            sd = 1
        elif a == "--sd-only":
            sd = 2
        elif a == "--with-swarm":
            swarm = 1
        elif a == "--swarm-only":
            swarm = 2
        else:
            raise o.usage("unknown option: %s  (try: halo help setup)" % a)
    if whisper == 2 or sd == 2 or swarm == 2:
        if with_hf or whisper == 1 or sd == 1 or swarm == 1:
            raise o.usage("--whisper-only, --sd-only and --swarm-only install just those; run a full setup for "
                          "--with-* options")
        if whisper == 2 or sd == 2:
            for t in ("git", "cmake", "ninja", "cc"):
                if not which(h, t):
                    raise o.die("%s is required to build it" % t)
        if whisper == 2:
            setup_whisper(h)
        if sd == 2:
            setup_sd(h)
        if swarm == 2:
            from .studio import setup_studio
            setup_studio(h)
        write_swap_config(h)
        return
    o.say("halo %s - setting up (nothing outside $HOME is touched)" % h.version)
    if with_hf:
        setup_hf_venv(h)
    check_deps(h)
    setup_llama_cpp(h)
    setup_llama_swap(h)
    setup_service(h)
    install_catalog(h)
    if whisper == 1:
        setup_whisper(h)
    if sd == 1:
        setup_sd(h)
    if swarm == 1:
        from .studio import setup_studio
        setup_studio(h)
    write_swap_config(h)
    o.blank()
    o.say("Setup complete.")
    o.note("Everything lives under %s and %s." % (h.data_dir, h.config_dir))
    o.note("Detected GTT: %s GiB. See 'halo tune' for optional system tuning." % h.gtt_gib)
    o.blank()
    if hf_cli(h):
        o.note("Next:  halo models select  ->  halo models refresh  ->  halo models pull all")
    else:
        o.note("Next:  install the Hugging Face CLI (halo setup --with-hf), then")
        o.note("       halo models select  ->  halo models refresh  ->  halo models pull all")


# -- update -------------------------------------------------------------------------------

def cmd_update(h: Halo, args: list[str]) -> None:
    from .lock import with_lock
    o = h.out
    a = args[0] if args else ""
    if a == "--check":
        o.stream = False
        update_check(h)
        return
    if a == "--rollback":
        with_lock(h, update_rollback, h)
        return
    if a:
        raise o.usage("usage: halo update [--check|--rollback]")
    with_lock(h, update_all, h)


# Optional components that `halo update` rebuilds when `halo setup` installed them.
AUX_BUILDS = (("whisper.cpp", "whisper-server"), ("stable-diffusion.cpp", "sd-server"))
# Where each is cloned from: (the setting that overrides it, the default).
AUX_REPOS = {"whisper.cpp": ("HALO_WHISPER_REPO", "https://github.com/ggml-org/whisper.cpp"),
             "stable-diffusion.cpp": ("HALO_SD_REPO", "https://github.com/leejet/stable-diffusion.cpp")}


def aux_ownership(h: Halo, name: str, target: str) -> tuple[str, bool | str | None]:
    """Whose the installed aux part is, with its source folder's is_clone
    state (git is asked once): 'halo' (its binary plus halo's record or a
    clone; one git cannot read counts when halo recorded building it),
    'unknown' (no record and a folder git cannot read: left alone, reported),
    'other' (a binary halo has no sign of building, left alone) or ''
    (not installed).
    update rebuilds halo's, cloning the source again when it was removed."""
    if not os.access(os.path.join(h.bin_dir, target), os.X_OK):
        return "", "ask"                 # git not asked: clone_check asks it
    state = is_clone(os.path.join(h.data_dir, name))
    if _recorded(h, name) or state is True:
        return "halo", state
    return ("unknown" if state is None else "other"), state


def aux_installed(h: Halo, name: str, target: str) -> bool:
    return aux_ownership(h, name, target)[0] == "halo"


def aux_unowned(h: Halo, name: str, target: str) -> bool:
    return aux_ownership(h, name, target)[0] == "other"


def fetch_newest(d: str) -> bool:
    """Fetch the newest commit of the clone's repository into FETCH_HEAD: its
    default branch, the one `git clone` takes, and nothing else."""
    return git("-C", d, "fetch", "--depth", "1", "origin", "HEAD") == 0


_URL = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<rest>[^\s'\"]*)")
_SCHEME_START = re.compile(r"^(?P<pre>\s*)(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<rest>.*)$", re.S)
_SCP = re.compile(r"^(?P<user>[^@\s]+)@(?P<rest>[^@/:\s]+:[^@\s]*)$")


def _hide_tail(after: str) -> str:
    cut = min([after.index(c) for c in "?#" if c in after] or [len(after)])
    return after if cut == len(after) else after[:cut + 1] + "***"   # a query or fragment may hold a token


def _hide_url(scheme: str, rest: str) -> str:
    # Shown only in the plain shapes: no @ at all, or exactly one, before the
    # first / ? or # (user[:secret]@host), with no space or comma in it.
    # Anything else (a secret holding / ? # or @, an @ in the path, a second
    # address glued on) hides the whole address rather than guess where a
    # secret ends.
    first = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "@" not in rest:
        return scheme + _hide_tail(rest)
    if rest.count("@") == 1 and "@" in first and not re.search(r"[\s,]", rest):
        user, after = rest.split("@", 1)
        return scheme + ("git" if user == "git" else "***") + "@" + _hide_tail(after)
    return scheme + "***"


def redact(text: str) -> str:
    """text for messages, with what may be a secret in any URL in it left out:
    in the plain shape (one @, before the first / ? or #) the user part is hidden
    (a password, or a token written as the user name; a git login stays) and
    the host stays; with any other @ the whole address becomes scheme://***,
    as where a secret ends cannot be told. A query or fragment is hidden
    after its ? or #."""
    return _URL.sub(lambda m: _hide_url(m.group("scheme"), m.group("rest")), text)


def safe_url(url: str) -> str:
    """The configured url for messages, by the same rules as redact (and
    never hiding less): a URL as a whole string, quotes and spaces too; the
    scp form user@host:path (git's rule: no / before the first colon) and
    its bracketed form [user@host]:path, where only a plain git login stays
    (an address with no login at all is shown as it is). A bracketed address
    holding an @ anywhere beyond that shape (after the path's colon, or with
    a space or comma there) is hidden whole as ***."""
    m = _SCHEME_START.match(url)
    if m:
        return m.group("pre") + _hide_url(m.group("scheme"), m.group("rest"))
    b = re.match(r"^\[(?P<inner>[^\]]*)\](?P<rest>:[^@\s,]*)\Z", url)   # [user@host]:path, plain
    if re.match(r"^\[[^\]]*\]:", url) and not b and "@" in url:
        return "***"
    if b:
        inner = b.group("inner")
        if "@" not in inner:
            return url
        user, host = inner.rsplit("@", 1)
        return url if user == "git" else "[***@%s]%s" % (host, b.group("rest"))
    m = _SCP.match(url)
    if m and "/" not in url.split(":", 1)[0]:
        return url if m.group("user") == "git" else "***@" + m.group("rest")
    if "@" in url and "/" not in url.split(":", 1)[0] and ":" in url:
        return "***"                            # scp-like but not plain: hide it all
    return redact(url)


# What kind of failure git's or ssh's text describes, for a URL that holds a
# login or anything else halo hides (a query or fragment): halo then names
# the kind and quotes none of the text, which may repeat what is hidden in
# forms no rule can recognize for sure.
_GIT_FAILURES = (     # first match wins: the more specific kinds come first
    (r"Permission denied, please try again|terminal prompts disabled|could not read (Username|Password) for"
     r"|Permission denied \((?![^)]*publickey)[^)]*(password|keyboard-interactive)", "it asks for credentials"),
    (r"Permission denied \([^)]*publickey", "ssh refused the key (Permission denied (publickey))"),
    (r"Host key verification failed", "ssh could not verify the host key"),
    (r"Authentication failed for|HTTP Basic: Access denied|The requested URL returned error: 40[13]",
     "the login was refused"),
    (r"Could not resolve host(name)?\b|Temporary failure in name resolution|Name or service not known",
     "the host name could not be resolved"),
    (r"Resolving (host )?timed out", "the host name could not be resolved (the lookup timed out)"),
    (r"Connection timed out|Operation timed out|timed out after|Connection timeout|Timeout was reached",
     "the connection timed out"),
    (r"No route to host|Network is unreachable", "the host could not be reached"),
    (r"Connection refused", "the connection was refused"),
    (r"Couldn't connect to server|Could not connect to server", "the connection could not be made"),
    (r"fatal: repository '[^']*' not found|Repository not found|does not appear to be a git repository"
     r"|The requested URL returned error: 404", "the repository was not found there"),
    (r"SSL certificate problem|server certificate verification failed|unable to get local issuer certificate"
     r"|gnutls_handshake\(\) failed|SSL: no alternative certificate|SSL: certificate subject name|SSL_connect"
     r"|SSL_ERROR|OpenSSL SSL_", "the TLS connection or its certificate check failed"),
)


def has_login(url: str) -> bool:
    """Whether url carries a login (user[:secret]@ in a URL's authority or an
    scp form's user part) other than a plain git one, which git's or ssh's
    text could repeat."""
    m = _SCHEME_START.match(url)
    if m:
        auth = re.split(r"[/?#]", m.group("rest"), maxsplit=1)[0]
        return "@" in m.group("rest") and not (auth.count("@") == 1 and auth.startswith("git@")
                                               and m.group("rest").count("@") == 1)
    b = re.match(r"^\[(?P<inner>[^\]]*)\]:[^@\s,]*\Z", url)        # [user@host]:path, plain
    if re.match(r"^\[[^\]]*\]:", url) and not b and "@" in url:
        return True                                              # anything more: a login, hidden
    if b:
        inner = b.group("inner")
        return "@" in inner and not (inner.startswith("git@") and inner.count("@") == 1)
    if ":" in url and "/" not in url.split(":", 1)[0] and "@" in url:   # scp-like (git's rule)
        return not (url.startswith("git@") and url.count("@") == 1)
    return False


def url_user(url: str) -> str:
    """The user part of url's authority (or of an scp form), '' if none."""
    m = _SCHEME_START.match(url)
    if m:
        auth = re.split(r"[/?#]", m.group("rest"), maxsplit=1)[0]
        return auth.rsplit("@", 1)[0] if "@" in auth else ""
    m = re.match(r"^(?P<user>[^\[/]*)@\[[^\]]*\]:", url)   # user@[host]:path, as git reads it
    if m:
        return m.group("user")
    m = re.match(r"^\[(?P<inner>[^\]]*)\]:", url)            # [user@host]:path: git hands user@host to ssh
    if m:
        return m.group("inner").rsplit("@", 1)[0] if "@" in m.group("inner") else ""
    head = url.split(":", 1)[0]
    if ":" in url and "/" not in head and not url.startswith("["):   # scp form: [user@]host before the first colon
        return head.rsplit("@", 1)[0] if "@" in head else ""
    return ""


def classify_git_failure(err: str) -> str:
    for pattern, kind in _GIT_FAILURES:
        if re.search(pattern, err):
            return kind
    return "git failed; its message is not shown, as it may repeat what the address hides"


# An scp-style user@host: in other tools' text (ssh prints one, also for a
# URL git rewrote through url.<base>.insteadOf): any user but git is hidden.
_SCP_HOST_IN_TEXT = re.compile(r"@(?:\[[^\]\s]+\]|[0-9A-Fa-f]*:[0-9A-Fa-f:]+|[^\s:@/'\"{}]*):")


_WRAP = "<[('\"`"
_SCHEME = r"[A-Za-z][A-Za-z0-9+.-]*://"
_SCHEME_HEAD = re.compile("^" + _SCHEME)


def _login(before: str) -> str:
    """The login that ends `before` (the text up to its @): the whole run
    after the last ASCII space (a secret may hold any other character, a
    non-breaking space too), past the quotes or brackets around it. Nothing
    else is guessed at: no prefix is stripped."""
    return re.split(r"[ \t\r\n\f\v]", before)[-1].lstrip(_WRAP)


def _is_redacted_login(before: str) -> bool:
    """Whether that login is one redact itself made: *** or scheme://***."""
    return bool(re.fullmatch("(?:%s)?\\*\\*\\*" % _SCHEME, _login(before)))


def _is_git_login(before: str) -> bool:
    """Whether that login is exactly git (also as scheme://git). Anything
    else, a path or a prefix glued on (/srv/git@, url=git@, ssh:git@), is not
    told apart from a secret and counts as a login to hide."""
    return bool(re.fullmatch("(?:%s)?git" % _SCHEME, _login(before)))


KEY_OR_PASSWORD = ("ssh refused the key, and the server also takes an interactive login (a password or a one-time "
                   "code), which this check cannot answer")
URL_PASSWORD = "ssh refused the key; ssh never uses a password written in the repository address"
URL_PASSWORD_ONLY = ("the server wants an interactive login (a password or a one-time code), and ssh never uses "
                     "a password written in the repository address")


def adjust_kind(kind: str, line: str, password: bool) -> str:
    """When ssh refused the key of a server that also takes an interactive
    login (password or keyboard-interactive): if the configured URL holds a
    password, say ssh does not use it; else name both, as halo does not
    guess whether a login in git's text holds one. When the server takes
    only an interactive login (credentials wanted) and the URL holds a
    password, say ssh does not use that password either."""
    offers = re.search(r"Permission denied \([^)]*(password|keyboard-interactive)", line)
    if kind.startswith("ssh refused the key") and offers:
        return URL_PASSWORD if password else KEY_OR_PASSWORD
    if kind == "it asks for credentials" and offers and password:
        return URL_PASSWORD_ONLY
    return kind


def redact_line(line: str) -> str:
    """One line of git's text for a URL with nothing hidden: any URL in it
    redacted, and the line left out whole when it names an scp-style login
    other than git (ssh prints user@host:, also for a login a
    url.<base>.insteadOf rule put in), as where such a login ends cannot be
    told for sure; its kind of failure stays."""
    line = redact(line)
    logins = [line[:m.start()] for m in _SCP_HOST_IN_TEXT.finditer(line)]
    # Shown only when every login in the line is exactly git, or one redact
    # already hid. Anything else is hidden whole: a prefix or path glued on
    # (token:git@, /srv/git@, url=git@), and an e-mail address before a colon
    # too, as none can be told from ssh's user@host: for sure. Hiding a
    # harmless line costs only its wording; its kind of failure stays.
    bad = [b for b in logins if not _is_git_login(b) and not _is_redacted_login(b)]
    if not bad:
        return line
    kind = adjust_kind(classify_git_failure(line), line, False)
    return "(a line naming a login, not shown%s)" % ("" if kind.startswith("git failed") else ": " + kind)


def redact_text(text: str) -> str:
    """git's text for a URL with nothing hidden, line by line (redact_line)."""
    return "\n".join(redact_line(ln) for ln in text.splitlines())


class OwnReason(str):
    """A reason ls_remote_head wrote itself (not git's text): shown as it is."""


NO_ANSWER = "no answer within 60 seconds"      # halo's own reasons, safe to show as they are
NO_TEMP_FILE = "no temporary file could be made"   # followed by the system's reason
GIT_DID_NOT_RUN = "git could not run"          # followed by the system's reason


def ls_remote_head(url: str) -> tuple[int, str, str]:
    """git ls-remote url HEAD: (exit code, output, error output)."""
    # Never a prompt: halo asks only to explain or compare. No terminal
    # prompt, no credential manager dialog, no askpass helper, and no
    # terminal at all (its own session), so ssh cannot ask for a passphrase
    # or a host key either; the user's own ssh command and key stay.
    # ssh without a terminal would fall back to a desktop askpass dialog:
    # no display, and askpass refused outright.
    env = {k: v for k, v in git_env().items()
           if k not in ("GIT_ASKPASS", "SSH_ASKPASS", "DISPLAY", "WAYLAND_DISPLAY")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", SSH_ASKPASS_REQUIRE="never")
    # Output goes to files, not pipes: something outside git's session that
    # inherits them (an ssh ControlMaster) cannot hold the wait open.
    with contextlib.ExitStack() as stack:
        try:
            fo = stack.enter_context(tempfile.TemporaryFile())
            fe = stack.enter_context(tempfile.TemporaryFile())
        except OSError as e:
            return 127, "", OwnReason("%s (%s)" % (NO_TEMP_FILE, e.strerror or "unknown error"))
        try:
            p = subprocess.Popen(["git", "-c", "core.askPass=", "ls-remote", "--", url, "HEAD"],
                                 stdin=subprocess.DEVNULL, start_new_session=True, stdout=fo, stderr=fe, env=env)
        except OSError as e:
            return 127, "", OwnReason("%s (%s)" % (GIT_DID_NOT_RUN, e.strerror or "unknown error"))
        except (ValueError, subprocess.SubprocessError):
            return 127, "", OwnReason("%s (the repository address or the environment holds a character git "
                                      "cannot be given, such as a NUL)" % GIT_DID_NOT_RUN)

        def stop():
            # git and its ssh share their own session: stop all of it.
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
        try:
            rc = p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            stop()
            return 124, "", OwnReason(NO_ANSWER)
        except BaseException:                # Ctrl-C and the like: never leave it running
            stop()
            raise
        fo.seek(0)
        fe.seek(0)
        return rc, fo.read().decode("utf-8", "replace"), fe.read().decode("utf-8", "replace")


_GIT_TRAILER = ("fatal: Could not read from remote repository.", "Please make sure you have the correct access",
                "and the repository exists.")


def _noise(ln: str) -> bool:
    """A line of git's text that never gives the reason: a warning, a hint,
    an askpass note."""
    return ln.startswith("ssh_askpass:") or ln.lower().startswith(("warning:", "hint:"))


def _one_stop(text: str) -> str:
    """text without one closing full stop (an ellipsis stays)."""
    return text[:-1] if text.endswith(".") and not text.endswith("..") else text


def reason_lines(lines: list[str]) -> list[int]:
    """Which of git's lines give the reason: the first fatal line; without
    one, ssh's own last two (its 'Permission denied', say); else the first
    that is not a warning, hint or askpass note; git's generic trailer last
    of all. Empty when every line is such a note: none of them decides the
    kind (a caller may still quote one)."""
    noise = _noise
    cause = [i for i, ln in enumerate(lines) if not ln.startswith(_GIT_TRAILER) and not noise(ln)]
    fatal = [i for i in cause if lines[i].startswith("fatal:")]
    rest = [i for i, ln in enumerate(lines) if not noise(ln)]
    return fatal[:1] or cause[-2:] or rest[:1]       # all noise: [] (no line gives the kind)


def remote_head(url: str) -> tuple[str, str]:
    """(the commit fetch_newest would fetch from url, i.e. its HEAD exactly,
    '') or ('', why not: what git said, or that it names no default branch)."""
    shown = safe_url(url)
    rc, out, err = ls_remote_head(url)
    if rc != 0:
        if isinstance(err, OwnReason):          # halo's own words, never git's text
            return "", "git could not read %s (%s)" % (shown, err)
        raw = [ln.strip() for ln in err.splitlines() if ln.strip()]
        source = reason_lines(raw)
        # The kind of the line that gave the reason (the last that has one),
        # not of the whole text: an earlier line, from a jump host say, must
        # not decide it.
        hidden = has_login(url) or shown != url
        kind, at = "", ""
        for i in reversed(source):
            k = classify_git_failure(raw[i])
            if not k.startswith("git failed"):
                kind, at = k, raw[i]
                break
        if not kind and hidden:
            # Nothing in the reason lines: for a hidden URL any line may still
            # tell the kind (none is shown either way). The last that does,
            # nearest git's own error, decides, on its own line only.
            quiet = [ln for ln in raw if not _noise(ln)]
            for ln in reversed(quiet):
                k = classify_git_failure(ln)
                if not k.startswith("git failed"):
                    kind, at = k, ln
                    break
            else:
                kind = classify_git_failure("")    # no line tells: the plain fallback
        # Credentials wanted judged on the line the kind came from and on the
        # configured URL alone: a login in git's text is never parsed for one.
        kind = adjust_kind(kind, at, bool(re.search(r":.", url_user(url))))
        if hidden:
            # The URL holds a login, or something else halo hides (a query
            # or fragment that may carry a token): name the kind of failure
            # and quote none of git's text, which may repeat it in any form.
            said = kind
        else:
            def bare(ln):                       # a hidden line's placeholder, without its own parentheses
                return ln[1:-1] if ln.startswith("(a line naming a login") and ln.endswith(")") else ln
            # All noise: its first line is still git's only words, and safe to
            # quote here (redacted); it just decides no kind.
            notes_only = not source
            if notes_only:                     # all notes: quote the first warning or hint, never askpass noise
                source = [i for i, ln in enumerate(raw) if not ln.startswith("ssh_askpass:")][:1]
            parts = [_one_stop(bare(redact_line(raw[i].replace(url, shown)))) for i in source]
            if notes_only:                     # a hidden note adds nothing
                parts = [p for p in parts if not p.startswith("a line naming a login, not shown")]
            said = "; ".join(p for p in parts if p) or "git gave no reason"
            notes = {KEY_OR_PASSWORD: KEY_OR_PASSWORD.split(", and ", 1)[1],
                     URL_PASSWORD: "ssh never uses a password written in the repository address",
                     URL_PASSWORD_ONLY: URL_PASSWORD_ONLY}
            if kind in notes and kind not in said:
                said += "; " + notes[kind]
        said = _one_stop(said)
        if kind == "it asks for credentials":
            said = "it asks for credentials, and this check does not prompt for them"
        elif kind.startswith(("ssh refused the key", "ssh could not verify")):
            said += ("; this check cannot ask for a key passphrase or confirm a new host key: load the key into "
                     "ssh-agent, or run halo update in a terminal to answer")
        return "", "git could not read %s (%s)" % (shown, said)
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == "HEAD":
            return sha.strip(), ""
    return "", "%s has no commits yet or names no default branch (its HEAD is unset)" % shown


def remote_newest(url: str) -> str:
    return remote_head(url)[0]


def origin_url(d: str) -> str:
    """remote.origin.url of d, a clone clone_check has already confirmed."""
    rc, out = capture(["git", "-C", d, "config", "--get", "remote.origin.url"])
    return out.strip() if rc == 0 else ""


def fetch_failure(d: str, what: str) -> str:
    """Why fetching the clone in d failed, as far as halo can tell."""
    url = origin_url(d)
    if not url:
        return "could not fetch %s: the clone has no origin remote (git -C %s remote add origin <url>)" % (what, d)
    why = remote_head(url)[1]
    return "could not fetch %s: %s" % (what, why or "the fetch from %s failed" % safe_url(url))


def clone_failure(url: str, what: str) -> str:
    why = remote_head(url)[1]
    return "could not clone %s: %s" % (what, why or "%s answers, so the clone failed on this machine (git's own "
                                       "message says why)" % safe_url(url))


def aux_only_flag(name: str) -> str:
    return "--whisper-only" if name == "whisper.cpp" else "--sd-only"


def aux_unowned_message(h: Halo, name: str, target: str, state: bool | str | None) -> str:
    """Why an installed binary is left alone, and how to hand it to halo."""
    d = os.path.join(h.data_dir, name)
    then = "run halo setup %s" % aux_only_flag(name)
    if not_a_clone(d, state):
        how = foreign_message(d, then)
    elif os.path.lexists(d) and not os.path.isdir(d):
        how = not_a_folder_message(d, then)
    else:
        how = "to have halo build it: halo setup %s" % aux_only_flag(name)
    return "%s was not built by halo (no record of building it), so halo update leaves it alone; %s" % (target, how)


def hf_venv_python(h: Halo) -> str:
    p = os.path.join(h.data_dir, "venv", "bin", "python")
    return p if os.access(p, os.X_OK) else ""


VERSION_PHASES = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "c": 3, "rc": 3, "pre": 3, "preview": 3, "post": 5,
                  "rev": 5, "r": 5}


def version_key(v: str) -> tuple:
    """PEP 440 order for the versions pip installs: the release padded ('2.5' is
    '2.5.0'), then dev < a < b < rc < the release < post. Local labels (+x) are
    ignored."""
    v = v.strip().lower().split("+")[0]
    m = re.match(r"v?(\d+(?:\.\d+)*)(.*)", v)
    if not m:
        return ((0, 0, 0, 0), 4, 0)
    release = [int(x) for x in m.group(1).split(".")]
    release = tuple((release + [0, 0, 0, 0])[:4]) if len(release) <= 4 else tuple(release)
    rest = m.group(2)
    phase, num = 4, 0
    for label, n in re.findall(r"[._-]?([a-z]+)[._-]?(\d*)", rest):
        if label in VERSION_PHASES:
            # A dev build of a pre- or post-release sorts just before it.
            if label == "dev" and phase != 4:
                num -= 0.5
                continue
            phase, num = VERSION_PHASES[label], int(n or 0)
    return (release, phase, num)


def version_newer(local: str, pin: str) -> bool:
    """local is past pin: a later release, or a post-release of it."""
    return bool(local and pin) and version_key(local) > version_key(pin)


def version_same(local: str, pin: str) -> bool:
    return bool(local and pin) and version_key(local) == version_key(pin)


def hf_venv_version(h: Halo) -> str:
    """The huggingface_hub version in halo's private venv, from its dist-info
    (no subprocess), under the python version the venv was made with."""
    venv = os.path.join(h.data_dir, "venv")
    pyver = ""
    try:
        with open(os.path.join(venv, "pyvenv.cfg")) as fh:
            for line in fh:
                k, _, v = line.partition("=")
                if k.strip() in ("version", "version_info"):
                    pyver = ".".join(v.strip().split(".")[:2])
    except OSError:
        pass
    found: list[str] = []
    # The venv's own python first (3.13t-style suffixes included), then any.
    for pattern in (["python%s*" % pyver] if pyver else []) + ["python*"]:
        for d in glob.glob(os.path.join(venv, "lib", pattern, "site-packages", "huggingface_hub-*.dist-info")):
            m = re.fullmatch(r"huggingface_hub-(.+)\.dist-info", os.path.basename(d))
            if m:
                found.append(m.group(1))
        if found:
            break
    # A leftover dist-info beside the live one: the highest version is the live one.
    return max(found, key=version_key) if found else ""


# Repositories known under another name (GitHub redirects the old one).
REPO_ALIASES = {"github.com/ggerganov/llama.cpp": "github.com/ggml-org/llama.cpp"}


def norm_repo(u: str) -> str:
    """A repository URL as host/owner/repo, whatever its spelling: https,
    http, ssh:// or scp-style (git@host:owner/repo), a user, 'www.', case,
    a trailing '/' or '.git'."""
    u = u.strip().lower().rstrip("/")
    u = u[:-4] if u.endswith(".git") else u
    m = re.match(r"^[a-z0-9+.-]+://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.*)$", u)
    if m:
        u = m.group(1) + "/" + m.group(2)
    else:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):(.*)$", u)      # scp-style
        if m:
            u = m.group(1) + "/" + m.group(2)
    u = u[4:] if u.startswith("www.") else u
    return REPO_ALIASES.get(u, u)


def same_repo(a: str, b: str) -> bool:
    return bool(a) and bool(b) and norm_repo(a) == norm_repo(b)


def clone_origin(d: str) -> str:
    """The origin a clone was configured with (insteadOf rewrites aside), or
    '' when d is not a clone; never a parent repository's."""
    if is_clone(d) is not True:
        return ""
    rc, out = capture(["git", "-C", d, "config", "--get", "remote.origin.url"])
    return out.strip() if rc == 0 else ""


def same_commit(a: str, b: str) -> bool:
    """Whether two commit ids name the same commit (one may be a short form)."""
    a, b = a.lower(), b.lower()
    return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))


def installed_llama_commit(h: Halo) -> str:
    """The llama.cpp commit that is installed now, for reports (version,
    update --check, the pin status): only with llama-server there, then
    llama.cpp.installed or halo's record, never the clone's HEAD (a failed
    build leaves that ahead). '' when nothing is installed."""
    if not os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK):
        return ""
    sha = _read_installed_file(h)
    if sha:
        return sha
    rec = _recorded(h, "llama.cpp")
    return rec if re.fullmatch(r"[0-9a-f]{7,40}", rec) else ""


def installed_report_sha(h: Halo) -> str:
    """What version and update --check show as installed: nothing without
    llama-server, else llama_installed_sha (with its HEAD fallback for an
    install from before the records were kept)."""
    if not os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK):
        return ""
    return llama_installed_sha(h)


def _recorded(h: Halo, name: str) -> str:
    rec = upstream.installed(h).get(name)
    sha = rec.get("commit") if isinstance(rec, dict) else None
    return sha.strip().lower() if isinstance(sha, str) else ""


def llama_pin_status(h: Halo) -> dict:
    """Whether the installed llama.cpp is the tested pin, one answer for
    doctor and update --check: the pin applies only when the clone's origin
    is the repository it names (a fork is not pinned)."""
    p = upstream.pin(h, "llama.cpp")
    pin_sha = (p.get("commit") or "").lower()
    applies = (bool(pin_sha) and os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK)
               and same_repo(p.get("repo") or "", clone_origin(h.build_dir)))
    have = installed_report_sha(h)
    return {"pin": pin_sha if applies else "", "installed": have, "applies": applies,
            "differs": applies and bool(have) and not same_commit(have, pin_sha)}


# What install.sh copies from a source checkout, compared to find out whether
# the checkout holds changes that were never installed.
SOURCE_FILES = ("halo", "halo-resolve", "halo-metrics", "halo-mcp", "models.json", "upstream.lock.json")


def source_changes(h: Halo) -> tuple[str, list[str]]:
    """The checkout install.sh last installed from (recorded in <data>/source)
    and what in it differs from the installed copy: the catalog, the upstream
    pins, the launchers and halo's code (src/halo). ("", []) when nothing is
    recorded or the checkout is gone; halo update only builds upstream, so this
    is how it notices a halo or catalog change still waiting for install.sh."""
    try:
        with open(os.path.join(h.data_dir, "source")) as fh:
            src = fh.readline().rstrip("\n")
    except OSError:
        return "", []
    if not src or not os.path.isfile(os.path.join(src, "install.sh")) \
            or os.path.realpath(src) == os.path.realpath(h.data_dir):
        return "", []

    def same(a: str, b: str) -> bool:
        try:
            with open(a, "rb") as fa, open(b, "rb") as fb:
                return fa.read() == fb.read()
        except OSError:
            return False

    changed = [f for f in SOURCE_FILES
               if os.path.isfile(os.path.join(src, f)) and not same(os.path.join(src, f), os.path.join(h.data_dir, f))]
    code = os.path.join("src", "halo")

    def py(d: str) -> set[str]:
        try:
            return {n for n in os.listdir(d) if n.endswith(".py")}
        except OSError:
            return set()
    mine, theirs = py(os.path.join(src, code)), py(os.path.join(h.data_dir, code))
    if mine != theirs or not all(same(os.path.join(src, code, n), os.path.join(h.data_dir, code, n)) for n in mine):
        changed.append(code)
    return src, changed


def source_note(h: Halo) -> None:
    src, changed = source_changes(h)
    if changed:
        h.out.note("%s has changes halo update does not install (%s): bash %s"
                   % (src, ", ".join(changed), os.path.join(src, "install.sh")))


def update_all(h: Halo) -> None:
    """llama.cpp and llama-swap move to the newest; whisper.cpp and stable-diffusion.cpp
    are rebuilt from their newest commit when installed, and halo's hf venv moves to the
    tested huggingface_hub. A failure in those optional parts keeps what was installed."""
    from .service import cmd_restart, is_active
    o = h.out
    setup_llama_cpp(h, update=True)
    setup_llama_swap(h, True)
    for name, target in AUX_BUILDS:
        owner, state = aux_ownership(h, name, target)
        if owner == "halo":
            try:
                (build_whisper if name == "whisper.cpp" else build_sd)(h)
            except BuildFailed as e:
                o.warn("%s was not updated (%s); the installed %s stays" % (name, e, target))
        elif owner == "other":
            o.note(aux_unowned_message(h, name, target, state))
        elif owner == "unknown":
            d = os.path.join(h.data_dir, name)
            o.note("%s is left alone: halo has no record of building it and git cannot read %s (%s); to hand it "
                   "to halo, fix what git reports or move the folder away, then run halo setup %s"
                   % (target, d, CLONE_ERRORS.get(d, "unknown error"), aux_only_flag(name)))
    if hf_venv_python(h):
        local, pin = hf_venv_version(h), upstream.pin(h, "huggingface_hub").get("version") or ""
        if version_newer(local, pin):
            o.note("huggingface_hub %s is newer than the tested %s; kept" % (local, pin))
            if not any(os.access(os.path.join(h.data_dir, "venv", "bin", n), os.X_OK) for n in ("hf", "huggingface-cli")):
                # Keep the version, but put its CLI back.
                pip = os.path.join(h.data_dir, "venv", "bin", "pip")
                if run([pip, "install", "--quiet", "--force-reinstall", "--no-deps",
                        "huggingface_hub==%s" % local]) != 0 or not hf_cli(h):
                    o.warn("the hf command is missing from halo's venv; reinstall with: halo setup --with-hf")
        else:
            try:
                install_hf_venv(h)
            except BuildFailed as e:
                o.warn("the Hugging Face CLI was not updated (%s); the installed one stays" % e)
    write_swap_config(h)
    if is_active(h):
        cmd_restart(h, [])
    elif os.path.isfile(os.path.join(h.unit_dir, h.service)):
        # A stopped router starts later from this unit: bring it up to date
        # now (it loads router.env, which halo writes with the config).
        from .service import setup_service
        setup_service(h, quiet=True)
    source_note(h)


def update_check(h: Halo) -> None:
    from .views import llama_swap_version
    o = h.out
    # The commit the installed binaries came from: after a failed or refused
    # build the clone already sits at the newer commit.
    local = installed_report_sha(h)
    built = os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK)
    # What halo update fetches from: the clone's own origin; the setting only
    # when there is no clone to update (update clones afresh from it).
    llama_problem = remote_why = ""
    state = is_clone(h.build_dir)
    if state is None:
        llama_problem = "git cannot read %s: %s" % (h.build_dir, CLONE_ERRORS.get(h.build_dir, "unknown error"))
    elif not_a_clone(h.build_dir, state):
        llama_problem = foreign_message(h.build_dir, "run halo update")
    elif os.path.lexists(h.build_dir) and not os.path.isdir(h.build_dir):
        llama_problem = not_a_folder_message(h.build_dir, "run halo update")
    url = ""
    if state is True:
        url = origin_url(h.build_dir)
        if not url:
            llama_problem = ("the clone in %s has no origin remote, so halo update cannot fetch "
                             "(git -C %s remote add origin <url>)" % (h.build_dir, h.build_dir))
    elif state is False and not llama_problem:
        url = h.var("HALO_LLAMA_CPP_REPO", "https://github.com/ggml-org/llama.cpp")
    remote, remote_why = remote_head(url) if url else ("", "")
    swap_local = llama_swap_version(h)
    try:
        swap_remote = jsonfmt.loads(fetch(h.var("HALO_LLAMA_SWAP_API", SWAP_API), timeout=10).decode()).get("tag_name") or ""
    except Exception:
        swap_remote = ""
    lkg = ""
    try:
        with open(os.path.join(h.data_dir, "last-known-good.sha")) as fh:
            lkg = fh.readline().rstrip("\n")
    except OSError:
        pass
    # The pin as upstream.lock.json states it; whether it applies to this
    # clone (and differs) is llama_pin_status's answer, shared with doctor.
    pin_status = llama_pin_status(h)
    pin_cpp = upstream.pin(h, "llama.cpp").get("commit") or ""
    pin_swap = upstream.pin(h, "llama-swap").get("tag") or ""
    aux = {}
    refused = {}                          # aux parts halo reports instead of comparing
    aux_why = {}                          # why an aux part's newest commit is unknown

    def aux_problem(name: str, a_local: str, a_remote: str) -> str:
        """Why an installed aux part's newest commit is unknown ('' if known)."""
        if not a_local or a_remote:
            return ""
        return aux_why.get(name) or ("its clone has no origin remote (git -C %s remote add origin <url>)"
                                     % os.path.join(h.data_dir, name))
    recorded = upstream.installed(h)
    for name, target in AUX_BUILDS:
        d = os.path.join(h.data_dir, name)
        a_local = a_remote = a_pin = ""
        owner, state = aux_ownership(h, name, target)
        if owner == "other":
            refused[name] = aux_unowned_message(h, name, target, state)
        elif state is None:
            rec = recorded.get(name)
            a_local = (rec.get("commit") if isinstance(rec, dict) else "") or ""
            refused[name] = "git cannot read %s: %s%s" % (d, CLONE_ERRORS.get(d, "unknown error"),
                                                          "" if owner == "halo" else
                                                          "; halo has no record of building it, so update leaves it "
                                                          "alone (fix what git reports or move the folder away, "
                                                          "then halo setup %s)" % aux_only_flag(name))
        elif state is False and owner == "halo":
            rec = recorded.get(name)
            a_local = (rec.get("commit") if isinstance(rec, dict) else "") or ""
            if not_a_clone(d, state):
                refused[name] = foreign_message(d, "run halo update")
            elif os.path.lexists(d) and not os.path.isdir(d):
                refused[name] = not_a_folder_message(d, "run halo update")
            else:
                # Its source was removed: halo update clones it again, from the
                # repository's default branch, as `git clone` does.
                var, default = AUX_REPOS[name]
                a_remote, aux_why[name] = remote_head(h.var(var, default))
                refused[name] = ("its source folder is missing or empty; halo update clones it again%s"
                                 % (" (newest: %s)" % a_remote[:12] if a_remote
                                    else "; but %s" % aux_why.get(name, "") if aux_why.get(name) else ""))
        elif state is True and owner == "halo":
            # The commit the installed binary was built from: after a failed
            # build the clone already sits at the newer commit.
            rec = recorded.get(name)
            a_local = (rec.get("commit") if isinstance(rec, dict) else "") or head_sha(d)
            # The clone's own origin: what `halo update` would fetch from.
            url = clone_origin(d)
            if url:
                a_remote, aux_why[name] = remote_head(url)
            p = upstream.pin(h, name)
            # The pin covers the repository it names, not a fork set with HALO_*_REPO.
            if same_repo(p.get("repo") or "", url):
                a_pin = p.get("commit") or ""
        aux[name] = (a_local, a_remote, a_pin)
    hf_local = hf_venv_version(h) if hf_venv_python(h) else ""
    pin_hf = upstream.pin(h, "huggingface_hub").get("version") or ""
    hf_newer = version_newer(hf_local, pin_hf)
    hf_update = bool(hf_local and pin_hf) and not hf_newer and not version_same(hf_local, pin_hf)
    if h.json:
        def n(v: str):
            return v or None
        report = {
            "llama_cpp": {"local": n(local), "remote": n(remote), "update": bool(local and remote and local != remote),
                          "built": built,
                          "problem": n(llama_problem or (remote_why if local or built else "")),
                          "last_known_good": n(lkg), "can_rollback": bool(lkg and lkg != local), "tested": n(pin_cpp),
                          "tested_applies": pin_status["applies"]},
            "llama_swap": {"local": n(swap_local), "remote": n(swap_remote),
                           "update": bool(swap_local and swap_remote and swap_local != swap_remote),
                           "tested": n(pin_swap)}}
        for name, (a_local, a_remote, a_pin) in aux.items():
            report[name.replace(".", "_").replace("-", "_")] = {
                "local": n(a_local), "remote": n(a_remote), "update": bool(a_local and a_remote and a_local != a_remote),
                "tested": n(a_pin), "problem": n(refused.get(name) or aux_problem(name, a_local, a_remote))}
        report["huggingface_hub"] = {"local": n(hf_local),
                                     "update": hf_update,
                                     "tested": n(pin_hf)}
        src, changed = source_changes(h)
        report["halo"] = {"source": n(src), "changed": changed, "install": bool(changed)}
        o.line(jsonfmt.pretty(report))
        return
    o.say("llama.cpp")
    if not built:
        o.warn("not built yet: halo setup" + ("; first: %s" % llama_problem if llama_problem else ""))
    elif not local:
        o.warn("installed, but halo has no record of the commit it was built from"
               + ("; %s" % (llama_problem or remote_why) if llama_problem or remote_why else ""))
    elif llama_problem or not remote:
        o.warn(llama_problem or remote_why)
    elif local == remote:
        o.ok("up to date (%s)" % local[:12])
    else:
        o.ok("update available: %s -> %s" % (local[:12], remote[:12]))
    if lkg and lkg != local:
        o.note("rollback target: %s (halo update --rollback)" % lkg[:12])
    if pin_status["differs"]:
        o.note("tested pin: %s (upstream.lock.json)" % pin_cpp[:12])
    o.say("llama-swap")
    if not swap_local:
        o.warn("not installed: halo setup")
    elif not swap_remote:
        o.warn("could not reach its release feed (%s)" % h.var("HALO_LLAMA_SWAP_API", SWAP_API))
    elif swap_local == swap_remote:
        o.ok("up to date (%s)" % swap_local)
    else:
        o.ok("update available: %s -> %s" % (swap_local, swap_remote))
    if pin_swap and swap_local and pin_swap != swap_local:
        o.note("tested pin: %s (upstream.lock.json)" % pin_swap)
    for name, why in refused.items():
        o.say(name)
        o.warn(why)
    # Optional parts: shown only when installed, so a plain install reads as before.
    for name, (a_local, a_remote, a_pin) in aux.items():
        if not a_local or name in refused:
            continue
        o.say(name)
        if not a_remote:
            o.warn(aux_problem(name, a_local, a_remote))
        elif a_local == a_remote:
            o.ok("up to date (%s)" % a_local[:12])
        else:
            o.ok("update available: %s -> %s" % (a_local[:12], a_remote[:12]))
        if a_pin and a_pin != a_local:
            o.note("tested pin: %s (upstream.lock.json)" % a_pin[:12])
    if hf_local:
        o.say("huggingface_hub")
        if hf_newer:
            o.ok("%s, newer than the tested %s; update keeps it" % (hf_local, pin_hf))
        elif hf_update:
            o.ok("update available: %s -> %s (the tested version)" % (hf_local, pin_hf))
        else:
            o.ok("at the tested version (%s)" % hf_local)
    src, changed = source_changes(h)
    if src:
        o.say("halo")
        if changed:
            o.ok("not yet installed from %s: %s (bash %s)" % (src, ", ".join(changed), os.path.join(src, "install.sh")))
        else:
            o.ok("installed from %s, up to date" % src)


def update_rollback(h: Halo) -> None:
    from .modelcmds import confirm
    from .service import cmd_restart, is_active
    o = h.out
    lkg_file = os.path.join(h.data_dir, "last-known-good.sha")
    if not os.path.isfile(lkg_file):
        raise o.die("no previous build recorded; nothing to roll back to")
    state = is_clone(h.build_dir)
    if state is None:
        raise o.die("git cannot read %s: %s" % (h.build_dir, CLONE_ERRORS.get(h.build_dir, "unknown error")))
    need_clone = False
    if state is False:
        if not_a_clone(h.build_dir, state):
            raise o.die(foreign_message(h.build_dir, "run halo setup"))
        if os.path.lexists(h.build_dir) and not os.path.isdir(h.build_dir):
            raise o.die(not_a_folder_message(h.build_dir, "run halo setup"))
        need_clone = True                # the source was removed: fetch it again for the target
    with open(lkg_file) as fh:
        target = fh.readline().rstrip("\n")
    if not re.fullmatch(r"[0-9a-f]{7,40}", target):
        raise o.die("last-known-good.sha does not hold a commit")
    current = llama_installed_sha(h)
    built = os.access(os.path.join(h.bin_dir, "llama-server"), os.X_OK)
    if built and target == current:
        raise o.die("already at %s" % target[:12])
    question = ("Roll llama.cpp back from %s to %s and rebuild?" % (current[:12] or "the installed build", target[:12])
                if built else "llama-server is not installed. Build llama.cpp %s (the last-known-good commit)?"
                % target[:12])
    if not confirm(h, question):
        o.note("kept")
        return
    o.say(("Rolling llama.cpp back to %s" if built else "Building llama.cpp %s") % target[:12])
    if need_clone:
        repo = h.var("HALO_LLAMA_CPP_REPO", "https://github.com/ggml-org/llama.cpp")
        if git("clone", "--depth", "1", "--", repo, h.build_dir) != 0:
            raise o.die(clone_failure(repo, "llama.cpp"))
    if capture(["git", "-C", h.build_dir, "cat-file", "-e", target + "^{commit}"])[0] != 0:
        if git("-C", h.build_dir, "fetch", "--depth", "1", "origin", target) != 0:
            origin = clone_origin(h.build_dir)
            where = origin or "origin"
            if need_clone:
                # Not left behind: the next try clones again, from the setting.
                cloned_from = h.var("HALO_LLAMA_CPP_REPO", "https://github.com/ggml-org/llama.cpp")
                if os.path.islink(h.build_dir):
                    try:
                        entries = os.listdir(h.build_dir)
                    except OSError:
                        entries = []
                    for entry in entries:
                        p = os.path.join(h.build_dir, entry)
                        if os.path.isdir(p) and not os.path.islink(p):
                            shutil.rmtree(p, ignore_errors=True)
                        else:
                            try:
                                os.unlink(p)
                            except OSError:
                                pass
                else:
                    shutil.rmtree(h.build_dir, ignore_errors=True)
                left = _has_content(h.build_dir)
                fix = ("cloned from %s: check the network, or set HALO_LLAMA_CPP_REPO to the repository the commit "
                       "came from%s" % (safe_url(cloned_from), "; first remove %s, which halo could not" % h.build_dir
                                        if left else ""))
            else:
                fix = ("point the clone at the repository it came from: git -C %s remote %s origin <url>"
                       % (h.build_dir, "set-url" if origin else "add"))
            raise o.die("could not fetch %s from %s: the network is down, or the commit is not in that repository (%s)"
                        % (target, safe_url(where), fix))
    if git("-C", h.build_dir, "reset", "--hard", target) != 0:
        raise o.die("could not check out %s" % target)
    # With binaries to move on from, it records `current` as the target, so
    # rolling back again returns; without, there is nothing to return to.
    back = current if built and current and current != target else ""
    build_llama_cpp(h, back)
    write_swap_config(h)
    if back:
        o.ok("now at %s; 'halo update --rollback' again returns to %s" % (target[:12], back[:12]))
    else:
        o.ok("now at %s" % target[:12])
    if is_active(h):
        cmd_restart(h, [])


# -- doctor / tune ---------------------------------------------------------------------------

def jq_length(v) -> str:
    """jq's length: items, keys or characters; a number's absolute value; 0 for null."""
    if isinstance(v, (list, dict, str)):
        return str(len(v))
    if isinstance(v, bool):
        return "0"
    if isinstance(v, (int, float)):
        return jsonfmt.text(jsonfmt.num(abs(v)))
    return "0"


def pacman_has(h: Halo, pkg: str) -> bool:
    return capture(["pacman", "-Qq", pkg])[0] == 0


def cmd_doctor(h: Halo, args: list[str]) -> None:
    o = h.out
    o.say("halo")
    o.ok("version %s  (%s)" % (h.version, h.self_path))
    o.say("System")
    g = h.gtt_gib
    o.ok("GTT available to the GPU: %s GiB" % g)
    if g < 16:
        o.warn("That is very low for local inference. Is this a Strix Halo machine?")
    elif g < 100:
        o.note("Untuned. Fine for models under %d GiB." % (g * 60 // 100))
        o.note("To raise it, see: halo tune")
    try:
        with open("/proc/cmdline") as fh:
            iommu_off = "amd_iommu=off" in fh.read()
    except OSError:
        iommu_off = False
    if iommu_off:
        o.ok("IOMMU disabled (reported ~6-7% on prompt processing)")
    else:
        o.note("IOMMU active. Optional tuning; see: halo tune")
    if which(h, "vulkaninfo"):
        _rc, out = capture(["vulkaninfo", "--summary"])
        if "radv" in out.lower():
            o.ok("Vulkan driver: RADV")
        else:
            o.warn("RADV is not the default driver")
            o.note("halo forces AMD_VULKAN_ICD=RADV for its own service regardless.")
    else:
        o.warn("vulkaninfo not installed; cannot check the Vulkan driver")
    if pacman_has(h, "amdvlk"):
        o.note("amdvlk installed; harmless here since the service pins RADV")
    # $(tuned-adm active | sed 's/.*: //' || echo "not managed by tuned"), with pipefail
    rc, out = capture(["tuned-adm", "active"])
    text = "".join(re.sub(r".*: ", "", line, count=1) for line in out.splitlines(keepends=True))
    if rc != 0:
        text += "not managed by tuned\n"
    o.note("Power profile: %s" % text.rstrip("\n"))
    o.say("Stack")
    for b in ("llama-server", "llama-bench", "llama-swap"):
        if os.access(os.path.join(h.bin_dir, b), os.X_OK):
            o.ok(b)
        else:
            o.bad("%s missing - run: halo setup" % b)
    upstream.compatibility_report(h)
    o.say("Catalog")
    cat_doc = None
    if os.path.isfile(h.catalog_file):
        try:
            with open(h.catalog_file) as fh:
                cat_doc = jsonfmt.load(fh)
            ok_json = cat_doc is not None and cat_doc is not False
        except ValueError:
            ok_json = False
        if ok_json and not isinstance(cat_doc, dict):
            o.bad("catalog at %s is JSON but not an object" % h.catalog_file)
        elif ok_json:
            cat = h.catalog if isinstance(h.catalog, dict) else {}
            models = cat.get("models")
            o.ok("catalog valid (%s models, updated %s)" % (jq_length(models),
                                                            jsonfmt.text(cat.get("updated"))))
        else:
            o.bad("catalog at %s is not valid JSON" % h.catalog_file)
    else:
        o.bad("no catalog - run: halo setup")
    if os.access(h.resolver, os.X_OK):
        o.ok("halo-resolve present")
    else:
        o.bad("halo-resolve missing beside halo")
    if os.path.isfile(h.resolved_file):
        r = h.resolved
        if r is not None and r is not False:
            o.ok("quants resolved for %d model(s)" % (len(r) if isinstance(r, (dict, list)) else 0))
        else:
            o.bad("resolved.json is corrupt - run: halo models refresh")
    else:
        o.warn("quants not resolved - run: halo models refresh")
    from .views import catalog_ok
    if not catalog_ok(h):
        o.note("Skipping model checks until the catalog is readable.")
        return
    o.say("Models")
    total = 0
    counted: set[str] = set()
    for slot in h.slots:
        sel = S.selected_for_slot(h, slot)
        if S.is_none(sel):
            o.note("%s: no model selected" % slot)
            continue
        if S.slot_model_path(h, slot) is not None:
            o.ok("%s: %s" % (slot, sel))
        else:
            o.warn("%s: %s not downloaded" % (slot, sel))
        if sel in counted:
            continue
        counted.add(sel)
        try:
            total += int(S.resolved_get(h, sel, "bytes") or 0)
        except ValueError:
            pass
    for s in h.slots:
        if S.is_none(S.selected_for_slot(h, s)):
            continue
        miss = S.slot_server_missing(h, s)
        if miss:
            o.bad("%s: %s is not built; requests to '%s' fail until you run: %s" % (s, miss, s, S.server_build_hint(miss)))
    warned: set[tuple[str, str]] = set()
    for s in S.active_slots(h):
        d = S.slot_draft(h, s)
        if not d or S.slot_model_path(h, s) is None or (S.draft_dir(h, s), d) in warned:
            continue
        warned.add((S.draft_dir(h, s), d))
        if S.draft_path(h, s, d) is None:
            others = sorted(f for f in os.listdir(S.draft_dir(h, s)) if f.endswith(".gguf")) \
                if os.path.isdir(S.draft_dir(h, s)) else []
            extra = " (draft/ holds %s, which is not its file)" % ", ".join(others) if others else ""
            o.warn("%s: draft model %s is not on disk%s; served without drafting until: halo models pull %s"
                   % (s, d, extra, s))
    o.note("Selected models total %s of weights." % S.human_gib(total))
    if total > g * 1073741824:
        o.note("That exceeds GTT, which is fine: llama-swap loads them on demand.")


def cmd_tune(h: Halo, args: list[str]) -> None:
    o = h.out
    pages = 112 * 1024 * 1024 // 4
    amdvlk = pacman_has(h, "amdvlk")
    if h.json:
        o.line(jsonfmt.pretty(tune_json(h.gtt_gib, pages, amdvlk)))
        return
    B, R, D = o.BOLD, o.RESET, o.DIM
    o.write(f"""{B}Optional system tuning{R}

halo does not apply any of this. Detected GTT right now: {h.gtt_gib} GiB.
The stack works fine untuned; these changes raise the ceiling on model size.
Read each one before running it, and understand the rollback.

{B}1. Raise GPU-addressable memory (biggest effect){R}

TTM defaults to roughly half of RAM. On 128 GiB that is ~64 GiB, which fits a
45 GiB coder model but not a 63 GiB one alongside anything else.

  {D}# The bootloader route: no initramfs rebuild needed, since the kernel
  # parses its own command line before any module loads. Add to your kernel
  # cmdline (limine.conf, /etc/kernel/cmdline, or GRUB_CMDLINE_LINUX_DEFAULT):
  ttm.pages_limit={pages} amdgpu.gttsize=114688 amd_iommu=off{R}

  {D}# The modprobe route: needs an initramfs rebuild, because amdgpu loads
  # from the initramfs, which carries its own frozen copy of /etc/modprobe.d.
  echo "options ttm pages_limit={pages}" | sudo tee /etc/modprobe.d/halo-amdgpu.conf
  sudo mkinitcpio -P    # or limine-mkinitcpio, or dracut-rebuild{R}

  Rollback: remove the cmdline entry or delete the file, then rebuild.
  Verify:   cat /sys/module/ttm/parameters/pages_limit

{B}2. BIOS{R}

  UMA frame buffer -> 512 MB. On Linux the iGPU is fed through GTT, so a large
  frame buffer only removes memory from the pool you actually use.

{B}3. Reduce ZRAM competition{R}

  CachyOS's ZRAM default competes with large model loads.

  {D}sudo mkdir -p /etc/systemd/zram-generator.conf.d
  printf '[zram0]\\nzram-size = ram / 8\\n' | \\
    sudo tee /etc/systemd/zram-generator.conf.d/10-halo.conf{R}

  Rollback: delete that file. The packaged default returns on reboot.

{B}4. Performance profile while docked{R}

  {D}sudo tuned-adm profile accelerator-performance{R}

  Rollback: sudo tuned-adm profile balanced

{B}5. Vulkan driver{R}

""")
    if amdvlk:
        o.write("  amdvlk is installed and can take priority over RADV, which is\n")
        o.write("  faster for inference here. halo already forces AMD_VULKAN_ICD=RADV\n")
        o.write("  for its own service, so removing it is optional.\n\n")
        o.write("  %sIf you want it gone:  sudo pacman -Rns amdvlk%s\n" % (D, R))
    else:
        o.write("  amdvlk is not installed. RADV will be used. Nothing to do.\n")
    o.blank()


def tune_json(gtt: int, pages: int, amdvlk: bool) -> dict:
    return {
        "gtt_gib": gtt,
        "note": "halo applies none of this. Read each item and its rollback before running anything.",
        "items": [
            {"id": "gtt", "title": "Raise GPU-addressable memory (biggest effect)",
             "why": "TTM defaults to roughly half of RAM. On 128 GiB that is ~64 GiB, which fits a 45 GiB coder model "
                    "but not a 63 GiB one alongside anything else.",
             "options": [
                 {"label": "Kernel command line (no initramfs rebuild)",
                  "commands": ["ttm.pages_limit=%d amdgpu.gttsize=114688 amd_iommu=off" % pages],
                  "detail": "Add to limine.conf, /etc/kernel/cmdline, or GRUB_CMDLINE_LINUX_DEFAULT."},
                 {"label": "modprobe option (needs an initramfs rebuild)",
                  "commands": ['echo "options ttm pages_limit=%d" | sudo tee /etc/modprobe.d/halo-amdgpu.conf' % pages,
                               "sudo mkinitcpio -P"],
                  "detail": "Or limine-mkinitcpio, or dracut-rebuild."}],
             "rollback": "Remove the cmdline entry or delete the file, then rebuild.",
             "verify": "cat /sys/module/ttm/parameters/pages_limit",
             "applied": gtt >= 100},
            {"id": "bios", "title": "BIOS: UMA frame buffer 512 MB",
             "why": "On Linux the iGPU is fed through GTT, so a large frame buffer only removes memory from the pool you "
                    "actually use.",
             "options": [], "rollback": "Set it back in the BIOS.", "verify": None, "applied": None},
            {"id": "zram", "title": "Reduce ZRAM competition",
             "why": "CachyOS's ZRAM default competes with large model loads.",
             "options": [{"label": "Smaller ZRAM", "detail": None, "commands": [
                 "sudo mkdir -p /etc/systemd/zram-generator.conf.d",
                 "printf '[zram0]\\nzram-size = ram / 8\\n' | sudo tee /etc/systemd/zram-generator.conf.d/10-halo.conf"]}],
             "rollback": "Delete that file. The packaged default returns on reboot.", "verify": "zramctl", "applied": None},
            {"id": "tuned", "title": "Performance profile while docked",
             "why": "Higher sustained clocks while on AC.",
             "options": [{"label": "tuned", "detail": None, "commands": ["sudo tuned-adm profile accelerator-performance"]}],
             "rollback": "sudo tuned-adm profile balanced", "verify": "tuned-adm active", "applied": None},
            {"id": "vulkan", "title": "Vulkan driver",
             "why": ("amdvlk is installed and can take priority over RADV, which is faster for inference here. halo "
                     "already forces AMD_VULKAN_ICD=RADV for its own service, so removing it is optional.")
             if amdvlk else "amdvlk is not installed. RADV will be used. Nothing to do.",
             "options": [{"label": "Remove amdvlk", "detail": None, "commands": ["sudo pacman -Rns amdvlk"]}] if amdvlk else [],
             "rollback": "sudo pacman -S amdvlk" if amdvlk else None, "verify": "vulkaninfo --summary",
             "applied": not amdvlk},
        ],
    }
