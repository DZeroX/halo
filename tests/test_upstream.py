#!/usr/bin/env python3
"""How halo judges its llama.cpp clone and pin: doctor's pin note, setup and
update --check, rollback records, clone detection (worktrees, bare and
nested repositories, GIT_DIR, unreadable folders) and the git errors halo
quotes. Moved out of test_access.sh, where it ran as one check; each
assertion now reports on its own and the run goes on after a failure.

  python3 tests/test_upstream.py
"""
import os
import sys
import tempfile
import traceback

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
passed = failed = 0


def check(ok, detail=None, line=0):
    """One assertion: counted, and on failure printed with its line here."""
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
        print("  FAIL  line %d: %s" % (line, detail if detail is not None else "assertion failed"))


def isolate_systemd(sb):
    """A systemctl that answers "inactive" and does nothing, first on PATH, and
    no route to the user bus: halo calls here restart the service when it is
    active, and must never reach the real one."""
    stub = os.path.join(sb, "stub-systemctl")
    os.makedirs(stub, exist_ok=True)
    with open(os.path.join(stub, "systemctl"), "w") as fh:
        fh.write('#!/bin/sh\ncase " $* " in *" is-active "*|*" is-enabled "*|*" show "*) exit 3 ;; esac\nexit 0\n')
    os.chmod(os.path.join(stub, "systemctl"), 0o755)
    os.environ["PATH"] = stub + os.pathsep + os.environ.get("PATH", "")
    for var in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        os.environ.pop(var, None)


