# halo

One command, and a desktop app, to run a local LLM stack, with image and
video generation, on an AMD Strix Halo machine (Ryzen AI Max+ 395 / gfx1151)
running CachyOS.

```
llama.cpp (Vulkan/RADV)            ─┐
whisper.cpp (speech)               ─┼─>  llama-swap  ->  http://127.0.0.1:8080/v1
stable-diffusion.cpp (image/video) ─┘    (one OpenAI-compatible endpoint; model names are slot names)
```

What it does:

- **Builds and runs the stack**: llama.cpp with Vulkan, llama-swap as a
  systemd user service, optionally whisper.cpp and stable-diffusion.cpp.
- **Picks and downloads models**: a curated catalog plus any GGUF repo on
  Hugging Face, with the quant chosen live to fit your memory.
- **Serves them under stable names** (*slots*: `coder`, `fast`, `reason`, and
  any you add for embeddings, reranking, speech, images or video), so
  changing the model never breaks a client's config.
- **Makes pictures and video**: `halo image` and `halo video`, with an
  uncensored text encoder and LoRAs. The router runs text, image or video,
  one at a time, so each gets the whole machine. For working by hand, `halo
  swarm` opens SwarmUI on ComfyUI (ROCm) with the same weights.
- **Tunes them**: speculative decoding (MTP, n-gram, draft models), per-model
  server flags, a memory planner, benchmarks with history.
- **Connects clients**: config for Pi, OpenCode, Aider, Continue, Open
  WebUI, LiteLLM, Codex CLI, Qwen Code, Claude Code and your shell, put in
  place on request; an MCP server; API keys and access from your network or
  Tailscale; images to vision models (`HALO_VISION`); Pi and other agents
  can make pictures and clips through the MCP server.
- **Watches the machine**: GPU, power, temperatures and memory, a recorder,
  per-model request and token totals (`halo usage`), and a guard that unloads
  models when the tablet runs hot or on battery.
- **A desktop app** (`halo gui`) with a tray icon that does all of the above.

## Contents

