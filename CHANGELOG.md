# Changelog

## 3.2 (2026-11-30)

**Tested pins move to the newest upstream (2026-12-17).** llama.cpp
80ca635e reads a 240K context 58% faster on this machine (817 against 517
t/s) and writes 15% faster there (about 44.6 against 38.2 t/s), mostly
from its new Vulkan epilogue fusion; short answers gain a few percent (76.9
against 72.4 t/s on code with MTP, 56.7 against 54.1 raw). MTP at draft 2
stays: draft 3 was 3% faster on code but 5% slower on prose, and Unsloth's
DFlash2 drafter for Qwen4, which this build now runs, was slower at every
draft length. Also llama-swap v284, stable-diffusion.cpp 9496c7b7 (19.2 s
per picture, unchanged), ComfyUI a9d0f809 (the first picture after a load
takes 38 s instead of 54; 11 s warm, unchanged; a 5 s HyperFlow clip 173 s),
SwarmUI de0539df and huggingface_hub 2.8.0. Run `halo update`, then `halo
setup --swarm-only` if you use the studio.

**Qwen4 stays.** Swift-Qwen4 (OS-Software's Heretic build) and the
GSQ-RCO IQ3_S quants of Qwen4 and Swift were measured against the default.
The IQ3_S quants decode 16% faster raw and 5-12% faster with MTP, but are
level at 240K and took longer to answer the same checked tasks; Swift in
UD-Q4_K_XL answered as well (85 against 86 of 90) and 9% faster, too little
to change the default.

**Partial downloads no longer count as progress made.** Since
huggingface_hub 2.0 every download attempt writes a partial file of its own
and starts it empty; nothing is resumed. An interrupted or killed download
(Ctrl-C, the GUI's Cancel, power loss) can leave its partial behind. halo
counted such partials as data already on disk, so the disk-space check
asked for too little, and `--json` progress counted them and other models'
partials too. Now an interrupted or failed pull removes the dead partials its
hf wrote once hf has exited; a pull refuses, naming the pid, while another
process here still writes the same files (an hf that outlived a killed
halo); the space check counts finished files only (and a 1.x
hf's resumable partial when halo cannot tell which hf runs); progress counts
only partials this download writes; and before downloading halo removes this
model's dead partials: any name when it runs its own hf 2.0 or newer, only
the per-attempt `<key>.<etag>.<id>.incomplete` and hub-cache copies
(`<32 hex>.incomplete`) with an hf from PATH. A partial someone may still be
writing is kept: one a process here holds open (an hf can outlive a killed
halo), or one written to in the last ten minutes by the folder's own clock
(a writer this host cannot see, such as another user, a container or
another machine of a shared folder, may be stalled). After a pull, a
finished file's leftovers go whatever their name or age. A rerun still
keeps every file that finished.

**Qwen4 on every chat slot.** `qwen4-35b-abliterated` (SC117's abliterated
Qwen4-35B-A3B in Unsloth's UD-Q4_K_XL, with Qwen's updated MTP layer built
in) is the new default for `fast`, `coder` and `reason`, served by one
process. Five uncensored Qwen4 builds were measured against the previous
defaults on this machine (llama.cpp b13023, served with each slot's
sampling). It decodes 62.8 t/s with MTP at draft 2, 16% slower than
Qwen3.6 Opus on short prompts but 11% faster with 180K in context, and
about twice Inkling 2 Mini's speed. It solved a hard counting puzzle 3/3
(Qwen3.6 0/3, Inkling 3/3) and passed the 180K needle Inkling missed.
`qwen3.6-35b-opus-abliterated` and `inkling2-mini-unbound` stay in the
catalog; `halo models select` brings them back. Run `halo models refresh`
and `halo models pull all` after updating, then `halo restart`.

**halo update points at install.sh.** `halo update` builds upstream only,
so a newer halo or catalog in your checkout waited unnoticed. install.sh now
records the checkout it ran from (`~/.local/share/halo/source`), and `halo
update` and `halo update --check` (`.halo` in `--json`) say when it holds a
catalog, pins, launchers or code not yet installed, with the install.sh to run.

**Tested pins move to what runs here.** llama.cpp 1f48d0c2 (2026-12-11) and
llama-swap v281 serve Qwen4 with MTP on all three chat slots. MTP draft 2
stays: on this build draft 3 was 6% faster on short code answers but slower
on prose, thinking and with 180K in context (37 against 40 t/s writing 500
tokens), and draft 4 slower still. Inkling 2 Mini with DSpark was not re-run
on this commit; the flag is still there.

**huggingface_hub 2.7.0.** The tested pin moves from 2.6.0: its download
path differs only by a request header for Xet files, and partial downloads
keep the names halo's pull progress counts (checked with an interrupted real
download).

**Qwen4 from huihui-ai.** `qwen4-35b-abliterated` now downloads
huihui-ai's abliterated Qwen4-35B-A3B (Unsloth's UD-Q4_K_XL with the MTP
layer) instead of SC117's build: same quant and layout, level with it on
this machine (72.1 t/s with MTP at draft 2, about 40 t/s with 180K in context,
the needle and the counting puzzle). The slot names and the model id stay;
run `halo models refresh`, `halo models pull all` and `halo restart`, then
`halo models clean` removes SC117's files.

**Five models per chat slot.** Each chat slot's menu now offers the five
best uncensored models for this machine, fastest first: `qwen4-35b-abliterated`,
`qwen3.6-35b-opus-abliterated`, `qwen3.6-35b-abliterated`,
`qwen3.6-35b-heretic` and `inkling2-mini-unbound` for `fast` and `coder`
(Inkling answers without thinking on `fast`), and `qwen4-35b-abliterated`,
`qwen3.6-35b-opus-abliterated`, `inkling2-mini-unbound`,
`qwen3.5-122b-heretic` and `qwen3.8-flash-next-abliterated` for `reason`.
Fifteen entries left the catalog: `qwen3.6-35b`, `qwen3-coder-next`, `flint`,
`laguna-s`, `qwen3.8-27b`, `qwen3.8-27b-abliterated`, `devstral-small-2`,
`seed-oss-36b`, `nemotron-3.5-lightning`, `granite-4-small`, `qwen3.5-122b`,
`qwen3.8-flash-next`, `qwen3.8-flash-next-abliterated-unsloth`,
`gemma-4-26b` and `gemma-4-31b`. They were stock (not uncensored) builds, or slower here than
the five kept. A slot still set to one of them shows it as not pulled;
`halo models search` and `halo models add` bring any of them back, and
`halo models forget` frees the disk space of one you have pulled.

**OpenCode replaces Pi.** `halo export pi` and `halo pi-config` are gone;
`halo opencode-config` prints what `halo export opencode` writes. That now
carries everything the Pi config did: each chat slot's real context and a
reply capped at half of it, a reasoning flag that follows the slot's
thinking profile (an Inkling slot thinks unless its profile pins it off),
image input for slots with a vision projector under `HALO_VISION=1`, and
halo's MCP server with a one-hour timeout, so OpenCode can call
`generate_image` and `generate_video` (OpenCode's own default is 5 s). It
merges into `~/.config/opencode/opencode.jsonc` when that is the file you
have, else `opencode.json`, and keeps your other providers, your default
models and any MCP server already named halo. The uninstaller lists
OpenCode's config instead of Pi's, and the app's Integrations page no longer
offers Pi.

**Preload is opt-in.** The router now starts with no model loaded; a model
loads on its first request or with `halo load` (also in the app). The new
`HALO_PRELOAD` setting brings back 3.1's boot preload of both chat models:
`halo config --set HALO_PRELOAD=1`, or the app's Settings.

**Leaner test run.** `tests/test_diff.sh` and its 561 recordings are gone:
they compared the Python port with the bash implementation, which 3.0
deleted, and they covered no feature the other suites miss (the inventory
cites none). `run_all.sh` runs about a third faster, and an output change no
longer means re-recording a hundred files.

**The image and video studio: SwarmUI on ComfyUI.** `halo setup --swarm-only`
(or `--with-swarm`) installs ComfyUI with AMD's ROCm 10.2 PyTorch for gfx1151
and SwarmUI on top of it, all under `~/.local/share/halo/studio` (private
venv and .NET; nothing system-wide), at versions pinned in
`upstream.lock.json`. `halo swarm` opens it: it links your image and video
weights in (nothing is copied), loads ComfyUI through the router as a mode of
its own (the text, image and video models unload first), and starts SwarmUI
at http://127.0.0.1:7801. Pictures come from SwarmUI's Generate tab, with
halo's uncensored text encoder (SwarmUI downloads nothing); video from the
HyperFlow workflows under `halo/` in its Comfy Workflow tab. `halo swarm stop`
frees the GPU again. The app's Images and Video tabs have an Open SwarmUI
button. halo patches ComfyUI to run halo's GGUF weights
(`comfyui_nodes/halo_nodes.py`); without its dequantise-once patch a picture
took 37 s. New settings: `HALO_COMFY_PORT` (8188) and `HALO_SWARM_PORT`
(7801). The uninstaller removes the studio and its unit.

**halo image and halo video run on ComfyUI when the studio is installed.**
Measured at full power, it is faster here: 16 s against 19 s per 1024x1024
MiniMax-H3 picture (11 s when the prompt repeats), 2.8 against 5.8 minutes per
5 s HyperFlow clip. The request, the files, their names and sidecars stay as
before (the sidecar now names the `engine`); clips from ComfyUI are MP4, silent
with `--no-audio`. The app's Images and Video tabs, `halo mode image|video` and
the MCP tools follow. stable-diffusion.cpp still serves models without a
ComfyUI workflow (LTX-2.5), `--ref`, video from `--image`/`--end-image`, and everything with
`HALO_GEN_BACKEND=sdcpp` (`comfyui` insists on ComfyUI; `auto` is the default).
Earlier comparisons that favoured stable-diffusion.cpp were taken while the GPU
was power-capped after several suspends.

**Newest upstream again (2026-12-05).** `upstream.lock.json` pins llama.cpp
7258196 (b13023), llama-swap v279, stable-diffusion.cpp 6f3aac6, whisper.cpp
1978877, huggingface_hub 2.6.0, ComfyUI cc0fe98 and SwarmUI 53370f8, each
built and run here: both chat slots, a picture through stable-diffusion.cpp
(18.9 s) and ComfyUI (16.2 s), a 5 s HyperFlow clip with sound (2.9 minutes),
a SwarmUI picture and a whisper-server transcription. b13023 measures about
2% slower than the build before it on the fast slot (70.2 against 71.7 t/s
tg128). ROCm PyTorch stays at 2.14: torch 2.15 is out, but torchvision 0.29
is still the newest and does not match it. The app's icons move to Lucide
1.88.0; CI uses actions/setup-python v7.1.0 and Forgejo's own upload-artifact
(v4.3.1), since upstream's v4 and later refuse to run on Forgejo.

**Fixes from a project sweep.**
- The download progress counts partial files again: huggingface_hub names a partial download after a hash of the file name, which halo's per-model filter never matched, so a resumed or running pull showed only its finished files.
- An image or video job started in the app keeps its model marked busy while the model loads; before, `halo guard` could unload a model whose cold load took longer than 30 s.
- The app's config.env editor reads `export X=1`, `'quoted'` values and trailing comments as halo does.
- `halo export mcp --write` works from an install path that contains spaces.
- `halo export` reports an error instead of crashing on a non-numeric ctx override.
- `halo apikey` and `halo expose` clear the unit's start limit before restarting, as `halo restart` does.
- `halo unload` reports an error instead of crashing on a malformed router reply.
- `halo mcp` runs the server under the system Python in isolated mode, as the `halo` launcher does.
- The app's speculative-decoding dialog offers `ngram-map-k`, and takes its list of modes from halo.
- halo-metrics reads config.env by the same rules as halo.

**Faster.**
- `halo state` takes 94 ms, down from 158: network modules load only when halo fetches something, and one `systemctl show` replaces three systemctl calls. The app reads the state through the same code.
- `halo config --schema` takes 56 ms, down from 91.
- `halo config --set` regenerates the router config in-process instead of starting a second halo.
- `models search` and `models upgrades` look up their repos side by side.
- The planner reads its GGUF cache once per run, and walks a model folder only when no resolved size is known.
- halo-metrics parses config.env again only when the file has changed.
- `halo gui` checks for PyQt6 and QtSvg with one Python start instead of two.

**A lighter app.**
- The state is read every few seconds as before, but an unchanged answer no longer wakes every page.
- The Slots page reads its extras (spec modes, user slots, memory plan) once per burst of changes and not while hidden; it used to start six halo processes on each refresh.
- The router's request counters are fetched only while the Dashboard is on screen.
- Poll timers are no longer restarted on every focus change.
- A long streamed answer re-renders less often (from every 80 ms up to every 500 ms as it grows).
- A finished picture or clip is decoded and saved off the UI thread.

**Video.** A new slot kind, `video`, served by the same stable-diffusion.cpp
server as images, with sound. `halo video "prompt"` saves a clip (AVI with
sound, or WebM with `--no-audio`) to `~/Videos/halo`; `--image` animates a
picture, `--end-image` sets the last frame, `--seconds` or `--frames` and
`--fps` set the length. The catalog has `hyperflow-h3-flash` (MiniMax-H3, the
open-weights leader, distilled to 4 steps: 5.5 min per 5 s clip at 768x432)
and `ltx-2.5-distilled` (3.4 min, less faithful to prompts).

**Better images.** `minimax-h3-image` replaces `qwen-image-2.1-turbo` as the
image model: 21 s per 1024x1024 picture against 45 s, and second among
open-weights models on Artificial Analysis's board. `halo image "prompt"`
saves PNGs to `~/Pictures/halo` with `--size`, `--steps`, `--seed`,
`--negative`, `-n`, `--image` (img2img) and `--ref` (editing). Every result
gets a JSON file beside it recording how it was made. `sdxl-turbo` leaves the
catalog.

Measured on this machine (stable-diffusion.cpp b3319c0, Vulkan/RADV), each
mode with the whole machine:

| images, 1024x1024 | per image | | video, 5 s 768x432 with sound | per clip |
|---|---|---|---|---|
| MiniMax-H3-Image Q8_0 | 21 s | | LTX-2.5 distilled | 3.4 min |
| Z-Image-Turbo | 36 s | | HyperFlow H3 Flash, 4 steps | 5.5 min |
| Qwen-Image-2.1-Turbo | 45 s | | HyperFlow H3 Flash, 6 steps | 7.9 min |
| FLUX.3 Image Klein | 55 s | | MiniMax-H3 (full) | 27 min |
| Krea 2 Turbo | 66 s | | | |

**Uncensored, as far as it goes.** Both MiniMax models use the Ultra-Heretic
abliteration of their Qwen3-VL-32B text encoder, the closest to the stock
encoder of the abliterations that load (the abliterated Z-Image encoders
tried made pictures follow prompts less well). The diffusion weights are
not abliterated, so halo now takes LoRAs: files in
`~/.local/share/halo/loras/<slot>/`, applied with `--lora NAME[:WEIGHT]`.

**One mode at a time.** The router now runs text (one heavy and one fast
chat model, plus the small embedding, rerank and speech models), image or
video, never two together, so each gets the whole machine. It uses
llama-swap's matrix router: a request for a model of another mode unloads
the current one first. `halo mode` shows the loaded mode and switches ahead
of time; `halo plan` sizes each mode on its own, with the measured peak for
image and video models (`peak_gib`). Image slots no longer stay loaded
beside the chat models.

**Everywhere.** The desktop app's Chat page has a rebuilt Images tab (sizes up
to 2048, steps, seed, negative prompt, start from a picture, progress and
cancel), a Video tab with a player, and mode buttons. halo-mcp has
`generate_image` (the picture comes back as image content too) and
`generate_video`. `halo export pi --write` also registers halo's MCP server in
Pi's `mcp.json`, with a timeout long enough for a clip.

**Fixes found on the way.** sd-server runs jobs in the background, so a
request for another mode can unload it mid-job: halo says so, and no longer
polls the job through `/upstream`, which loaded the model back. Ctrl-C
cancels the job on the server. `halo guard`'s `unload-heavy` reads its list
from a `# heavy:` line in the router config (the groups it read are gone),
which now includes image and video models, and the guard waits while a
generation runs. LTX-2.5's VAE decodes in tiles: decoded whole, a 5 s clip
ran one GPU dispatch past the kernel's compute timeout and reset the GPU.

**Desktop app.** `halo gui --quit` asks the running app to quit, and still
confirms first if a download or other change is in progress. The app has a
new icon, and `--install-desktop` tells Plasma to reload icons so the
menu shows it without logging out. Quitting no longer pops up "halo is still
running": Qt 6 closes every window on quit, and the window took that close
for "hide to the tray".

**Desktop app sweep.** A review of the whole app found and fixed about fifty
problems, each with a check in `test_gui_smoke.py`:
- **Chat:** an HTTP error shows the server's reason (context exceeded, model
  failed to load) instead of "Bad Request". A failed send puts your question
  back in the input instead of leaving a turn that breaks every later send.
  You can scroll and select while an answer streams. Chats save atomically,
  and two in the same second no longer overwrite each other. Deleting a chat
  that is streaming keeps it deleted, and the list highlight always matches
  the chat shown. Compare shows thinking, uses Max tokens and has a Stop.
