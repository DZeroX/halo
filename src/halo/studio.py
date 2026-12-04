"""The image and video studio: SwarmUI on ComfyUI, for working by hand.

halo's own image and video path (`halo image`, `halo video`, the app's tabs,
MCP) stays on stable-diffusion.cpp, which is faster on this machine. The
studio adds the interactive side: SwarmUI's Generate tab for pictures, and
the ComfyUI workflow editor inside it for video and anything else (editing,
inpainting, upscaling, control).

Everything lives under ~/.local/share/halo/studio:

  ComfyUI/           the engine, at the tested commit, run by the router
  venv/              its Python, with AMD's ROCm PyTorch for gfx1151
  hyperflow-h3-flash/  HyperFlow's ComfyUI node and workflows
  SwarmUI/           the web UI, built with the .NET below
  dotnet/            a private .NET SDK (SwarmUI is a .NET app)
  models/            links to halo's own weights, laid out the way SwarmUI and
                     ComfyUI look for them; nothing is copied
  output/            ComfyUI's own output (SwarmUI saves to ~/Pictures/halo/swarmui)

ComfyUI is an entry in the router config, so it is one more exclusive mode
(asking for a text, image or video model unloads it, and opening the studio
unloads them). SwarmUI talks to it on a fixed port: it cannot send the
router's API key. SwarmUI itself is a small web server (no GPU memory), run
as its own user unit, halo-swarm.service.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from typing import Any

from . import gen, router, upstream
from . import slots as S
from .context import Halo

ROUTER_KEY = "comfyui"
SWARM_UNIT = "halo-swarm.service"

# SwarmUI's names for the MiniMax-H3 parts (its CommonModels and its MiniMax
# text-encoder lookup). Linking halo's files under these names makes SwarmUI
# use them instead of downloading Comfy-Org's: for the text encoder that
# matters, as halo's is the uncensored build. halo_nodes.py lets ComfyUI's
# plain CLIPLoader read the GGUF behind the .safetensors name.
ENCODER_ALIASES = {"qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"}
VAE_FOLDER = {"minimax_h3_": "MiniMaxH3"}
# SwarmUI model classes for catalog models whose GGUF it cannot classify
# itself (written as <model>.swarm.json beside the link). HyperFlow is left
# out on purpose: its GGUF needs HyperFlow's own loader and sigmas, which
# only the workflows in the ComfyUI tab use.
SWARM_ARCH = {"minimax-h3-image": "minimax-h3-image"}
# HyperFlow's example workflows, adapted to halo's files, for the ComfyUI tab.
HYPERFLOW_WORKFLOWS = ("hyperflow_t2v.json", "hyperflow_i2v.json", "hyperflow_flf2v.json")


class StudioFailed(Exception):
    pass


# -- where things are ---------------------------------------------------------------------

def root(h: Halo) -> str:
    return os.path.join(h.data_dir, "studio")


def comfy_dir(h: Halo) -> str:
    return os.path.join(root(h), "ComfyUI")


def venv_python(h: Halo) -> str:
    return os.path.join(root(h), "venv", "bin", "python")


def swarm_dir(h: Halo) -> str:
    return os.path.join(root(h), "SwarmUI")


def swarm_dll(h: Halo) -> str:
    return os.path.join(swarm_dir(h), "src", "bin", "live_release", "SwarmUI.dll")


def dotnet(h: Halo) -> str:
    return os.path.join(root(h), "dotnet", "dotnet")


def models_dir(h: Halo) -> str:
    return os.path.join(root(h), "models")


def model_paths_file(h: Halo) -> str:
    return os.path.join(root(h), "extra_model_paths.yaml")


def swarm_output(h: Halo) -> str:
    return os.path.join(gen.output_dir(h, "image"), "swarmui")


def comfy_port(h: Halo) -> str:
    return h.var("HALO_COMFY_PORT", "8188")


def swarm_port(h: Halo) -> str:
    return h.var("HALO_SWARM_PORT", "7801")


def swarm_url(h: Halo) -> str:
    return "http://127.0.0.1:%s" % swarm_port(h)


def comfy_installed(h: Halo) -> bool:
    return os.path.isfile(os.path.join(comfy_dir(h), "main.py")) and os.access(venv_python(h), os.X_OK)


def swarm_installed(h: Halo) -> bool:
    return os.path.isfile(swarm_dll(h)) and os.access(dotnet(h), os.X_OK)


# -- the router entry ---------------------------------------------------------------------

def router_entry(h: Halo) -> str:
    """ComfyUI as a router process. A fixed port (SwarmUI connects to it
    directly) and no idle timeout: SwarmUI's requests do not pass through the
    router, so it could not tell ComfyUI is in use. It unloads when another
    mode is asked for, or with halo swarm stop."""
    p = comfy_port(h)
    return "".join([
        '  "%s":\n' % ROUTER_KEY,
        "    cmd: >\n",
        "      '%s'\n" % S.sq(venv_python(h)),
        "      '%s'\n" % S.sq(os.path.join(comfy_dir(h), "main.py")),
        "      --extra-model-paths-config '%s'\n" % S.sq(model_paths_file(h)),
        "      --output-directory '%s'\n" % S.sq(os.path.join(root(h), "output")),
        # Unified memory: keeping everything on the GPU saves the copies;
        # memory-mapped loading of large files is slow on ROCm.
        "      --gpu-only\n",
        "      --disable-mmap\n",
        "      --disable-auto-launch\n",
        "      --listen 127.0.0.1\n",
        "      --port %s\n" % p,
        '    proxy: "http://127.0.0.1:%s"\n' % p,
        '    checkEndpoint: "/system_stats"\n',
        "    ttl: 0\n",
    ])


# -- models -------------------------------------------------------------------------------

def _link(target: str, link: str) -> None:
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.symlink(target, link)


def link_models(h: Halo) -> list[str]:
    """Lay halo's image and video weights out for SwarmUI and ComfyUI, as
    links (rebuilt each time, so a changed slot or a removed model leaves
    nothing behind). Returns the diffusion models linked."""
    d = models_dir(h)
    # Only what halo put there goes: links and the .swarm.json files it writes.
    for top, dirs, files in os.walk(d, topdown=False):
        for n in files + dirs:
            p = os.path.join(top, n)
            if os.path.islink(p) or n.endswith(".swarm.json"):
                os.unlink(p)
            elif os.path.isdir(p) and not os.listdir(p):
                os.rmdir(p)
    for sub in ("diffusion_models", "text_encoders", "VAE", "Lora"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    linked: list[str] = []
    for slot in h.slots:
        if S.slot_kind(h, slot) not in S.GEN_KINDS:
            continue
        path = S.slot_model_path(h, slot)
        if path is None:
            continue
        sel = S.selected_for_slot(h, slot)
        name = os.path.basename(path)
        target = os.path.join(d, "diffusion_models", name)
        if not os.path.lexists(target):
            _link(path, target)
            linked.append(name)
            arch = SWARM_ARCH.get(sel)
            if arch:
                with open(os.path.splitext(target)[0] + ".swarm.json", "w") as fh:
                    json.dump({"modelspec.architecture": arch, "modelspec.title": "%s (halo)" % sel}, fh)
        pdir = os.path.join(h.model_dir, S.slot_dir_of(h, path))
        for role, _repo, f in S.resolved_parts(h, sel):
            pp = S.part_path(pdir, f)
            if pp is None:
                continue
            base = os.path.basename(pp)
            if role == "llm":
                for n in (base, ENCODER_ALIASES.get(base)):
                    if n and not os.path.lexists(os.path.join(d, "text_encoders", n)):
                        _link(pp, os.path.join(d, "text_encoders", n))
            elif "vae" in role:
                folder = next((v for k, v in VAE_FOLDER.items() if base.startswith(k)), "")
                link = os.path.join(d, "VAE", folder, base)
                if not os.path.lexists(link):
                    _link(pp, link)
        loras = S.lora_dir(h, slot)
        if os.path.isdir(loras) and not os.path.lexists(os.path.join(d, "Lora", slot)):
            _link(loras, os.path.join(d, "Lora", slot))
    return linked


def write_model_paths(h: Halo) -> None:
    """ComfyUI reads the same folders as SwarmUI (it is told their names, so
    both must agree)."""
    from .files import atomic_write
    d = models_dir(h)
    atomic_write(model_paths_file(h), "\n".join([
        "# Written by halo: the folders ComfyUI shares with SwarmUI (links to halo's weights).",
        "halo:",
        "  base_path: %s" % json.dumps(d),
        "  diffusion_models: diffusion_models",
        "  text_encoders: text_encoders",
        "  clip: text_encoders",
        "  vae: VAE",
        "  loras: Lora",
        ""]), mode=0o644)


def write_workflows(h: Halo) -> list[str]:
    """HyperFlow's ComfyUI workflows, pointed at halo's files and at the 4
    steps halo uses (as good as 6, faster), in ComfyUI's workflow list under
    halo/. Rewritten each time, from HyperFlow's originals."""
    src = os.path.join(root(h), "hyperflow-h3-flash", "integrations", "ComfyUI-HyperFlow-Flash", "example_workflows")
    dest = os.path.join(comfy_dir(h), "user", "default", "workflows", "halo")
    video = [S.slot_model_path(h, s) for s in h.slots if S.slot_kind(h, s) == "video"]
    unet = next((os.path.basename(p) for p in video if p and "hyperflow" in os.path.basename(p)), "")
    written = []
    if not unet or not os.path.isdir(src):
        return written
    os.makedirs(dest, exist_ok=True)
    for name in HYPERFLOW_WORKFLOWS:
        try:
            with open(os.path.join(src, name)) as fh:
                wf = json.load(fh)
        except (OSError, ValueError):
            continue
        groups = [wf.get("nodes") or []] + [g.get("nodes") or [] for g in
                                           (wf.get("definitions") or {}).get("subgraphs") or []]
        for node in (n for g in groups for n in g):
            v = node.get("widgets_values")
            if not isinstance(v, list) or not v:
                continue
            t = node.get("type")
            if t == "HyperFlowLoader":
                v[0] = unet
            elif t == "CLIPLoader" and str(v[0]).startswith("qwen3vl_32b_minimax_h3"):
                v[0] = ENCODER_ALIASES["qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf"]
            elif t == "VAELoader" and str(v[0]).startswith("minimax_h3_"):
                v[0] = "MiniMaxH3/" + str(v[0])
            elif t == "HyperFlowSigmas":
                v[0] = 4
        from .files import atomic_write
        atomic_write(os.path.join(dest, name), json.dumps(wf, indent=1) + "\n", mode=0o644)
        written.append(name)
    return written


