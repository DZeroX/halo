"""halo's ComfyUI patches: let ComfyUI (and SwarmUI on top of it) use the
weights halo downloads for its image and video slots.

halo serves those slots with stable-diffusion.cpp, from GGUF files. ComfyUI
can load GGUF through ComfyUI-GGUF, but four things still stand in the way:

1. The MiniMax-H3 text encoder (Qwen3-VL-32B, cut to 50 layers) is a
   text-only GGUF. ComfyUI recognises that encoder by its vision tower, so it
   took this file for Mistral and failed. It is recognised here by its
   shape: 5120 wide, Qwen's q_norm, exactly 50 layers.
2. Unsloth's MiniMax-H3-Image GGUF lacks the config that Comfy-Org's
   safetensors carry in their metadata (6 output heads and their sigma
   grid). It is supplied here when a MiniMax-H3 image model has none.
3. ComfyUI-GGUF dequantises every weight on every step: 37 s per 1024x1024
   image on this machine against 27 s for bf16. The diffusion model's
   weights are dequantised once and kept (29 s). Weights with a LoRA patched
   on take the normal path, so LoRAs still apply.
4. SwarmUI asks ComfyUI's plain CLIPLoader for the encoder under Comfy-Org's
   file name (halo links that name to the uncensored GGUF, so SwarmUI never
   downloads the stock encoder). A GGUF file asked for that way is handed
   to ComfyUI-GGUF.

Installed by install.sh beside halo (comfyui_nodes/), and by `halo setup --with-swarm`
as a link into ComfyUI's custom_nodes.
It adds no nodes of its own.
"""

import json
import logging
import sys

import comfy.model_detection
import comfy.sd
import folder_paths
import nodes

NODE_CLASS_MAPPINGS = {}
log = logging.getLogger("halo")


def _gguf(module):
    """A module of ComfyUI-GGUF (custom nodes load under their folder name)."""
    for name, m in list(sys.modules.items()):
        if name.endswith("ComfyUI-GGUF." + module) or name.endswith("ComfyUI-GGUF/" + module):
            return m
    return None


def is_gguf(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"GGUF"
    except OSError:
        return False


# -- 1. the text-only MiniMax-H3 encoder --------------------------------------------------

_detect_te = comfy.sd.detect_te_model


def detect_te_model(sd):
    te = _detect_te(sd)
    mistral = {getattr(comfy.sd.TEModel, n, None) for n in ("MISTRAL3_24B", "MISTRAL3_24B_PRUNED_FLUX2")}
    if te in mistral and "model.layers.0.self_attn.q_norm.weight" in sd \
            and "model.layers.49.self_attn.q_proj.weight" in sd and "model.layers.50.self_attn.q_proj.weight" not in sd:
        return comfy.sd.TEModel.QWEN3VL_32B
    return te


comfy.sd.detect_te_model = detect_te_model


# -- 2. the MiniMax-H3-Image config -----------------------------------------------------

# From Comfy-Org/MiniMax-H3-Image's minimax_h3_image_pruned_bf16.safetensors metadata.
H3_IMAGE_CONFIG = {"transformer": {"pdd_steps": 6, "pdd_sigmas": [
    1.0, 0.9675236940383911, 0.8875485062599182, 0.75, 0.5327739119529724, 0.23200887441635132, 0.0]}}
_detect_unet = comfy.model_detection.detect_unet_config


def detect_unet_config(state_dict, key_prefix, metadata=None):
    keys = state_dict.keys()
    if (metadata is None or "config" not in metadata) and f"{key_prefix}video_patch_proj.weight" in keys \
            and f"{key_prefix}condition_proj.weight" in keys \
            and f"{key_prefix}audio_patch_proj.weight" not in keys:
        metadata = dict(metadata or {}, config=json.dumps(H3_IMAGE_CONFIG))
    return _detect_unet(state_dict, key_prefix, metadata=metadata)


comfy.model_detection.detect_unet_config = detect_unet_config


# -- 3. dequantise the diffusion model once ---------------------------------------------

_ops = _gguf("ops")
if _ops is not None:
    _get_weight = _ops.GGMLLayer.get_weight

    def get_weight(self, tensor, dtype):
        if tensor is None or getattr(tensor, "patches", None) or not getattr(self, "_halo_keep", False):
            return _get_weight(self, tensor, dtype)
        kept = getattr(tensor, "_halo_dequant", None)
        if kept is not None and kept.dtype == dtype and kept.device == tensor.device:
            return kept
        weight = _get_weight(self, tensor, dtype)
        try:
            tensor._halo_dequant = weight
        except Exception:
            pass
        return weight

    _ops.GGMLLayer.get_weight = get_weight

    # Only diffusion models keep theirs: a 32B text encoder in bf16 would not
    # fit beside one.
    _load_dm = comfy.sd.load_diffusion_model_state_dict

    def load_diffusion_model_state_dict(*args, **kwargs):
        patcher = _load_dm(*args, **kwargs)
        try:
            for m in patcher.model.modules():
                if isinstance(m, _ops.GGMLLayer):
                    m._halo_keep = True
        except Exception:
            pass
        return patcher

    comfy.sd.load_diffusion_model_state_dict = load_diffusion_model_state_dict
else:
    log.warning("halo: ComfyUI-GGUF is not loaded; GGUF weights are dequantised on every step")


# -- 4. a GGUF encoder asked for by a .safetensors name ------------------------------------

_load_clip = nodes.CLIPLoader.load_clip


def load_clip(self, clip_name, type="stable_diffusion", device="default"):
    path = folder_paths.get_full_path_or_raise("text_encoders", clip_name)
    gguf_nodes, gguf_loader = _gguf("nodes"), _gguf("loader")
    if is_gguf(path) and gguf_nodes is not None and gguf_loader is not None:
        clip_type = getattr(comfy.sd.CLIPType, type.upper(), comfy.sd.CLIPType.STABLE_DIFFUSION)
        loader = gguf_nodes.CLIPLoaderGGUF()
        return (loader.load_patcher([path], clip_type, [gguf_loader.gguf_clip_loader(path)]),)
    return _load_clip(self, clip_name, type, device)


nodes.CLIPLoader.load_clip = load_clip
