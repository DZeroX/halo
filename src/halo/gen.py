"""Image and video generation through the router.

One client for every surface (the CLI's `halo image` and `halo video`, the
desktop app, and halo-mcp for OpenCode and other agents): it posts a job to
sd-server's native async API through llama-swap's /upstream passthrough
(which loads the slot's model, unloading the other mode first), polls it for
progress, and saves the result with a JSON sidecar recording how it was
made.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from . import jsonfmt, router
from . import slots as S
from .context import Halo


class GenError(Exception):
    pass


class Unloaded(GenError):
    """The job's model was unloaded under it."""


EXT = {"png": "png", "jpeg": "jpg", "webp": "webp", "webm": "webm", "avi": "avi", "mp4": "mp4"}


def gen_slots(h: Halo, kind: str) -> list[str]:
    """Slots of a generation kind that have a model selected, the ones whose
    model is on disk (so the router serves them) first."""
    found = [s for s in h.slots if S.slot_kind(h, s) == kind and not S.is_none(S.selected_for_slot(h, s))]
    return sorted(found, key=lambda s: S.slot_model_path(h, s) is None)


def pick_slot(h: Halo, kind: str, slot: str = "") -> str:
    if slot:
        if not S.valid_slot(h, slot):
            raise GenError("not a known slot: '%s'" % slot)
        if S.slot_kind(h, slot) != kind:
            raise GenError("slot '%s' is a %s slot, not %s" % (slot, S.slot_kind(h, slot), kind))
        return slot
    found = gen_slots(h, kind)
    if not found:
        raise GenError("no %s slot has a model. Add one with: halo slots add %s --kind %s, then "
                       "halo models select %s <id> && halo models pull %s" % (kind, kind, kind, kind, kind))
    return found[0]


def defaults(h: Halo, slot: str) -> dict[str, Any]:
    """The selected model's gen_defaults, with halo's fallbacks."""
    kind = S.slot_kind(h, slot)
    base: dict[str, Any] = {"width": 1024, "height": 1024} if kind == "image" else {
        "width": 768, "height": 432, "frames": 121, "fps": 24, "audio": True}
    m = h.models_by_id.get(S.selected_for_slot(h, slot)) or {}
    d = m.get("gen_defaults")
    if isinstance(d, dict):
        base.update(d)
    return base


def parse_size(v: str) -> tuple[int, int]:
    m = re.fullmatch(r"([1-9][0-9]{1,4})[xX]([1-9][0-9]{1,4})", v or "")
    if not m:
        raise GenError("--size takes WIDTHxHEIGHT, like 1024x1024")
    return int(m.group(1)), int(m.group(2))


def b64_file(path: str) -> str:
    try:
        with open(os.path.expanduser(path), "rb") as fh:
            return base64.b64encode(fh.read()).decode()
    except OSError as e:
        raise GenError("cannot read %s: %s" % (path, e.strerror)) from None


LORA_EXT = (".safetensors", ".gguf", ".sft", ".ckpt", ".pt")


def loras(h: Halo, slot: str) -> list[str]:
    """The LoRA files in a slot's LoRA directory, as sd-server names them."""
    d = S.lora_dir(h, S.lora_slot(h, slot))
    found = []
    for root, _dirs, files in os.walk(d):
        for f in files:
            if f.lower().endswith(LORA_EXT):
                found.append(os.path.relpath(os.path.join(root, f), d))
    return sorted(found)


def lora_spec(h: Halo, slot: str, spec: str) -> dict[str, Any]:
    """NAME[:WEIGHT] -> sd-server's {path, multiplier}. NAME may leave out
    the extension."""
    name, _, w = spec.partition(":") if not os.path.isabs(spec) else (spec, "", "")
    try:
        weight = float(w) if w else 1.0
    except ValueError:
        raise GenError("a LoRA is NAME or NAME:WEIGHT, got '%s'" % spec) from None
    have = loras(h, slot)
    pick = next((f for f in have if f == name), None) or next(
        (f for f in have if os.path.splitext(f)[0] == name), None)
    if pick is None:
        where = S.lora_dir(h, S.lora_slot(h, slot))
        raise GenError("no LoRA '%s' in %s%s" % (name, where, " (it has: %s)" % ", ".join(have) if have else
                                                 "; put LoRA files there"))
    return {"path": pick, "multiplier": weight}


