"""halo image, halo video and halo mode."""

from __future__ import annotations

import sys
from typing import Any

from . import jsonfmt, router
from . import slots as S
from .context import Halo

IMAGE_USAGE = ("usage: halo image <prompt> [--slot S] [--size WxH] [--steps N] [--cfg X] [--seed N] "
               "[--negative TEXT] [-n N] [--image FILE [--strength X]] [--ref FILE] [--lora NAME[:W]] [-o PATH]")
VIDEO_USAGE = ("usage: halo video <prompt> [--slot S] [--size WxH] [--seconds S|--frames N] [--fps N] "
               "[--steps N] [--cfg X] [--seed N] [--negative TEXT] [--image FIRST] [--end-image LAST] "
               "[--no-audio] [--lora NAME[:W]] [-o PATH]")

VALUE_OPTS = {
    "image": {"--slot", "--size", "--steps", "--cfg", "--seed", "--negative", "-n", "--image", "--strength",
              "--ref", "--lora", "-o", "--out"},
    "video": {"--slot", "--size", "--seconds", "--frames", "--fps", "--steps", "--cfg", "--seed", "--negative",
              "--image", "--end-image", "--lora", "-o", "--out"},
}
NUMBER = {"--steps": r"[1-9][0-9]{0,2}", "--seed": r"-1|[0-9]{1,10}", "-n": r"[1-8]", "--frames": r"[1-9][0-9]{0,3}",
          "--fps": r"[1-9][0-9]?", "--cfg": r"[0-9]+(\.[0-9]+)?", "--strength": r"0(\.[0-9]+)?|1(\.0+)?",
          "--seconds": r"[0-9]+(\.[0-9]+)?"}


def parse(h: Halo, kind: str, args: list[str]) -> tuple[dict[str, Any], str, str]:
    import re

    from .gen import GenError, parse_size
    o = h.out
    usage = IMAGE_USAGE if kind == "image" else VIDEO_USAGE
    opts: dict[str, Any] = {"ref": [], "lora": []}
    slot, out = "", ""
    words: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in VALUE_OPTS[kind]:
            if i + 1 >= len(args):
                raise o.usage("%s needs a value" % a)
            i += 1
            v = args[i]
            if a in NUMBER and not re.fullmatch(NUMBER[a], v):
                raise o.usage("%s takes a number, got '%s'" % (a, v))
            if a == "--slot":
                slot = v
            elif a in ("-o", "--out"):
                out = v
            elif a == "--size":
                try:
                    opts["width"], opts["height"] = parse_size(v)
                except GenError as e:
                    raise o.usage(str(e)) from None
            elif a == "--ref":
                opts["ref"].append(v)
            elif a == "--lora":
                opts["lora"].append(v)
            else:
                key = {"-n": "n", "--negative": "negative", "--end-image": "end_image"}.get(a, a[2:])
                opts[key] = v
        elif a == "--no-audio" and kind == "video":
            opts["audio"] = False
        elif a.startswith("-") and a != "-":
            raise o.usage("unknown option: %s\n%s" % (a, usage))
        else:
            words.append(a)
        i += 1
    if "seconds" in opts and "frames" in opts:
        raise o.usage("give --seconds or --frames, not both")
    prompt = " ".join(w for w in words if w != "-")
    if not prompt or "-" in words:
        if not sys.stdin.isatty() or "-" in words:
            prompt = (prompt + " " + sys.stdin.read()).strip()
    if not prompt:
        raise o.usage(usage)
    opts["prompt"] = prompt
    return opts, slot, out


def _generate(h: Halo, kind: str, args: list[str]) -> None:
    from . import gen
    o = h.out
    h.require_catalog()
    opts, slot, out = parse(h, kind, args)
    if not router.get(h, "/running"):
        raise o.die("the router is not running. Start it with: halo start")
    tty = sys.stderr.isatty() and not h.json
    last = [""]

    def progress(st: dict[str, Any]) -> None:
        if not tty:
            return
        line = gen.progress_text(st)
        if line != last[0]:
            sys.stderr.write("\r\033[K%s%s%s" % (o.DIM, line, o.RESET))
            sys.stderr.flush()
            last[0] = line

    try:
        pick = gen.pick_slot(h, kind, slot)
        if tty:
            sys.stderr.write("%s%s mode: loading %s if needed (other models unload)%s\n" % (
                o.DIM, kind, pick, o.RESET))
        res = gen.generate(h, kind, opts, pick, out, on_progress=progress)
    except gen.GenError as e:
        if tty and last[0]:
            sys.stderr.write("\n")
        raise o.die(str(e)) from None
    except KeyboardInterrupt:
        if tty:
            sys.stderr.write("\n")
        raise o.die("interrupted; the job was cancelled") from None
    if tty and last[0]:
        sys.stderr.write("\r\033[K")
    if h.json:
        o.line(jsonfmt.pretty(res))
        return
    for f in res["files"]:
        o.line(f)
    if sys.stderr.isatty():
        sys.stderr.write("%s%s, seed %s, %ss%s\n" % (o.DIM, res["model"], res["seed"], res["seconds"], o.RESET))