# -- SwarmUI's own files ------------------------------------------------------------------

def swarm_settings(h: Halo) -> str:
    """SwarmUI's settings for a halo install: no install wizard, no update
    checks, models from the shared folders, pictures to ~/Pictures/halo."""
    return "\n".join([
        "IsInstalled: true",
        "InstallDate: %s" % time.strftime("%Y-%m-%d"),
        "InstallVersion: halo",
        "LaunchMode: none",
        "Paths:",
        "    ModelRoot: %s" % models_dir(h),
        "    SDModelFolder: diffusion_models",
        "    SDVAEFolder: VAE",
        "    SDLoraFolder: Lora",
        "    SDClipFolder: text_encoders",
        "    OutputPath: %s" % swarm_output(h),
        "    AppendUserNameToOutputPath: false",
        "Maintenance:",
        "    CheckForUpdates: false",
        ""])


def swarm_backends(h: Halo) -> str:
    """One backend: halo's ComfyUI, which may be unloaded (idle) while another
    mode has the GPU."""
    return "\n".join([
        "0:",
        "    type: comfyui_api",
        "    title: halo ComfyUI",
        "    enabled: true",
        "    settings:",
        "        Address: http://127.0.0.1:%s" % comfy_port(h),
        "        AllowIdle: true",
        ""])