def build_body(h: Halo, slot: str, opts: dict[str, Any]) -> dict[str, Any]:
    """The sd-server job body for a request. opts keys: prompt, negative,
    width, height, steps, cfg, seed, n, frames, seconds, fps, audio, image
    (init/first frame path), end_image (last frame path), ref (list of
    reference image paths), strength, lora (list of NAME[:WEIGHT])."""
    kind = S.slot_kind(h, slot)
    d = defaults(h, slot)
    prompt = (opts.get("prompt") or "").strip()
    if not prompt:
        raise GenError("no prompt given")
    w = int(opts.get("width") or d["width"])
    hh = int(opts.get("height") or d["height"])
    for v in (w, hh):
        if not 64 <= v <= 4096:
            raise GenError("width and height must be 64 to 4096")
    seed = opts.get("seed")
    if seed in (None, "", -1, "-1"):
        seed = random.randint(0, 2**31 - 1)
    body: dict[str, Any] = {"prompt": prompt, "width": w, "height": hh, "seed": int(seed)}
    neg = opts.get("negative") if opts.get("negative") is not None else d.get("negative")
    if neg:
        body["negative_prompt"] = neg
    sp: dict[str, Any] = {}
    steps = opts.get("steps") or d.get("steps")
    if steps:
        sp["sample_steps"] = int(steps)
    cfg = opts.get("cfg") if opts.get("cfg") not in (None, "") else d.get("cfg")
    if cfg not in (None, ""):
        sp["guidance"] = {"txt_cfg": float(cfg)}
    if sp:
        body["sample_params"] = sp
    if opts.get("image"):
        body["init_image"] = b64_file(opts["image"])
        if kind == "image":
            body["strength"] = float(opts.get("strength") or 0.75)
    if opts.get("ref"):
        body["ref_images"] = [b64_file(p) for p in opts["ref"]]
    if opts.get("lora"):
        body["lora"] = [lora_spec(h, slot, x) for x in opts["lora"]]
    if kind == "video":
        fps = int(opts.get("fps") or d.get("fps") or 24)
        if opts.get("seconds"):
            frames = round(float(opts["seconds"]) * fps) + 1
        else:
            frames = int(opts.get("frames") or d.get("frames") or 121)
        if not 1 <= frames <= 1000:
            raise GenError("a clip is 1 to 1000 frames")
        body.update(video_frames=frames, fps=fps)
        audio = opts.get("audio") if opts.get("audio") is not None else d.get("audio", True)
        # sd-server writes audio only into AVI; its WebM is silent.
        body["output_format"] = "avi" if audio else "webm"
        if opts.get("end_image"):
            body["end_image"] = b64_file(opts["end_image"])
    else:
        n = int(opts.get("n") or 1)
        if not 1 <= n <= 8:
            raise GenError("-n takes 1 to 8 images")
        if n > 1:
            body["batch_count"] = n
        body["output_format"] = "png"
    return body


def _call(h: Halo, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 30) -> dict[str, Any]:
    host, port = router.router_host(h), int(h.var("HALO_PORT"))
    headers = dict(router.auth_headers(h))
    raw = b""
    if body is not None:
        raw = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    try:
        status, data = router.request(host, port, method, path, headers, raw, timeout=timeout)
    except OSError as e:
        raise GenError("the router did not answer (%s). Start it with: halo start" % e) from None
    try:
        # strict=False: llama-swap's /running can carry raw control characters.
        doc = json.loads(data.decode("utf-8", "replace"), strict=False) if data else {}
    except ValueError:
        doc = {}
    if status >= 400:
        msg = doc.get("error") if isinstance(doc, dict) else None
        if isinstance(msg, dict):
            msg = msg.get("message") or msg.get("code")
        raise GenError("the server refused the request (HTTP %d)%s" % (status, ": %s" % msg if msg else ""))
    return doc if isinstance(doc, dict) else {}


def busy_path(key: str) -> str:
    """A file a generation keeps fresh while its job runs. sd-server cannot
    say it is busy, so halo guard reads this before unloading a model. It
    lives in halo's data directory, as halo-metrics expects: halo writes
    nothing outside $HOME."""
    home = os.environ.get("HOME") or os.path.expanduser("~")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "halo", "busy", re.sub(r"[^A-Za-z0-9._-]", "_", key))


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # someone else's process
    return True