def cmd_image(h: Halo, args: list[str]) -> None:
    _generate(h, "image", args)


def cmd_video(h: Halo, args: list[str]) -> None:
    _generate(h, "video", args)


MODES = ("text", "image", "video")


def running_modes(h: Halo) -> tuple[list[str], list[str]] | None:
    """(modes loaded, keys loaded) from the router, or None when it is down."""
    from .swapconfig import is_helper, mode_of
    body = router.get(h, "/running", 3)
    if not body:
        return None
    try:
        doc = jsonfmt.loads(body)
    except ValueError:
        return None
    running = doc.get("running") if isinstance(doc, dict) else None
    keys = [r.get("model") for r in running if isinstance(r, dict)] if isinstance(running, list) else []
    by_key: dict[str, list[str]] = {}
    for s in S.active_slots(h):
        by_key.setdefault(S.swap_key(h, s), []).append(s)
    modes: list[str] = []
    from .studio import ROUTER_KEY
    for k in keys:
        if k == ROUTER_KEY:
            if "studio" not in modes:
                modes.append("studio")  # halo swarm's ComfyUI, a mode of its own
            continue
        slots = by_key.get(k)
        if not slots:
            continue
        if is_helper(h, slots):
            continue  # the small aux models stay in every mode
        m = mode_of(h, slots)
        if m not in modes:
            modes.append(m)
    return modes, [k for k in keys if isinstance(k, str)]


def mode_slots(h: Halo, mode: str) -> list[str]:
    """The slots to load to enter a mode: for text the first fast and the
    first heavy chat slot; for image or video the first such slot."""
    if mode in S.GEN_KINDS:
        from .gen import gen_slots
        return [s for s in gen_slots(h, mode) if S.slot_model_path(h, s) is not None][:1]
    picks: list[str] = []
    seen: set[str] = set()
    for group in ("fast", "heavy"):
        for s in S.active_slots(h):
            if S.slot_kind(h, s) == "chat" and S.slot_group(h, s) == group and S.slot_model_path(h, s) is not None:
                if S.swap_key(h, s) not in seen:
                    picks.append(s)
                    seen.add(S.swap_key(h, s))
                break
    return picks


def cmd_mode(h: Halo, args: list[str]) -> None:
    from .service import cmd_load
    o = h.out
    h.require_catalog()
    if len(args) > 1 or (args and args[0] not in MODES):
        raise o.usage("usage: halo mode [text|image|video]")
    state = running_modes(h)
    if not args:
        if h.json:
            o.line(jsonfmt.pretty({"running": state is not None,
                                   "mode": (state[0][0] if state and state[0] else None),
                                   "models": state[1] if state else []}))
            return
        if state is None:
            o.note("the router is not running. Start it with: halo start")
            return
        o.line(state[0][0] if state[0] else "idle")
        return
    if state is None:
        raise o.die("the router is not running. Start it with: halo start")
    want = args[0]
    slots = mode_slots(h, want)
    if not slots:
        raise o.die("no downloaded %s slot to load" % ("chat" if want == "text" else want))
    if state[0] and state[0] != [want]:
        o.note("leaving %s mode: its models unload first" % " and ".join(state[0]))
    if want in S.GEN_KINDS:
        from . import gen
        from .studio import load_comfy
        try:
            engines = {gen.choose_engine(h, s, {}) for s in slots}
        except gen.GenError as e:
            raise o.die(str(e)) from None
        if engines == {"comfyui"}:
            # halo image and video run on ComfyUI here: load that.
            o.say("Loading ComfyUI (it runs %s here)" % want)
            load_comfy(h)
            if not h.json:
                o.ok("%s mode (ComfyUI)" % want)
            return
    for s in slots:
        cmd_load(h, [s])
    if not h.json:
        o.ok("%s mode" % want)