def write_swarm_files(h: Halo) -> None:
    """Settings once (SwarmUI keeps what you change in it there), the backend
    every time (its address follows HALO_COMFY_PORT)."""
    from .files import atomic_write
    data = os.path.join(swarm_dir(h), "Data")
    os.makedirs(data, exist_ok=True)
    settings = os.path.join(data, "Settings.fds")
    if not os.path.isfile(settings):
        atomic_write(settings, swarm_settings(h), mode=0o644)
    atomic_write(os.path.join(data, "Backends.fds"), swarm_backends(h), mode=0o644)


def swarm_unit(h: Halo) -> str:
    return f"""[Unit]
Description=halo - SwarmUI, the image and video studio (on halo's ComfyUI)
After={h.service}

[Service]
Type=simple
WorkingDirectory={swarm_dir(h)}
Environment=DOTNET_ROOT={os.path.dirname(dotnet(h))}
Environment=DOTNET_CLI_TELEMETRY_OPTOUT=1
ExecStart="{dotnet(h)}" "{swarm_dll(h)}" --launch_mode none --host 127.0.0.1 --port {swarm_port(h)}
Restart=on-failure
RestartSec=5
"""


def write_unit(h: Halo) -> None:
    from .files import atomic_write
    from .service import systemctl
    atomic_write(os.path.join(h.unit_dir, SWARM_UNIT), swarm_unit(h), mode=0o644)
    systemctl("daemon-reload")