- [What "userspace only" does and does not mean](#what-userspace-only-does-and-does-not-mean)
- [What it writes, and where](#what-it-writes-and-where)
- [Install](#install)
- [The desktop app](#the-desktop-app)
- [Slots, not models](#slots-not-models)
- [How model data is sourced](#how-model-data-is-sourced)
- [Daily use](#daily-use)
- [Connecting clients](#connecting-clients)
- [Using it from other machines](#using-it-from-other-machines)
- [Getting more out of the hardware](#getting-more-out-of-the-hardware)
- [More kinds of model](#more-kinds-of-model)
- [Images and video](#images-and-video)
  - [The studio: SwarmUI on ComfyUI](#the-studio-swarmui-on-comfyui)
- [Profiles](#profiles)
- [Watching the machine](#watching-the-machine)
- [Configuring](#configuring)
- [Scripting: --json](#scripting---json)
- [Freeing disk space](#freeing-disk-space)
- [Choosing a context size](#choosing-a-context-size)
- [Running untuned](#running-untuned)
- [Design notes](#design-notes)
- [Catastrophic failure modes](#catastrophic-failure-modes)
- [Getting help](#getting-help)
- [Tests](#tests)
- [Version history](#version-history)

## What "userspace only" does and does not mean

`halo` never calls `sudo`, never writes outside `$HOME`, and installs no
packages. That was verified by running every command with a `sudo` that
refuses to execute, and checking for files created outside `$HOME`.

It does **not** mean halo cannot affect your machine. Running as your
own user, it can still:

- **Fill your disk.** A handful of models is easily 100+ GB. `models pull` refuses to start a
  download that would leave under 5 GiB free, but it does not watch the disk
  while downloading.
- **Exhaust memory.** The service has a `MemoryHigh` cgroup brake, but GPU
  allocations through GTT are not reliably accounted against it. A model
  larger than available memory can still push the system into swap or invoke
  the kernel OOM killer, which kills processes system-wide. `halo plan` tells
  you beforehand whether your models fit.
- **Overheat a thin tablet.** Sustained inference on a Flow Z13 is a real
  thermal load. The optional guard (`halo monitor enable` with
  `HALO_GUARD_TEMP_C`) unloads models under sustained heat; nothing else
  limits power or temperature, and halo never changes power profiles.
- **Expose your machine,** if you ask it to. `halo expose lan` or `tailscale`
  lets other computers make this one load and run models. The router always
  requires an API key, but a key is not a firewall.
- **Execute third-party code.** This is the largest residual risk and it is
  not removable:
  - `setup` compiles llama.cpp (and, if you ask, whisper.cpp and
    stable-diffusion.cpp) from upstream source and runs it.
  - `setup` downloads a prebuilt `llama-swap` binary from GitHub releases and
    executes it. Its sha256 is checked against the one pinned in
    `upstream.lock.json` (or, on `update`, the one GitHub publishes, when it
    publishes one), but there is no signature verification.
  - `models pull` runs the Hugging Face CLI, which is pip-installed code.
  - GGUF files are parsed by llama.cpp, which has had parser CVEs.

  All of it runs with your user's full privileges: your SSH keys, your
  browser profile, your documents. "Userspace" is not a sandbox. If you want
  a real boundary, run the stack as a dedicated user or inside a container.

## What it writes, and where

Everything lives under `$HOME`. `halo` does not call `sudo`, does not install
packages, does not write to `/etc`, and does not rebuild your initramfs.

| Written | |
|---|---|
| `~/.local/share/halo/` | the program (`halo` and its Python package in `src/`, `halo-resolve`, `halo-metrics`, `halo-mcp`, `upstream.lock.json`, `models.json`, `uninstall.sh`) and the desktop app; what `setup`/`update` installed (`upstream.installed.json`); cached GGUF header facts (`cache/`); llama.cpp, whisper.cpp and stable-diffusion.cpp sources and binaries; llama-swap; models; the optional Hugging Face venv; benchmark history (`bench.jsonl`), recorded telemetry (`telemetry.sqlite`) and saved chats (`chats/`, private); your LoRAs (`loras/<slot>/`); a marker per running image or video job (`busy/`) that tells the guard not to unload that model; and sd-server's own folders (`sd-server/`: its scripts, previews and model catalog) |
| `~/.config/halo/` | catalog, slot choices, settings (`config.env`), your catalog additions and per-model flags (`models.user.json`), resolved quants, the generated router config, profiles, API keys (`apikeys.env`, mode 600; halo writes the keys it reads there to `router.env` for the router and `upstream.keys` for the model servers, both mode 600), and `client.env` from `halo export env` |
| `~/.config/systemd/user/halo-swap.service` | the router, a **user** unit, not a system one |
| `~/.config/systemd/user/halo-monitor.service` | only after `halo monitor enable`: the telemetry recorder and guard |
| `~/.local/share/applications/halo.desktop`, `~/.local/share/icons/.../halo.svg` | only after `halo gui --install-desktop` |
| `~/.config/autostart/halo.desktop` | only after `halo gui --autostart on` |
| `~/Pictures/halo/`, `~/Videos/halo/` | what `halo image` and `halo video` (and the app, and the MCP tools) make, each with a JSON file recording how; `-o` puts them elsewhere. The uninstaller lists them and leaves them to you |
| `~/.config/fish/completions/halo.fish` | only if fish is installed: tab completion, from `install.sh` |
| other programs' config: `~/.pi/agent/models.json`, `settings.json` and `mcp.json`, `~/.config/opencode/opencode.json`, `~/.aider.conf.yml`, `~/.continue/config.yaml`, `~/.config/litellm/halo.yaml`, `~/open-webui.env`, `~/.config/fish/conf.d/halo.fish`, `~/.codex/config.toml`, `~/.qwen/settings.json`, `~/.config/halo/claude-code.env` | only when you run `halo export <client> --write` (or press Apply in the app), after confirmation, with a `.halo-backup-<date>` copy of anything it changes |

To remove it:

```bash
U=~/.local/share/halo/uninstall.sh

bash $U                # asks before each group
bash $U --dry-run      # show what it would do, change nothing
bash $U --keep-models  # keep the weights and your LoRAs, remove everything else
```

It deletes only under `$HOME`, only after you confirm, and never calls sudo.
Client config that `export --write` merged into other programs is listed, not
deleted (their backups restore the old versions), and it tells you if Claude
Code still has halo as an MCP server. If it finds system files left by a
pre-release build — which did write to `/etc` before that behaviour was
removed — it reports them with the exact revert commands and leaves them
alone. A data or models directory that is a symlink (moved to another disk)
loses only the link unless you also say yes to removing what it points to.
Answering nothing, or hitting EOF, counts as "no".

System-level tuning is optional and printed, never applied:

```bash
halo tune     # shows what you could change, with rollback for each
```

### Confirming which copy you are running

`halo` on your PATH is `~/.local/bin/halo`, a link to the installed copy in
`~/.local/share/halo/`, not to the folder you unpacked or cloned. After
changing or updating the source, run `bash install.sh` again. If behaviour
does not match this README, check:

```bash
halo version                        # should print the current version
readlink -f "$(command -v halo)"
type -a halo                        # more than one line means a stale copy
```

Some pre-release builds copied the `halo` script to `~/.local/bin/halo` instead of
linking it; `bash install.sh` replaces such a stale copy cleanly.

## Install

```bash
bash install.sh              # copies halo into ~/.local/share/halo, links ~/.local/bin/halo
halo setup --with-hf         # builds llama.cpp, installs the service and the Hugging Face CLI
                             # add --with-whisper / --with-sd to also build speech and image/video servers
halo doctor                  # read-only check of the machine and the stack
halo models select           # or keep the defaults
halo models refresh          # which quant of each model fits your memory
halo models pull all
halo start
```

`halo setup` is idempotent. It checks dependencies and reports missing ones
with the `pacman` line to run — it will not install them for you. Upgrading
halo itself is `bash install.sh` again, then `halo restart` so the service
picks up the new unit. An upgrade also refreshes the catalog in
`~/.config/halo/models.json`, keeping the old copy as a dated `.bak` beside
it; your own additions in `models.user.json` are never touched.

Prefer windows to terminals? Everything is also in the desktop app:

```bash
halo gui                       # needs python-pyqt6 (and qt6-svg for its own look)
halo gui --install-desktop     # add it to the application menu
halo gui --autostart on        # start in the system tray at login
halo gui --tray                # start hidden in the tray
halo gui --quit                # quit the running app
```

### Recommended but optional

**`ccache`** — `sudo pacman -S ccache`. The first build takes about ten minutes
either way, but with ccache every later `halo update` reuses cached object
files and finishes in well under a minute. `setup` passes `-DGGML_CCACHE=ON`
when it finds ccache and `OFF` when it does not, so the build is quiet either
way.

**The tuning in `halo tune`** — raises GPU-addressable memory from roughly half
your RAM to 112 GiB. Without it you can run one large model at a time; with it,
both default chat models (Qwen3.6 for `coder`/`fast`, Inkling 2 for `reason`)
stay resident together and `qwen3.5-122b` fits at 4-bit.
See [Running untuned](#running-untuned) for what running without it costs.

### Keeping it current

A fresh `halo setup` installs the llama.cpp, stable-diffusion.cpp and
whisper.cpp commits, the llama-swap release and the huggingface_hub version
(for the `--with-hf` venv) named in `upstream.lock.json`: a combination tested
on this hardware. Re-running setup on an existing install moves llama.cpp to
the newest commit, as `update` does (a clone nothing was installed from yet
goes to the tested commit, as a fresh one does), and a repository you point
halo at with `HALO_*_REPO` is followed as it is, not pinned. `halo update`
moves to the newest llama.cpp and llama-swap, rebuilds whisper.cpp and
stable-diffusion.cpp from their newest commits when they are installed, and
moves the `--with-hf` venv to the tested huggingface_hub. It checks llama.cpp
and llama-swap before they replace anything that works:

- the new llama-server must accept every flag your router config uses;
- the new binaries must be self-contained: llama.cpp is built static
  (`-DBUILD_SHARED_LIBS=OFF`, as whisper.cpp is), and a binary that would load
  libraries from its build tree is not installed (checked with `readelf`
  when it is installed), so no later build can change the running server;
- the llama-swap download must match the sha256 GitHub publishes for it
  (when the release has one);
- the new llama-swap must accept your router config (`-validate`, when that
  llama-swap supports it).

If a check fails, the installed binaries stay and halo says why, and the
rollback target moves only when a new build installs; a
whisper.cpp or stable-diffusion.cpp that does not build keeps its installed
binary without failing the update. `halo update
--check` shows what is available for every installed part (the commit its
binaries were built from) against the tested pins, `halo update
--rollback` returns to the llama.cpp commit you had before, and `halo doctor`
checks the installed binaries against your config at any time. What is
installed is recorded in `~/.local/share/halo/upstream.installed.json`.

## The desktop app

`halo gui` is a PyQt6 app with a system tray icon. It is a thin client: every
change it makes is a `halo` command, run exactly as you would type it, so the
same validation, locks and confirmations apply, and a terminal and the app can
be used side by side. To stay responsive it reads state, the catalog and
settings by calling halo's own Python code on a worker thread rather than
starting `halo` every few seconds. Changes run one at a time, as the CLI's lock requires;
if a terminal command holds the lock, the app says which one and offers to
run when it finishes.

| Page | What it does | CLI underneath |
|---|---|---|
| Dashboard | router state, start/stop/restart, start at login, what is loaded with load/unload, live GPU busy, power, temperature, GTT, RAM, battery, request totals | `start` `stop` `restart` `enable` `disable` `load` `unload` `state` |
| Slots | a model drop-down per slot, quant pin, speculative decoding shown per slot, and an Actions menu: resolve, download, compare quants, speculative decoding, server flags, benchmark, chat, remove weights; add or remove slots; the memory plan | `models select` `refresh` `pull` `quants` `spec` `flags` `rm`, `slots`, `plan` |
| Chat | streaming chat with thinking shown apart, sampling sliders (catalog profile or custom), saved conversations, Markdown export; compare slots side by side; an Images tab (size, steps, seed, negative prompt, start from a picture, progress and cancel) and a Video tab with a player; buttons that switch between text, image and video mode | the router's `/v1/chat/completions` and sd-server's job API (`ask`, `image`, `video` and `mode` on the CLI) |
| Catalog | every model with its numbers, filter, use in a slot, forget your additions | `models options` `models select` `models forget` |
| Hugging Face Hub | search, discover, upgrades; per-repo quants with fit, the model card, add to a slot | `models search` `discover` `upgrades` `info` `readme` `add` |
| Activity | every command the app ran, with download progress, speed, ETA, cancel and retry | `models pull --json` progress events |
| Disk | space per slot, leftovers, free space, clean up with a preview | `models disk` `models clean --dry-run` then `--yes` |
| Logs | the service journal with follow, level and filter; llama-swap's live log; every request the router served with tokens, speed and how many drafted tokens were accepted | `logs --json`, `/logs/stream`, `/api/metrics/activity`, `usage` |
| Settings | a form for every setting, built from `config --schema`, with where each value comes from; a raw `config.env` editor that still validates through halo | `config --show` `--set` `--unset` |
| Profiles | save, load (with a diff and an autosave first), import, export | `profile` |
| Access and API keys | this machine, your network, or Tailscale; create, copy and revoke keys | `expose` `apikey` |
| Telemetry | live charts; hour, day and week history when the recorder runs | `telemetry` `monitor` `history` |
| Benchmarks | bench and bench-ctx, offering to unload first; history and a per-commit chart | `bench` `bench-ctx` `bench history` |
| Setup and update | setup (with the HF CLI, whisper.cpp and stable-diffusion.cpp), check for updates, update, roll back | `setup` `update --check` `update` `update --rollback` |
| Integrations | per client: where its config goes, whether that file exists, the steps, and an Apply button that puts it there | `export`, `export --write` |
| Doctor, System tuning, Help | the matching commands, with copy buttons where you run things yourself | `doctor` `tune` `help` |

The app follows Plasma's light or dark setting. The Appearance menu at the
bottom of the sidebar picks light, dark or system, or the desktop's own style
(Breeze) instead; `HALO_GUI_THEME=light|dark|system|native` overrides it for
one run. Its look is modelled on shadcn/ui, with the Inter font (SIL Open Font
License) and Lucide icons (ISC licence) bundled in `gui/halo_gui/resources`,
each with its licence.

Closing the window keeps the app in the tray. The tray icon is grey when the
router is stopped, blue when it runs with nothing loaded, green with a model
loaded, red when it failed; its menu starts, stops and restarts the router,
switches slot models, loads and unloads, and opens any page. You get a
notification when a long download or build finishes while the window is
hidden. Starting `halo gui` again brings the running window forward
(`halo gui --page slots` opens it on a page), and `halo gui --quit` quits it
(asking first if a change is still running); `HALO_GUI_DEBUG=1` logs every
command the app runs to stderr.

The GUI smoke test (`tests/gui/check_basics.py`) reads the command list from
halo's Python package (`halo.cli.COMMANDS`) and fails if any command has no
place in the app (shell completions excepted), so the two cannot drift.

## Slots, not models

`halo` thinks in **slots** — roles you fill, not fixed models:

| Slot | Purpose | Default |
|---|---|---|
| `coder` | Where real coding work goes; thinks first | Qwen3.6-35B-A3B Opus distill, abliterated (MTP) |
| `fast` | Low-latency edits, tool loops, agent turns; no thinking | Qwen3.6-35B-A3B Opus distill, abliterated (MTP) |
| `reason` | Harder problems; thinks at length | Inkling 2 Mini, uncensored (nokeep's v3; DSpark drafter) |

You can add your own, including embedding, rerank and speech-to-text slots
([More kinds of model](#more-kinds-of-model)) and image and video slots
([Images and video](#images-and-video)). By default `coder` and `fast` share
one Qwen3.6 model, loaded once, and `reason` runs Inkling 2 Mini beside it.
See "Speed-first layout" below for why, and how the slots still behave
differently.

Swap any of them:

```bash
halo models options                      # every choice with size and measured speed
halo models select                       # walk all three slots
halo models select fast                  # just one
halo models select coder qwen3-coder-next   # without prompts
```

Your choice is saved to `~/.config/halo/slots.conf` and the router config
regenerates automatically (`halo restart` applies it). The API model name is
always the *slot* name, so changing the underlying model never breaks your
editor config.

### Speed-first layout

The default layout is built for tokens per second at long context (128K out
of the box; 256K with `HALO_CTX_HEAVY=262144 HALO_CTX_FAST=262144`, see
[Configuring](#configuring)):

- **Two models, both resident.** `fast` and `coder` share one Qwen3.6
  `llama-server` (one warm prompt cache, weights stored once, in the first
  such slot's directory); `reason` runs Inkling 2 Mini in a second one.
  Together they are the router's text mode, so neither unloads the other,
  and with `HALO_PRELOAD=1` both are preloaded when the service starts when
  the memory plan says text mode fits (by default nothing loads until its
  first request or `halo load`). An image or video request swaps them out for the
  generation model, and the next chat request swaps them back
  ([Images and video](#images-and-video)).
- **Slots become request profiles.** A catalog model can publish `sampling`
  presets, and each slot names one with `profile`. llama-swap applies them
  per request name, so the same loaded model answers:
  - `coder`: thinking on, Qwen's coding sampling (temperature 0.6), with a
    1024-token thinking budget. On everyday coding requests that measured
    about 2x faster to a finished answer (a palindrome function: 48 s to
    21 s) with the same answers.
  - `fast`: thinking off, so no 1-2K thinking tokens before each answer. A
    trivial request drops from about 17 seconds to about 1.
  - `reason`: Inkling 2 Mini, thinking at `reasoning_effort` 0.9 with its
    authors' sampling (temperature 0.6, top_p 1.0), no thinking budget: the
    slot to use when getting it right matters more than time.

  Change a budget with `halo config --set HALO_THINK_coder=<tokens>` (-1
  for unlimited, 0 for none) and `halo restart`. Budgets work for every chat
  slot, including ones you add and models without sampling profiles, and
  with `HALO_SLOT_PARAMS=0`: a shared model gets llama.cpp's per-request
  `reasoning_budget_tokens`, a model only one slot uses gets
  `--reasoning-budget`. A profile that turns thinking off (`fast`) ignores
  it.

  Profiles override the client's sampling, because greedy decoding
  (`temperature: 0`, which some clients send) makes these models loop while
  thinking. To control sampling yourself, request the model id
  (`qwen3.6-35b-opus-abliterated`), which passes your parameters through, or set
  `HALO_SLOT_PARAMS=0`. The app's Chat page does the former in its "Custom"
  sampling mode.
- **Why Qwen3.6-35B-A3B.** It activates 3B parameters per token and only 10
  of its 40 layers use full attention, so the KV cache at 256K is about 2.7 GiB
with the q8_0 cache it runs (5 GiB at f16)
  and it keeps its speed deep into the context. It embeds MTP layers: on a
  Flow Z13 (llama.cpp b12826) it decodes 72.0 t/s raw, and served with its
  slot sampling 62.6 t/s plain, 85.7 t/s with MTP at draft 2.
- **Why the abliterated build.** huihui-ai's abliteration removes refusals
  from the same weights. It ships plain llama-quantize Q5_K (24 GiB), which
  reads fewer bytes per token than Unsloth's UD-Q5_K_XL (26 GiB). Measured
  head to head with the served settings: decode +18% empty, +14% at 64K,
  +9% at 196K, with the same prompt speed, MTP acceptance, 172K needle
  result, tool calls and coding answers. Unsloth's `qwen3.6-35b` stays one
  `halo models select` away.
- **Why the Opus distill.** huihui-ai's abliteration of a Claude-4.7-Opus
  reasoning distill of the same model. Same quant and the same speed per
  token, but it thinks far less before answering: measured 13.9 s to a
  finished coder answer instead of 19.3 s, 5.6 s instead of 37.5 s on a
  logic puzzle, with correct code, tool calls and the 197K needle. Its MTP
  drafts are accepted a little less often (80-83% vs 84-92%).
- **Why Q5, not Q4** (measured on Unsloth's quants). UD-Q4_K_XL decodes 5% faster on its own, but its MTP
  drafts are accepted less often (72% vs 80%), so both land at about 78 t/s.
  Q5 is the same speed at higher quality.
- **q8_0 KV cache.** The catalog runs Qwen3.6 with a q8_0 cache: decode
  measured +11% at 64K and +16% at 196K, the same at short context, and the
  197K needle test still passes.
- **Why Inkling 2 Mini on reason.** Thinking Machines' 26B MoE (3.4B
  active) with a looped core that runs part of the network more than once
  per token, trained for a 1M context; nokeep's v3 build removes refusals
  and curbs its over-thinking. In comparisons on this machine (22 single
  tasks four times each, plus agent projects with a test loop) it passed
  more hard one-shot coding, bug-fix and reasoning tasks than the Qwen3.6
  default, tied it on the agent projects, and took about 2.6 times as long
  overall. It decodes 34.3 t/s raw; served, 25.5 t/s plain and 31.9 t/s with
  its DSpark drafter. `halo models select --set reason=qwen3.6-35b-opus-abliterated`
  puts the faster model back.
- **Memory.** 24 GiB (Qwen) and 19 GiB (Inkling) of weights plus their KV
  caches at 256K leave room for a large prompt cache (`HALO_CACHE_RAM`),
  which keeps several long agent sessions warm.

Selecting different models per slot still works exactly as before: a model
used by one slot, without profiles, gets its own process under the slot name.
llama-swap then loads and unloads on demand: `coder` and `reason` are in the
`heavy` group, so only one is resident, `fast` can stay loaded alongside
either, and embedding, rerank and speech slots sit in an `aux` group that
stays loaded in every mode. Image and video slots are modes of their own.
Idle models unload after `HALO_IDLE_TTL` seconds (15 minutes by default).

### Keeping the catalog current

```bash
halo models upgrades
```

Two things, both mechanical:

- **What still fits.** Each selected model is checked against your current
  memory budget, which changes when you retune GTT or alter the context size.
  A model that no longer fits is reported before you hit it at load time.
- **Newer repos in families you already use.** Searches the Hub for the
  families of your *selected* models only — checking every catalogued term
  would mean over a dozen unauthenticated searches in a row and risk a rate limit. Pass
  terms to widen it: `halo models upgrades qwen3 glm`.

What it deliberately does **not** do is tell you which model is better. There is
no machine-readable source linking model quality to GGUF repos, so ranking
"improved" versions automatically would mean inventing a judgement. It surfaces
what is new and what fits; the choice stays yours.

### Finding more models

The shipped catalog is a starting point, not a limit. Any GGUF repo on Hugging
Face can be added:

```bash
halo models search devstral        # search by name; on a terminal, pick one to add
halo models info unsloth/Some-Model-GGUF     # what the Hub knows; 'models readme' prints its card
halo models add coder unsloth/Some-Model-GGUF
halo models forget some-model      # remove one you added
```

`search` reports each result's parameter count, architecture, context length,
and licence from the Hub's parsed GGUF metadata, plus the largest quant that
fits your budget — or a warning when nothing does. Gated repos are flagged so
you know to accept their terms first. Details cost one API call per result, so
only the first 8 are enriched (`HALO_SEARCH_DETAIL` changes that). `add` verifies the repo
resolves to a usable quant before writing anything, so a typo fails immediately
rather than at download time. Set `HF_TOKEN`, or log in once with
`hf auth login`, to raise the Hub's rate limit and reach gated repos.

Your additions live in `~/.config/halo/models.user.json`, which `halo setup`
never touches — the shipped `models.json` can be replaced without losing them.
An entry in that file with the same id as a shipped model overrides it (edit
the file for that; `halo models add` refuses an id already in the catalog).

Added models have no curated parameter counts, so they show as "size unknown";
`halo bench` records their speed in the benchmark history (`models quants`,
`bench history`), and you can add `params_total`/`params_active` to their
entry in `models.user.json` yourself.

### Available options

Run `halo models options` for the full, up-to-date list with sizes, measured
speeds, context and scores; `models.json` holds the same facts. Every shipped
chat option takes at least a 256K context; `halo models add` brings back any
model the catalog dropped (CHANGELOG.md says what was dropped and why).

**coder** — `qwen3-coder-next` · `flint` · `laguna-s` · `qwen3.8-27b` ·
`devstral-small-2` · `seed-oss-36b`

**fast** — `qwen3.6-35b-opus-abliterated` (the fast and coder default) ·
`qwen3.6-35b-abliterated` · `qwen3.6-35b-heretic` · `qwen3.6-35b` ·
`nemotron-3.5-lightning` · `granite-4-small`

**reason** — `inkling2-mini-unbound` (the reason default) · `qwen3.5-122b` ·
`qwen3.8-flash-next` · `qwen3.8-27b-abliterated` · `qwen3.5-122b-heretic` ·
`qwen3.8-flash-next-abliterated` · `qwen3.8-flash-next-abliterated-unsloth`
(needs `HALO_QUANT_BUDGET_GIB=92`) · `gemma-4-26b` · `gemma-4-31b` · `none`.
The 64 GiB and larger ones run alone.

**For slots you add** — embeddings: `nomic-embed-1.5`, `qwen3-embedding-0.6b` ·
rerank: `bge-reranker-v2-m3` · speech to text: `whisper-large-v3-turbo`,
`whisper-base-en` (for testing) · images: `minimax-h3-image`, `sd-turbo` (for
testing) · video: `hyperflow-h3-flash`, `ltx-2.5-distilled` · speculative
decoding drafts: `qwen3-0.6b-draft` (for Qwen3-tokenizer models)

An option marked "NEEDS FORK" will not load on the stock Vulkan build, and
`halo` warns you when you pick one; none of the shipped options need one.
Speeds in the catalog are decode tokens/sec on an ASUS ROG Flow Z13 (Strix
Halo, 128 GB, GTT raised to 112 GiB): `llama-bench` tg128, plus end-to-end
server numbers with MTP where a model has it.

## How model data is sourced

Two halves, deliberately split:

**Curated (`models.json`)** — anything needing judgement: parameter counts,
active parameters, measured tokens/sec on Strix Halo, published scores,
sampling profiles, MTP draft lengths, and whether a model needs a llama.cpp
fork. Edit it freely; `halo setup` saves your version with a timestamp
(`models.json.<date>.bak`) before replacing it.

**Resolved live (Hugging Face API)** — anything mechanical: which quants a repo
actually ships and what they weigh. `halo models refresh` queries the Hub,
groups files by quantization, sums shards, and picks a quant that fits your
budget (60% of GTT by default). A split upload missing some of its parts is
skipped with a warning, and a file the Hub gives no size for is shown as
unknown and never taken as fitting. Each slot is sized on its own, before any
KV cache, so refresh ends by checking the text models together and warns,
pointing at `halo plan`, when they would exceed GTT. Models that are not GGUF quant sets — whisper's
`.bin` files, image and video models with their encoder and VAE parts — have
their files named in the catalog instead and need no lookup. Image and video
entries also carry their measured time per result (`measured_s`), peak memory
(`peak_gib`), default size, steps and length (`gen_defaults`), and whether
their text encoder is abliterated (`uncensored`).

**Two limits shape that choice, and both matter on this hardware.** Decode speed
is set by how many bytes must be read per parameter, so the quant is a direct
speed dial rather than only a quality knob.

- Selection stops at `HALO_QUANT_CEILING` (default `UD-Q5_K_XL`) instead of
  taking the largest quant that happens to fit. Q8_0 is roughly half the
  tokens/sec of Q4_K_M for quality gains most people cannot detect. Raise it
  with `halo config --set HALO_QUANT_CEILING=Q8_0` if you want maximum
  fidelity. When nothing at or below the ceiling fits but a quant above it
  does, refresh takes the smallest one that fits and says so.
- Unquantized formats (BF16, F16, F32) are excluded entirely. They are 2 bytes
  per parameter, and RADV reports no native BF16 on Strix Halo, so those
  tensors are converted at runtime as well.

Both are overridden by pinning a quant per slot.

```bash
halo models refresh                       # resolve quants for selected models
halo models quants coder                  # compare every quant: size, fit, decode speed
halo config --set HALO_QUANT_coder=Q6_K   # pin one, then:
halo models refresh coder
halo models discover                      # find newer GGUF repos on the Hub
```

This is why quant filenames changing upstream do not break `pull` — the file
list comes from the Hub, not a hardcoded glob.

### Why scores are not fetched from a leaderboard

SWE-bench's leaderboard *is* machine-readable — it lives in `data/leaderboards.json`
in the swe-bench.github.io repo. It is still the wrong input here:

1. **Entries are systems, not models.** The board ranks scaffold+model
   combinations. No field maps to a GGUF repo.
2. **Most local models aren't on it.** The figures model cards quote are
   self-reported; official submission requires reasoning traces that
   open-weight labs mostly skip.
3. **Score is the wrong sort key for this box.** Ranking by SWE-bench puts
   GLM-5.2 (744B) and Kimi K3 (2.8T) on top — neither fits 128 GB. What decides
   your experience is *active* parameters and quantized footprint.

So scores live in `models.json`, marked with their source, and are shown with
an asterisk. They inform your choice; they do not drive it.

## Daily use

```bash
halo start / stop / restart
halo status        # service, slots, what is loaded, memory
halo load coder    # warm a model now; 'halo unload [slot|all]' frees memory
halo logs          # follow the service journal (--no-follow, --since today)
halo bench coder   # tokens/sec at the current context
halo bench-ctx     # compare 32K / 64K / 128K / 256K
halo bench history # every run, with model, quant and llama.cpp commit
halo bench sweep coder --apply   # find the fastest ubatch and KV cache type, and keep it
halo usage         # requests and tokens per model since the router started
halo image "..."   # a picture; 'halo video "..."' a clip; 'halo mode' which is loaded
halo enable        # start at login (prints the lingering command); 'halo disable' stops that
halo update        # rebuild llama.cpp, refresh llama-swap ('--check' first, '--rollback' to undo)
```

## Connecting clients

Any OpenAI-compatible client works with `http://127.0.0.1:8080/v1`, using a
slot name as the model, and an API key: the router always requires one, on
this machine too. halo creates one named `local` the first time it writes the
router config; `halo apikey show local` prints it, and `halo export` puts it
in the client's config for you.

Ask from the terminal:

```bash
halo ask fast "one-line summary of what MTP is"
git diff | halo ask coder --system "Review this diff. Be brief."
```

Client configuration, generated from your actual slots, contexts and API key.
Each export says which file it belongs in and what to do next; `--write` puts
it there after asking:

```bash
halo export opencode              # the config, where it goes, and the steps
halo export opencode --write      # merge it into ~/.config/opencode/opencode.json
halo export fish --write          # HALO_BASE_URL, HALO_API_KEY and HALO_MODEL for every new fish shell
```

| Client | Goes in | `--write` |
|---|---|---|
| `pi` | `~/.pi/agent/models.json` (or `$PI_CODING_AGENT_DIR`) | merges the `halo` provider, keeping your other providers; makes halo's first chat slot Pi's default model in `settings.json` only if you have none; registers halo's MCP server in `mcp.json` (so Pi can make pictures and clips) unless one named halo is there |
| `opencode` | `~/.config/opencode/opencode.json` | merges the `halo` provider; your default model is kept if you have one |
| `aider` | `~/.aider.conf.yml` | creates it; an existing one is never rewritten, add the printed lines yourself |
| `continue` | `~/.continue/config.yaml` | creates it; an existing one is never rewritten |
| `openwebui` | `~/open-webui.env` (for `docker run --env-file`) | writes it; or add the connection in Open WebUI's admin settings instead |
| `litellm` | `~/.config/litellm/halo.yaml` | creates it; an existing one is never rewritten |
| `env` | `~/.config/halo/client.env` | writes it (`HALO_BASE_URL`, `HALO_API_KEY`, `HALO_MODEL`; it never sets `OPENAI_*` for every program); source it from `~/.bashrc` or `~/.zshrc` |
| `fish` | `$XDG_CONFIG_HOME/fish/conf.d/halo.fish` (`~/.config/fish/...`) | writes the same `HALO_*` variables; fish loads it in every new shell |
| `mcp` | Claude Code's user settings | runs `claude mcp add --scope user halo -- halo mcp` |
| `codex` | `~/.codex/config.toml` | creates it (Responses API); an existing one is never rewritten |
| `qwen-code` | `~/.qwen/settings.json` | merges halo's slots into its OpenAI-compatible models; your default model is kept |
| `claude-code` | `~/.config/halo/claude-code.env` | writes `ANTHROPIC_*` variables for llama-server's Anthropic-compatible API; start with `(. ~/.config/halo/claude-code.env && claude)` |

Anything `--write` changes is copied to `<file>.halo-backup-<date>` first, and
a file holding an API key is made readable only by you. The app's
Integrations page shows the same destination, steps and an Apply button for
every target.
`halo pi-config` still prints Pi's provider block on its own; don't redirect
it over an existing `models.json`, which would replace your other providers.
In Pi, each slot keeps the thinking its sampling profile gives it (`coder`
and `reason` think, `fast` does not), and that wins over Pi's `/thinking`
level: switch thinking by switching slot with `/model`. With
`HALO_SLOT_PARAMS=0` the profiles are off and Pi's `/thinking` decides.
Inkling 2 slots (`reason` by default) are the exception: Pi's `/thinking`
low, medium and high set its `reasoning_effort` over the profile, and
`/thinking off` leaves the profile's.

halo is also an MCP server, so Claude Code (or any MCP client) can check the
stack and ask the local models:

```bash
claude mcp add --scope user halo -- halo mcp                     # read-only tools, plus ask_slot
claude mcp add --scope user halo -- halo mcp --allow-mutations   # also start/stop, switch, load/unload
pi mcp add halo -- halo mcp                                      # the same for Pi
halo mcp --print-config                             # print the Claude Code line and the JSON for other clients
```

Its tools: `halo_status`, `list_slots`, `catalog`, `ask_slot`,
`generate_image`, `generate_video`, `telemetry`, `memory_plan`,
`bench_history`, `router_logs`, and with `--allow-mutations`
`start_router`, `stop_router`, `select_model`, `load_slot`, `unload`. Every
tool runs the `halo` CLI, so the same checks and locks apply. It speaks MCP
2025-11-25: requests run concurrently (a `ping` answers while a model is
still writing), a cancelled request stops its halo process, results come as
structured content too, and halo's state, catalog, memory plan and router log
are readable as resources (`halo://state`, `halo://catalog`, `halo://plan`,
`halo://logs`). The generation tools take starting and reference pictures
only from picture files (checked by name and content) under your home folder,
not in hidden files or folders, since the result comes back to the client; and
their `out` never replaces a file.

Images: with `HALO_VISION=1` (`halo config --set HALO_VISION=1`, then
`halo restart`) a chat model whose vision projector (`mmproj`) is downloaded
gets it, and accepts images in `/v1/chat/completions`:

```bash
halo ask coder "What is in this screenshot?" --image ~/shot.png
```

The projector costs about 1 GiB more memory per model process.

Tab completion: `install.sh` sets it up for fish; for bash or zsh add
`source <(halo completions bash)` (or `zsh`) to your shell's rc file.

## Using it from other machines

The router listens on 127.0.0.1. To use the models from a phone or another
computer, create a key for it, then choose who can reach it:

```bash
halo apikey new phone        # prints the key; 'halo apikey show phone' again later
halo expose lan              # or: halo expose tailscale
halo expose local            # back to this machine only
```

The router requires a key on every request, on this machine too: llama-swap
starts processes on request and answers any web origin, so without a key any
program or web page that can reach the port could load models here. When
there is no key, halo creates one named `local` as it writes the router
config (setup, update, start, restart, expose, any model change) and says so;
revoking the last key replaces it with a new one (`local`, or `local2` if a
hand-written line holds that name). Keys are
kept in `~/.config/halo/apikeys.env` (mode 600). halo reads that file one
way only and writes what it found to `router.env`, which the service loads
into llama-swap's environment, and `upstream.keys`; `llama-swap.yaml` never
contains them. A value must be printable ASCII without spaces, quotes or a
backslash, and not start with `#` (halo's own keys always are); halo leaves
any other line in the file, does not use it, and says so. The model
servers behind the router (llama-server, sd-server) each listen on their own
loopback port and require the same keys, from `~/.config/halo/upstream.keys`
(mode 600, rewritten with every key change): a web page or another program
that finds such a port gets 401, while the router forwards your client's key
unchanged. Clients send it as `Authorization: Bearer <key>` (spelled
exactly so) or `x-api-key`; the router also takes Basic and other spellings,
but the model servers do not. whisper-server (speech-to-text slots) has no
key option and answers any web origin, so while one is loaded a web page
could send it audio and read the transcription; it cannot read your files.
halo itself,
the app, the guard and `halo export` use the first key automatically, and
connect to wherever the router listens (a Tailscale-only router refuses
loopback). Changes restart a running router so they apply at once. Firewall
rules are printed, never applied; Tailscale must be installed and up.

## Getting more out of the hardware

```bash
halo plan                    # do the selected models fit together? KV cache from each GGUF header
halo models quants coder     # every quant: size, fits, decode speed (measured or estimated)
halo models spec coder ngram-mod          # speculative decoding: auto|mtp|ngram-*|draft:<id>|none
halo models flags qwen3.6-35b --set cache_type_k=q8_0 --set cache_type_v=q8_0
halo update --check          # anything new? 'halo update --rollback' undoes a bad one
```

- **The memory plan** reads each model's GGUF header for its layers and KV
  heads, so the KV cache estimate is right for hybrid models (Qwen3.6 keeps a
  cache on only 10 of its 40 layers), for sliding-window layers (which keep
  only their window plus one batch) and for looped cores (Inkling 2 runs 12
  of its 24 blocks three times, each pass with its own cache: 8 full and 40
  sliding layer instances, 4.4 GiB at 256K). A drafter adds its weights and
  its own context, and compute buffers grow with `HALO_UBATCH`; measured on
  this machine the plan lands within a few percent, on the high side. The
  router runs one mode at a time, so the plan sizes each on its own: text is
  one heavy, one fast and every aux model (heavy models swap with each
  other); image and video are their largest model, at the peak measured for
  it, plus the small aux models. The worst mode is what has to fit.
- **Speculative decoding** guesses a few tokens cheaply and has the model
  check them in one pass. `auto` uses MTP layers when a model ships them,
  otherwise the model's catalog drafter (DSpark for `inkling2-mini-unbound`).
  `ngram-mod` reuses text already in the context, costs no memory, and helps
  most when editing code. `draft:<id>` uses a small model of the same family
  (the same tokenizer); `halo models pull <slot>` downloads it into the slot's
  `draft/` folder, and `models clean` keeps it. The app's request log shows
  how many drafted tokens were accepted.
- **Server flags** per model: context, KV cache type (q8_0 halves the cache),
  micro-batch, parallel slots, threads, and extra `--flag value` items, all
  validated before they reach the command llama-swap runs. Extra flags are
  tuning flags only (sampling, context and batches, cache types, flash
  attention, threads, GPU layers, rope/yarn, speculative decoding, load mode (`--load-mode`: mmap, mlock),
  reasoning): flags that change the address, open files or enable server
  tools (`--host`, `--tools`, `--log-file`, `--listen-ip`, …) are refused,
  and halo's own `--host 127.0.0.1 --port` always come last. They are stored in
  `models.user.json`, so they survive catalog updates.
- **Update and rollback.** `halo update` keeps the working binaries if the
  new ones fail halo's checks, and records the commit it replaces when it
  moves to a new one; `halo update --rollback` rebuilds that commit, and
  running it again returns. `halo doctor` checks the installed binaries
  against your router config (Compatibility) at any time.
- **Finding the fastest settings.** `halo bench sweep <slot>` runs
  llama-bench over ubatch 512/1024/2048 with the f16 and q8_0 KV cache and
  ranks them by the time of a typical agent turn; `--depth N` measures deep in
  the context, and `--apply` stores the winner as that model's flags.

## More kinds of model

Slots are not only for chat:

```bash
halo slots add embed --kind embedding && halo models select embed nomic-embed-1.5
halo slots add rerank --kind rerank   && halo models select rerank bge-reranker-v2-m3
halo setup --whisper-only             # builds whisper.cpp's server with Vulkan
halo slots add ears --kind stt        && halo models select ears whisper-large-v3-turbo
halo models pull all && halo restart
```

Image and video slots have [a section of their own](#images-and-video).

Embedding, rerank and speech slots live in an `aux` group that stays loaded
beside your chat models, and through image and video mode too. They are served under their slot names at
`/v1/embeddings`, `/v1/rerank` and `/v1/audio/transcriptions`. `halo slots`
lists every slot, and `halo slots rm <name>` removes one you added.

Newer image and video models ship in parts: a diffusion model, a text
encoder, a VAE and sometimes an audio VAE, often from different repos. A
catalog entry names them under `parts`
(`{"llm": {"repo": ..., "file": ...}, "vae": {...}}`). `halo models pull`
fetches each into the slot's directory, `models clean` keeps them, and the
model is served with `--diffusion-model`, `--llm`, `--vae`, `--audio-vae` and
so on instead of `--model`. A slot whose parts are not all on disk is not
served.

## Images and video

```bash
halo setup --sd-only                  # stable-diffusion.cpp's server, with Vulkan
halo slots add image --kind image     && halo models select image minimax-h3-image
halo slots add video --kind video     && halo models select video hyperflow-h3-flash
halo models pull image video && halo restart

halo image "a lighthouse in a storm, oil painting"          # ~/Pictures/halo/*.png
halo video "a corgi surfing at sunset, waves and gulls"     # ~/Videos/halo/, with sound
halo mode                                                   # text, image, video or idle
```

**One mode at a time.** The router runs text (your chat models: one heavy, one
fast, plus the small aux models), image or video, never two together, so each
gets the whole machine. Asking for a model of another mode unloads the current
one first. The first picture after coding waits for the chat models to unload
and the image model to load, and the next chat request switches back.
`halo mode image` switches ahead of time. `halo plan` shows the memory each
mode needs.

`halo image` and `halo video` save each result with a JSON file beside it
recording the prompt, seed, model and settings. They never replace a file:
`-o` naming a file refuses before the job starts if it, its `.json`, or (with
`-n`) a numbered `NAME-N` file exists. Size, steps and length
default to the model's own settings from the catalog. `--seed` repeats a
result, `--image` starts from a picture (for video, the first frame) and
`--ref` gives an editing model reference pictures. See `halo help image` and
`halo help video`. With the studio installed (below), both run on its ComfyUI,
which is faster here, and clips are MP4. On stable-diffusion.cpp, clips with
sound are AVI, because sd-server's WebM encoder is silent, and `--no-audio`
writes WebM. `HALO_GEN_BACKEND` picks the engine: `auto` (the default),
`comfyui` or `sdcpp`.

Clients can call the same server directly. `/v1/images/generations` is the
OpenAI-style route for images, using the slot name as the model. Both kinds
also have sd-server's job API at
`/upstream/<slot>/sdcpp/v1/img_gen` and `/vid_gen`, polled at
`/upstream/<slot>/sdcpp/v1/jobs/<id>`, which is what halo uses. The desktop
app's Chat page has Images and Video tabs, and halo's MCP server has
`generate_image` and `generate_video` tools that Pi and other agents can use.

**Which models, and why.** Every candidate was timed on this machine (Strix
Halo, Vulkan/RADV, stable-diffusion.cpp), each with the whole machine:

| Images, 1024×1024 | Per image | Peak GTT |
|---|---|---|
| **MiniMax-H3-Image** (Q8_0, 6 steps) | **21 s** | 41 GiB |
| Z-Image-Turbo (Q8_0, 8 steps) | 36 s | 13 GiB |
| Qwen-Image-2.1-Turbo (Q8_0, 8 steps; the old default) | 45 s | 24 GiB |
| FLUX.3 Image Klein (Q8_0, 16 steps) | 55 s | 12 GiB |
| Krea 2 Turbo (Q8_0, 8 steps) | 66 s | 22 GiB |

| Video, 5 s at 768×432, 24 fps, with sound | Per clip | Peak GTT |
|---|---|---|
| LTX-2.5 distilled (Q8_0, 8 steps, tiled VAE) | 3.4 min | 51 GiB |
| **HyperFlow H3 Flash** (Q8_0, 4 steps) | **5.5 min** | 42 GiB |
| HyperFlow H3 Flash (6 steps) | 7.9 min | 42 GiB |
| MiniMax-H3 (Q4_K_M, 20 steps) | 27 min | 41 GiB |

MiniMax-H3-Image was the fastest and is the second-ranked open-weights image
model on Artificial Analysis's board; its Q4 quant is no faster than Q8 here.
For video, HyperFlow keeps the open board's leader (MiniMax-H3) at a quarter of
its time; LTX-2.5 is faster still but follows prompts less closely and has no
uncensored text encoder.

**Uncensored.** Both MiniMax models use the Ultra-Heretic abliteration of
their Qwen3-VL-32B text encoder, so the encoder does not soften prompts (its
pictures stay closest to the stock encoder's of the abliterations tried).
That is as far as abliteration goes: the diffusion weights are not
abliterated, so content a model never learned needs a LoRA. Put LoRA files in
`~/.local/share/halo/loras/<slot>/` and add `--lora NAME[:WEIGHT]`.

**One GPU dispatch, one timeout.** The kernel resets the GPU when a single
compute dispatch runs past its timeout. LTX-2.5's VAE decoding a whole 5 s
clip did, so its catalog entry decodes in tiles (`--vae-tiling
--temporal-tiling`). A model of your own that fails with "ErrorDeviceLost"
probably needs the same.


### The studio: SwarmUI on ComfyUI

```bash
halo setup --swarm-only     # ComfyUI with ROCm PyTorch, and SwarmUI (about 9 GB)
halo swarm                  # opens http://127.0.0.1:7801
halo swarm stop             # frees the GPU for text again
```

Once installed, the studio's ComfyUI also runs `halo image`, `halo video`, the
app's Images and Video tabs and the MCP tools, because it is faster here (below).
stable-diffusion.cpp stays for other models, for `--ref`, for video from a
first or last frame (ComfyUI would read those pictures with the text encoder's
vision part, which the uncensored encoder lacks), and when
`HALO_GEN_BACKEND=sdcpp`. The studio itself is for working by hand: SwarmUI's Generate tab for pictures, and ComfyUI's node editor
(SwarmUI's Comfy Workflow tab) for video and anything else, such as editing,
inpainting, upscaling and control. It uses the same weights as your image and
video slots, linked under `~/.local/share/halo/studio/models` rather than
copied, with the uncensored text encoder: SwarmUI downloads nothing. Video
starts from the HyperFlow workflows under `halo/` in the workflow list, set to
halo's 4 steps.

ComfyUI is a mode of its own in the router: opening the studio unloads the
text, image and video models, and asking for any of them unloads ComfyUI.
SwarmUI connects to ComfyUI directly (`HALO_COMFY_PORT`, 8188), so ComfyUI has
no idle timeout; `halo swarm stop` or another mode unloads it.

Measured on this machine at full power (on AC, performance profile), warm:

| | stable-diffusion.cpp, Vulkan | ComfyUI, ROCm 10.2 |
|---|---|---|
| MiniMax-H3-Image, 1024×1024, 6 steps | 19 s | 16 s (11 s when the prompt repeats) |
| HyperFlow H3 Flash, 5 s at 768×432 with sound | 5.8 min | 2.8 min |

ComfyUI runs
halo's GGUF weights with a few patches of halo's (`comfyui_nodes/halo_nodes.py`):
it recognises the text-only uncensored encoder, supplies the image model's
sampling config that the GGUF lacks, and dequantises the diffusion model once
instead of on every step (37 s per picture without that). PyTorch comes from
AMD's ROCm 10.2 wheels for gfx1151 in a private venv, so nothing is installed
system-wide; .NET for SwarmUI is private too. Versions are pinned in
`upstream.lock.json`.

## Profiles

```bash
halo profile save docked --note "256K context, big coder"
halo profile save battery --note "32K, small model"
halo profile show battery        # the difference from the current setup
halo profile load battery        # shows the difference, asks, autosaves first
halo config --set HALO_PROFILE_ON_BATTERY=battery --set HALO_PROFILE_ON_AC=docked
```

A profile holds `config.env`, slot choices (with speculative decoding), your
catalog additions and resolved quants. It never holds API keys or
`HALO_LISTEN`: who can reach the router changes only with `halo expose`, so
loading a profile keeps the current exposure (an older profile that sets
`HALO_LISTEN` has it ignored, with a note). Loading merges the profile's
resolved quants into `resolved.json`, so models it doesn't mention keep theirs. With the recorder running (`halo
monitor enable`), the last line makes halo switch profiles when you unplug and
plug back in, restarting a running router so the profile applies.

Profiles can be shared (`halo profile export <name> <file.tar.gz>`, `halo
profile import <file>`). An imported profile may only set halo's own settings
and slot choices — anything else is refused, including server flags in its
catalog additions that `halo models flags` would not accept — and every load
checks that again, because the guard loads profiles with nobody watching. An
import that fails these checks leaves an existing profile of that name as it
was.

## Watching the machine

```bash
halo telemetry               # GPU busy, power, clock, temperature, GTT, fans, battery
halo telemetry --watch 2     # keep printing
halo top                     # full-screen: telemetry, what is loaded, request totals
halo monitor enable          # record in the background (a second user unit)
halo history --since 86400   # what it recorded
```

Readings come from sysfs and `/proc` and need no root (`halo-metrics`). The
recorder keeps full detail for a day and one row a minute for 30 days in
`~/.local/share/halo/telemetry.sqlite`.

The recorder also runs a guard. A thin tablet under sustained inference gets
hot, and a model left loaded drains the battery, so you can have halo unload
models, with a desktop notification, when:

```bash
halo config --set HALO_GUARD_TEMP_C=92 --set HALO_GUARD_SUSTAIN_S=30
halo config --set HALO_GUARD_ON_BATTERY=unload-heavy --set HALO_GUARD_BATTERY_PCT=25
```

`unload-heavy` unloads the heavy chat models and any image or video model.
The heat condition must hold for the whole sustain window, and the guard acts
again only after the GPU cools 5 °C below the limit. It waits for in-flight
requests and for a picture or clip being made, retries an unload the router refused, and never changes power
profiles or anything else system-wide: it asks the router to unload, or (with
`HALO_PROFILE_ON_AC`/`HALO_PROFILE_ON_BATTERY`) loads a halo profile and
restarts the router (a restart refused because another halo command holds
the lock is retried on later checks).
Heat does not wait for requests forever, because a busy GPU is a hot one: past
the sustain window the guard unloads anyway once the GPU is 5 °C over the
limit, or has stayed over it for another 120 s. The guard runs before each
reading is stored, so a full disk or a locked telemetry database costs
readings, not protection. A limit that is not a number (`HALO_GUARD_TEMP_C=90C`)
or a GPU temperature that cannot be read is logged once in the monitor's
journal and listed under `warnings` by `halo guard --once`, which checks right now.

## Configuring

```bash
halo config                                   # guided: context, idle TTL, mmap, MTP, prompt cache, budget, quant ceiling, port
halo config --show                            # every effective setting, and where it came from
halo config --set HALO_IDLE_TTL=3600          # without prompts; checked before anything is written
halo config --unset HALO_UBATCH               # back to the default
halo config --edit                            # the raw file in $EDITOR
```

Every setting is listed by `halo help config` and `halo config --show`;
`halo config --schema --json` gives each one's type and presets, and the app's
Settings page is built from that table.

For the fastest 256K setup on a tuned 128 GB machine, these were measured on
a Flow Z13:

```bash
HALO_CTX_HEAVY=262144
HALO_CTX_FAST=262144
HALO_UBATCH=1024        # +13-18% prompt processing; 2048 was slower
HALO_IDLE_TTL=0         # never unload the chat models
HALO_CACHE_RAM=32768    # prompt cache, MiB
```

The guided path shows each setting's current value with a few presets, and for
context sizes it estimates how long a full context takes to ingest — that wait
is the practical limit on how much context is worth having. Answers are written
as you confirm them, so interrupting keeps what you have already set.

## Scripting: --json

Every command accepts `--json`, `--yes` and `--quiet`, anywhere on the line.

- Read commands print exactly one JSON document: `status`, `state`, `version`,
  `doctor` (as events), `tune`, `plan`, `config --show`, `config --schema`,
  `models list`, `options`, `disk`, `search`, `discover`, `upgrades`, `info`,
  `readme`, `quants`, `spec`, `flags <id>`, `clean --dry-run`, `slots`,
  `profile list`/`show`, `apikey list`/`show`, `expose`, `export <client>`,
  `update --check`, `bench history`, `telemetry`, `history`, `monitor status`,
  `usage`, `ask`, `image`, `video`, `mode`.
- Commands that change things print JSON Lines as they go and end with
  `{"ev":"done","rc":N}`; downloads add `download_start`, `progress` and
  `download_end` events, benchmarks `bench_row`, `ctx_start` and `ctx_row`.
  `logs --json` prints one `{ts, prio, msg}` object per line.
- Exit codes: 0 ok, 1 error, 2 usage, **3** a confirmation was needed (pass
  `--yes`), **75** another halo command holds the lock (benchmarks take it
  too, so weights cannot be removed or replaced mid-run). `halo state --json`
  names the holder, going by the lock itself rather than the pid in the lock
  file; `HALO_LOCK_WAIT=<seconds>` waits for it instead.

The interactive commands all have non-interactive forms:

```bash
halo models select --set coder=qwen3-coder-next --set fast=qwen3.6-35b
halo config --set HALO_CTX_HEAVY=65536 --set HALO_IDLE_TTL=3600
halo config --unset HALO_UBATCH
halo models clean --yes
halo models rm reason --dry-run          # then --yes
halo export pi --write --yes
```

`config --set` checks every value against the setting's type before writing
anything, so one bad value leaves `config.env` untouched. `halo help json` has
the details.

## Freeing disk space

If you have switched quants at any point, run `halo models disk` first.
`hf download` never removes anything, so switching quants leaves the old files
in place — a slot can end up holding both a Q5 and an IQ4 set.

```bash
halo models disk               # what each slot uses, plus free space
halo models clean --dry-run    # what would go
halo models clean              # delete weights no longer in use
halo models rm coder           # delete one slot's weights (asks; --dry-run previews)
```

`clean` compares what is on disk against the resolved file list and removes
the difference, along with the weights in directories that no longer match a
slot (other files there are listed and left alone). It skips any slot with no
resolved list rather than guessing, and any slot whose resolved files are not
all downloaded yet (after a refresh or a profile load, what is there may be
what the router serves). It keeps draft models in use, the encoder and VAE
parts of image and video models, and the weights your saved profiles use
(including the ones `HALO_PROFILE_ON_AC`/`_ON_BATTERY` name; `autosave-*`
profiles only when named there), and says which it kept for a profile. It
removes only the folders it empties, and `--dry-run` lists those too. LoRAs live
outside the models directory and are never touched. The app's Disk page previews and asks the same way.

The Hugging Face cache under `~/.cache/huggingface` is shown by `disk` but
never touched, since other tools share it. Clear it with `hf cache rm <repo>`
(or `hf cache prune`).

## Choosing a context size

Prefill is the bottleneck on this hardware, and its cost scales with how much
context is already in the KV cache. What matters is not raw throughput but how
long a full context takes to ingest before the first token appears.

```bash
halo unload coder
halo bench-ctx coder          # or: halo bench-ctx coder 16384 32768
```

Each size loads the model again, so budget several minutes per size. Progress
is printed before and after each one, with how long it took, since llama-bench
itself stays silent until it finishes. Sizes that do not fit are reported as
such rather than crashing. The output gives prefill rate, decode rate, and the
time to fill that context:

```
  CONTEXT    PREFILL      DECODE       FILL TIME      NOTE
  32K        244 t/s      33.0 t/s     2m 14s         noticeable
  64K        198 t/s      31.0 t/s     5m 31s         painful
```

Pick the largest size whose wait you accept, then
`halo config --set HALO_CTX_HEAVY=<tokens>` and `halo restart`. Smaller
contexts also free GTT, which is what lets two models stay resident at once;
`halo plan --ctx <tokens>` shows the memory either way.

## Running untuned

`halo` reads `/sys/module/ttm/parameters/pages_limit` to learn how much memory
the GPU can address, rather than assuming a tuned value. On a stock kernel TTM
defaults to roughly half of RAM, so a 128 GB Flow Z13 reports about **64 GiB**.

That is a real constraint, not a fatal one:

| Model | Size | Untuned (~64 GiB) |
|---|---|---|
| `qwen3.6-35b-opus-abliterated` | ~25 GB | comfortable |
| `qwen3-coder-next` | ~46-55 GB | fits alone |
| `qwen3.5-122b` | ~58 GB at 4-bit | needs tuning; untuned budget forces a 2-bit quant |
| `minimax-h3-image`, `hyperflow-h3-flash` | 41-42 GiB at peak | fits: image and video run alone |
| `ltx-2.5-distilled` | 51 GiB at peak | fits |

The quant budget defaults to 60% of detected GTT, so `halo models refresh` will
automatically pick smaller quants on an untuned machine. What you lose is
headroom: if `halo plan` says text mode (Qwen3.6 for `coder`/`fast` plus
Inkling 2 for `reason`) does not fit, halo (with `HALO_PRELOAD=1`) preloads
only the first, and the other loads on its first request. Pick smaller models or contexts so the
plan fits.

If you later apply the tuning from `halo tune`, re-run `halo models refresh` and
it will pick larger quants on its own.

## Design notes

- halo is one Python package (`src/halo`, standard library only) behind a
  small launcher; the desktop app and the MCP server use the same code. The
  router config is generated by `swapconfig.py`; settings are declared once
  in `settings.py`, which `config`, `config --schema` and the app's Settings
  page read (`halo help config` describes them in prose). The tests pin its behaviour: golden router configs, recorded
  command output, and an inventory test that fails when anything a user can
  reach has no test.
- Upstream versions are pinned in `upstream.lock.json` (see
  [Keeping it current](#keeping-it-current)).
- Every generated chat command uses `--jinja`. Without it, tool-calling breaks
  in every agent client.
- mmap is used by default. Loading without it (`--load-mode none`, which
  `HALO_NO_MMAP=1` sets; older llama.cpp called it `--no-mmap`) reads the file into page cache and then
  copies it into a second full-size buffer, which measured 1m48s versus 32s for
  a 55 GiB model on Strix Halo, and pushed the machine into swap. Set
  `HALO_NO_MMAP=1` only if you actually observe load thrash.
- The KV cache is f16 unless the catalog says otherwise for a model:
  qwen3.6-35b ships q8_0, measured faster to decode at 64K and beyond with no
  loss at short context and prompt speed within a few percent. Change it per
  model with `halo models flags <id> --set cache_type_k=...`; your choice
  wins over the catalog, and `halo models flags <id>` shows what is in
  effect. `halo bench` and `bench-ctx` measure with the same cache type and
  ubatch the router uses.
- `--parallel 1` is the default. Speculative decoding inverts and roughly
  halves throughput at higher parallelism on this hardware. Embedding and
  rerank slots use 4, since they serve many short requests.
- MTP speculative decoding is on for models whose GGUF embeds MTP layers
  (catalog field `"mtp"`, the draft length). The model drafts its own next
  tokens, which is where `--parallel 1` pays off. Measured on a Flow Z13,
  served with the slot's sampling: `qwen3.6-35b-opus-abliterated` 62.6 ->
  85.7 t/s at draft length 2 (llama.cpp b12826), `qwen3.5-122b` 24 -> 36 t/s
  at 3. Longer drafts were slower (the 122B managed 28 t/s at 6), so the
  catalog ships the measured best rather than vendor suggestions. No draft
  model is downloaded for MTP. Set `HALO_MTP=0` to turn it off everywhere, or
  choose per slot with `halo models spec`.
- Some builds ship their MTP head as a separate file instead
  (`mtp-<model>-<quant>.gguf`; in the catalog, `qwen3.8-flash-next-abliterated`). Catalog entries with
  `"mtp_sidecar": true` resolve, download and budget that head with the
  weights (Q8_0 preferred; `"mtp_quant"` picks another), and halo serves it
  with `--spec-type draft-mtp --spec-draft-model <head>`. Without the head on
  disk the model is served without MTP.
- Models without MTP layers can name a catalog drafter instead (`"drafter"`,
  with `"draft_n"` as the draft length). `inkling2-mini-unbound` uses
  `inkling2-mini-dspark`, a DSpark head from another repository
  (`"draft_type": "dspark"`, fixed `"files"`). Under `auto`, `halo models
  pull` downloads it into the slot's `draft/` folder, `models clean` keeps it,
  and halo serves it with `--spec-type draft-dspark --spec-draft-model
  <drafter>`. Without the drafter on disk the model is served without it;
  `HALO_MTP=0` and `halo models spec <slot> none` turn it off too.
- `HALO_UBATCH` sets `--ubatch-size`. Unset, llama.cpp's default applies.
  A larger physical batch can speed prefill; measure with
  `llama-bench -ub 512,1024,2048` before changing it.
- The resolver never treats speculative-decoding sidecars (`MTP/`, `mtp-*`,
  `dspark*`, `dflash*`) as quants. They carry quant labels of their own, and
  counted as quants, a 2.5 GB MTP head would "fit" in place of a 100 GB
  model. An MTP head is only added beside the weights for `mtp_sidecar`
  entries.
- API keys reach llama-swap as `${env.HALO_KEY_*}` macros, loaded by the unit
  from `router.env` (which halo writes from `apikeys.env`), so the router config can be pasted into an issue
  without leaking a key. A macro whose variable is unset stops llama-swap
  from starting, rather than running with an empty key list.
- Values that end up on a command line llama-swap runs — binary and model
  paths, extra flags, catalog `args` — are quoted or checked against an
  allowlist of tuning flags for that server (llama-server, sd-server or
  whisper-server); a hand-edited or imported override that fails is dropped
  with a warning naming the flag, not passed on.
- `KillSignal=SIGINT`; `llama-server` has ignored SIGTERM on some builds.
- Modes are llama-swap's `matrix` router: one variable per model process and
  one set per mode (`text`, `image`, `video`), the small aux models in every
  set. A request outside the current set makes llama-swap evict it. A
  `# heavy:` comment in the router config lists what `unload-heavy` unloads.
- sd-server runs image and video as background jobs and cannot report being
  busy, so halo keeps a marker file fresh in `~/.local/share/halo/busy/` while
  it polls a job, and the guard reads it. Before polling, halo checks the
  router's `/running` list: polling through `/upstream` would load a model
  that another mode just evicted.
- Image and video servers use `--vae-tiling` where one GPU dispatch would
  otherwise run past the kernel's compute timeout and reset the GPU
  (`ErrorDeviceLost`).

## Catastrophic failure modes

Four things could genuinely ruin your day. All are mitigated, none is
eliminated.

**Filling the disk.** CachyOS defaults to btrfs, where a full filesystem is
not a soft failure: it can go effectively read-only and refuse even `rm` until
a balance is run, and a full root partition breaks logins, journald, and the
desktop session. A handful of models is easily 100+ GB. `models pull` refuses to start a
download that would leave under 5 GiB free, counting every download in the
run. It does **not** monitor during the download, so a concurrent disk filler
can still get you.

**Memory exhaustion.** The service cgroup is a brake, not a wall — GPU
allocations through GTT are not reliably charged to it. A model larger than
available memory pushes the machine into swap and can invoke the kernel OOM
killer, which chooses its victim system-wide and may kill your compositor and
unsaved work with it. `models refresh` sizing quants to 60% of detected GTT,
and `halo plan` before you load a combination, are the real protection here.

**Exposing the router.** `halo expose lan` or `tailscale` lets others make
this machine load and run models. The router always requires an API key, kept
out of the config, but a bearer token is not a firewall: on an untrusted
network, use Tailscale rather than `lan`, and `halo expose local` when you are
done.

**Executing third-party binaries.** `setup` runs a prebuilt `llama-swap` from
GitHub releases (its sha256 is checked: the pinned one on setup, and on update
the one GitHub publishes, when it publishes one; nothing is signed, so that
only proves it is the file that was pinned or published), compiles upstream llama.cpp
(and whisper.cpp and stable-diffusion.cpp if you ask), and `pull` uses
pip-installed Hugging Face code. Any of these could be compromised upstream,
and all run with your full user privileges. This is not fixable within the
design; run as a dedicated user or in a container if the risk matters to you.

Not on the list: hardware damage. Sustained inference is a real thermal load
on a Flow Z13, but the SoC throttles and shuts down long before anything is
harmed. You will get slow, not broken.

## Getting help

```bash
halo help                      # one-screen overview
halo help bench-ctx            # detail for one command
halo help models clean         # detail for a subcommand
halo bench-ctx --help          # same thing
```

Every command has a detailed topic with a synopsis, examples, and the
gotchas specific to it, including every `models` subcommand, the uninstaller,
and `halo help json` for scripting. The app's Help page shows the same topics.

## Tests

```bash
bash tests/run_all.sh                         # every suite except the HALO_E2E ones, no network, a sandbox each
bash tests/run_all.sh -j                      # the same, all suites at once (about 45 s instead of 2 min)
UPDATE=1 bash tests/test_commands.sh          # re-record output after an intended change (review the diff)
HALO_E2E=1 bash tests/test_e2e.sh             # real downloads (a few GB of small models, cached) and real models on the GPU
HALO_E2E=1 bash tests/test_e2e_rollback.sh    # update and rollback with three real llama.cpp builds
HALO_E2E=1 bash tests/test_sweep.sh           # nearly every command and subcommand, for real, in a sandbox
```

| Suite | Covers |
|---|---|
| `test_config.sh` | the generated router config against golden files; `models clean` and `rm` safety |
| `test_json.sh` | the `--json` contract, non-interactive forms, exit codes, locking, download progress |
| `test_features.sh` | speculative decoding, server flags, slot kinds, the memory plan, API keys and exposure, export and `--write`, profiles, MCP, update and rollback (as root, as in CI, the unreadable-file check is skipped: `chmod 000` doesn't stop root) |
| `test_commands.sh` | every command whose output does not depend on the machine, against recorded output: exit code, stdout, stderr and the systemctl, journalctl, router and Hub calls it made (stubs, a fake router and a fake Hub); a `sudo` that refuses is on the PATH throughout |
| `test_data_safety.sh` | commands that write or delete your data: image and video saves never overwrite (sidecars included), `models clean` keeps what saved profiles and not-yet-downloaded quants need, `profile import`/`load` are checked, atomic and leave `HALO_LISTEN` alone, settings are re-read after a lock wait, symlinked client configs stay symlinks, the MCP server takes only picture files from your home folder and saves only inside it |
| `test_guard_resolve.py` | Hub output reaching the terminal, unknown quant sizes, refresh's memory check, the lock probe, benchmarks under the lock, the boot preload with an unknown KV cache |
| `test_inventory.py` | every command, `models` subcommand, export target, help topic, setting and MCP tool has a test that covers it |
| `test_catalog.py` | the catalog schema |
| `test_docs.py` | the documentation against the code: every command, setting and default, export target, speculative decoding mode and help topic appears in the help, the README and the app; usage errors exit 2; the version agrees everywhere |
| `test_install.sh` | install, upgrade (catalog backups) and uninstall in a throwaway `HOME` |
| `test_build_safety.sh` | build, update and install safety with stub builds: static, self-contained llama.cpp binaries, the rollback target, `update --check` against the installed build, the tested pin on setup, the launcher's isolation, staged installs and uninstall's symlink handling |
| `test_resolve.py` | quant parsing and choice in `halo-resolve` |
| `test_metrics.py` | telemetry, the recorder and the guard, on a fake sysfs |
| `test_access.sh` | the extra-flag allowlist (including imported profiles and image models), halo's address last, the router's API key always set, paths with spaces, and the app's private single-instance socket; with llama-swap installed, a generated config served on loopback refuses requests without the key |
| `test_upstream.py` | how halo judges its llama.cpp clone and pin: doctor's pin note, setup and `update --check`, rollback records, clone detection (worktrees, bare and nested repositories, `GIT_DIR`, unreadable folders) and the git errors it quotes |
| `test_studio.py` | the image and video studio without installing it: the router entry and its mode, the model links SwarmUI and ComfyUI share (the encoder under the name SwarmUI asks for, so it downloads nothing), the HyperFlow workflows, SwarmUI's settings and unit |
| `test_gui_smoke.py` | every page of the desktop app, headless, with clicks going through the real CLI and a fake router (with sd-server's job API for the Images and Video tabs); it runs the files in `tests/gui/`: `harness.py` (sandbox, fake router, app) and one `check_*.py` per area (basics, each page's features, chat, page fixes, core, appearance, launcher), in order, in one app |
| `test_e2e.sh` | chat, draft speculative decoding, embeddings, rerank, speech, images, switching modes, API keys, the GUI's chat client, MCP, the guard and a non-loopback router, on real hardware |
| `test_e2e_rollback.sh` | `update`, `update --check` and `update --rollback` with real builds |
| `test_sweep.sh` | nearly every command and subcommand run for real (a full `setup`, benchmarks, Hub requests, loading models), with your binaries and weights hard-linked into a sandbox |

Every suite runs halo under its own config and data directories and its own
`HOME`, and the end-to-end tests run their own llama-swap on a free port, so
none of them touches your service, config, weights or other programs' files.

## Version history

See [CHANGELOG.md](CHANGELOG.md).