- **Images and Video:** Cancel and a stopped router always end the job
  instead of leaving the tab stuck on "cancelling…". A job the server already
  took is cancelled there.
- **Pages:**
  - Catalog and other sorted tables keep the selected record when they
    refresh, so actions no longer hit another model.
  - Settings keeps your other unsaved edits when you apply or reset one, and
    no longer jumps to the top. A raw `config.env` save asks before it
    removes settings.
  - Profiles always compares afresh before Load.
  - Hub ignores out-of-order results and looks up a row only once you stop on
    it.
  - Logs no longer repeats the router's history and keeps your place.
  - Benchmarks offers only chat slots.
  - Telemetry, Tune, Profiles and Slots report failures instead of failing
    silently.
- **Underneath:**
  - A failed command's dialog no longer holds up the queue.
  - Declining "Run when free" or a confirmation no longer shows an error.
  - "Run when free" waits on the lock file instead of polling, and can be
    cancelled.
  - Quitting stops every process group, SIGKILLing what ignores SIGTERM, and
    shows no stray dialogs.
  - In the tray the app wakes far less: the version is cached, the tray icon
    and tooltip update only on change, and the job timer runs only while
    something runs.
  - Minimised or covered, pages stop following logs.
  - A second launch passes its Wayland activation token so the window comes
    forward.
  - Two launches at once no longer start two copies.