def prepare(h: Halo) -> list[str]:
    """Everything halo keeps in step with the slots before the studio opens."""
    linked = link_models(h)
    write_model_paths(h)
    write_workflows(h)
    if os.path.isdir(swarm_dir(h)):
        write_swarm_files(h)
    return linked


# -- install ------------------------------------------------------------------------------

def _run(argv: list[str], **kw: Any) -> int:
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, **kw).returncode
    except OSError:
        return 127


def _git_pinned(h: Halo, name: str, d: str) -> None:
    """A clone of the pinned repository at the tested commit (fetched again
    when it already exists, so setup also moves it to a newer pin)."""
    from .setup import git, same_repo
    p = upstream.pin(h, name)
    repo, commit = p.get("repo") or "", p.get("commit") or ""
    if not repo or not commit:
        raise StudioFailed("upstream.lock.json has no %s entry" % name)
    if os.path.isdir(os.path.join(d, ".git")):
        if not same_repo(_origin(d), repo):
            raise StudioFailed("%s is a clone of another repository; move it away, then try again" % d)
    elif os.path.lexists(d) and (not os.path.isdir(d) or os.listdir(d)):
        raise StudioFailed("%s exists and is not a clone; move it away, then try again" % d)
    else:
        os.makedirs(d, exist_ok=True)
        # init names the folder itself: git() pins a work tree on -C calls,
        # which init refuses without a git dir.
        if git("init", "-q", d) != 0 or git("-C", d, "remote", "add", "origin", repo) != 0:
            raise StudioFailed("could not start a clone of %s" % name)
    if git("-C", d, "fetch", "-q", "--depth", "1", "origin", commit) != 0 or \
            git("-C", d, "reset", "-q", "--hard", commit) != 0:
        raise StudioFailed("could not fetch %s at the tested commit %s" % (name, commit[:12]))
    upstream.record(h, name, {"commit": commit})
    h.out.ok("%s at the tested commit %s" % (name, commit[:12]))


def _origin(d: str) -> str:
    from .setup import capture
    rc, out = capture(["git", "-C", d, "remote", "get-url", "origin"])
    return out.strip() if rc == 0 else ""


def _pip(h: Halo, *args: str) -> None:
    if _run([venv_python(h), "-m", "pip", "install", "-q", "--disable-pip-version-check", *args]) != 0:
        raise StudioFailed("pip install %s failed" % " ".join(a for a in args if not a.startswith("-"))[:120])


def _link_node(target: str, name: str, h: Halo) -> None:
    link = os.path.join(comfy_dir(h), "custom_nodes", name)
    if os.path.islink(link):
        os.unlink(link)
    if not os.path.lexists(link):
        os.symlink(target, link)


def install_comfy(h: Halo) -> None:
    o = h.out
    o.say("Installing ComfyUI with ROCm PyTorch for gfx1151 (several GB; nothing outside $HOME)")
    os.makedirs(root(h), exist_ok=True)
    _git_pinned(h, "ComfyUI", comfy_dir(h))
    _git_pinned(h, "ComfyUI-GGUF", os.path.join(comfy_dir(h), "custom_nodes", "ComfyUI-GGUF"))
    _git_pinned(h, "hyperflow-h3-flash", os.path.join(root(h), "hyperflow-h3-flash"))
    if not os.access(venv_python(h), os.X_OK):
        py = "/usr/bin/python3" if os.access("/usr/bin/python3", os.X_OK) else shutil.which("python3") or "python3"
        if _run([py, "-m", "venv", os.path.dirname(os.path.dirname(venv_python(h)))]) != 0:
            raise StudioFailed("could not create the Python venv")
    torch = upstream.pin(h, "rocm-pytorch")
    if not torch.get("index") or not torch.get("packages"):
        raise StudioFailed("upstream.lock.json has no rocm-pytorch entry")
    o.note("PyTorch %s from %s" % (" ".join(torch["packages"]), torch["index"]))
    _pip(h, "--index-url", torch["index"], "--extra-index-url", "https://pypi.org/simple", *torch["packages"])
    _pip(h, "-r", os.path.join(comfy_dir(h), "requirements.txt"))
    _pip(h, "-r", os.path.join(comfy_dir(h), "custom_nodes", "ComfyUI-GGUF", "requirements.txt"))
    # SwarmUI's core nodes need OpenCV.
    _pip(h, "opencv-python-headless")
    upstream.record(h, "rocm-pytorch", {"packages": torch["packages"]})
    _link_node(os.path.join(root(h), "hyperflow-h3-flash", "integrations", "ComfyUI-HyperFlow-Flash"),
               "ComfyUI-HyperFlow-Flash", h)
    _link_node(os.path.join(h.home_dir, "comfyui_nodes", "halo_nodes.py"), "halo_nodes.py", h)
    o.ok("ComfyUI installed in %s" % comfy_dir(h))


