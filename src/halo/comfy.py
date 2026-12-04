"""halo image and halo video on ComfyUI (the studio's engine), when it is
installed and knows the slot's model.

Measured on this machine at full power, ComfyUI on ROCm runs halo's models
much faster than stable-diffusion.cpp on Vulkan: a 1024x1024 MiniMax-H3
picture in 11 s against 19 s, a 5 s HyperFlow clip in 2.8 minutes against
5.8. So gen.py sends jobs here, and keeps stable-diffusion.cpp for models
and options ComfyUI is not set up for (HALO_GEN_BACKEND chooses).

The request is the same sd-server job body gen.build_body makes; it is
turned into a ComfyUI workflow, run through the router (/upstream/comfyui,
which loads ComfyUI and unloads the other modes), and the result comes back
as a job document of the shape gen.save already writes, so files, sidecars
and naming are the same whichever engine made them.
"""

from __future__ import annotations

import base64
import os
import random
import time
from collections.abc import Callable
from typing import Any

from . import slots as S
from . import studio
from .context import Halo

# Catalog models with a ComfyUI workflow here, and their kind.
MODELS = {"minimax-h3-image": "image", "hyperflow-h3-flash": "video"}
API = "/upstream/%s" % studio.ROUTER_KEY


class Unsupported(Exception):
    """A request this backend has no workflow for (stable-diffusion.cpp takes it)."""


# -- which engine -------------------------------------------------------------------------

def unsupported(h: Halo, slot: str, body: dict[str, Any]) -> str:
    """Why ComfyUI cannot take this request, or "" when it can."""
    if not studio.comfy_installed(h):
        return "the studio is not installed (halo setup --swarm-only)"
    sel = S.selected_for_slot(h, slot)
    if MODELS.get(sel) != S.slot_kind(h, slot):
        return "halo has no ComfyUI workflow for %s" % sel
    if body.get("ref_images"):
        return "--ref (reference pictures) runs on stable-diffusion.cpp"
    if S.slot_kind(h, slot) == "video" and (body.get("init_image") or body.get("end_image")):
        # MiniMax-H3's frame conditioning reads the pictures with Qwen3-VL's
        # vision tower, which the text-only uncensored encoder does not have.
        return "--image and --end-image on video run on stable-diffusion.cpp"
    if not _parts(h, slot).get("llm"):
        return "the text encoder of %s is not downloaded" % sel
    return ""


def _parts(h: Halo, slot: str) -> dict[str, str]:
    """role -> file name for the slot's parts on disk."""
    path = S.slot_model_path(h, slot) or ""
    pdir = os.path.join(h.model_dir, S.slot_dir_of(h, path))
    out = {}
    for role, _repo, f in S.resolved_parts(h, S.selected_for_slot(h, slot)):
        p = S.part_path(pdir, f)
        if p:
            out[role] = os.path.basename(p)
    return out


def _vae(name: str) -> str:
    """A VAE's name as ComfyUI lists it (studio.link_models' folders)."""
    folder = next((v for k, v in studio.VAE_FOLDER.items() if name.startswith(k)), "")
    return "%s/%s" % (folder, name) if folder else name


def _catalog_flag(h: Halo, slot: str, flag: str, default: float) -> float:
    """A number from the model's sd-server args (--steps 6, --cfg-scale 1.0),
    so both engines use the catalog's settings."""
    args = (S.model_field(h, S.selected_for_slot(h, slot), "args") or "").split()
    try:
        return float(args[args.index(flag) + 1])
    except (ValueError, IndexError):
        return default


# -- workflows ----------------------------------------------------------------------------

def _input_image(h: Halo, data_b64: str, tag: str, keep: list[str]) -> str:
    """A picture from the request, placed in ComfyUI's input folder for
    LoadImage (removed when the job ends)."""
    name = "halo-%s.png" % tag.replace("/", "-")
    d = os.path.join(studio.comfy_dir(h), "input")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "wb") as fh:
        fh.write(base64.b64decode(data_b64))
    keep.append(os.path.join(d, name))
    return name


def _loras(h: Halo, slot: str, body: dict[str, Any], wf: dict[str, Any], model: list[Any]) -> list[Any]:
    """LoRAs chained on the model, from the slot's LoRA folder as linked
    under the studio's Lora/<slot>/."""
    for i, lo in enumerate(body.get("lora") or []):
        node = "lora%d" % i
        wf[node] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": model, "lora_name": "%s/%s" % (S.lora_slot(h, slot), lo["path"]),
            "strength_model": float(lo.get("multiplier", 1.0))}}
        model = [node, 0]
    return model


