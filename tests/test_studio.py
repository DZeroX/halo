#!/usr/bin/env python3
"""The image and video studio (SwarmUI on ComfyUI), without installing it:
the router entry and mode, the model links SwarmUI and ComfyUI share, the
HyperFlow workflows, SwarmUI's own files and its unit. Everything happens in
a sandbox; nothing is downloaded and no GPU is used.

  python3 tests/test_studio.py
"""

import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "src"))

passed = failed = 0


def t(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("  PASS  %s" % name)
    else:
        failed += 1
        print("  FAIL  %s  %s" % (name, detail))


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


sb = tempfile.mkdtemp(prefix="halo-studio.")
isolate_systemd(sb)
for var in [v for v in os.environ if v.startswith("HALO_")]:
    os.environ.pop(var)
os.environ.update({"HOME": sb + "/home", "XDG_CONFIG_HOME": sb + "/cfg", "XDG_DATA_HOME": sb + "/data",
                   "HALO_GTT_GIB": "112", "HALO_THREADS": "16", "HALO_PORT": "18999"})
cfg, data = sb + "/cfg/halo", sb + "/data/halo"
models = data + "/models"


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


try:
    from halo import studio
    from halo.context import Halo
    from halo.swapconfig import render

    # Image and video slots with MiniMax-H3 models and their parts on disk,
    # as halo models pull leaves them.
    os.makedirs(cfg, exist_ok=True)
    # The shipped catalog plus the dropped models tests still use as examples.
    _cat = json.load(open(os.path.join(REPO, "models.json")))
    _cat["models"] += json.load(open(os.path.join(REPO, "tests", "fixtures", "catalog-extra.json")))["models"]
    with open(cfg + "/models.json", "w") as _fh:
        json.dump(_cat, _fh, indent=2)
    # Slots you add live in models.user.json, as halo slots add writes them.
    write(cfg + "/models.user.json", json.dumps({"slots": {
        "image": {"purpose": "images", "default": "none", "group": "aux", "kind": "image"},
        "video": {"purpose": "video", "default": "none", "group": "aux", "kind": "video"}}}))
    write(cfg + "/slots.conf", 'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"\n'
          'SLOT_image="minimax-h3-image"\nSLOT_video="hyperflow-h3-flash"\n')
    enc = "qwen3-vl-32b-ultra-heretic-minimax-h3-q6_k.gguf"
    files = {"image": ["minimax_h3_image_pruned-Q8_0.gguf", enc, "vae/minimax_h3_image_vae_fp16.safetensors"],
             "video": ["fl2va_gguf/minimax_h3_fl2va_hyperflow_flash_14b-Q8_0.gguf", enc,
                       "vae/minimax_h3_video_vae_fp16.safetensors", "vae/minimax_h3_audio_vae_fp32.safetensors"]}
    for slot, fs in files.items():
        for f in fs:
            write("%s/%s/%s" % (models, slot, f), "x")
    resolved = {
        "minimax-h3-image": {"quant": "Q8_0", "bytes": 1, "files": [files["image"][0]], "parts": [
            {"role": "llm", "repo": "r", "file": enc}, {"role": "vae", "repo": "r", "file": files["image"][2]}]},
        "hyperflow-h3-flash": {"quant": "Q8_0", "bytes": 1, "files": [files["video"][0]], "parts": [
            {"role": "llm", "repo": "r", "file": enc}, {"role": "vae", "repo": "r", "file": files["video"][2]},
            {"role": "audio_vae", "repo": "r", "file": files["video"][3]}]},
        "qwen3.6-35b": {"quant": "Q5", "bytes": 1, "files": ["q.gguf"]}}
    write(cfg + "/resolved.json", json.dumps(resolved))
    write(models + "/coder/q.gguf", "x")
    os.makedirs(data + "/loras/image", exist_ok=True)

    h = Halo({})
    t("the sandbox has an image and a video slot", {"image", "video"} <= set(h.slots), h.slots)

    # 1. Not installed: the router config has no ComfyUI.
    t("no studio, no comfyui entry", '"comfyui"' not in render(Halo({})))

    # 2. Installed (a ComfyUI checkout and its venv): one more mode.
    write(data + "/studio/ComfyUI/main.py")
    write(data + "/studio/venv/bin/python", "#!/bin/sh\n")
    os.chmod(data + "/studio/venv/bin/python", 0o755)
    h = Halo({})
    t("comfy_installed sees it", studio.comfy_installed(h))
    yaml = render(h)
    t("the router runs ComfyUI", '  "comfyui":\n' in yaml and "/studio/ComfyUI/main.py'" in yaml, yaml[-1500:])
    t("on its fixed port, loopback only", "--listen 127.0.0.1\n      --port 8188\n" in yaml
      and 'proxy: "http://127.0.0.1:8188"' in yaml)
    t("with no idle timeout (SwarmUI bypasses the router)", '"comfyui":' in yaml
      and yaml.split('"comfyui":', 1)[1].split("\n  \"", 1)[0].count("ttl: 0") == 1)
    t("a mode of its own", 'studio: "' in yaml, yaml[yaml.find("sets:"):])
    t("and among what unload-heavy frees", '"comfyui"' in [ln for ln in yaml.splitlines() if "# heavy:" in ln][0])
    os.environ["HALO_COMFY_PORT"] = "9188"
    yaml = render(Halo({}))
    t("HALO_COMFY_PORT moves it", "--port 9188\n" in yaml and "127.0.0.1:9188" in yaml)
    os.environ.pop("HALO_COMFY_PORT")

    # 3. The shared model folders.
    h = Halo({})
    linked = studio.link_models(h)
    sm = data + "/studio/models"
    t("both diffusion models linked", sorted(linked) == sorted(
        [os.path.basename(files["image"][0]), os.path.basename(files["video"][0])]), linked)
    t("links, not copies", os.path.islink(sm + "/diffusion_models/" + os.path.basename(files["image"][0])))
    t("the encoder under its own name", os.path.islink(sm + "/text_encoders/" + enc))
    alias = sm + "/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
    t("and under the name SwarmUI asks for (so it downloads nothing)",
      os.path.islink(alias) and os.path.realpath(alias) == os.path.realpath(models + "/image/" + enc))
    t("VAEs where SwarmUI looks", all(os.path.islink(sm + "/VAE/MiniMaxH3/" + n) for n in (
        "minimax_h3_image_vae_fp16.safetensors", "minimax_h3_video_vae_fp16.safetensors",
        "minimax_h3_audio_vae_fp32.safetensors")))
    side = sm + "/diffusion_models/minimax_h3_image_pruned-Q8_0.swarm.json"
    t("the image model is classified for SwarmUI", os.path.isfile(side)
      and json.load(open(side)).get("modelspec.architecture") == "minimax-h3-image")
    t("HyperFlow is not (it runs from the ComfyUI workflows)",
      not os.path.exists(sm + "/diffusion_models/minimax_h3_fl2va_hyperflow_flash_14b-Q8_0.swarm.json"))
    t("LoRA folders linked per slot", os.path.islink(sm + "/Lora/image"))
    # A slot that changes leaves nothing behind; a file you put there stays.
    write(sm + "/diffusion_models/mine.safetensors", "keep")
    write(cfg + "/slots.conf", 'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"\n'
          'SLOT_image="minimax-h3-image"\nSLOT_video="none"\n')
    studio.link_models(Halo({}))
    t("an emptied slot's links go", not os.path.lexists(sm + "/diffusion_models/" + os.path.basename(files["video"][0]))
      and not os.path.lexists(sm + "/VAE/MiniMaxH3/minimax_h3_audio_vae_fp32.safetensors"))
    t("a file that is not halo's link stays", os.path.isfile(sm + "/diffusion_models/mine.safetensors"))
    t("the weights themselves are untouched", os.path.isfile(models + "/video/" + files["video"][0]))

    # 4. ComfyUI's model paths agree with SwarmUI's folders.
    studio.write_model_paths(h)
    paths = open(data + "/studio/extra_model_paths.yaml").read()
    t("ComfyUI reads the shared folders", json.dumps(sm) in paths and "diffusion_models: diffusion_models" in paths
      and "vae: VAE" in paths and "text_encoders: text_encoders" in paths, paths)

    # 5. HyperFlow's workflows, pointed at halo's files.
    write(cfg + "/slots.conf", 'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"\n'
          'SLOT_image="minimax-h3-image"\nSLOT_video="hyperflow-h3-flash"\n')
    ex = data + "/studio/hyperflow-h3-flash/integrations/ComfyUI-HyperFlow-Flash/example_workflows"
    wf = {"nodes": [{"type": "HyperFlowLoader", "widgets_values": ["minimax_h3_fl2va_hyperflow_flash_14b-Q4_K_M.gguf", "auto"]},
                    {"type": "CLIPLoader", "widgets_values": ["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "minimax", "default"]},
                    {"type": "VAELoader", "widgets_values": ["minimax_h3_video_vae_fp16.safetensors"]},
                    {"type": "HyperFlowSigmas", "widgets_values": [6]}]}
    write(ex + "/hyperflow_t2v.json", json.dumps(wf))
    written = studio.write_workflows(Halo({}))
    out = json.load(open(data + "/studio/ComfyUI/user/default/workflows/halo/hyperflow_t2v.json"))
    vals = {n["type"]: n["widgets_values"] for n in out["nodes"]}
    t("a workflow per HyperFlow example found", written == ["hyperflow_t2v.json"], written)
    t("it loads halo's Q8 model", vals["HyperFlowLoader"][0] == "minimax_h3_fl2va_hyperflow_flash_14b-Q8_0.gguf")
    t("the VAE from SwarmUI's folder", vals["VAELoader"][0] == "MiniMaxH3/minimax_h3_video_vae_fp16.safetensors")
    t("at halo's 4 steps", vals["HyperFlowSigmas"][0] == 4)

    # 6. SwarmUI's files: settings once, the backend every time.
    os.makedirs(data + "/studio/SwarmUI", exist_ok=True)
    studio.write_swarm_files(Halo({}))
    settings = open(data + "/studio/SwarmUI/Data/Settings.fds").read()
    t("no install wizard, no update checks", "IsInstalled: true" in settings and "CheckForUpdates: false" in settings)
    t("models from the shared folders", "    ModelRoot: %s\n" % sm in settings
      and "SDModelFolder: diffusion_models" in settings)
    t("pictures to ~/Pictures/halo/swarmui", "OutputPath: %s/home/Pictures/halo/swarmui" % sb in settings, settings)
    write(data + "/studio/SwarmUI/Data/Settings.fds", settings + "Theme: mine\n")
    os.environ["HALO_COMFY_PORT"] = "9188"
    studio.write_swarm_files(Halo({}))
    os.environ.pop("HALO_COMFY_PORT")
    t("your SwarmUI settings are kept", "Theme: mine" in open(data + "/studio/SwarmUI/Data/Settings.fds").read())
    backends = open(data + "/studio/SwarmUI/Data/Backends.fds").read()
    t("the backend follows HALO_COMFY_PORT", "type: comfyui_api" in backends
      and "Address: http://127.0.0.1:9188" in backends and "AllowIdle: true" in backends, backends)

    # 7. SwarmUI's unit: loopback, the private .NET, no start at login.
    unit = studio.swarm_unit(Halo({}))
    t("the unit runs SwarmUI on loopback", "--host 127.0.0.1 --port 7801" in unit and "SwarmUI.dll" in unit)
    t("with the private .NET", "Environment=DOTNET_ROOT=%s/studio/dotnet" % data in unit)
    t("and is not started at login", "[Install]" not in unit)
    os.environ["HALO_SWARM_PORT"] = "7999"
    t("HALO_SWARM_PORT moves it", "--port 7999" in studio.swarm_unit(Halo({}))
      and studio.swarm_url(Halo({})) == "http://127.0.0.1:7999")
    os.environ.pop("HALO_SWARM_PORT")

    # 8. A pinned checkout: a fresh clone at the tested commit, moved to a
    # new pin on the next setup, and a folder that is not its clone refused.
    import subprocess

    from halo import upstream
    src = sb + "/upstream-src"
    os.makedirs(src)
    g = ["git", "-C", src, "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", src], check=True)
    commits = []
    for i in range(2):
        write(src + "/f", str(i))
        subprocess.run(g + ["add", "f"], check=True)
        subprocess.run(g + ["commit", "-q", "-m", str(i)], check=True)
        commits.append(subprocess.run(g + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip())
    subprocess.run(g + ["config", "uploadpack.allowReachableSHA1InWant", "true"], check=True)
    h = Halo({})
    pins = {"ComfyUI": {"repo": "file://" + src, "commit": commits[0]}}
    upstream.shipped = lambda _h: pins
    dest = sb + "/clone"
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        studio._git_pinned(h, "ComfyUI", dest)
    head = lambda: subprocess.run(["git", "-C", dest, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    t("a fresh clone is at the tested commit", head() == commits[0], head())
    t("and recorded as installed", upstream.installed(h).get("ComfyUI", {}).get("commit") == commits[0])
    pins["ComfyUI"]["commit"] = commits[1]
    with contextlib.redirect_stdout(io.StringIO()):
        studio._git_pinned(h, "ComfyUI", dest)
    t("a new pin moves it", head() == commits[1], head())
    other = sb + "/notaclone"
    write(other + "/something", "x")
    try:
        studio._git_pinned(h, "ComfyUI", other)
        refused = False
    except studio.StudioFailed:
        refused = True
    t("a folder with other files is refused, not overwritten", refused and os.path.isfile(other + "/something"))

    # 9. halo image and video on ComfyUI, through a fake router that answers
    # like ComfyUI behind /upstream/comfyui: it records each workflow and
    # "renders" a file into the studio's output folder.
    import http.server
    import threading

    from halo import gen
    upstream.shipped = lambda _h: {}
    seen, fail = [], {"next": False}

    class Fake(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, obj, status=200):
            b = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path == "/running":
                return self.send({"running": [{"model": "comfyui", "state": "ready"}]})
            pid = self.path.rsplit("/", 1)[-1]
            wf = next((w for p, w in seen if p == pid), None)
            if wf is None:
                return self.send({})
            if fail["next"]:
                return self.send({pid: {"status": {"status_str": "error", "messages": [
                    ["execution_error", {"node_type": "KSampler", "exception_message": "out of memory"}]]}}})
            save = next(n for n in wf.values() if n["class_type"] in ("SaveImage", "SaveVideo"))
            sub, base = save["inputs"]["filename_prefix"].rsplit("/", 1)
            name = "%s_00001_.%s" % (base, "png" if save["class_type"] == "SaveImage" else "mp4")
            write("%s/studio/output/%s/%s" % (data, sub, name), "media-" + pid)
            self.send({pid: {"status": {"status_str": "success"},
                             "outputs": {"save": {"images": [{"filename": name, "subfolder": sub, "type": "output"}]}}}})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path.endswith("/prompt"):
                pid = "p%d" % len(seen)
                seen.append((pid, body["prompt"]))
                return self.send({"prompt_id": pid})
            self.send({})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.environ["HALO_PORT"] = str(srv.server_address[1])
    write(cfg + "/slots.conf", 'SLOT_coder="qwen3.6-35b"\nSLOT_fast="qwen3.6-35b"\nSLOT_reason="qwen3.6-35b"\n'
          'SLOT_image="minimax-h3-image"\nSLOT_video="hyperflow-h3-flash"\n')
    out = sb + "/out"
    os.makedirs(out)
    h = Halo({})
    res = gen.generate(h, "image", {"prompt": "a fox", "seed": 10, "n": 2}, out=out)
    t("a picture runs on ComfyUI when the studio has its model", res["engine"] == "ComfyUI", res)
    t("one workflow per picture, seeds counted on", [w["sample"]["inputs"]["seed"] for _p, w in seen] == [10, 11])
    wf = seen[0][1]
    t("the catalog's steps and guidance", wf["sample"]["inputs"]["steps"] == 6 and wf["sample"]["inputs"]["cfg"] == 1.0)
    t("halo's GGUF files, the uncensored encoder by its own name",
      wf["unet"]["inputs"]["unet_name"] == "minimax_h3_image_pruned-Q8_0.gguf"
      and wf["clip"]["inputs"]["clip_name"] == enc and wf["clip"]["class_type"] == "CLIPLoaderGGUF")
    t("the VAE from the shared folder", wf["vae"]["inputs"]["vae_name"] == "MiniMaxH3/minimax_h3_image_vae_fp16.safetensors")
    t("saved as halo saves, with sidecars naming the engine", len(res["files"]) == 2 and all(
        json.load(open(os.path.splitext(f)[0] + ".json"))["engine"] == "ComfyUI" for f in res["files"]))
    t("the file holds ComfyUI's output", open(res["files"][1]).read() == "media-p1")
    t("ComfyUI's copies are removed", not any(files for _d, _s, files in os.walk(data + "/studio/output")))

    seen.clear()
    pic = sb + "/start.png"
    write(pic, "png")
    res = gen.generate(h, "image", {"prompt": "a fox", "seed": 1, "image": pic, "strength": 0.5}, out=out)
    wf = seen[0][1]
    t("--image starts from the picture at --strength", wf["sample"]["inputs"]["denoise"] == 0.5
      and wf["sample"]["inputs"]["latent_image"] == ["enc", 0] and wf["init"]["class_type"] == "LoadImage")
    t("and the copy for ComfyUI is cleaned up", not os.path.exists(
        "%s/studio/ComfyUI/input/%s" % (data, wf["init"]["inputs"]["image"])))

    seen.clear()
    res = gen.generate(h, "video", {"prompt": "waves", "seed": 3, "frames": 121}, out=out)
    wf = seen[0][1]
    t("a clip runs HyperFlow's workflow", res["engine"] == "ComfyUI" and wf["unet"]["class_type"] == "HyperFlowLoader"
      and wf["sigmas"]["inputs"]["steps"] == 4)
    t("decoded in tiles (no GPU timeout), with sound", wf["decode"]["class_type"] == "VAEDecodeTiled"
      and "audio" in wf["video"]["inputs"])
    t("saved as MP4", res["files"][0].endswith(".mp4"), res["files"])
    seen.clear()
    res = gen.generate(h, "video", {"prompt": "waves", "seed": 3, "audio": False}, out=out + "/quiet.mp4")
    wf = seen[0][1]
    t("--no-audio leaves the sound out", "audio" not in wf["video"]["inputs"] and "adecode" not in wf)
    t("and is still an MP4 (-o x.mp4 is accepted)", res["files"] == [out + "/quiet.mp4"], res["files"])
    vbody = gen.build_body(h, "video", {"prompt": "waves", "image": pic})
    t("a first frame (it needs the encoder's vision part) goes to stable-diffusion.cpp",
      gen.choose_engine(h, "video", vbody) == "sdcpp")

    fail["next"] = True
    try:
        gen.generate(h, "image", {"prompt": "a fox", "seed": 1}, out=out)
        why = ""
    except gen.GenError as e:
        why = str(e)
    fail["next"] = False
    t("a failed prompt says why", "KSampler: out of memory" in why, why)

    # Which engine: HALO_GEN_BACKEND, and what ComfyUI has no workflow for.
    body = gen.build_body(h, "image", {"prompt": "x"})
    t("auto takes ComfyUI here", gen.choose_engine(Halo({}), "image", dict(body)) == "comfyui")
    os.environ["HALO_GEN_BACKEND"] = "sdcpp"
    t("HALO_GEN_BACKEND=sdcpp keeps stable-diffusion.cpp", gen.choose_engine(Halo({}), "image", dict(body)) == "sdcpp")
    os.environ["HALO_GEN_BACKEND"] = "auto"
    t("--ref goes to stable-diffusion.cpp", gen.choose_engine(Halo({}), "image", dict(body, ref_images=["x"])) == "sdcpp")
    os.unlink(data + "/studio/ComfyUI/main.py")
    t("without the studio, stable-diffusion.cpp", gen.choose_engine(Halo({}), "image", dict(body)) == "sdcpp")
    os.environ["HALO_GEN_BACKEND"] = "comfyui"
    try:
        gen.choose_engine(Halo({}), "image", dict(body))
        refused = False
    except gen.GenError:
        refused = True
    t("HALO_GEN_BACKEND=comfyui without the studio is an error", refused)
    os.environ.pop("HALO_GEN_BACKEND")
    srv.shutdown()
finally:
    shutil.rmtree(sb, ignore_errors=True)

print()
print("passed=%d failed=%d" % (passed, failed))
sys.exit(1 if failed else 0)