def install_swarm(h: Halo) -> None:
    o = h.out
    o.say("Installing SwarmUI with a private .NET (about 1 GB)")
    pin = upstream.pin(h, "dotnet")
    if not os.access(dotnet(h), os.X_OK) or pin.get("sdk") not in _dotnet_sdks(h):
        script = os.path.join(root(h), "dotnet-install.sh")
        from .setup import fetch
        try:
            data = fetch(pin.get("script") or "https://dot.net/v1/dotnet-install.sh", timeout=60)
        except OSError as e:
            raise StudioFailed("could not download dotnet-install.sh: %s" % e) from None
        with open(script, "wb") as fh:
            fh.write(data)
        target = os.path.dirname(dotnet(h))
        for extra in (["--channel", pin.get("sdk_channel", "10.0")],
                      ["--channel", pin.get("runtime_channel", "8.0"), "--runtime", "aspnetcore"]):
            if _run(["bash", script, *extra, "--install-dir", target, "--no-path"],
                    stdout=subprocess.DEVNULL) != 0:
                raise StudioFailed("the .NET install failed")
        os.unlink(script)
    _git_pinned(h, "SwarmUI", swarm_dir(h))
    env = dict(os.environ, DOTNET_ROOT=os.path.dirname(dotnet(h)), DOTNET_CLI_TELEMETRY_OPTOUT="1",
               DOTNET_NOLOGO="1")
    out = os.path.dirname(swarm_dll(h))
    if _run([dotnet(h), "build", os.path.join(swarm_dir(h), "src", "SwarmUI.csproj"), "--configuration", "Release",
             "-o", out, "-v", "quiet", "-nologo"], env=env, stdout=subprocess.DEVNULL) != 0:
        raise StudioFailed("SwarmUI did not build")
    # SwarmUI's core ComfyUI nodes, from the same checkout.
    _link_node(os.path.join(swarm_dir(h), "src", "BuiltinExtensions", "ComfyUIBackend", "ExtraNodes",
                            "SwarmComfyCommon"), "SwarmComfyCommon", h)
    write_swarm_files(h)
    write_unit(h)
    o.ok("SwarmUI installed in %s" % swarm_dir(h))