**Desktop app look.** The app has a new look in the style of shadcn/ui:
neutral colours, thin borders, rounded cards, Inter, and Lucide line icons,
in light and dark. It follows Plasma's light or dark setting as it changes,
and the Appearance menu at the bottom of the sidebar picks light, dark,
system, or the desktop's own style (Breeze, as before). Each page's main
action is highlighted, and confirmations show a red button for anything that
deletes. The font and icons ship with the app. The icons, check marks and
arrows are SVG, drawn by `qt6-svg` (optional for Arch's `python-pyqt6`):
without it `halo gui` prints the pacman line and the app uses the desktop's
style, saying why in the Appearance menu. Native mode follows desktop font
and colour changes as they happen. The tray menu keeps the desktop's icons,
since Plasma draws it in the panel's colours. If the cache can't be
written, the theme's images go to a private folder in the runtime directory.
Dialogs highlight their OK button. In Chat, Compare and model cards, fenced
code blocks get a shaded background, tables thin borders, and a model's
thinking a shaded box; they and links follow theme switches. Quitting while
a background read is still running no longer aborts the app, and it waits
only for reads already under way.

**Model servers require the key too.** The router required a key, but the
model servers behind it each listen on their own loopback port with none:
llama-server answers any web origin, so a web page you visited could use a
chat model directly on its port, and any local program could drive
sd-server, whose scripts can read your files. Every llama-server and
sd-server now requires the router's keys (`~/.config/halo/upstream.keys`,
mode 600); the router forwards your client's key, so nothing through it
changes. halo is the only reader of `apikeys.env`: the router loads the keys
halo found there from `router.env`, and the app and the guard use
`upstream.keys`, so a hand-edited line can never mean one key to the router
and another to halo. `halo start` now writes the config, the key files and the
service unit from your settings first, as `halo restart` always did, so the
three always fit; it stops on a setting that is not valid. sd-server keeps its scripts, previews and model catalog under
`~/.local/share/halo/sd-server` instead of `$HOME`, without its media
viewer. Chat models declare their context in the router config, which
llama-swap used to read from the server. The MCP image and video tools save
only inside your home folder, outside hidden folders, and halo checks the
image format and job id that sd-server sends back.