sys.argv[1:] = [REPO, tempfile.mkdtemp(prefix="halo-upstream.")]
isolate_systemd(sys.argv[2])
try:
    import contextlib
    import io
    import json
    import os
    import subprocess
    import sys
    sys.path.insert(0, sys.argv[1] + "/src")
    sb = sys.argv[2]
    for var in ("HALO_QUIET", "HALO_JSON", "HALO_LLAMA_CPP_REPO"):
        os.environ.pop(var, None)
    os.environ.update({"HOME": sb + "/home", "XDG_CONFIG_HOME": sb + "/pincheck/cfg", "XDG_DATA_HOME": sb + "/pincheck/data"})
    from halo import context, upstream
    h = context.Halo({})
    lock = upstream.pin(h, "llama.cpp")
    os.makedirs(h.bin_dir, exist_ok=True)
    os.makedirs(h.build_dir, exist_ok=True)
    subprocess.run(["git", "-C", h.build_dir, "init", "-q"], check=True)
    def origin(url):
        subprocess.run(["git", "-C", h.build_dir, "remote", "remove", "origin"], stderr=subprocess.DEVNULL)
        subprocess.run(["git", "-C", h.build_dir, "remote", "add", "origin", url], check=True)
    def installed(sha=None, record=None):
        for f in ("llama.cpp.installed", "upstream.installed.json"):
            try:
                os.unlink(os.path.join(h.data_dir, f))
            except OSError:
                pass
        if sha:
            open(os.path.join(h.data_dir, "llama.cpp.installed"), "w").write(sha + "\n")
        if record:
            json.dump({"llama.cpp": {"commit": record}}, open(os.path.join(h.data_dir, "upstream.installed.json"), "w"))
    def note():
        hh = context.Halo({})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            upstream.pin_note(hh, hh.out, os.path.join(h.bin_dir, "llama-server"))
        return buf.getvalue()
    other = "0123456789abcdef0123456789abcdef01234567"
    try:
        origin(lock["repo"] + ".git")         # the pinned repository, spelt with .git
        installed(sha=other)
        check(note() == "", "no llama-server: no note", line=36)
        srv = os.path.join(h.bin_dir, "llama-server")
        open(srv, "w").write("#!/bin/sh\n")
        os.chmod(srv, 0o755)
        check("not the commit upstream.lock.json was tested with" in note(), note(), line=40)
        installed(sha=lock["commit"][:12])
        check(note() == "", "a short form of the pin is the pin", line=42)
        installed(record=other)
        check("tested with" in note(), "halo's record when llama.cpp.installed is missing", line=44)
        origin("https://example.org/fork/llama.cpp")
        installed(sha=other)
        check(note() == "", "a clone of a fork is not pinned", line=47)
        # Other spellings of the pinned repository count as it.
        from halo import setup
        for spelling in ("git@github.com:ggml-org/llama.cpp.git", "ssh://git@github.com/ggml-org/llama.cpp",
                         "http://www.GitHub.com/ggml-org/llama.cpp/", "https://github.com/ggerganov/llama.cpp"):
            check(setup.same_repo(lock["repo"], spelling), spelling, line=52)
        origin("git@github.com:ggml-org/llama.cpp.git")
        check("tested with" in note(), "an SSH clone of the pinned repository", line=54)
        # A malformed record, with a pinned clone present: no crash, and no note
        # (there is no valid installed commit to judge).
        origin(lock["repo"])
        installed(sha=None)
        for rec in ('{"llama.cpp": "abc"}', '{"llama.cpp": {"commit": 123}}', '{"llama.cpp": {"commit": "8"}}'):
            open(os.path.join(h.data_dir, "upstream.installed.json"), "w").write(rec)
            check(note() == "", rec, line=61)
        installed(sha=other)
        # No origin, or no clone: no note.
        subprocess.run(["git", "-C", h.build_dir, "remote", "remove", "origin"], check=True)
        check(note() == "", "no origin", line=65)
        import shutil as _sh
        _sh.rmtree(h.build_dir)
        check(note() == "", "no clone", line=68)
        # An empty .git inside a parent repository whose origin is the pinned
        # one: not a clone, never the parent's origin, never fetched or reset.
        from halo import setup as _setup
        parent = os.path.dirname(h.build_dir)
        subprocess.run(["git", "-C", parent, "init", "-q"], check=True)
        subprocess.run(["git", "-C", parent, "remote", "add", "origin", lock["repo"]], check=True)
        os.makedirs(os.path.join(h.build_dir, ".git"))
        check(not _setup.is_clone(h.build_dir) and _setup.clone_origin(h.build_dir) == "", "an empty .git", line=76)
        check(_setup.not_a_clone(h.build_dir), "setup refuses to fetch, reset or clone there", line=77)
        check(note() == "", "a parent repository's origin is never the clone's", line=78)
        # GIT_DIR pointing at another repository changes nothing.
        _sh.rmtree(h.build_dir)
        os.makedirs(h.build_dir)
        subprocess.run(["git", "-C", h.build_dir, "init", "-q"], check=True)
        subprocess.run(["git", "-C", h.build_dir, "remote", "add", "origin", "https://example.org/fork/llama.cpp"], check=True)
        os.environ["GIT_DIR"] = os.path.join(parent, ".git")
        try:
            check(_setup.is_clone(h.build_dir) and "fork" in _setup.clone_origin(h.build_dir), "GIT_DIR ignored", line=86)
            check(note() == "", "the clone's own (fork) origin, not GIT_DIR's", line=87)
        finally:
            os.environ.pop("GIT_DIR")
        _sh.rmtree(os.path.join(parent, ".git"))
        # core.bare=true in a clone's own config does not change the answer
        # (the work tree is pinned, as git() pins it for fetch and reset).
        cb = os.path.join(sb, "pincheck", "corebare")
        subprocess.run(["git", "init", "-q", cb], check=True)
        subprocess.run(["git", "-C", cb, "config", "core.bare", "true"], check=True)
        check(_setup.is_clone(cb) is True, "a clone with core.bare=true", line=96)
        # A bare repository as the folder itself is not a clone of its own.
        bare = os.path.join(sb, "pincheck", "bare")
        subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
        check(_setup.is_clone(bare) is False, "a bare repository", line=100)
        # A ':' in the parent path defeats GIT_CEILING_DIRECTORIES: an empty .git
        # inside a repository must still not count as a clone.
        colon = os.path.join(sb, "pincheck", "a:b", "llama.cpp")
        os.makedirs(os.path.join(colon, ".git"))
        subprocess.run(["git", "-C", os.path.join(sb, "pincheck"), "init", "-q"], check=True)
        try:
            check(_setup.is_clone(colon) is False and _setup.not_a_clone(colon), "the repository git opens must be its own", line=107)
        finally:
            _sh.rmtree(os.path.join(sb, "pincheck", ".git"))
        # .git leading elsewhere is never the folder's own: a symlink, or a
        # gitfile into another repository.
        other_repo = os.path.join(sb, "pincheck", "otherrepo")
        subprocess.run(["git", "init", "-q", other_repo], check=True)
        for name, make in (("symlinked", lambda p: os.symlink(os.path.join(other_repo, ".git"), os.path.join(p, ".git"))),
                           ("gitfile", lambda p: open(os.path.join(p, ".git"), "w").write(
                               "gitdir: %s\n" % os.path.join(other_repo, ".git")))):
            p = os.path.join(sb, "pincheck", name)
            os.makedirs(p)
            make(p)
            check(_setup.is_clone(p) is False, name, line=120)
        # A linked worktree shares its main repository's objects and shallow
        # file: not a plain clone of its own either (with the user's global git
        # config kept out of these calls).
        genv = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "-C", other_repo, "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=genv)
        wt = os.path.join(sb, "pincheck", "worktree")
        subprocess.run(["git", "-C", other_repo, "worktree", "add", "-q", wt], check=True, env=genv)
        check(_setup.is_clone(wt) is False, "a linked worktree", line=129)
        try:
            _setup.clone_check(wt, _setup.BuildFailed)
            raise SystemExit("clone_check accepted a worktree")
        except _setup.BuildFailed as e:
            check("worktree, submodule" in str(e), e, line=134)
        # A .git file that links nowhere: the plain message, and no git call needed.
        junk = os.path.join(sb, "pincheck", "junkgit")
        os.makedirs(junk)
        open(os.path.join(junk, ".git"), "w").write("garbage\n")
        check(_setup.is_clone(junk) is False, None, line=139)
        try:
            _setup.clone_check(junk, _setup.BuildFailed)
            raise SystemExit("clone_check accepted a junk .git")
        except _setup.BuildFailed as e:
            check("not a git clone of its own" in str(e) and "worktree" not in str(e), e, line=144)
        # setup with llama-server gone starts over (tested pin, no rollback
        # target, stale records removed); update keeps its rollback target.
        calls = {}
        saved = (_setup.git, _setup.checkout_pin, _setup.build_llama_cpp)
        _setup.git = lambda *a: 0
        _setup.checkout_pin = lambda *a: calls.setdefault("pin", True)
        _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
        clone = context.Halo({}).build_dir
        _sh.rmtree(clone, ignore_errors=True)
        subprocess.run(["git", "init", "-q", clone], check=True)
        for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", other)):
            open(os.path.join(h.data_dir, f), "w").write(v + "\n")
        srv = os.path.join(h.bin_dir, "llama-server")
        os.unlink(srv)                       # llama-server gone
        try:
            _setup.setup_llama_cpp(context.Halo({}))
            check(calls.get("pin") and calls["previous"] == "", calls, line=161)
            check(not os.path.exists(os.path.join(h.data_dir, "last-known-good.sha")), "no rollback target after the build", line=162)
            # A fresh build that fails: both records stay as they were (rollback).
            for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", other)):
                open(os.path.join(h.data_dir, f), "w").write(v + "\n")
            def failing(hh, previous):
                raise _setup.BuildFailed("cmake failed")
            _setup.build_llama_cpp = failing
            try:
                _setup.setup_llama_cpp(context.Halo({}))
            except _setup.BuildFailed:
                pass
            check(os.path.exists(os.path.join(h.data_dir, "last-known-good.sha")), "rollback still possible", line=173)
            check(_setup.llama_installed_sha(context.Halo({})) == other, "rollback still sees the old install", line=174)
            check(_setup.installed_report_sha(context.Halo({})) == "", "nothing reported installed without llama-server", line=175)
            _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
            # llama-server installed, clone deleted: update moves on from the
            # installed commit and keeps the rollback target.
            open(srv, "w").write("#!/bin/sh\n")
            os.chmod(srv, 0o755)
            for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", "2222222")):
                open(os.path.join(h.data_dir, f), "w").write(v + "\n")
            _sh.rmtree(context.Halo({}).build_dir)
            calls.clear()
            _setup.setup_llama_cpp(context.Halo({}), update=True)
            check(calls["previous"] == other and not calls.get("pin"), "update re-clones at the newest, not the pin", line=186)
            check(open(os.path.join(h.data_dir, "last-known-good.sha")).read() == "2222222\n", "target kept", line=187)
            os.unlink(srv)
            subprocess.run(["git", "init", "-q", context.Halo({}).build_dir], check=True)   # the clone back for what follows
            # Rollback with llama-server gone: builds the target, records no
            # return target, and fetches the source again when it was removed.
            gitcalls = []
            _setup.git = lambda *a: gitcalls.append(a) or 0
            real_capture = _setup.capture
            _setup.capture = lambda argv: ((0, "") if argv[:2] == ["git", "-C"] and "cat-file" in argv
                                           else real_capture(argv))
            built = {}
            _setup.build_llama_cpp = lambda hh, previous: built.__setitem__("previous", previous)
            real_swap = _setup.write_swap_config
            _setup.write_swap_config = lambda hh: None
            for f, v in (("llama.cpp.installed", other), ("last-known-good.sha", "3333333")):
                open(os.path.join(h.data_dir, f), "w").write(v + "\n")
            _sh.rmtree(context.Halo({}).build_dir)
            try:
                _setup.update_rollback(context.Halo({"yes": True}))
            finally:
                _setup.write_swap_config = real_swap
                _setup.capture = real_capture
                _setup.git = lambda *a: 0
                _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
            check(any(c[:1] == ("clone",) for c in gitcalls), "the removed source is fetched again", line=211)
            check(built.get("previous") == "", "no return target without binaries", line=212)
            _setup.build_llama_cpp = lambda hh, previous: calls.__setitem__("previous", previous)
            _setup.git = lambda *a: 0
            subprocess.run(["git", "init", "-q", context.Halo({}).build_dir], check=True)
            # A broken symlink where the folder belongs is called that.
            dangling = os.path.join(sb, "pincheck", "dangling")
            os.symlink(os.path.join(sb, "pincheck", "nowhere"), dangling)
            check("a broken symlink" in _setup.not_a_folder_message(dangling), None, line=219)
            # update --check names a stray file where an aux source belongs.
            wbin = os.path.join(h.bin_dir, "whisper-server")
            open(wbin, "w").write("#!/bin/sh\n")
            os.chmod(wbin, 0o755)
            wdir = os.path.join(h.data_dir, "whisper.cpp")
            _sh.rmtree(wdir, ignore_errors=True)
            open(wdir, "w").write("x")
            from halo import upstream as _up
            _up.record(context.Halo({}), "whisper.cpp", {"commit": "4444444"})       # halo built it
            check(_setup.aux_installed(context.Halo({}), "whisper.cpp", "whisper-server"), "a stray file is reported, not skipped", line=229)
            saved_api = os.environ.get("HALO_LLAMA_SWAP_API")
            os.environ["HALO_LLAMA_SWAP_API"] = "file://" + os.path.join(sb, "pincheck", "none")   # no network
            hq = context.Halo({"json": True})
            buf = io.StringIO()
            real_cap = _setup.capture
            _setup.capture = lambda argv: (1, "")     # no network in the check
            real_ls = _setup.ls_remote_head
            _setup.ls_remote_head = lambda url: (128, "", "fatal: offline")
            try:
                with contextlib.redirect_stdout(buf):
                    _setup.update_check(hq)
            finally:
                _setup.capture = real_cap
                _setup.ls_remote_head = real_ls
                if saved_api is None:
                    os.environ.pop("HALO_LLAMA_SWAP_API", None)
                else:
                    os.environ["HALO_LLAMA_SWAP_API"] = saved_api
            rep = json.loads(buf.getvalue())
            check("is a file, not a folder" in (rep["whisper_cpp"]["problem"] or ""), rep["whisper_cpp"], line=249)
            os.unlink(wdir)
            # Its source removed: update --check says update clones it again, with
            # the recorded commit as local and no made-up one.
            os.environ["HALO_LLAMA_SWAP_API"] = "file://" + os.path.join(sb, "pincheck", "none")
            buf = io.StringIO()
            _setup.capture = lambda argv: (1, "")
            _setup.ls_remote_head = lambda url: (0, "5555555555\tHEAD\n", "")
            try:
                with contextlib.redirect_stdout(buf):
                    _setup.update_check(context.Halo({"json": True}))
            finally:
                _setup.capture = real_cap
                _setup.ls_remote_head = real_ls
                if saved_api is None:
                    os.environ.pop("HALO_LLAMA_SWAP_API", None)
                else:
                    os.environ["HALO_LLAMA_SWAP_API"] = saved_api
            wj = json.loads(buf.getvalue())["whisper_cpp"]
            check(wj["local"] == "4444444" and "clones it again" in (wj["problem"] or ""), wj, line=268)
            # An existing aux clone without its binary takes the tested pin; with
            # the binary it stays at the newest.
            subprocess.run(["git", "init", "-q", wdir], check=True)
            pins = []
            class _Stop(Exception):
                pass
            def pin_and_stop(*a):
                pins.append(a[1])
                raise _Stop()
            saved_aux = (_setup.git, _setup.checkout_pin)
            _setup.git = lambda *a: 0
            _setup.checkout_pin = pin_and_stop
            real_run = _setup.run
            _setup.run = lambda argv, **kw: (_ for _ in ()).throw(_Stop())    # stop before cmake
            try:
                for with_bin, want in ((True, []), (False, ["whisper.cpp"])):
                    pins.clear()
                    if not with_bin:
                        os.unlink(wbin)
                    try:
                        _setup.build_aux(context.Halo({}), "whisper.cpp", "HALO_WHISPER_REPO", "https://example.org/w",
                                         "whisper-server", [], False)
                    except _Stop:
                        pass
                    check(pins == want, (with_bin, pins), line=293)
            finally:
                _setup.git, _setup.checkout_pin = saved_aux
                _setup.run = real_run
            _sh.rmtree(wdir)
            # A binary halo did not build (no source, no record) is left alone;
            # one halo built (its record) has a removed source cloned again, at
            # the newest commit, not the pin.
            open(wbin, "w").write("#!/bin/sh\n")
            os.chmod(wbin, 0o755)
            _up.record(context.Halo({}), "whisper.cpp", {"commit": ""})
            os.makedirs(wdir)                                  # an empty folder is no sign of halo either
            check(not _setup.aux_installed(context.Halo({}), "whisper.cpp", "whisper-server"), "not halo's", line=305)
            check(_setup.aux_unowned(context.Halo({}), "whisper.cpp", "whisper-server"), None, line=306)
            msg = _setup.aux_unowned_message(context.Halo({}), "whisper.cpp", "whisper-server", False)
            check("halo setup --whisper-only" in msg, msg, line=308)
            open(os.path.join(wdir, "mine"), "w").write("x")       # a foreign folder: move it away first
            msg = _setup.aux_unowned_message(context.Halo({}), "whisper.cpp", "whisper-server", False)
            check("move it away" in msg and "--whisper-only" in msg, msg, line=311)
            os.unlink(os.path.join(wdir, "mine"))
            os.rmdir(wdir)
            # A folder git cannot read, with no record: left alone, not rebuilt.
            real_is_clone = _setup.is_clone
            _setup.is_clone = lambda d: None
            try:
                check(_setup.aux_ownership(context.Halo({}), "whisper.cpp", "whisper-server")[0] == "unknown", None, line=318)
            finally:
                _setup.is_clone = real_is_clone
            # The newest commit is the remote's HEAD exactly, never another ref
            # that ends in /HEAD, and never master in its place.
            real_cap2 = _setup.ls_remote_head
            _setup.ls_remote_head = lambda url: (0, "7777777\trefs/remotes/origin/HEAD\n6666666\tHEAD\n", "")
            try:
                check(_setup.remote_newest("file:///x") == "6666666", None, line=326)
                _setup.ls_remote_head = lambda url: (0, "7777777\trefs/remotes/origin/HEAD\n", "")
                check(_setup.remote_newest("file:///x") == "", None, line=328)
                check("names no default branch" in _setup.remote_head("file:///x")[1], None, line=329)
                # Unreachable: git's own reason, with any token left out of the URL.
                # (git is not asked: its answer is stubbed, offline.)
                sec = "https://bob:SECRET@example.invalid/r.git"
                _setup.ls_remote_head = lambda url: (128, "", "fatal: unable to access '%s/': Could not resolve host\n"
                                                     "fatal: Could not read from remote repository.\n" % url)
                sha, why = _setup.remote_head(sec)
                check(sha == "" and "SECRET" not in why and "could not be resolved" in why, why, line=336)
                check(_setup.safe_url(sec) == "https://***@example.invalid/r.git", None, line=337)
                check(_setup.safe_url("ssh://git@github.com/o/r.git") == "ssh://git@github.com/o/r.git", "a login stays", line=338)
                check(_setup.safe_url("git@github.com:o/r.git") == "git@github.com:o/r.git", None, line=339)
                check(_setup.safe_url("https://h/r.git?access_token=XYZ") == "https://h/r.git?***", None, line=340)
                check(_setup.safe_url("bob:TOK@host:o/r.git") == "***@host:o/r.git", None, line=341)
                check(_setup.safe_url("https://ghp_TOKEN@github.com/o/r") == "https://***@github.com/o/r", "token as user", line=342)
                check("pa/ss" not in _setup.safe_url("https://bob:pa/ss@host/r.git"), _setup.safe_url("https://bob:pa/ss@host/r.git"), line=343)
                for u, want in (("https://bob:pa?ss@host/r.git", "https://***"),
                                ("ssh://git@h:2222/o/r.git", "ssh://git@h:2222/o/r.git"),
                                ("https://bob:2024/pw@host/r.git", "https://***"),
                                ("https://bob:/pw@host/r", "https://***"),
                                ("https://ab/cd@host/r", "https://***"),
                                ("https://bob:p@ss/w@host/r", "https://***"),
                                ("https://bob:secr?et/x@host/r", "https://***"),
                                ("https://bob:pa#ss/w@host/r", "https://***"),
                                ("https://github.com/o/r@v1/x", "https://***"),
                                ("https://host/r.git#tok", "https://host/r.git#***"),
                                ("ssh://git@h:2222/o/r@x.git", "ssh://***"),
                                ("https://bob:it's@host/r", "https://***@host/r"),
                                ("https://bob:pa ss@host/r", "https://***"),
                                ("https://github.com/o/r", "https://github.com/o/r"),
                                ("/srv/a@h:b", "/srv/a@h:b"),
                                ("bob:pa/ss@host:o/r.git", "***@host:o/r.git"),
                                ("git@h:o/r@x.git", "***")):
                    check(_setup.safe_url(u) == want, (u, _setup.safe_url(u), want), line=361)
                # git's own text, with the user part already dropped by git, still loses the query.
                check("XYZ" not in _setup.redact("fatal: unable to access 'https://h/r.git?access_token=XYZ/': x"), None, line=363)
                # ssh's reason wins over a warning and git's generic trailer.
                _setup.ls_remote_head = lambda url: (128, "", "Warning: Permanently added 'h' (ED25519)\n"
                                                     "git@h: Permission denied (publickey).\n"
                                                     "fatal: Could not read from remote repository.\n\n"
                                                     "Please make sure you have the correct access rights\n"
                                                     "and the repository exists.\n")
                why = _setup.remote_head("git@h:o/r.git")[1]
                check("Permission denied" in why, why, line=371)
                _setup.ls_remote_head = lambda url: (128, "", "bob:TOK@host: Permission denied (publickey).\n")
                why = _setup.remote_head("bob:TOK@host:o/r.git")[1]
                check("TOK" not in why and "refused the key" in why, why, line=374)   # the server offers publickey only
                _setup.ls_remote_head = lambda url: (128, "", "u:tokx@h: Permission denied (publickey).\n")
                why = _setup.remote_head("ssh://u:tokx@h/r")[1]
                check("tokx" not in why, why, line=377)
                _setup.ls_remote_head = lambda url: (128, "", "u:tokx@h: Permission denied (publickey).\n")
                why = _setup.remote_head("ssh://u%3Atokx@h/r")[1]
                check("tokx" not in why, why, line=380)
                _setup.ls_remote_head = lambda url: (128, "", "Please login as the user tokx.\nssh: Could not resolve hostname h\n")
                why = _setup.remote_head("ssh://ssh:tokx@h/r")[1]
                check("tokx" not in why and "could not be resolved" in why, why, line=383)
                _setup.ls_remote_head = lambda url: (128, "", "fatal: '//u:tokx@h/x' does not appear to be a git repository\n")
                why = _setup.remote_head("my_scheme://u:tokx@h/x")[1]
                check("tokx" not in why, why, line=386)
                for u, want in ((" https://u:tok@h/x", " https://***@h/x"),
                                ("https://git@a/x,https://u:tok@b/y", "https://***"),
                                ("u:tok@host:a://b", "***@host:a://b"),
                                ("git@h:o/r,https://u:tok@b/y", "***"),
                                ("bob@h:o/r,https://u:tok@b/y", "***"),
                                ("https://git@h/x tok@other", "https://***"),
                                ("ssh://git@h/@scope/r", "ssh://***")):
                    got = _setup.safe_url(u)
                    check(got == want and "tok" not in got, (u, got, want), line=395)
                check("tok" not in _setup.safe_url("my_scheme://u:tok@h/x"), None, line=396)
                check("abc" not in _setup.safe_url("https://h?access_token=abc@def"), None, line=397)
                # A URL holding a login: the kind of failure, none of git's text.
                for u, err in (("ssh://tokq@h/o/r@x.git", "tokq@h: Permission denied (publickey).\n"),
                               ("ssh://bob:pa/ssq@h/r", "ssh: Could not resolve hostname bob:pa: Name or service not known\n"),
                               ("ssh://ab@h/r", "ab@h: Permission denied (publickey).\n")):
                    _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                    why = _setup.remote_head(u)[1]
                    check("tokq" not in why and "pa/ss" not in why and "bob:pa" not in why and "ab@" not in why, why, line=404)
                for u, err, want in (("ssh://bob@sslgit.example/r", "kex: Connection reset by peer\n", "not shown"),
                                     ("ssh://bob@h/r", "sh: 1: myssh: not found\n", "not shown"),
                                     ("ssh://bob:pw9@h/r", "bob@h: Permission denied (publickey,password).\n",
                                      "never uses a password"),
                                     ("https://u:tk9@h/r", "fatal: unable to access: The requested URL returned error: 404\n",
                                      "not found there")):
                    _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                    why = _setup.remote_head(u)[1]
                    check(want in why and "pw9" not in why and "tk9" not in why, (u, why), line=413)
                _setup.ls_remote_head = lambda url: (124, "", _setup.OwnReason("no answer within 60 seconds"))
                check("no answer within 60 seconds" in _setup.remote_head("https://u:tk9@h/r")[1], None, line=415)
                # No login (a fragment only): git's own words, redacted.
                _setup.ls_remote_head = lambda url: (128, "", "fatal: something odd\n")
                check("something odd" in _setup.remote_head("https://host/r.git")[1], None, line=418)
                check("not shown" in _setup.remote_head("https://host/r.git#tok")[1], "a hidden fragment: kind only", line=419)
                # An scp login git rewrote in (insteadOf) is hidden in git's text too.
                _setup.ls_remote_head = lambda url: (128, "", "bob:TK9@host: Permission denied (publickey).\n")
                why = _setup.remote_head("ssh://host/r")[1]
                check("TK9" not in why and "refused the key" in why, why, line=423)   # publickey only: the key, not a password
                # A user from ~/.ssh/config: the reason's kind and hint stay.
                _setup.ls_remote_head = lambda url: (128, "", "dz@forge: Permission denied (publickey).\n"
                                                     "fatal: Could not read from remote repository.\n")
                why = _setup.remote_head("ssh://forge/x/halo.git")[1]
                check("refused the key" in why and "ssh-agent" in why, why, line=428)
                # A git URL with a port in git's text is kept.
                check("forge:2222" in _setup.redact_text("fatal: 'ssh://git@forge:2222/x/halo.git' not found"), None, line=430)
                check("tk9" not in _setup.redact_text("bob:tk9@my_forge: Permission denied (publickey)."), None, line=431)
                check("tk9" not in _setup.redact_text("bob:tk9@::1: Permission denied (publickey)."), None, line=432)
                check("reflog" in _setup.redact_text("warning: HEAD@{1}: reflog"), None, line=433)
                for t in ("bob:pw9@bücher.example: Permission denied (publickey).", "bob:pw9@my~host: x",
                          "fatal: 'bob:pw9@my+host:repo' does not appear to be a git repository", "bob:pw9@: x"):
                    check("pw9" not in _setup.redact_text(t), t, line=436)
                # One strict rule: a login in git's text is shown only when it is
                # exactly git (or scheme://git), wrapped or not; anything else
                # hides the line, keeping its kind of failure.
                for t in ("git@forge: Permission denied (publickey).", "<git@forge>: x", "'git@h:r' x", "`git@h:r` x",
                          "see <ssh://git@forge:22/r.git>: x", "fatal: 'ssh://git@forge:2222/x/halo.git' not found"):
                    check("not shown" not in _setup.redact_text(t), t, line=442)
                for t in ("ssh:bob@h: Permission denied (publickey).", "tok3n:git@host:repo x", "deploy:git@forge: x",
                          "bob:x=git@host: x", "bob:s3,git@host: x", "bob:s3[git@host: x", "bob:s3<git@host: x",
                          "bob:pa/git@host: x", "bob:x(git@host: x", "bob:x'git@host: x", "tok3n/git@host: x",
                          "s3cr3t=git@host: x", "s3cr3t,git@host: x", "bob\xa0git@h: x", "fatal:git@h: x", "Error:git@h: x",
                          "ssh:/tok/git@h: x", "ssh:'//tok3n/git@h: x", "remote:git@h: x", "url=git@forge:repo: x",
                          "fatal: '/srv/git@mirror:repo' does not appear to be a git repository"):
                    got = _setup.redact_text(t)
                    check("not shown" in got, t, line=450)
                    for secret in ("tok", "s3", "deploy", "bob", "pa/", "x="):
                        check(secret not in got, (t, got), line=452)
                check("refused the key" in _setup.redact_text("bob@h: Permission denied (publickey)."), None, line=453)
                check("refused the key" in _setup.redact_text("bob@h: Permission denied (publickey,password)."), None, line=454)
                # Key or password: a login in git's text is never parsed for a
                # password; with a server taking both, halo names both.
                for t in ("fatal:'bob@host", "url=ssh://bob@host", "remote.origin.url=ssh://bob@host", "bob@h",
                          "bob:pa/ss@host", "bob:(pw@host", "fatal:ssh://bob@host:22", "Error:git@forge", "ssh:hunter2@host",
                          "bob:pa=ss@host", "git:pw@forge", "ERROR:pw@host"):
                    got = _setup.redact_text(t + ": Permission denied (publickey,password).")
                    check("also takes an interactive login" in got and "ssh-agent" not in got, (t, got), line=461)
                    for secret in ("hunter2", "pa/ss", "(pw", "pa=ss", ":pw@"):
                        check(secret not in got, (t, got), line=463)
                got = _setup.redact_text("bob@forge: Permission denied (publickey,keyboard-interactive).")
                check("also takes an interactive login" in got, got, line=465)
                # A jump host's password offer does not speak for the target.
                _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Permission denied (publickey,password).\n"
                                                     "bob@forge: Permission denied (publickey).\nfatal: weird\n")
                why = _setup.remote_head("ssh://bob@forge/r")[1]
                check("also takes an interactive login" not in why, why, line=470)
                # An scp path holding @ and : is no login.
                check(_setup.url_user("forge:/srv/a@b:c") == "", None, line=472)
                # A shown URL still says the server takes a password; hints joined with ;.
                _setup.ls_remote_head = lambda url: (128, "", "git@forge: Permission denied (publickey,password).\n")
                why = _setup.remote_head("ssh://git@forge/r")[1]
                check("also takes an interactive login" in why and "))" not in why, why, line=476)
                check(".;" not in why, why, line=477)
                _setup.ls_remote_head = lambda url: (128, "", "bob@forge: Permission denied (publickey,password).\n")
                why = _setup.remote_head("ssh://forge/r")[1]
                check("((" not in why and "not shown" in why, why, line=480)
                check(_setup.url_user("u:p@[::1]:repo") == "u:p", None, line=481)
                _setup.ls_remote_head = lambda url: (128, "", "dz@h: Permission denied (password).\n")
                check("never uses a password written" in _setup.remote_head("ssh://dz:pw9@h/r")[1], None, line=483)
                _setup.ls_remote_head = lambda url: (128, "", "bob@h: Permission denied (publickey,password).\n")
                check("interactive login" in _setup.remote_head("ssh://bob:@h/r")[1], "an empty password is none", line=485)
                _setup.ls_remote_head = lambda url: (128, "", "warning: Connection timed out somewhere\nfatal: weird\n")
                check("timed out" not in _setup.remote_head("ssh://bob:x9@h/r")[1], "a warning does not decide", line=487)
                _setup.ls_remote_head = lambda url: (128, "", "Connection closed by 1.2.3.4 port 22.\n"
                                                     "git@forge: Permission denied (publickey).\n")
                check(".;" not in _setup.remote_head("ssh://git@forge/r")[1], None, line=490)
                _setup.ls_remote_head = lambda url: (128, "", "fatal: unable to access foo...\n")
                check("foo..." in _setup.remote_head("ssh://git@forge/r")[1], None, line=492)
                check(_setup.url_user("[dz:pw9@h]:r") == "dz:pw9", None, line=493)
                check(_setup.safe_url("[dz:pw9@h]:r") == "[***@h]:r" and not _setup.has_login("[git@h]:r"), None, line=494)
                check(_setup.has_login("[dz:pw9@h]:r"), None, line=495)
                for u in ("[git@h]:o/r,https://u:tok@b/y", "[h]:o/r,https://u:tok@b/y", "[bob@h]:o/r,https://u:tok@b/y",
                          "[h]:tok@x", "[h]:tok@[b]:c"):
                    check(_setup.safe_url(u) == "***" and _setup.has_login(u), u, line=498)
                _setup.ls_remote_head = lambda url: (128, "", "warning: x\n")
                check("warning: x" in _setup.remote_head("ssh://h/r")[1], None, line=500)
                check(_setup.safe_url("[proj]/me@work") == "[proj]/me@work" and not _setup.has_login("[proj]/me@work"), None, line=501)
                check(_setup.safe_url("[bob@h]:r\n").endswith("\n") == _setup.safe_url("[git@h]:r\n").endswith("\n"), None, line=502)
                _setup.ls_remote_head = lambda url: (128, "", "ssh_askpass: exec(/usr/bin/ssh-askpass): No such file\nhint: try again\n")
                why = _setup.remote_head("ssh://h/r")[1]
                check("ssh_askpass" not in why and "try again" in why, why, line=505)
                _setup.ls_remote_head = lambda url: (128, "", "bob@h: Permission denied (publickey).\n"
                                                     "warning: Connection timed out somewhere\n")
                check("refused the key" in _setup.remote_head("ssh://bob:x9@h/r")[1], None, line=508)
                for e in ("warning: Connection timed out somewhere\n", "hint: Permission denied (publickey)\n"):
                    _setup.ls_remote_head = lambda url, e=e: (128, "", e)
                    why = _setup.remote_head("ssh://bob:x9@h/r")[1]
                    check("timed out" not in why and "refused the key" not in why, why, line=512)
                _setup.ls_remote_head = lambda url: (128, "", "a.\n.\n")
                check("; )" not in _setup.remote_head("ssh://h/r")[1], None, line=514)
                _setup.ls_remote_head = lambda url: (128, "", "dz@h: Permission denied (keyboard-interactive).\n")
                check("interactive login" in _setup.remote_head("ssh://dz:pw9@h/r")[1], None, line=516)
                for t in ("bob:s3cr***@host: Permission denied (publickey).", "tok3n***@forge: x"):
                    got = _setup.redact_text(t)
                    check("not shown" in got and "s3cr" not in got and "tok3n" not in got, (t, got), line=519)
                # The configured URL holding a password: credentials wanted.
                _setup.ls_remote_head = lambda url: (128, "", "bob@h: Permission denied (publickey,password).\n")
                check("never uses a password written" in _setup.remote_head("ssh://bob:pw9@h/r")[1], None, line=522)
                why = _setup.remote_head("ssh://h/r")[1]
                check("also takes an interactive login" in why and "ssh-agent" in why, why, line=524)
                check(not _setup._is_git_login("ssh://evil/git") and _setup._is_git_login("ssh://git"), None, line=525)
                # git's text that merely looks like halo's own is still git's.
                _setup.ls_remote_head = lambda url: (127, "", "no temporary file could be made (tk9)")
                check("tk9" not in _setup.remote_head("https://u:tk9@h/r")[1], None, line=528)
                # Unknown reason, no login in the URL: git's line, not an earlier line's kind.
                _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Permission denied (publickey).\n"
                                                     "fatal: unable to access: weird thing\n")
                why = _setup.remote_head("ssh://forge/r")[1]
                check("weird thing" in why and "ssh-agent" not in why, why, line=533)
                _setup.ls_remote_head = lambda url: (128, "", "alice:pw@jump: Permission denied (publickey,password).\n"
                                                     "bob@forge: Permission denied (publickey).\n")
                check("ssh-agent" in _setup.remote_head("ssh://forge/r")[1], None, line=536)
                _setup.ls_remote_head = lambda url: (127, "", _setup.OwnReason("no temporary file could be made (No space left on device)"))
                check("No space left" in _setup.remote_head("https://u:tk9@h/r")[1], None, line=538)
                check("refused the key" in _setup.redact_text("bob:TK@host: Permission denied (publickey)."), None, line=539)
                _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Connection refused\nbob@forge: Permission denied (password).\n")
                check("does not prompt" in _setup.remote_head("ssh://forge/r")[1], None, line=541)
                _setup.ls_remote_head = lambda url: (128, "", "alice@jump: Permission denied (publickey,password).\n"
                                                     "ssh: connect to host forge port 22: Connection refused\n")
                check("connection was refused" in _setup.remote_head("ssh://bob@forge/r")[1], None, line=544)
                check("also takes an interactive login" in _setup.redact_text("bob:tk9@forge: Permission denied (publickey,password)."), None, line=545)
                C = _setup.classify_git_failure
                check("asks for credentials" not in C("dz@h: Permission denied (gssapi-with-mic,publickey,password)."), None, line=547)
                check("refused the key" in C("bob@h: Permission denied (gssapi-keyex,gssapi-with-mic,publickey)."), None, line=548)
                check("resolved" in C("Resolving timed out after 5000 milliseconds"), None, line=549)
                _setup.ls_remote_head = lambda url: (128, "", "Permission denied, please try again.\n"
                                                     "fatal: repository 'ssh://forge/x' not found\n")
                why = _setup.remote_head("ssh://forge/x")[1]
                check("not found" in why and "credentials" not in why, why, line=553)
                for u, err, want in (("ssh://bob@h/r", "bob@h: Permission denied (publickey,gssapi-keyex,gssapi-with-mic).\n",
                                      "refused the key"),
                                     ("https://u:tk9@h/r", "fatal: unable to access 'https://h/r/': Failed to connect to h "
                                      "port 443 after 130000 ms: Connection timed out\n", "timed out"),
                                     ("ssh://host:2222/llama@b4500", "Permission denied (publickey).\n", "refused the key"),
                                     ("https://u:tk9@h/r", "SSL: no alternative certificate subject name matches\n", "TLS"),
                                     ("ssh://host/r?tok=SEC9", "fatal: '/r?tok=SEC9' does not appear to be a git repository\n",
                                      "not found there")):
                    _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                    why = _setup.remote_head(u)[1]
                    check(want in why and "SEC9" not in why and "tk9" not in why, (u, why), line=564)
                _setup.ls_remote_head = lambda url: (124, "", "fatal: unable to access 'https://u:pw9@h/r/': x")
                check("pw9" not in _setup.remote_head("https://u:pw9@h/r")[1], None, line=566)
                check("p@ss" not in _setup.redact_text("bob:p@ss@host: Permission denied (publickey)."), None, line=567)
                for t in ("bob:p/ss9@host: Permission denied (publickey).", "bob:p'ss9@host: x", "bob:p ss9@host: x"):
                    check("ss9" not in _setup.redact_text(t), t, line=569)
                check("git@host: Permission denied" in _setup.redact_text("git@host: Permission denied (publickey)."), None, line=570)
                for u, err, want in (("https://u:tk9@127.0.0.1:1/x", "fatal: unable to access 'x': Failed to connect to "
                                      "127.0.0.1:1 after 0 ms: Could not connect to server\n", "could not be made"),
                                     ("ssh://u:tk9@h/r", "ssh: connect to host h port 22: No route to host\n", "could not be reached"),
                                     ("ssh://dz@h/r", "dz@h: Permission denied (publickey,password).\n", "refused the key"),
                                     ("ssh://dz:pw9@h/r", "dz@h: Permission denied (publickey,password).\n", "never uses a password"),
                                     ("ssh://dz:pw9@h/r", "dz@h: Permission denied (password).\n", "never uses a password written"),
                                     ("https://u:tk9@h/r", "Failed to connect to h port 443 after 75000 ms: Timeout was reached\n",
                                      "timed out")):
                    _setup.ls_remote_head = lambda url, err=err: (128, "", err)
                    why = _setup.remote_head(u)[1]
                    check(want in why and "tk9" not in why and "pw9" not in why, (u, why), line=581)
                _setup.ls_remote_head = lambda url: (127, "", _setup.OwnReason("git could not run (No such file or directory)"))
                check("No such file or directory" in _setup.remote_head("https://u:tk9@h/r")[1], None, line=583)
                # A local path: git's own reason, untouched.
                _setup.ls_remote_head = lambda url: (128, "", "fatal: '%s' does not appear to be a git repository\n" % url)
                why = _setup.remote_head("/home/me/src/llama@b4500")[1]
                check("does not appear to be a git repository" in why, why, line=587)
                check("SECRET" not in _setup.clone_failure(sec, "x"), None, line=588)
                _setup.ls_remote_head = real_cap2
                # A URL that looks like an option is never taken as one (local, no network).
                check(_setup.remote_head("--upload-pack=touch " + os.path.join(sb, "pwned"))[0] == "", None, line=591)
                check(not os.path.exists(os.path.join(sb, "pwned")), None, line=592)
            finally:
                _setup.ls_remote_head = real_cap2
            _up.record(context.Halo({}), "whisper.cpp", {"commit": "4444444"})
            check(_setup.aux_installed(context.Halo({}), "whisper.cpp", "whisper-server"), "halo's, source removed", line=596)
            gitcalls2, pins = [], []
            _setup.git = lambda *a: gitcalls2.append(a) or 0
            _setup.checkout_pin = lambda *a: pins.append(a[1])
            _setup.run = lambda argv, **kw: (_ for _ in ()).throw(_Stop())
            try:
                _setup.build_aux(context.Halo({}), "whisper.cpp", "HALO_WHISPER_REPO", "https://example.org/w",
                                 "whisper-server", [], False)
            except _Stop:
                pass
            finally:
                _setup.git, _setup.checkout_pin = saved_aux
                _setup.run = real_run
            check(any(c[:1] == ("clone",) for c in gitcalls2) and pins == [], (gitcalls2, pins), line=609)
            # fetch_failure: a clone without origin is told to add one; with one,
            # the reason names the repository.
            fdir = os.path.join(sb, "pincheck", "noorigin")
            subprocess.run(["git", "init", "-q", fdir], check=True)
            check("has no origin remote" in _setup.fetch_failure(fdir, "x"), None, line=614)
            subprocess.run(["git", "-C", fdir, "remote", "add", "origin", "https://u:TOKEN@example.invalid/f.git"],
                           check=True)
            real_ls2 = _setup.ls_remote_head
            _setup.ls_remote_head = lambda url: (128, "", "fatal: repository '%s' not found\n" % url)
            try:
                msg = _setup.fetch_failure(fdir, "x")
            finally:
                _setup.ls_remote_head = real_ls2
            check("example.invalid/f.git" in msg and "TOKEN" not in msg, msg, line=623)
            _sh.rmtree(fdir)
            os.unlink(wbin)
            _up.record(context.Halo({}), "whisper.cpp", {"commit": ""})      # no record left for later checks
            # A stray file where the folder belongs: said so, not 'git cannot read'.
            stray = os.path.join(sb, "pincheck", "strayfile")
            open(stray, "w").write("x")
            check(_setup.is_clone(stray) is False, None, line=630)
            try:
                _setup.clone_check(stray, _setup.BuildFailed)
                raise SystemExit("clone_check accepted a file")
            except _setup.BuildFailed as e:
                check("is a file, not a folder" in str(e), e, line=635)
            calls.clear()
            lkg = os.path.join(h.data_dir, "last-known-good.sha")
            open(lkg, "w").write("1111111\n")
            open(os.path.join(h.data_dir, "llama.cpp.installed"), "w").write(other + "\n")
            _setup.setup_llama_cpp(context.Halo({}), update=True)
            check(calls["previous"] == other and not calls.get("pin"), calls, line=641)
            check(open(lkg).read() == "1111111\n", "update leaves the rollback target to the build", line=642)
        finally:
            _setup.git, _setup.checkout_pin, _setup.build_llama_cpp = saved
            open(srv, "w").write("#!/bin/sh\n")
            os.chmod(srv, 0o755)
        # A relative folder: git() pins an absolute --work-tree.
        calls = []
        real_run = _setup.run
        _setup.run = lambda argv, **kw: calls.append(argv) or 0
        try:
            _setup.git("-C", "rel/dir", "status")
        finally:
            _setup.run = real_run
        check(calls[0][3:5] == ["--work-tree", os.path.abspath("rel/dir")], calls, line=655)
        # llama.cpp.installed counts without llama-server (rollback needs it);
        # halo's record does not.
        os.unlink(os.path.join(h.bin_dir, "llama-server"))
        installed(sha=other)
        check(_setup.llama_installed_sha(h) == other, "llama.cpp.installed without llama-server", line=660)
        installed(record=other)
        check(_setup.llama_installed_sha(h) == "", "the record alone, without llama-server", line=662)
        # Setup and the aux builds refuse a folder that is not a clone of its own.
        from halo.output import HaloExit
        _sh.rmtree(h.build_dir)
        os.makedirs(os.path.join(h.build_dir, ".git"))
        open(os.path.join(h.build_dir, "keep.txt"), "w").write("mine")
        try:
            _setup.setup_llama_cpp(context.Halo({}))
            raise SystemExit("setup used a folder that is not a clone")
        except HaloExit:
            pass
        aux = os.path.join(h.data_dir, "whisper.cpp")
        os.makedirs(os.path.join(aux, ".git"), exist_ok=True)
        try:
            _setup.build_aux(context.Halo({}), "whisper.cpp", "HALO_WHISPER_REPO", "https://example.org/w", "whisper-server",
                             [], False)
            raise SystemExit("an aux build used a folder that is not a clone")
        except _setup.BuildFailed:
            pass
        check(open(os.path.join(h.build_dir, "keep.txt")).read() == "mine", "nothing touched", line=681)
        # git that cannot answer (a folder owned by another user): unknown, and setup says why.
        gstub = os.path.join(sb, "pincheck", "gitstub")
        os.makedirs(gstub, exist_ok=True)
        # As git prints it: the reason first, a hint after.
        open(gstub + "/git", "w").write("#!/bin/sh\necho 'fatal: detected dubious ownership in repository' >&2\n"
                                        "echo 'To add an exception, call: git config --global --add safe.directory x' >&2\nexit 128\n")
        os.chmod(gstub + "/git", 0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = gstub + ":" + old_path
        try:
            check(_setup.is_clone(h.build_dir) is None and not _setup.not_a_clone(h.build_dir), "unknown, not foreign", line=692)
            try:
                _setup.clone_check(h.build_dir, _setup.BuildFailed)
                raise SystemExit("clone_check accepted an unreadable clone")
            except _setup.BuildFailed as e:
                check("dubious ownership" in str(e), e, line=697)
        finally:
            os.environ["PATH"] = old_path
    finally:
        import shutil
        shutil.rmtree(sb + "/pincheck", ignore_errors=True)

except SystemExit as e:              # a check that cannot go on
    failed += 1
    print("  FAIL  %s" % e)
except Exception:
    failed += 1
    print("  FAIL  stopped by an error:\n" + traceback.format_exc())
finally:
    import shutil
    shutil.rmtree(sys.argv[2], ignore_errors=True)
print("  %s  %d checks of the llama.cpp pin and clone" % ("PASS" if not failed else "FAIL", passed + failed))
print()
print("passed=%d failed=%d" % (passed, failed))
sys.exit(1 if failed else 0)