def _dotnet_sdks(h: Halo) -> str:
    try:
        r = subprocess.run([dotnet(h), "--list-sdks"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
        return r.stdout
    except OSError:
        return ""


def setup_studio(h: Halo) -> None:
    """halo setup --with-swarm / --swarm-only."""
    from .swapconfig import write_swap_config
    o = h.out
    for t in ("git", "bash"):
        if not shutil.which(t, path=h.environ.get("PATH")):
            raise o.die("%s is required to install the studio" % t)
    try:
        install_comfy(h)
        install_swarm(h)
    except StudioFailed as e:
        raise o.die(str(e)) from None
    prepare(h)
    write_swap_config(h)
    o.note("Open it with: halo swarm")


# -- halo swarm ---------------------------------------------------------------------------

def _router_running(h: Halo) -> bool:
    return bool(router.get(h, "/running"))


def comfy_loaded(h: Halo, running: str | None = None) -> bool:
    """Whether the router has ComfyUI ready (running: a /running answer
    already in hand)."""
    try:
        doc = json.loads((running if running is not None else router.get(h, "/running")) or "{}")
    except ValueError:
        return False
    return isinstance(doc, dict) and any(isinstance(r, dict) and r.get("model") == ROUTER_KEY and r.get("state") == "ready"
               for r in doc.get("running") or [])


def load_comfy(h: Halo) -> None:
    """Through the router, so the other modes unload first."""
    o = h.out
    try:
        status, _ = router.request(router.router_host(h), int(h.var("HALO_PORT")), "GET",
                                   "/upstream/%s/system_stats" % ROUTER_KEY, router.auth_headers(h), timeout=900)
    except (OSError, ValueError):
        status = 0
    if not 200 <= status < 400:
        raise o.die("ComfyUI did not start. Check: halo logs")


def unload_comfy(h: Halo) -> None:
    try:
        router.request(router.router_host(h), int(h.var("HALO_PORT")), "POST",
                       "/api/models/unload/%s" % ROUTER_KEY, router.auth_headers(h), timeout=30)
    except (OSError, ValueError):
        pass


def _wait_http(url: str, seconds: float) -> bool:
    import urllib.request
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=2):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def status_doc(h: Halo) -> dict[str, Any]:
    from .service import systemctl
    running = router.get(h, "/running")
    return {"comfyui_installed": comfy_installed(h), "swarmui_installed": swarm_installed(h),
            "comfyui_loaded": bool(running) and comfy_loaded(h, running),
            "swarmui_active": systemctl("is-active", "--quiet", SWARM_UNIT) == 0,
            "url": swarm_url(h), "comfyui_port": int(comfy_port(h)), "models": models_dir(h)}


def cmd_swarm(h: Halo, args: list[str]) -> None:
    """status reads; open, start and stop change things, under halo's lock."""
    if args and args[0] == "status":
        return swarm(h, args)
    from .lock import with_lock
    return with_lock(h, swarm, h, args)


def swarm(h: Halo, args: list[str]) -> None:
    from .service import systemctl
    from .swapconfig import write_swap_config
    o = h.out
    # The subcommand may be left out: halo swarm --no-browser opens it.
    sub = args[0] if args and not args[0].startswith("-") else "open"
    rest = args[1:] if args and not args[0].startswith("-") else args
    if sub == "status":
        doc = status_doc(h)
        if h.json:
            from . import jsonfmt
            o.line(jsonfmt.pretty(doc))
            return
        o.line("ComfyUI   %s" % ("loaded" if doc["comfyui_loaded"] else "installed, not loaded"
                                 if doc["comfyui_installed"] else "not installed"))
        o.line("SwarmUI   %s" % ("running at %s" % doc["url"] if doc["swarmui_active"] else "installed, not running"
                                 if doc["swarmui_installed"] else "not installed"))
        return
    if sub not in ("open", "start", "stop"):
        raise o.usage("usage: halo swarm [open|start|stop|status] [--no-browser]")
    unknown = [a for a in rest if a != "--no-browser"]
    if unknown:
        raise o.usage("unknown option: %s  (try: halo help swarm)" % unknown[0])
    o.stream = True
    if sub == "stop":
        systemctl("stop", SWARM_UNIT)
        if _router_running(h):
            unload_comfy(h)
        o.ok("studio stopped; ComfyUI unloaded")
        return
    if not (comfy_installed(h) and swarm_installed(h)):
        raise o.die("the studio is not installed. Install it with: halo setup --swarm-only")
    if not _router_running(h):
        raise o.die("the router is not running. Start it with: halo start")
    linked = prepare(h)
    write_unit(h)
    write_swap_config(h)
    if not linked:
        o.warn("no image or video model is downloaded yet; SwarmUI will have nothing to run")
    o.say("Loading ComfyUI (unloads the text, image and video models)")
    load_comfy(h)
    # After ComfyUI is up: SwarmUI reads which nodes it has when it connects.
    if systemctl("restart", SWARM_UNIT, quiet=False) != 0:
        raise o.die("SwarmUI did not start. Check: journalctl --user -u %s" % SWARM_UNIT)
    if not _wait_http(swarm_url(h), 90):
        raise o.die("SwarmUI did not answer at %s. Check: journalctl --user -u %s" % (swarm_url(h), SWARM_UNIT))
    o.ok("SwarmUI is ready at %s" % swarm_url(h))
    o.note("Pictures: the Generate tab. Video: the Comfy Workflow tab, workflows under halo/.")
    if sub == "open" and "--no-browser" not in rest and not h.json:
        opener = shutil.which("xdg-open", path=h.environ.get("PATH"))
        if opener:
            subprocess.Popen([opener, swarm_url(h)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