**Safety sweep of the CLI.** A review of everything outside the desktop app
found 53 problems; all are fixed, each with a test (four new suites:
`test_build_safety.sh`, `test_data_safety.sh`, `test_access.sh`,
`test_guard_resolve.py`).
- **The router always requires an API key**, on this machine too: without
  one, any web page could drive it. halo creates a `local` key when there is
  none. halo, the app and the guard use it by themselves; clients set up by
  hand need `halo export <client> --write` again.
- **Extra server flags are an allowlist** of tuning flags. `--host`,
  `--tools`, `--log-file` and the like, from an override or an imported
  profile, never reach a server, and halo's own address is always last.
- **llama.cpp builds static binaries** (`BUILD_SHARED_LIBS=OFF`), so a failed
  or refused build no longer changes the running server. The rollback target
  moves only when a build installs, and `update --check` reports the
  installed build. Run `halo update` once to get them.
- **`models clean`** keeps weights that saved profiles use, and a slot's
  current weights until its new ones are downloaded. Image and video saves
  never overwrite a file. `profile import` validates before replacing
  anything.
- **Profiles never carry `HALO_LISTEN`**: only `halo expose` changes who can
  reach the router.
- **`halo export env`/`fish`** set `HALO_BASE_URL`/`HALO_API_KEY`/`HALO_MODEL`,
  no longer `OPENAI_*`.
- **The thermal guard** keeps working when the telemetry database fails. It
  unloads even while busy once the GPU stays hot (120 s, or 5 °C over the
  limit), and says when its limit is malformed or the temperature unreadable.
- **Also:**
  - The `halo` launcher no longer imports Python files from the current
    directory.
  - Hub text is cleaned before it reaches the terminal.
  - Incomplete split uploads are rejected, and an unknown KV cache no longer
    counts as zero for the boot preload.
  - Benchmarks take the lock.
  - Writes to `slots.conf` and client configs are atomic and go through
    symlinks.
  - The MCP server takes only image files from your home folder.

**Upstream.** stable-diffusion.cpp b3319c0 (FLUX.3, LTX-2.5, MiniMax-H3 and
HyperFlow support).

**Tidying.** The guard's marker for a running job moved from
`$XDG_RUNTIME_DIR` to `~/.local/share/halo/busy/`, so halo again writes
nothing outside `$HOME`. The uninstaller lists Pi's `mcp.json` with the
other client config, and `~/Pictures/halo` and `~/Videos/halo` as yours to
keep. `halo models clean --yes` no longer prints "Would free" before it
frees. The README, `halo help` and the app's setup page describe the modes,
video slots and LoRAs throughout.

## 3.1 (2026-11-28)

**Inkling 2 Mini on reason.** The reason slot now defaults to
`inkling2-mini-unbound`: nokeep's uncensored Inkling 2 Mini (v3, Q5_K_M), a
26B MoE with 3.4B active parameters, a looped core and a 1M trained
context. On this machine it got more hard one-shot coding, bug-fix and
reasoning tasks right than the Qwen3.6 Opus-abliterated distill, which stays
the fast and coder default: about 2.7 times faster, and even on agent tasks
with a test loop. Measured on llama.cpp b12826:

| | raw decode (llama-bench) | served, plain | served, drafting |
|---|---|---|---|
| qwen3.6-35b-opus-abliterated | 72.0 t/s | 62.6 t/s | 85.7 t/s (MTP 2, +37%) |
| inkling2-mini-unbound | 34.3 t/s | 25.5 t/s | 31.9 t/s (DSpark 2, +26%) |

"Served" is through the router with each slot's own sampling; the catalog
keeps those as `served_ts` and `served_spec_ts`, which the speed column and
summaries prefer ("~34.3 t/s (served: 25.5, 31.9 with DSpark)"). Both models
stay resident (fast group and heavy group): 75 GiB of GTT with the image
model loaded too. Selections you made with `halo models select` are kept;
`halo models select --set reason=inkling2-mini-unbound` switches yours.

**DSpark drafters.** A catalog model without MTP layers can name a drafter
(`"drafter"`, with `"draft_n"`), and a draft entry can name its llama-server
draft type (`"draft_type": "dspark"`) and fixed files from another
repository. Under `auto`, `models refresh` records the drafter, `models
pull` downloads it into the slot's `draft/` folder, `models clean` keeps it,
and the router serves it with `--spec-type draft-dspark`. `HALO_MTP=0` and
`halo models spec <slot> none` turn it off; without the file on disk the
model is served without it. Slots sharing one process share its drafter:
pull, clean and the router all take the first explicit choice among them.

**Thinking by reasoning_effort.** Inkling 2 sets thinking with
`reasoning_effort` (0 to 0.99), not `enable_thinking`. Think budgets, Pi's
reasoning flag and the app's thinking toggle understand both. Pi gets the
Qwen thinking format only for `enable_thinking` models. An Inkling slot
thinks (and is a reasoning model to Pi) unless its profile pins thinking
off; Pi's /thinking low, medium and high set its effort over the profile,
and /thinking off leaves the profile's. The app's Custom sampling sends only
the switch the slot's model reads, at its profile's own effort.

**Both chat models preload.** With the fast group and the heavy group on
different models, halo preloaded nothing and the first request to each
waited for a load. Now the first chat process of the fast and of the heavy
group, and any chat slot in the aux group, load at start when the memory
plan's worst case for the processes in the router config (drafters
included) fits; else only the first.