def clear_dead_markers(directory: str, stale: float = 30) -> None:
    """Remove markers left by jobs whose process is gone (killed, crashed):
    a stale marker no longer counts, but should not pile up either."""
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    now = time.time()
    for e in entries:
        try:
            if now - e.stat(follow_symlinks=False).st_mtime < stale:
                continue
            with open(e.path) as fh:
                pid = int(fh.read().split()[0])
        except (OSError, ValueError, IndexError):
            continue
        if pid > 0 and not _pid_alive(pid):
            try:
                os.unlink(e.path)
            except OSError:
                pass


def mark_busy(key: str, token: str) -> None:
    """One marker per job (key.token), so two jobs on one model do not clear
    each other's; the guard counts any fresh key.* marker."""
    p = busy_path(key) + "." + token
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        fresh = not os.path.exists(p)
        with open(p, "w") as fh:
            fh.write("%d\n" % os.getpid())
        if fresh:
            clear_dead_markers(os.path.dirname(p))
    except OSError:
        pass


@contextmanager
def keep_busy(key: str, token: str, every: float = 10):
    """Keep a job's marker fresh from a thread while the caller blocks (the
    first request of a job waits for the model to load, which may take
    minutes; the guard treats a marker older than 30 s as stale)."""
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(every):
            mark_busy(key, token)

    mark_busy(key, token)
    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(timeout=every + 1)


def clear_busy(key: str, token: str) -> None:
    try:
        os.unlink(busy_path(key) + "." + token)
    except OSError:
        pass


def upstream(h: Halo, slot: str) -> str:
    return "/upstream/%s/sdcpp/v1" % S.swap_key(h, slot)


def submit(h: Halo, slot: str, body: dict[str, Any]) -> str:
    kind = S.slot_kind(h, slot)
    # The first request loads the model, after unloading the other mode, so
    # it may take minutes.
    doc = _call(h, "POST", "%s/%s" % (upstream(h, slot), "vid_gen" if kind == "video" else "img_gen"), body,
                timeout=1800)
    jid = doc.get("id")
    if not valid_job_id(jid):
        raise GenError("the server did not return a job")
    return jid


def loaded(h: Halo, slot: str) -> bool | None:
    """Whether the router still has the slot's process; None when it cannot
    say. A request through /upstream would load it again, so a job whose
    model was unloaded must not be polled there."""
    return loaded_key(h, S.swap_key(h, slot))


def loaded_key(h: Halo, key: str) -> bool | None:
    """loaded() for a router process by its id."""
    try:
        doc = _call(h, "GET", "/running", timeout=10)
    except GenError:
        return None
    running = doc.get("running")
    if not isinstance(running, list):
        return None
    # A process that is stopping is on its way out; asking it anything through
    # /upstream would start it again.
    return any(isinstance(r, dict) and r.get("model") == key and r.get("state", "ready") in ("ready", "starting")
               for r in running)