def image_workflow(h: Halo, slot: str, body: dict[str, Any], seed: int, prefix: str,
                   inputs: list[str]) -> dict[str, Any]:
    parts = _parts(h, slot)
    sp = body.get("sample_params") or {}
    steps = int(sp.get("sample_steps") or _catalog_flag(h, slot, "--steps", 6))
    cfg = float(((sp.get("guidance") or {}).get("txt_cfg")) or _catalog_flag(h, slot, "--cfg-scale", 1.0))
    w, ht = body["width"], body["height"]
    wf: dict[str, Any] = {
        "unet": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": os.path.basename(S.slot_model_path(h, slot))}},
        "clip": {"class_type": "CLIPLoaderGGUF", "inputs": {"clip_name": parts["llm"], "type": "minimax"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": _vae(parts.get("vae", ""))}},
        "pos": {"class_type": "MiniMaxH3ImageConditioning", "inputs": {
            "clip": ["clip", 0], "prompt": body["prompt"], "width": w, "height": ht}},
    }
    if body.get("negative_prompt") and cfg != 1.0:
        wf["neg"] = {"class_type": "MiniMaxH3ImageConditioning", "inputs": {
            "clip": ["clip", 0], "prompt": body["negative_prompt"], "width": w, "height": ht}}
    else:
        wf["neg"] = {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["pos", 0]}}
    latent: list[Any] = ["pos", 1]
    denoise = 1.0
    if body.get("init_image"):
        # halo image --image: start from the picture, --strength of the way.
        wf["init"] = {"class_type": "LoadImage", "inputs": {"image": _input_image(h, body["init_image"], prefix, inputs)}}
        wf["fit"] = {"class_type": "ImageScale", "inputs": {"image": ["init", 0], "upscale_method": "lanczos",
                                                             "width": w, "height": ht, "crop": "center"}}
        wf["enc"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["fit", 0], "vae": ["vae", 0]}}
        latent, denoise = ["enc", 0], float(body.get("strength") or 0.75)
    wf["sample"] = {"class_type": "KSampler", "inputs": {
        "model": _loras(h, slot, body, wf, ["unet", 0]), "seed": seed, "steps": steps, "cfg": cfg,
        "sampler_name": "euler", "scheduler": "simple", "positive": ["pos", 0], "negative": ["neg", 0],
        "latent_image": latent, "denoise": denoise}}
    wf["decode"] = {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}}
    wf["save"] = {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": prefix}}
    return wf


def video_workflow(h: Halo, slot: str, body: dict[str, Any], prefix: str) -> dict[str, Any]:
    """HyperFlow's text to video, as its ComfyUI workflows wire it (a first or
    last frame goes to stable-diffusion.cpp: see unsupported), with the VAE
    decoded in tiles (a whole clip in one
    dispatch runs past the GPU's compute timeout)."""
    parts = _parts(h, slot)
    sp = body.get("sample_params") or {}
    steps = int(sp.get("sample_steps") or 4)
    audio = body.get("audio", True)
    i2v: dict[str, Any] = {"clip": ["clip", 0], "vae": ["vae", 0], "prompt": body["prompt"], "width": body["width"],
                           "height": body["height"], "length": int(body["video_frames"])}
    wf: dict[str, Any] = {
        "unet": {"class_type": "HyperFlowLoader", "inputs": {"unet_name": os.path.basename(S.slot_model_path(h, slot))}},
        "clip": {"class_type": "CLIPLoaderGGUF", "inputs": {"clip_name": parts["llm"], "type": "minimax"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": _vae(parts.get("vae", ""))}},
    }
    model = _loras(h, slot, body, wf, ["unet", 0])
    wf.update({
        "cond": {"class_type": "MiniMaxH3ImageToVideo", "inputs": i2v},
        "sigmas": {"class_type": "HyperFlowSigmas", "inputs": {"model": model, "steps": steps}},
        "sampler": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "noise": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(body["seed"])}},
        "guider": {"class_type": "BasicGuider", "inputs": {"model": model, "conditioning": ["cond", 0]}},
        "sample": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["noise", 0], "guider": ["guider", 0], "sampler": ["sampler", 0], "sigmas": ["sigmas", 0],
            "latent_image": ["cond", 1]}},
        "decode": {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["sample", 0], "vae": ["vae", 0], "tile_size": 512, "overlap": 64, "temporal_size": 64,
            "temporal_overlap": 8}},
    })
    video: dict[str, Any] = {"images": ["decode", 0], "fps": int(body.get("fps") or 24)}
    if audio and parts.get("audio_vae"):
        wf["avae"] = {"class_type": "VAELoader", "inputs": {"vae_name": _vae(parts["audio_vae"])}}
        wf["adecode"] = {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["sample", 0], "vae": ["avae", 0]}}
        video["audio"] = ["adecode", 0]
    wf["video"] = {"class_type": "CreateVideo", "inputs": video}
    wf["save"] = {"class_type": "SaveVideo", "inputs": {"video": ["video", 0], "filename_prefix": prefix,
                                                         "format": "mp4", "codec": "auto"}}
    return wf


# -- running ------------------------------------------------------------------------------