**Newest upstream, all of it.** `upstream.lock.json` pins llama.cpp
8e23278 (b12826: Inkling 2, its Vulkan flash-attention bias and DSpark),
llama-swap v277, stable-diffusion.cpp 3b0426f, whisper.cpp 79b1191 (built
and transcribing here now) and huggingface_hub 2.5.0. `halo update` also
rebuilds whisper.cpp and stable-diffusion.cpp when they are installed and
moves the `--with-hf` venv to the tested huggingface_hub; a failure in those
keeps the installed binary without failing the update (a warning, not an
error event). `update --check` reports every installed part by the commit
its binary was built from, against its pin when it comes from the pinned
repository; a huggingface_hub newer than the tested one is kept, not
downgraded.

**Fixed.**
- `halo plan` reads sliding-window and looped layers from the GGUF header:
  it had counted all of Inkling's layers as full attention (12.8 GiB of KV
  at 256K; llama-server allocates 4.4). It also counts a drafter's own
  context and grows the compute guess with `HALO_UBATCH`. With Qwen, Inkling
  and the image model loaded it now says 78.4 GB against 75 GiB measured.
- A draft model whose files are resolved is looked up by name only: a stray
  `.gguf` left in a slot's `draft/` folder was served as its drafter.
  `halo doctor` says when a slot's drafter is not on disk, and what is in
  `draft/` instead.
- `halo start` and `halo restart` clear systemd's start limit first: the
  unit allows 3 starts in 300 s against crash loops, and a few deliberate
  restarts while changing settings left the service failed with
  start-limit-hit.
- The three "export ... is valid YAML" checks failed silently in a venv
  without PyYAML. `requirements-dev.txt` now lists the lint and test tools
  for CI and local venvs, and `tests/run_all.sh` says when PyYAML is
  missing.

## 3.0 (2026-11-18)

halo is now a Python program (standard library only); the 6,800-line bash
script it grew from is gone. Every command, flag, exit code, `--json`
document and file kept its exact form, apart from the fixes listed below:
during the port each command was run
by both implementations, across sandboxes and on a real setup, and their
output and the files they left behind compared byte for byte
(`tests/test_diff.sh` keeps those recordings).

**Pi replaces Crush.** `halo export pi` and `halo pi-config` write a `halo`
provider into Pi's `~/.pi/agent/models.json` (or `$PI_CODING_AGENT_DIR`):
your chat slots with their real context sizes (a reply capped at half of
it), models with a thinking switch marked as reasoning models unless the
slot's profile pins thinking off (Qwen Coder has no switch), and image input
for slots with a vision projector (`HALO_VISION=1`). `--write` merges it,
keeping your other providers, and makes the first chat slot Pi's default
model only when `settings.json` names none; an unreadable `settings.json`
gets a note instead of a crash. The `crush` target and `halo crush-config`
are gone; the app's Integrations page, the help, the uninstaller's report
and `halo mcp`'s steps name Pi instead.

**Faster.** `halo --json state`, which the desktop app polls, takes about
55 ms instead of 190; `halo plan` about 30 ms instead of 490 (GGUF header
facts are cached). The desktop app reads state in-process on a worker
thread instead of starting halo every five seconds.

**Safer updates.** `upstream.lock.json` pins the llama.cpp and
stable-diffusion.cpp commits tested here, a current whisper.cpp commit, the
llama-swap release (with its sha256) and the huggingface_hub version, and a
fresh `halo setup` installs exactly those. `halo update` still moves to the
newest, but a new llama-server must accept every flag the router config
uses, a llama-swap download must match its published sha256 (when GitHub
publishes one), and a new
llama-swap must accept the config - otherwise the working binaries stay.
`doctor` checks the installed binaries against the config.

**New.**
- `halo completions fish|bash|zsh`, with live slot, model and profile names.
- `halo usage`: requests and tokens per model since the router started.
- `halo bench sweep [slot] [--depth N] [--apply]`: llama-bench over ubatch
  and KV cache type, ranked by the time of a typical agent turn; `--apply`
  keeps the winner as the model's flags.
- Exports for Codex CLI, Qwen Code and Claude Code (`halo export codex`,
  `qwen-code`, `claude-code`).
- `HALO_VISION=1` serves chat models with their downloaded vision projector;
  `halo ask --image FILE`.
- The MCP server speaks the 2025-11-25 spec: concurrent requests (ping
  answers while a model writes), cancellation, progress, structured results,
  strict schemas, honest annotations, and resources (state, catalog, plan,
  router log).

**Fixed.**
- The router config is written atomically; a failure part-way kept a
  truncated file before.
- A no-op `halo update` no longer overwrites the rollback target, and
  rollback never records a commit that did not build.
- `halo update` runs entirely under the lock.
- The monitor unit had an ordering cycle; unit paths are quoted.
- A download could keep halo's lock after halo was killed.
- Two `export --write` runs in one second overwrote the first backup.
- Times in `bench history` and `history` are local; `history --points`
  applies to the table; `models upgrades` says why the Hub had no answer.
- A corrupt `models.user.json`, `bench.jsonl` line or non-archive no longer
  crashes `models flags`, `bench history` or `profile import`.
- config.env and slots.conf are parsed, not executed as shell.
- install.sh keeps the three newest catalog backups instead of all of them.
- A fresh `setup` on current llama.cpp failed: its shallow clone looked like
  build "b1", so the web UI download did not match. halo now passes the
  release number of the commit it builds.
- From a line-by-line review of the port: `stop`, `enable`, `disable` and
  `logs` report a systemctl or journalctl failure in their exit code; MCP
  tools that change things run one at a time again (concurrent ones
  collided on the lock); `models rm` removes a slot directory that is a
  symlink; an unexpected file error ends a `--json` stream properly instead
  of with a traceback; prompts trim blanks as before; `profile import`
  checks the catalog's shape as before; the default thread count honours
  OMP_NUM_THREADS; a malformed HALO_GTT_GIB is reported; doctor reports an
  odd catalog instead of crashing.
- What `setup` and `update` installed is recorded in its own file,
  `~/.local/share/halo/upstream.installed.json`; installed, it shared a
  directory with the shipped pins and the first update overwrote them.
- `setup` no longer requires jq and curl, which nothing uses any more.
- `models pull` and `models forget` without arguments exit 2 (usage), as
  documented. The desktop app's Integrations page has the Codex CLI, Qwen
  Code and Claude Code targets, and its Help page every topic.