def valid_job_id(jid: Any) -> bool:
    """Whether a job id the server gave is safe in a URL path. One rule for
    submit, status, cancel and the desktop app."""
    return isinstance(jid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", jid) is not None


def _job_id(jid: str) -> str:
    if not valid_job_id(jid):
        raise GenError("the server answered with an unexpected job id")
    return jid


def status(h: Halo, slot: str, jid: str) -> dict[str, Any]:
    jid = _job_id(jid)
    if loaded(h, slot) is False:
        raise Unloaded(slot)
    return _call(h, "GET", "%s/jobs/%s" % (upstream(h, slot), jid), timeout=120)


def cancel(h: Halo, slot: str, jid: str) -> None:
    if loaded(h, slot) is False or not valid_job_id(jid):
        return
    try:
        _call(h, "POST", "%s/jobs/%s/cancel" % (upstream(h, slot), jid), {}, timeout=30)
    except GenError:
        pass


def progress_text(st: dict[str, Any]) -> str:
    p = st.get("progress")
    p = p if isinstance(p, dict) else {}
    stage = p.get("stage") or st.get("status") or ""
    done, total = p.get("completed"), p.get("total")
    el = _elapsed(st)
    s = "%s %s/%s" % (stage, done, total) if done is not None and total else str(stage)
    return "%s  %ds" % (s, el) if el else s


def run(h: Halo, slot: str, body: dict[str, Any], on_progress: Callable[[dict[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None, poll: float = 1.0) -> dict[str, Any]:
    """Submit and wait. Returns the finished job document. Leaving any other
    way than a finished or failed job (Ctrl-C, SIGTERM from a cancelled MCP
    call) cancels the job on the server too."""
    key = S.swap_key(h, slot)
    token = "%d-%d" % (os.getpid(), random.randint(0, 2**31))
    try:
        with keep_busy(key, token):
            jid = submit(h, slot, body)
    except BaseException:
        clear_busy(key, token)
        raise
    try:
        while True:
            mark_busy(key, token)
            if should_cancel and should_cancel():
                cancel(h, slot, jid)
                raise GenError("cancelled")
            try:
                st = status(h, slot, jid)
            except Unloaded:
                raise GenError("lost the job: a request for a model of another mode unloaded the %s model. Try "
                               "again when nothing else needs the GPU" % slot) from None
            except GenError as e:
                # sd-server works on a job in the background, so the router sees
                # no request in flight: a request for a model of another mode
                # unloads it mid-job, and the job is gone with it.
                raise GenError("lost the job (%s). Most likely a request for a model of another mode unloaded "
                               "the %s model; try again when nothing else needs the GPU" % (e, slot)) from None
            if on_progress:
                on_progress(st)
            s = st.get("status")
            if s == "completed":
                return st
            if s in ("failed", "cancelled"):
                raise GenError("generation %s: %s" % (s, error_text(st)))
            time.sleep(poll)
    except GenError:
        raise
    except BaseException:
        cancel(h, slot, jid)
        raise
    finally:
        clear_busy(key, token)


def output_dir(h: Halo, kind: str) -> str:
    sub = "Videos" if kind == "video" else "Pictures"
    return os.path.join(h.home, sub, "halo")


def media_ext(body: dict[str, Any], kind: str = "image") -> str:
    fmt = body.get("output_format")
    return (EXT.get(fmt) if isinstance(fmt, str) else None) or ("avi" if kind == "video" else "png")


def _split_out(h: Halo, kind: str, out: str, ext: str) -> tuple[str, str]:
    """(directory, fixed file name or "") for an -o value."""
    if not out:
        return output_dir(h, kind), ""
    out = os.path.expanduser(out)
    if os.path.isdir(out) or out.endswith("/"):
        return out, ""
    fixed = os.path.basename(out)
    if not os.path.splitext(fixed)[1]:
        fixed += "." + ext
    return os.path.dirname(out) or ".", fixed


def _sidecar(path: str) -> str:
    return os.path.splitext(path)[0] + ".json"


def planned_paths(h: Halo, kind: str, body: dict[str, Any], out: str, count: int, ext: str,
                  stamp: str = "") -> list[str]:
    """The media files a job of `count` outputs saves to (each with its .json
    sidecar beside it). A fixed -o name gives NAME, or NAME-1, NAME-2, ...;
    otherwise names are made from the time and the prompt, moved on to a free
    name when a file (or its sidecar) is already there."""
    target_dir, fixed = _split_out(h, kind, out, ext)
    if fixed:
        if count == 1:
            return [os.path.join(target_dir, fixed)]
        stem, e = os.path.splitext(fixed)
        return [os.path.join(target_dir, "%s-%d%s" % (stem, i + 1, e)) for i in range(count)]
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    words = re.sub(r"[^a-z0-9]+", "-", body["prompt"].lower()).strip("-")[:40].rstrip("-") or kind
    paths = []
    for i in range(count):
        base_name = "%s-%s%s.%s" % (stamp, words, "-%d" % (i + 1) if count > 1 else "", ext)
        paths.append(_free_name(target_dir, base_name, taken=paths))
    return paths


def _free_name(target_dir: str, base_name: str, taken: list[str] | None = None) -> str:
    """target_dir/base_name, or base_N, so that neither it nor its sidecar
    exists (nor is already planned)."""
    stem, ext = os.path.splitext(base_name)
    name, n = base_name, 2
    while True:
        p = os.path.join(target_dir, name)
        if not (os.path.lexists(p) or os.path.lexists(_sidecar(p)) or p in (taken or [])
                or _sidecar(p) in [_sidecar(t) for t in taken or []]):
            return p
        name = "%s_%d%s" % (stem, n, ext)
        n += 1


def check_out(out: str, body: dict[str, Any], no_overwrite: bool = True, h: Halo | None = None,
              kind: str = "") -> None:
    """Refuse an -o that would go wrong, before the job runs: a file name
    with another extension (x.json would be overwritten by the sidecar), or
    a file name whose media or sidecar files exist (NAME.json, and NAME-N.ext
    with -n). Generation never replaces a file."""
    if not out:
        return
    out = os.path.expanduser(out)
    if os.path.isdir(out) or out.endswith("/"):
        return
    ext = os.path.splitext(out)[1].lower().lstrip(".")
    want = media_ext(body, kind or "image")
    if ext and ext != want and not (want == "jpg" and ext == "jpeg"):
        raise GenError("-o %s: this makes a .%s file; name it .%s or give a directory" % (out, want, want))
    if not no_overwrite:
        return
    count = 1 if body.get("video_frames") else int(body.get("batch_count") or 1)
    if h is not None:
        paths = planned_paths(h, kind or ("video" if body.get("video_frames") else "image"), body, out, count, want)
    else:
        d, fixed = os.path.dirname(out) or ".", os.path.basename(out)
        if not os.path.splitext(fixed)[1]:
            fixed += "." + want
        stem, e = os.path.splitext(fixed)
        names = [fixed] if count == 1 else ["%s-%d%s" % (stem, i + 1, e) for i in range(count)]
        paths = [os.path.join(d, n) for n in names]
    for p in paths:
        for q in (p, _sidecar(p)):
            if os.path.lexists(q):
                raise GenError("%s exists; generation never replaces a file. Give a new file name or a directory" % q)


def _create(path: str, data: bytes) -> None:
    """Write a new file; fails with FileExistsError rather than replace one,
    even if it appeared a moment ago."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            fh.write(data)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


def save(h: Halo, slot: str, body: dict[str, Any], job: dict[str, Any], out: str = "") -> list[str]:
    """Write the job's media next to a JSON sidecar. out may be a file (one
    output) or a directory; empty means ~/Pictures/halo or ~/Videos/halo.
    Nothing is ever replaced: every file is created new, and a name taken
    meanwhile moves on to NAME_2 and so on."""
    kind = S.slot_kind(h, slot)
    # The server's answer is checked, never trusted: odd values become a
    # GenError (which every caller reports), not a crash.
    res = job.get("result")
    res = res if isinstance(res, dict) else {}
    server_fmt = res.get("output_format")
    fmt = server_fmt or body.get("output_format") or ("avi" if kind == "video" else "png")
    images = res.get("images") if isinstance(res.get("images"), list) else []
    blobs = [res.get("b64_json")] if kind == "video" else [i.get("b64_json") if isinstance(i, dict) else None
                                                          for i in images]
    datas = []
    if isinstance(job.get("_data"), list) and job["_data"]:
        datas = list(job["_data"])        # ComfyUI's files, read already (comfy.run)
    elif not blobs or not all(isinstance(b, str) and b for b in blobs):
        # Every entry or none: a dropped one would shift the seeds the
        # sidecars record (image i is seed + i).
        raise GenError("the job finished without usable output")
    else:
        for b in blobs:   # all decoded before anything is written: never half a batch
            try:
                datas.append(base64.b64decode(re.sub(r"\s+", "", b), validate=True))
            except (ValueError, TypeError):
                raise GenError("the server's output is not valid base64") from None
    # Only a known format becomes a file extension (a name from the server
    # with a slash would leave the folder); an unknown one falls back to what
    # halo asked for, so a finished job is never thrown away.
    ext = (EXT.get(fmt) if isinstance(fmt, str) else None) or media_ext(body, kind)
    target_dir, _fixed = _split_out(h, kind, out, ext)
    os.makedirs(target_dir, exist_ok=True)
    meta = {"slot": slot, "model": S.selected_for_slot(h, slot), "kind": kind, "prompt": body["prompt"],
            "negative": body.get("negative_prompt"), "seed": body["seed"], "width": body["width"],
            "height": body["height"], "steps": (body.get("sample_params") or {}).get("sample_steps"),
            "cfg": ((body.get("sample_params") or {}).get("guidance") or {}).get("txt_cfg"),
            "frames": body.get("video_frames"), "fps": body.get("fps"), "lora": body.get("lora"),
            # A format the server named that halo does not know: the file is
            # named after what halo asked for, so say what it really holds.
            **({"server_format": str(server_fmt)[:40]}
               if server_fmt and not (isinstance(server_fmt, str) and server_fmt in EXT) else {}),
            "seconds": _elapsed(job), "engine": job.get("engine") or "stable-diffusion.cpp",
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    paths: list[str] = []
    try:
        _write_all(h, kind, body, out, ext, meta, datas, paths)
    except BaseException:
        # Never half a batch: what this save wrote goes again.
        for p in paths:
            for f in (p, _sidecar(p)):
                try:
                    os.unlink(f)
                except OSError:
                    pass
        raise
    return paths


def _write_all(h: Halo, kind: str, body: dict[str, Any], out: str, ext: str, meta: dict[str, Any],
               datas: list[bytes], paths: list[str]) -> None:
    for i, (data, want) in enumerate(zip(datas, planned_paths(h, kind, body, out, len(datas), ext), strict=True)):
        p = want
        while True:
            try:
                _create(p, data)
            except FileExistsError:
                # Taken since the check: the next free name, never a replacement.
                p = _free_name(os.path.dirname(want), os.path.basename(want))
                continue
            side = jsonfmt.pretty(dict(meta, seed=body["seed"] + i if kind == "image" else body["seed"],
                                       file=os.path.basename(p))) + "\n"
            try:
                _create(_sidecar(p), side.encode())
            except FileExistsError:
                os.unlink(p)
                p = _free_name(os.path.dirname(want), os.path.basename(want))
                continue
            except BaseException:
                os.unlink(p)
                raise
            break
        paths.append(p)


def error_text(st: dict[str, Any]) -> str:
    """Why a job failed, from whatever shape the server's error has."""
    err = st.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("code") or "no reason given")[:500]
    return str(err)[:500] if err else "no reason given"


def _elapsed(job: dict[str, Any]) -> float:
    prog = job.get("progress")
    ms = prog.get("elapsed_ms") if isinstance(prog, dict) else None
    return round(ms / 1000, 1) if isinstance(ms, (int, float)) else 0.0


def generate(h: Halo, kind: str, opts: dict[str, Any], slot: str = "", out: str = "",
             on_progress: Callable[[dict[str, Any]], None] | None = None,
             should_cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Everything at once: pick the slot, build, run, save. Returns
    {slot, model, files, seed, seconds}."""
    slot = pick_slot(h, kind, slot)
    if S.slot_model_path(h, slot) is None:
        raise GenError("%s's model is not downloaded. Get it with: halo models pull %s" % (slot, slot))
    body = build_body(h, slot, opts)
    engine = choose_engine(h, slot, body)
    if engine == "sdcpp":
        miss = S.slot_server_missing(h, slot)
        if miss:
            raise GenError("%s needs %s, which is not built yet. Build it with: %s"
                           % (slot, miss, S.server_build_hint(miss)))
    check_out(out, body, True, h, S.slot_kind(h, slot))
    job = run_job(h, slot, body, engine, on_progress, should_cancel)
    files = save(h, slot, body, job, out)
    return {"slot": slot, "model": S.selected_for_slot(h, slot), "files": files, "seed": body["seed"],
            "seconds": _elapsed(job), "engine": job.get("engine") or "stable-diffusion.cpp"}


def choose_engine(h: Halo, slot: str, body: dict[str, Any]) -> str:
    """"comfyui" or "sdcpp" for a request, by HALO_GEN_BACKEND: auto (the
    default) takes ComfyUI, faster here, when it is installed and has a
    workflow for the model and options; comfyui insists; sdcpp never uses
    it. A video for ComfyUI is saved as MP4 (with sound unless --no-audio)."""
    from . import comfy
    want = h.var("HALO_GEN_BACKEND", "auto") or "auto"
    if want == "sdcpp":
        return "sdcpp"
    why = comfy.unsupported(h, slot, body)
    if why:
        if want == "comfyui":
            raise GenError("HALO_GEN_BACKEND=comfyui, but %s" % why)
        return "sdcpp"
    if S.slot_kind(h, slot) == "video":
        # One container either way on ComfyUI: MP4, silent with --no-audio.
        body["audio"] = body.get("output_format") != "webm"
        body["output_format"] = "mp4"
    return "comfyui"


def run_job(h: Halo, slot: str, body: dict[str, Any], engine: str,
            on_progress: Callable[[dict[str, Any]], None] | None = None,
            should_cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """run() on the chosen engine; the job document says which made it."""
    if engine == "comfyui":
        from . import comfy
        job = comfy.run(h, slot, body, on_progress, should_cancel)
        job["engine"] = "ComfyUI"
        return job
    return run(h, slot, body, on_progress, should_cancel)