def _outputs(h: Halo, entry: dict[str, Any]) -> list[str]:
    """The files a finished prompt saved, from ComfyUI's history."""
    files = []
    for out in (entry.get("outputs") or {}).values():
        for item in (out.get("images") or []) + (out.get("gifs") or []) + (out.get("videos") or []):
            if not isinstance(item, dict) or item.get("type") != "output":
                continue
            name, sub = str(item.get("filename") or ""), str(item.get("subfolder") or "")
            p = os.path.realpath(os.path.join(studio.root(h), "output", sub, name))
            # Only files inside ComfyUI's output folder.
            if name and p.startswith(os.path.join(os.path.realpath(studio.root(h)), "output", "")):
                files.append(p)
    return files


def _error(entry: dict[str, Any]) -> str:
    for kind, msg in (entry.get("status") or {}).get("messages") or []:
        if kind == "execution_error" and isinstance(msg, dict):
            return "%s: %s" % (msg.get("node_type") or "ComfyUI", str(msg.get("exception_message") or "").strip())
    return "no reason given"


def run(h: Halo, slot: str, body: dict[str, Any], on_progress: Callable[[dict[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None, poll: float = 1.0) -> dict[str, Any]:
    """gen.run on ComfyUI: queue the workflows (one per picture, seed + i as
    halo numbers them), wait, and return a job document gen.save writes."""
    from . import gen
    kind = S.slot_kind(h, slot)
    token = "%d-%d" % (os.getpid(), random.randint(0, 2**31))
    prefix = "halo/%s" % token
    inputs: list[str] = []
    n = int(body.get("batch_count") or 1) if kind == "image" else 1
    try:
        wfs = [image_workflow(h, slot, body, body["seed"] + i, "%s-%d" % (prefix, i), inputs) for i in range(n)] \
            if kind == "image" else [video_workflow(h, slot, body, prefix)]
    except KeyError as e:
        raise gen.GenError("a part of %s is missing for ComfyUI (%s)" % (S.selected_for_slot(h, slot), e)) from None
    started = time.monotonic()
    ids: list[str] = []
    key = studio.ROUTER_KEY

    def doc(state: str, done: int = 0) -> dict[str, Any]:
        return {"status": state, "progress": {"stage": "%s %d/%d" % (state, done, len(wfs)) if len(wfs) > 1 else state,
                                              "elapsed_ms": (time.monotonic() - started) * 1000}}

    files: list[str] = []
    try:
        with gen.keep_busy(key, token):
            # The first request loads ComfyUI (after unloading the other modes).
            for wf in wfs:
                ids.append(_queue(h, wf))
            while True:
                gen.mark_busy(key, token)
                if should_cancel and should_cancel():
                    raise gen.GenError("cancelled")
                if gen.loaded_key(h, key) is False:
                    raise gen.GenError("lost the job: a request for a model of another mode unloaded ComfyUI. "
                                       "Try again when nothing else needs the GPU")
                done = []
                for i in ids:
                    hist = gen._call(h, "GET", "%s/history/%s" % (API, i), timeout=60)
                    if isinstance(hist.get(i), dict):
                        done.append(hist[i])
                for entry in done:
                    if (entry.get("status") or {}).get("status_str") == "error":
                        raise gen.GenError("generation failed: %s" % _error(entry))
                if on_progress:
                    on_progress(doc("running", len(done)))
                if len(done) == len(ids):
                    for entry in done:
                        files += _outputs(h, entry)
                    break
                time.sleep(poll)
        if len(files) != n:
            raise gen.GenError("the job finished without usable output")
        datas = []
        for f in files:
            with open(f, "rb") as fh:
                datas.append(fh.read())
        res: dict[str, Any] = {"output_format": "mp4" if kind == "video" else "png"}
        job = doc("completed", len(ids))
        job["result"], job["_data"] = res, datas
        return job
    except BaseException:
        for i in ids:
            _cancel(h, i)
        raise
    finally:
        for f in files + inputs:
            try:
                os.unlink(f)
            except OSError:
                pass


def _queue(h: Halo, wf: dict[str, Any]) -> str:
    from . import gen
    doc = gen._call(h, "POST", "%s/prompt" % API, {"prompt": wf}, timeout=1800)
    pid = doc.get("prompt_id")
    if not gen.valid_job_id(pid):
        err = doc.get("error") or doc.get("node_errors")
        raise gen.GenError("ComfyUI refused the workflow: %s" % (str(err)[:400] or "no reason given"))
    return pid


def _cancel(h: Halo, pid: str) -> None:
    from . import gen
    if gen.loaded_key(h, studio.ROUTER_KEY) is False:
        return
    for path, body in (("%s/queue" % API, {"delete": [pid]}), ("%s/interrupt" % API, {"prompt_id": pid})):
        try:
            gen._call(h, "POST", path, body, timeout=30)
        except gen.GenError:
            pass