- Tab completion covers every subcommand's options.
- Documentation brought in line with 3.0 throughout (help, README, the app,
  the MCP server's descriptions).
- The uninstaller's report said nothing about the `.halo-backup-*` copies
  beside client config unless every client had one: a single `ls` over all
  the patterns failed as soon as one matched nothing.

**Tooling.** ruff and shellcheck clean; a CI workflow runs the hermetic
suites; new suites for every command's output (`test_commands.sh`), the
recorded port comparisons (`test_diff.sh`) and a feature inventory that fails
when a command, setting, help topic or MCP tool has no test.

**Since 2.0**

- Catalog refreshed 2026-11-05 against llama.cpp 6023692 (November shootout,
  each model measured at 256K context on this machine):

  | Model | Decode, empty / 64K / 196K | With MTP | Prompt, empty / 64K / 196K |
  |---|---|---|---|
  | Qwen3.6-35B-A3B | 59.5 / 42.1 / 27.4 t/s | 79 t/s (draft 2) | 1410 / 468 / 188 t/s |
  | Flint | 61.0 / 38.9 / 23.5 t/s | no MTP layers | 1185 / 377 / 158 t/s |

  Qwen3.6 stays the default in every slot. Flint is added as a `coder`
  option. Xing4.0-29B-A4B is left out: it hung the GPU's compute queue.
- 2026-11-12: the chat catalog is Unsloth's quants plus abliterated builds
  of them. Laguna-XS (AtomicChat) is removed; `qwen3.8-flash-next` moves to
  Unsloth's Dynamic v3.1 quants (UD-IQ1_M fits the default budget). Added
  `qwen3.6-35b-abliterated` and `qwen3.8-flash-next-abliterated` (huihui-ai).
  The abliterated Qwen3.6 is the new default in every slot, measured with
  q8_0 KV, ub 1024 and MTP 2 against Unsloth's Qwen3.6:

  | | Unsloth UD-Q5_K_XL | Abliterated Q5_K |
  |---|---|---|
  | Decode, empty / 64K / 196K | 59.2 / 47.2 / 34.0 t/s | 70.6 / 54.2 / 37.2 t/s |
  | Prompt, empty / 64K | 1407 / 471 t/s | 1425 / 479 t/s |
  | Server with MTP, acceptance | 70-73 t/s, 84-91% | 79-83 t/s, 84-92% |
  | 172K needle | found | found |
- 2026-11-18: images move to `qwen-image-2.1-turbo`, the open-weights leader on
  Arena's text-to-image board, distilled to 8 steps. Measured at 1024×1024 on
  stable-diffusion.cpp 532d2c1 (Vulkan): 43 s per image warm (4.8 s per step,
  4.3 s VAE decode), correct text in the image. The F16 diffusion model is
  slower here (64 s, 7.4 s per step), so the catalog uses Unsloth's Q8_0.
  Catalog image entries can now come in `parts` (text encoder, VAE).
- 2026-11-17: abliterated and Heretic Qwen builds with MTP. The default in
  every slot is now `qwen3.6-35b-opus-abliterated`. Added
  `qwen3.6-35b-heretic`, `qwen3.8-27b-abliterated` and `qwen3.5-122b-heretic`.
  `qwen3.8-flash-next-abliterated` now points at SC117's build; huihui-ai's
  is `qwen3.8-flash-next-abliterated-unsloth`. Measured with llama.cpp
  e0949d0, q8_0 KV and ub 1024:

  | | Abliterated (old default) | Opus distill | Heretic | Qwen3.8-27B |
  |---|---|---|---|---|
  | Decode, empty / 64K / 196K (t/s) | 69.8 / 53.9 / 37.7 | 70.4 / 53.4 / 37.6 | 69.5 / 53.6 / 36.7 | 10.7 / 9.5 / 7.8 |
  | With MTP, acceptance | 79-83 t/s, 84-92% | 77-80 t/s, 80-83% | 78-80 t/s, 85-87% | 24 t/s (draft 3), 80-84% |
  | Coder answer / bash / puzzle | 19.3 / 12.9 / 37.5 s | 13.9 / 9.8 / 5.6 s | 22.1 / 14.0 / 40.3 s | 60.6 / 52.6 / 38.4 s |
  | Code correct, tool call, 197K needle | yes | yes | yes | yes |

  A Fable-5 distill Heretic build (mradermacher) was dropped: its MTP block
  is incomplete and llama.cpp refuses to load it. The 122B heretic and
  Flash-Next builds have not been measured yet.
- MTP heads shipped as separate files: catalog `mtp_sidecar: true` makes
  `halo models refresh` resolve one `mtp-*.gguf` head beside the weights
  (`mtp_quant` picks its quant; its bytes count toward the budget), and halo
  serves it with `--spec-type draft-mtp --spec-draft-model`. `halo-resolve`
  ranks `Q3_K_L`.
- `halo-resolve`: llama-quantize's short names `Q5_K`, `Q4_K` and `Q3_K` are
  ranked (they had been ignored, so huihui-ai's repo resolved to Q2_K);
  patch files are never weights; a catalog entry's `include` regex limits
  which files of a mixed repo count (`HALO_RESOLVE_INCLUDE`).
- Qwen3.6 runs with a q8_0 KV cache by default (catalog `cache_type_k` /
  `cache_type_v`): measured +11% decode at 64K and +16% at 196K, unchanged
  at short context, with the 197K needle test still passing. Your own
  `halo models flags` override wins; `halo models flags <id>` shows the
  cache type in effect. Also measured and not adopted: UD-Q4_K_XL (+3%) and
  `--ubatch-size 2048` (slower prompts).
- `halo-resolve`: each quant uses one file set, and copies whose names differ
  only in letter case are dropped with a warning (they had been counted
  twice). `*imatrix*` files are never treated as weights. `Q5_0` is ranked.
- A catalog schema test (`tests/test_catalog.py`): field types, slot
  defaults, `files` for speech and image models.
- Thinking budgets per slot: the catalog gives `coder` 1024 tokens
  (`think_budget`), `HALO_THINK_<slot>` overrides it, for any chat slot.
  `slots rm` clears a removed slot's budget, and a leftover per-slot
  setting no longer blocks `profile load`, `profile import` or `--unset`. Measured on everyday
  coding requests: about 2x faster to the finished answer.
- The shared chat model is preloaded again when aux slots (embedding,
  speech, image) exist; an added image slot had cost it its preload, so the
  first request after a start waited for a cold load.
- `halo bench` and `bench-ctx` run llama-bench with the model's served KV
  cache type and ubatch. The history records the cache types and ubatch,
  `bench history` shows a KV column, and `models quants` only counts runs
  with the cache type the model is served with.
- `install.sh` refreshes the catalog in `~/.config/halo` on upgrade (old copy
  kept as a dated `.bak`).
- Fixed: the Integrations page could show the previous client's file and
  Apply button when its reload after Apply finished after you had switched
  client.

**2.0**

- The desktop app (`halo gui`) with a system tray icon, covering every
  command: Dashboard, Slots, Chat (with side-by-side comparison and an Images
  tab), Catalog, Hub, Activity, Disk, Logs (with a request log), Settings,
  Profiles, Access and API keys, Telemetry, Benchmarks, Doctor, System tuning,
  Setup and update, Integrations, Help.
- `--json`, `--yes` and `--quiet` on every command; JSON Lines progress for
  downloads, builds and benchmarks; exit codes 3 (needs `--yes`) and 75 (lock
  held).
- Non-interactive `models select`, `config --set` / `--unset` / `--schema`,
  `models clean --yes`. One settings table drives the guided config, `--show`,
  validation and the app's form.
- `halo state`, `load`, `unload`, `models info`, `models readme`, `bench
  history`, `bench --save-pp`, `logs --no-follow --since`.
- Telemetry: `halo-metrics`, `telemetry`, `top`, `monitor`, `history`, and the
  thermal and battery `guard`.
- `ask`; `export` for nine clients, saying where each config goes, with
  `--write` to merge or create it (backed up); an MCP server (`halo mcp`).
- `apikey` and `expose` (LAN or Tailscale, keys required, kept out of the
  router config).
- `plan`, `models quants`, `models spec` (MTP, n-gram, draft models),
  `models flags`, `update --check` and `update --rollback`.
- `slots` with embedding, rerank, speech-to-text (whisper.cpp) and image
  (stable-diffusion.cpp) kinds; matching models in the catalog.
- `profile` save, load, show, import and export, with automatic switching on
  AC and battery.
- The lock is re-entrant, records its holder, and no longer truncates the
  holder's record when another command fails to get it.
- **Behaviour change:** `models rm` now asks before deleting. On a terminal
  answer y; in scripts pass `--yes` (without it, exit code 3 and nothing is
  deleted). `models clean` likewise refuses without a terminal or `--yes`.
- `halo-resolve` gained `quants`, `readme` and `ggufinfo`, and falls back to
  the token `hf auth login` saved when `HF_TOKEN` is not set.
- Fixed along the way: `models pull` refused every download when the models
  directory did not exist yet, and exited 0 when nothing downloaded; `status`
  ignored a router not started by systemd; `profile list` failed on a profile
  without a note; a systemd that could not be reached aborted `expose` and
  `apikey` after they had written the unit; the desktop app no longer claims a
  desktop-file name it does not have (which the portal rejected with a
  warning); `halo load` reported failure for speech and image models that
  had loaded (it asked them for a `/health` page they do not have);
  `history --json` said `recording` whenever a history file existed, not
  only while the recorder is writing.

**1.0** — first release.

Everything before this was pre-release iteration, not a shipped version. That
process found 39 defects, and the ones worth knowing about because they shaped
the current design:

**Security and data loss**

- Path traversal in `models rm`: the guard tested `[ -d "$MODEL_DIR/$slot" ]`,
  which a traversing path satisfies, so `models rm ../bin` deleted the binaries
  directory. Slot arguments are now validated against the declared slot list.
- Unquoted model paths reached llama-swap's `cmd:`, which it executes. GGUF
  filenames come from Hugging Face, so they are attacker-influenced. Paths are
  single-quoted with embedded quotes escaped.
- The uninstaller deleted models the user had just declined to delete, because
  `$DATA_DIR` contains `$MODEL_DIR`. The binaries step now detects that models
  are still present and removes only the build tree, binaries, and venv.

**Failure modes that could wedge the system**

- `MemoryMax` is a hard cgroup kill; combined with `Restart=on-failure` and no
  rate limit, a model that could not fit was OOM-killed and retried forever.
  Now `MemoryHigh` with `StartLimitBurst=3`.
- No free-space check before downloading. CachyOS defaults to btrfs, where a
  full filesystem can go effectively read-only. Checked now, cumulatively
  across a whole `pull all`, with a 5 GiB floor.
- A failed `update` was unrecoverable: `git reset --hard` on a shallow clone
  discards the previous commit. The prior SHA is saved and printed on failure,
  and binaries are copied rather than symlinked into the build tree.
- No locking against concurrent runs. Mutating commands take an `flock`;
  read-only ones deliberately do not.

**Correctness**

- `mmproj` projector files were classified as their own quant group, so
  choosing a quant would silently omit them and break vision on gemma-4. They
  are attached to every quant group now.
- `die` inside `$(...)` only exits the subshell, so a corrupt catalog printed
  empty output and carried on. Validation happens up front.
- Missing `jq` degraded silently rather than erroring.
- `spirv-headers` and `spirv-tools` were absent from the dependency check,
  because it only probed for executables and these ship no binary. They now
  fail the check instead of failing the build.
- Integer division floored the quant budget to 0 on low-memory machines.

**Fixes made before release** (function names refer to the bash
implementation replaced in 3.0)

- `F32` was listed as unquantized but missing from `QUANT_RANK`, so pinning it
  silently failed. Added to the rank list.
- `quant_of` used substring matching, so `Q2_K` matched inside `Q2_K_S` and
  `IQ1_S` matched inside `UD-IQ1_S`. Now uses regex token boundaries.
- File count in `models pull` reported twice the real number. Each file
  adds two arguments (`--include` and the path), so the count is halved.
- `mmproj` files could be selected as the model path in `slot_model_path`,
  breaking multimodal models. Now excluded from the path search.
- `llama-swap` could never be updated after install. `halo update` now
  re-downloads it.
- `llama-cli` was built but never used. Removed from the build.
- `HALO_THREADS` was hardcoded to 16. Now defaults to `nproc`.
- `set_config_var` interpolated the key name into a regex without escaping.
  Now escapes regex metacharacters.
- `models_search` called `models_add` without holding the lock. Now wraps in
  `with_lock`.
- `install_catalog` did not invalidate the catalog cache after replacing the
  file. Now calls `catalog_invalidate`.
- `models_pull` called `models_refresh` (which calls `write_swap_config`)
  mid-loop for each unresolved slot. Now collects and refreshes once.
- `cmd_start`/`cmd_stop`/`cmd_enable`/`cmd_disable` reported success even when
  nothing changed. Now check `is-active`/`is-enabled` first.
- `hf download` exit code was not checked. Now captured with a resume hint.
- `PENDING_KIB` was not reconciled after a failed download. Now subtracted.
- `halo-resolve` could print raw Python tracebacks for unexpected exceptions.
  Now caught with a clean error message.
- `halo-resolve` only tried the `main` branch. Now falls back to `master`.
- Pagination cap of 20 pages was silent. Now prints a warning.
- `sort` commands used locale-dependent ordering. Now use `LC_ALL=C`.
- `models` usage message was missing `upgrades`, `disk`, and `clean`.
- Doctor help hardcoded "1.0". Now uses `$HALO_VERSION`.
- Dead code `print_manual_steps` removed.
- `models.json` had a broken note on `qwen3-14b` (leading `. `).
- Test suite expanded from 31 to 61 tests; fragile import hack replaced.
- `config --show` was missing `HALO_QUANT_CEILING` from its output.
- `cmd_info` in `halo-resolve` did not validate its budget argument, unlike
  `cmd_resolve`. Now catches `ValueError` with a clean message.
- `with_lock` silently skipped locking when `flock` was absent. Now warns.
- `bench-ctx` did not check for an empty sizes array. Now dies with a message.
- `crush-config` built its JSON array with one `jq` subprocess per model.
  Now builds in a single pass.
- `config --edit` did not check the editor's exit code. Now warns on failure.
- `setup_llama_cpp` did not check `git clone`, `git fetch`, or `cmake`
  configure failures. Now each has an explicit error message.
- `cmd_bench` did not check `llama-bench` exit code. Now dies with a message.
- `cmd_setup` silently ignored unknown arguments. Now validates options.
- Temp files from `resolved_set`, `models_add`, `models_forget`, and
  `setup_llama_swap` were leaked on failure. Now cleaned up.
- `next_page_url` only checked `segments[1]` for `rel`, missing pagination
  links where `rel` appears in a later segment or with different quoting.
- `halo doctor` reported "0 models" for a corrupt `resolved.json`. Now
  validates the JSON and tells you to re-run `refresh`.
- `cmd_status` made two HTTP requests to `/running`. Now fetches once.
- `SLOTS` was populated from the shipped catalog only, so user-defined slots
  from `models.user.json` were silently rejected. Now uses `catalog_read`.
- `valid_slot` allowed spaces and dashes in slot names, which broke
  `SLOT_$slot` indirect expansion and unquoted `$(active_slots)` iteration.
  Now validates against `^[a-zA-Z_][a-zA-Z0-9_]*$`.
- `models_upgrades` and `models_discover` used `|| discover_rc=$?` on a
  process substitution, which never captures the exit code. Resolver
  failures were indistinguishable from "nothing found". Now captures
  output to a variable and checks the exit code.
- `models_search` showed "nothing found" on resolver failure instead of
  the actual error. Now distinguishes the two.
- `models_refresh` and `models_add` captured resolver stderr with `2>&1`,
  swallowing pagination warnings into parsed output. Now captures stderr
  separately and passes warnings through.
- `cmd_start` and `cmd_restart` gave no helpful message on `systemctl`
  failure. Now says "Check: halo logs".
- `install.sh` failed with a generic error on missing source files. Now
  checks all required files upfront with a clear message.
- Speculative-decoding sidecars (`MTP/mtp-*.gguf`, `dspark-*.gguf`) were
  grouped as quants. On Qwen3.8-Flash-Next a 5 GB MTP head was offered as
  "Q4_K_M" for a 177B model and would have been auto-selected. They are
  now skipped, and `slot_model_path` never picks one as the model.
- UD quants missing from `QUANT_RANK` (`UD-IQ4_XS`, `UD-Q8_K_XL`, and
  others) matched their plain label, because `-` counts as a token
  boundary. When a repo shipped both, their files merged into one group
  with double the size. All current UD labels are ranked now, and an
  unknown UD quant is left unrecognised rather than mislabelled.
- MTP speculative decoding for models that embed MTP layers, with the
  `HALO_MTP` kill switch, plus an opt-in `HALO_UBATCH`.
- Speed-first layout: slots selecting one model share one process, one
  download and one directory. Per-slot request profiles (`profile`,
  `sampling`), preload at startup, slot names listed in `/v1/models`,
  `HALO_CACHE_RAM` and `HALO_SLOT_PARAMS`. `crush-config` points Crush's
  small model at `fast` when it is the same process.
- `models clean` could not tell a redundant copy from the only one. It now
  protects whichever copy is actually served, even when a stale quant sits in
  the owning slot's directory. `tests/test_config.sh` covers it, alongside
  golden files for the generated router config.
- Shared weights now stay reachable when the slot holding them moves to
  another model. The remaining slots keep being served from that copy,
  `clean` keeps it, and `select` no longer suggests deleting it.
- `models clean` leaves a slot's directory alone when its model has no
  resolved file list, rather than guessing which copy is real.
- `models rm` warns about every slot actually served from what it deletes,
  and names the right slot when asked to remove one that holds nothing.
- A quant pin on any slot sharing a model applies to it, whichever slot
  `refresh` reaches first. Conflicting pins are reported.
- `config --edit` applies what was just saved instead of the values read at
  startup, and rejects invalid ones immediately.
- A misspelled `HALO_QUANT_CEILING` or pinned quant is rejected with the list
  of known names. The ceiling typo used to disable the limit silently, and
  the pin typo fell back to automatic selection. A pin the repo does not offer
  is now reported.
- `halo-resolve` no longer warns about a truncated file list for repos with
  no GGUF files.
- Catalog refreshed again: every entry re-checked against the Hub's GGUF
  metadata and its model card. GLM-4.7-Flash, Qwen3-14B and Granite 4 had
  wrong context lengths. Entries under 256K and superseded Qwen3 releases
  were removed, and Qwen3.8-Flash-Next was added (with `IQ2_XS` and `Q2_0`
  ranked for its GSQ quants). MTP was enabled for Qwen3.8-27B, whose GGUF
  embeds it. Speeds are now all measured on a Flow Z13 and show the MTP
  figure where there is one.
- Catalog refreshed for September 2026. The defaults are now all 256K-context
  MoEs. Removed entries that no longer fit a 67 GiB budget or had been
  superseded (`qwen3-coder-480b`, `qwen3-235b`, `nemotron-3-super`,
  `devstral-small`, `mistral-small-32`, and `glm-4.6-air`, whose repo is gone).

**What earlier versions did to your system**

Pre-release builds wrote to `/etc/modprobe.d`, `/etc/systemd/zram-generator.conf.d`,
and `/etc/udev/rules.d`, rebuilt the initramfs, changed the tuned profile, and
removed `amdvlk`. 1.0 does none of that: `halo tune` prints those changes with
rollback steps and applies nothing. If you ran a pre-release `setup`,
`uninstall.sh` detects the leftover files and tells you how to revert them.
