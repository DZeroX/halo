"""Image and video generation through the router.

One client for every surface (the CLI's `halo image` and `halo video`, the
desktop app, halo-mcp and the Pi tools): it posts a job to sd-server's native
async API through llama-swap's /upstream passthrough (which loads the slot's
model, unloading the other mode first), polls it for progress, and saves the
result with a JSON sidecar recording how it was made.
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import time
from collections.abc import Callable
from typing import Any

from . import jsonfmt, router
from . import slots as S
from .context import Halo


class GenError(Exception):
    pass


class Unloaded(GenError):
    """The job's model was unloaded under it."""


EXT = {"png": "png", "jpeg": "jpg", "webp": "webp", "webm": "webm", "avi": "avi"}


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


def mark_busy(key: str, token: str) -> None:
    """One marker per job (key.token), so two jobs on one model do not clear
    each other's; the guard counts any fresh key.* marker."""
    p = busy_path(key) + "." + token
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write("%d\n" % os.getpid())
    except OSError:
        pass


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
    if not isinstance(jid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", jid):
        raise GenError("the server did not return a job")
    return jid


def loaded(h: Halo, slot: str) -> bool | None:
    """Whether the router still has the slot's process; None when it cannot
    say. A request through /upstream would load it again, so a job whose
    model was unloaded must not be polled there."""
    try:
        doc = _call(h, "GET", "/running", timeout=10)
    except GenError:
        return None
    running = doc.get("running")
    if not isinstance(running, list):
        return None
    key = S.swap_key(h, slot)
    # A process that is stopping is on its way out; asking it anything through
    # /upstream would start it again.
    return any(isinstance(r, dict) and r.get("model") == key and r.get("state", "ready") in ("ready", "starting")
               for r in running)


def status(h: Halo, slot: str, jid: str) -> dict[str, Any]:
    if loaded(h, slot) is False:
        raise Unloaded(slot)
    return _call(h, "GET", "%s/jobs/%s" % (upstream(h, slot), jid), timeout=120)


def cancel(h: Halo, slot: str, jid: str) -> None:
    if loaded(h, slot) is False:
        return
    try:
        _call(h, "POST", "%s/jobs/%s/cancel" % (upstream(h, slot), jid), {}, timeout=30)
    except GenError:
        pass


def progress_text(st: dict[str, Any]) -> str:
    p = st.get("progress") or {}
    stage = p.get("stage") or st.get("status") or ""
    done, total = p.get("completed"), p.get("total")
    el = (p.get("elapsed_ms") or 0) / 1000
    s = "%s %s/%s" % (stage, done, total) if done is not None and total else str(stage)
    return "%s  %ds" % (s, el) if el else s


def run(h: Halo, slot: str, body: dict[str, Any], on_progress: Callable[[dict[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None, poll: float = 1.0) -> dict[str, Any]:
    """Submit and wait. Returns the finished job document. Leaving any other
    way than a finished or failed job (Ctrl-C, SIGTERM from a cancelled MCP
    call) cancels the job on the server too."""
    key = S.swap_key(h, slot)
    token = "%d-%d" % (os.getpid(), random.randint(0, 2**31))
    mark_busy(key, token)
    try:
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
                err = st.get("error") or {}
                raise GenError("generation %s: %s" % (s, err.get("message") or err.get("code") or "no reason given"))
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


def media_ext(body: dict[str, Any]) -> str:
    fmt = body.get("output_format") or "png"
    return EXT.get(fmt, fmt)


def check_out(out: str, body: dict[str, Any], no_overwrite: bool = False) -> None:
    """Refuse an -o that would go wrong, before the job runs: a file name
    with another extension (x.json would be overwritten by the sidecar), or,
    with no_overwrite, a file that exists."""
    if not out:
        return
    out = os.path.expanduser(out)
    if os.path.isdir(out) or out.endswith("/"):
        return
    ext = os.path.splitext(out)[1].lower().lstrip(".")
    want = media_ext(body)
    if ext and ext != want and not (want == "jpg" and ext == "jpeg"):
        raise GenError("-o %s: this makes a .%s file; name it .%s or give a directory" % (out, want, want))
    if no_overwrite and (os.path.lexists(out) or os.path.lexists(out + "." + want)):
        raise GenError("%s exists; give a new file name or a directory" % out)


def save(h: Halo, slot: str, body: dict[str, Any], job: dict[str, Any], out: str = "") -> list[str]:
    """Write the job's media next to a JSON sidecar. out may be a file (one
    output) or a directory; empty means ~/Pictures/halo or ~/Videos/halo."""
    kind = S.slot_kind(h, slot)
    res = job.get("result") or {}
    fmt = res.get("output_format") or body.get("output_format") or ("avi" if kind == "video" else "png")
    blobs = [res.get("b64_json")] if kind == "video" else [i.get("b64_json") for i in res.get("images") or []]
    blobs = [b for b in blobs if isinstance(b, str) and b]
    if not blobs:
        raise GenError("the job finished without any output")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    words = re.sub(r"[^a-z0-9]+", "-", body["prompt"].lower()).strip("-")[:40].rstrip("-") or kind
    target_dir, fixed = output_dir(h, kind), ""
    if out:
        out = os.path.expanduser(out)
        if os.path.isdir(out) or out.endswith("/"):
            target_dir = out
        else:
            target_dir, fixed = os.path.dirname(out) or ".", os.path.basename(out)
            if not os.path.splitext(fixed)[1]:
                fixed += "." + EXT.get(fmt, fmt)
    os.makedirs(target_dir, exist_ok=True)
    meta = {"slot": slot, "model": S.selected_for_slot(h, slot), "kind": kind, "prompt": body["prompt"],
            "negative": body.get("negative_prompt"), "seed": body["seed"], "width": body["width"],
            "height": body["height"], "steps": (body.get("sample_params") or {}).get("sample_steps"),
            "cfg": ((body.get("sample_params") or {}).get("guidance") or {}).get("txt_cfg"),
            "frames": body.get("video_frames"), "fps": body.get("fps"), "lora": body.get("lora"),
            "seconds": round((job.get("progress") or {}).get("elapsed_ms", 0) / 1000, 1),
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    paths = []
    for i, b in enumerate(blobs):
        if fixed and len(blobs) == 1:
            name = fixed
        elif fixed:
            stem, ext = os.path.splitext(fixed)
            name = "%s-%d%s" % (stem, i + 1, ext)
        else:
            name = "%s-%s%s.%s" % (stamp, words, "-%d" % (i + 1) if len(blobs) > 1 else "", EXT.get(fmt, fmt))
            # Never overwrite an earlier result with the same prompt and second.
            n = 2
            base_name = name
            while os.path.lexists(os.path.join(target_dir, name)):
                stem, ext = os.path.splitext(base_name)
                name = "%s_%d%s" % (stem, n, ext)
                n += 1
        p = os.path.join(target_dir, name)
        with open(p, "wb") as fh:
            fh.write(base64.b64decode(b))
        with open(os.path.splitext(p)[0] + ".json", "w") as fh:
            fh.write(jsonfmt.pretty(dict(meta, seed=body["seed"] + i if kind == "image" else body["seed"],
                                         file=os.path.basename(p))) + "\n")
        paths.append(p)
    return paths


def generate(h: Halo, kind: str, opts: dict[str, Any], slot: str = "", out: str = "",
             on_progress: Callable[[dict[str, Any]], None] | None = None,
             should_cancel: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Everything at once: pick the slot, build, run, save. Returns
    {slot, model, files, seed, seconds}."""
    slot = pick_slot(h, kind, slot)
    if S.slot_model_path(h, slot) is None:
        raise GenError("%s's model is not downloaded. Get it with: halo models pull %s" % (slot, slot))
    miss = S.slot_server_missing(h, slot)
    if miss:
        raise GenError("%s needs %s, which is not built yet. Build it with: %s" % (slot, miss, S.server_build_hint(miss)))
    body = build_body(h, slot, opts)
    check_out(out, body)
    job = run(h, slot, body, on_progress, should_cancel)
    files = save(h, slot, body, job, out)
    return {"slot": slot, "model": S.selected_for_slot(h, slot), "files": files, "seed": body["seed"],
            "seconds": round(((job.get("progress") or {}).get("elapsed_ms") or 0) / 1000, 1)}
