# halo

One command, and a desktop app, to run a local LLM stack on an AMD Strix Halo
machine (Ryzen AI Max+ 395 / gfx1151) running CachyOS.

```
llama.cpp (Vulkan/RADV) ─┐
whisper.cpp (speech)    ─┼─>  llama-swap  ->  http://127.0.0.1:8080/v1
stable-diffusion.cpp    ─┘    (one OpenAI-compatible endpoint; model names are slot names)
```

What it does:

- **Builds and runs the stack**: llama.cpp with Vulkan, llama-swap as a
  systemd user service, optionally whisper.cpp and stable-diffusion.cpp.
- **Picks and downloads models**: a curated catalog plus any GGUF repo on
  Hugging Face, with the quant chosen live to fit your memory.
- **Serves them under stable names** (*slots*: `coder`, `fast`, `reason`, and
  any you add for embeddings, reranking, speech or images), so changing the
  model never breaks a client's config.
- **Tunes them**: speculative decoding (MTP, n-gram, draft models), per-model
  server flags, a memory planner, benchmarks with history.
- **Connects clients**: config for Crush, OpenCode, Aider, Continue, Open
  WebUI, LiteLLM and your shell, put in place on request; an MCP server; API
  keys and access from your network or Tailscale.
- **Watches the machine**: GPU, power, temperatures and memory, a recorder,
  and a guard that unloads models when the tablet runs hot or on battery.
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

It does **not** mean the script cannot affect your machine. Running as your
own user, it can still:

- **Fill your disk.** Three models is 100+ GB. `models pull` refuses to start a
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
  lets other computers make this one load and run models. halo refuses to do
  that without an API key, but a key is not a firewall.
- **Execute third-party code.** This is the largest residual risk and it is
  not removable:
  - `setup` compiles llama.cpp (and, if you ask, whisper.cpp and
    stable-diffusion.cpp) from upstream source and runs it.
  - `setup` downloads a prebuilt `llama-swap` binary from GitHub releases and
    executes it. There is no signature verification.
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
| `~/.local/share/halo/` | the scripts (`halo`, `halo-resolve`, `halo-metrics`, `halo-mcp`) and the desktop app; llama.cpp, whisper.cpp and stable-diffusion.cpp sources and binaries; llama-swap; models; the optional Hugging Face venv; benchmark history (`bench.jsonl`), recorded telemetry (`telemetry.sqlite`) and saved chats (`chats/`, private) |
| `~/.config/halo/` | catalog, slot choices, settings (`config.env`), your catalog additions and per-model flags (`models.user.json`), resolved quants, the generated router config, profiles, API keys (`apikeys.env`, mode 600), and `client.env` from `halo export env` |
| `~/.config/systemd/user/halo-swap.service` | the router, a **user** unit, not a system one |
| `~/.config/systemd/user/halo-monitor.service` | only after `halo monitor enable`: the telemetry recorder and guard |
| `~/.local/share/applications/halo.desktop`, `~/.local/share/icons/.../halo.svg` | only after `halo gui --install-desktop` |
| `~/.config/autostart/halo.desktop` | only after `halo gui --autostart on` |
| other programs' config: `~/.config/crush/crush.json`, `~/.config/opencode/opencode.json`, `~/.aider.conf.yml`, `~/.continue/config.yaml`, `~/.config/litellm/halo.yaml`, `~/open-webui.env`, `~/.config/fish/conf.d/halo.fish` | only when you run `halo export <client> --write` (or press Apply in the app), after confirmation, with a `.halo-backup-<date>` copy of anything it changes |

To remove it:

```bash
U=~/.local/share/halo/uninstall.sh

bash $U                # asks before each group
bash $U --dry-run      # show what it would do, change nothing
bash $U --keep-models  # keep the weights, remove everything else
```

It deletes only under `$HOME`, only after you confirm, and never calls sudo.
Client config that `export --write` merged into other programs is listed, not
deleted (their backups restore the old versions), and it tells you if Claude
Code still has halo as an MCP server. If it finds system files left by a
pre-release build — which did write to `/etc` before that behaviour was
removed — it reports them with the exact revert commands and leaves them
alone. Answering nothing, or hitting EOF, counts as "no".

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

Some pre-release builds copied the script to `~/.local/bin/halo` instead of
linking it; `bash install.sh` replaces such a stale copy cleanly.

## Install

```bash
bash install.sh              # copies halo into ~/.local/share/halo, links ~/.local/bin/halo
halo setup --with-hf         # builds llama.cpp, installs the service and the Hugging Face CLI
                             # add --with-whisper / --with-sd to also build speech and image servers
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
halo gui                       # needs python-pyqt6
halo gui --install-desktop     # add it to the application menu
halo gui --autostart on        # start in the system tray at login
halo gui --tray                # start hidden in the tray
```

### Recommended but optional

**`ccache`** — `sudo pacman -S ccache`. The first build takes about ten minutes
either way, but with ccache every later `halo update` reuses cached object
files and finishes in well under a minute. `setup` passes `-DGGML_CCACHE=ON`
when it finds ccache and `OFF` when it does not, so the build is quiet either
way.

**The tuning in `halo tune`** — raises GPU-addressable memory from roughly half
your RAM to 112 GiB. Without it you can run one large model at a time; with it,
`coder` and `fast` stay resident together and `qwen3.5-122b` fits at 4-bit.
See [Running untuned](#running-untuned) for what running without it costs.

## The desktop app

`halo gui` is a PyQt6 app with a system tray icon. It is a thin client: every
change it makes is a `halo` command, run exactly as you would type it, so the
same validation, locks and confirmations apply, and a terminal and the app can
be used side by side. Changes run one at a time, as the CLI's lock requires;
if a terminal command holds the lock, the app says which one and offers to
run when it finishes.

| Page | What it does | CLI underneath |
|---|---|---|
| Dashboard | router state, start/stop/restart, start at login, what is loaded with load/unload, live GPU busy, power, temperature, GTT, RAM, battery, request totals | `start` `stop` `restart` `enable` `disable` `load` `unload` `state` |
| Slots | a model drop-down per slot, quant pin, speculative decoding shown per slot, and an Actions menu: resolve, download, compare quants, speculative decoding, server flags, benchmark, chat, remove weights; add or remove slots; the memory plan | `models select` `refresh` `pull` `quants` `spec` `flags` `rm`, `slots`, `plan` |
| Chat | streaming chat with thinking shown apart, sampling sliders (catalog profile or custom), saved conversations, Markdown export; compare slots side by side; an Images tab for image slots | the router's `/v1/chat/completions` and `/v1/images/generations` (`ask` on the CLI) |
| Catalog | every model with its numbers, filter, use in a slot, forget your additions | `models options` `models select` `models forget` |
| Hugging Face Hub | search, discover, upgrades; per-repo quants with fit, the model card, add to a slot | `models search` `discover` `upgrades` `info` `readme` `add` |
| Activity | every command the app ran, with download progress, speed, ETA, cancel and retry | `models pull --json` progress events |
| Disk | space per slot, leftovers, free space, clean up with a preview | `models disk` `models clean --dry-run` then `--yes` |
| Logs | the service journal with follow, level and filter; llama-swap's live log; every request the router served with tokens, speed and how many drafted tokens were accepted | `logs --json`, `/logs/stream`, `/api/metrics/activity` |
| Settings | a form for every setting, built from `config --schema`, with where each value comes from; a raw `config.env` editor that still validates through halo | `config --show` `--set` `--unset` |
| Profiles | save, load (with a diff and an autosave first), import, export | `profile` |
| Access and API keys | this machine, your network, or Tailscale; create, copy and revoke keys | `expose` `apikey` |
| Telemetry | live charts; hour, day and week history when the recorder runs | `telemetry` `monitor` `history` |
| Benchmarks | bench and bench-ctx, offering to unload first; history and a per-commit chart | `bench` `bench-ctx` `bench history` |
| Setup and update | setup (with the HF CLI, whisper.cpp and stable-diffusion.cpp), check for updates, update, roll back | `setup` `update --check` `update` `update --rollback` |
| Integrations | per client: where its config goes, whether that file exists, the steps, and an Apply button that puts it there | `export`, `export --write` |
| Doctor, System tuning, Help | the matching commands, with copy buttons where you run things yourself | `doctor` `tune` `help` |

Closing the window keeps the app in the tray. The tray icon is grey when the
router is stopped, blue when it runs with nothing loaded, green with a model
loaded, red when it failed; its menu starts, stops and restarts the router,
switches slot models, loads and unloads, and opens any page. You get a
notification when a long download or build finishes while the window is
hidden. Starting `halo gui` again brings the running window forward
(`halo gui --page slots` opens it on a page); `HALO_GUI_DEBUG=1` logs every
command the app runs to stderr.

A test (`tests/test_gui_smoke.py`) reads the command list out of the `halo`
script and fails if any command has no place in the app, so the two cannot
drift.

## Slots, not models

`halo` thinks in **slots** — roles you fill, not fixed models:

| Slot | Purpose | Default |
|---|---|---|
| `coder` | Where real coding work goes; thinks first | Qwen3.6-35B-A3B Opus distill, abliterated (MTP) |
| `fast` | Low-latency edits, tool loops, agent turns; no thinking | Qwen3.6-35B-A3B Opus distill, abliterated (MTP) |
| `reason` | Harder problems; thinks at length | Qwen3.6-35B-A3B Opus distill, abliterated (MTP) |

You can add your own, including embedding, rerank, speech-to-text and image
slots ([More kinds of model](#more-kinds-of-model)). By default all three chat
slots are one model, loaded once. See "Speed-first layout" below for why, and
how the slots still behave differently.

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

The default is built for tokens per second at a 256K context:

- **One model, one process.** Slots that select the same model share a
  single `llama-server`. Nothing is swapped or reloaded, there is one warm
  prompt cache, and the weights are stored and downloaded once (in the
  first such slot's directory). It is preloaded when the service starts,
  including when you have added embedding, speech or image slots.
- **Slots become request profiles.** A catalog model can publish `sampling`
  presets, and each slot names one with `profile`. llama-swap applies them
  per request name, so the same loaded model answers:
  - `coder`: thinking on, Qwen's coding sampling (temperature 0.6), with a
    1024-token thinking budget. On everyday coding requests that measured
    about 2x faster to a finished answer (a palindrome function: 48 s to
    21 s) with the same answers.
  - `fast`: thinking off, so no 1-2K thinking tokens before each answer. A
    trivial request drops from about 17 seconds to about 1.
  - `reason`: thinking on, Qwen's general sampling (temperature 1.0), no
    thinking budget: the slot to use when quality matters more than time.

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
  of its 40 layers use full attention, so the KV cache at 256K is about 5 GiB
  and it keeps its speed deep into the context. It embeds MTP layers:
  measured 57 -> 79 t/s on a Flow Z13.
- **Why the abliterated build.** huihui-ai's abliteration removes refusals
  from the same weights. It ships plain llama-quantize Q5_K (25 GB), which
  reads fewer bytes per token than Unsloth's UD-Q5_K_XL (27 GB). Measured
  head to head with the served settings: decode +18% empty, +14% at 64K,
  +9% at 196K, with the same prompt speed, MTP acceptance, 172K needle
  result, tool calls and coding answers. Unsloth's `qwen3.6-35b` stays one
  `halo models select` away.
- **Why the Opus distill.** huihui-ai's abliteration of a Claude-4.7-Opus
  reasoning distill of the same model. Same quant and the same speed per
  token, but it thinks far less before answering: measured 13.9 s to a
  finished coder answer instead of 19.3 s, 5.6 s instead of 37.5 s on a
  logic puzzle, with correct code, tool calls and the 197K needle. Its MTP
  drafts are accepted a little less often (80-83% vs 84-92%), so MTP decode
  is about 79 t/s instead of 81.
- **Why Q5, not Q4** (measured on Unsloth's quants). UD-Q4_K_XL decodes 5% faster on its own, but its MTP
  drafts are accepted less often (72% vs 80%), so both land at about 78 t/s.
  Q5 is the same speed at higher quality.
- **q8_0 KV cache.** The catalog runs Qwen3.6 with a q8_0 cache: decode
  measured +11% at 64K and +16% at 196K, the same at short context, and the
  197K needle test still passes.
- **Memory.** 26 GiB of weights plus a few GiB of KV at 256K leaves room
  for a large prompt cache (`HALO_CACHE_RAM`), which keeps several long agent
  sessions warm.

Selecting different models per slot still works exactly as before: a model
used by one slot, without profiles, gets its own process under the slot name.
llama-swap then loads and unloads on demand: `coder` and `reason` share the
`heavy` group, so only one is resident, `fast` can stay loaded alongside
either, and embedding, rerank, speech and image slots sit in an `aux` group
that stays loaded beside everything. Idle models unload after
`HALO_IDLE_TTL` seconds (15 minutes by default).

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
A model you add with the same id as a shipped one overrides it.

Added models have no curated parameter counts or measured speeds, so they show
as "size unknown" until you run `halo bench` on them.

### Available options

Run `halo models options` for the full, up-to-date list with parameters,
speeds, and scores. A summary:

Every shipped chat option takes at least a 256K context. Entries that could
not (gpt-oss, GLM-4.7-Flash, Qwen3-14B) or that newer releases superseded
(Qwen3-Coder-30B, Qwen3-30B-2507, Qwen3-Next-80B) were removed in September
2026; `halo models add` brings any of them back. In November 2026,
Xing4.0-29B-A4B was tested and left out: on this hardware it hung the GPU's
compute queue (amdgpu fence timeouts) and slowed to about 11 t/s at 64K
context. Since 2026-11-12 the chat options are Unsloth's quants plus
abliterated builds of them; Laguna-XS (AtomicChat) and the ISTA GSQ build of
Qwen3.8-Flash-Next were dropped.

**coder** — `qwen3-coder-next` (55G, ~47 t/s) · `flint` (40B-A3B, 30G, ~61
t/s, no MTP, always thinks) · `laguna-s` (118B-A8B, 54G) ·
`qwen3.8-27b` (dense, MTP, slow) · `devstral-small-2` (24B dense, 384K ctx) ·
`seed-oss-36b` (36B dense, 512K ctx)

**fast** — `qwen3.6-35b-opus-abliterated` (huihui-ai's abliteration of an
Opus reasoning distill; 25G Q5_K, ~70 t/s, ~79 with MTP, short thinking; the
default everywhere) · `qwen3.6-35b-abliterated` (huihui-ai, 25G Q5_K, ~70
t/s, ~81 with MTP; the default until 2026-11-17) · `qwen3.6-35b-heretic`
(llmfan46's Heretic build, 25G Q5_K_M, ~70 t/s, ~79 with MTP) ·
`qwen3.6-35b` (Unsloth, 26G, ~60 t/s, 79 with MTP) · `nemotron-3.5-lightning` (28G, 1M ctx, MTP) ·
`granite-4-small` (32B, 9B active, Mamba, 1M ctx)

**reason** — `qwen3.5-122b` (58G, 10B active, ~25 t/s, 36 with MTP) ·
`qwen3.8-flash-next` (125B-A6B, UD-IQ1_M 64 GiB; run it alone) ·
`qwen3.8-27b-abliterated` (dense, 19 GiB, ~11 t/s, 24 with MTP 3) ·
`qwen3.5-122b-heretic` (Q3_K_L 65 GiB, MTP; run it alone) ·
`qwen3.8-flash-next-abliterated` (SC117, IQ2_XS 64 GiB plus a separate MTP
head; run it alone) · `qwen3.8-flash-next-abliterated-unsloth` (huihui-ai,
88 GiB UD-IQ4_XS; needs `HALO_QUANT_BUDGET_GIB=92`) · `gemma-4-26b` (14G, QAT) · `gemma-4-31b` (17G, dense, QAT) · `none`

**For slots you add** — embeddings: `nomic-embed-1.5` (768 dimensions, tiny),
`qwen3-embedding-0.6b` (multilingual, 32K) · rerank: `bge-reranker-v2-m3` ·
speech to text: `whisper-large-v3-turbo`, `whisper-base-en` (small, for
testing) · images: `qwen-image-2.1-turbo` (Qwen-Image-2.1 Turbo, 8 steps,
1024×1024 in ~43 s; 16 GB in three parts), `sdxl-turbo`, `sd-turbo` (512×512 in
a few seconds) · speculative decoding drafts:
`qwen3-0.6b-draft` (for Qwen3-tokenizer models)

Options marked "NEEDS FORK" will not load on the stock Vulkan build, and
`halo` warns you when you pick one. None of the shipped options need a fork
now: Laguna's base support is in upstream llama.cpp, and only its DFlash
speculative decoding still requires poolside's fork.

Speeds are decode tokens/sec measured on an ASUS ROG Flow Z13 (Strix Halo,
128 GB, GTT raised to 112 GiB) with `llama-bench` tg128, plus end-to-end
server numbers with MTP where a model has it. Models without a speed have not
been run on it yet. A cooled mini-PC will be somewhat faster.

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
budget (60% of GTT by default). Models that are not GGUF quant sets — whisper's
`.bin` files, single-file image models — have their files named in the catalog
instead and need no lookup.

**Two limits shape that choice, and both matter on this hardware.** Decode speed
is set by how many bytes must be read per parameter, so the quant is a direct
speed dial rather than only a quality knob.

- Selection stops at `HALO_QUANT_CEILING` (default `UD-Q5_K_XL`) instead of
  taking the largest quant that happens to fit. Q8_0 is roughly half the
  tokens/sec of Q4_K_M for quality gains most people cannot detect. Raise it
  with `halo config --set HALO_QUANT_CEILING=Q8_0` if you want maximum
  fidelity.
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
2. **Most local models aren't on it.** GLM-4.7-Flash's 59.2 and Laguna XS's
   70.9 are self-reported model-card figures; official submission requires
   reasoning traces that open-weight labs mostly skip.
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
halo enable        # start at login (prints the lingering command)
halo update        # rebuild llama.cpp, refresh llama-swap ('--check' first, '--rollback' to undo)
```

## Connecting clients

Any OpenAI-compatible client works with `http://127.0.0.1:8080/v1`, using a
slot name as the model. Without API keys any key string is accepted; with them
(see [Using it from other machines](#using-it-from-other-machines)) send one.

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
halo export fish --write          # OPENAI_* variables for every new fish shell
```

| Client | Goes in | `--write` |
|---|---|---|
| `crush` | `~/.config/crush/crush.json` | merges the `halo` provider into your file and makes halo Crush's large and small model; everything else is kept |
| `opencode` | `~/.config/opencode/opencode.json` | merges the `halo` provider; your default model is kept if you have one |
| `aider` | `~/.aider.conf.yml` | creates it; an existing one is never rewritten, add the printed lines yourself |
| `continue` | `~/.continue/config.yaml` | creates it; an existing one is never rewritten |
| `openwebui` | `~/open-webui.env` (for `docker run --env-file`) | writes it; or add the connection in Open WebUI's admin settings instead |
| `litellm` | `~/.config/litellm/halo.yaml` | creates it; an existing one is never rewritten |
| `env` | `~/.config/halo/client.env` | writes it; source it from `~/.bashrc` or `~/.zshrc` |
| `fish` | `~/.config/fish/conf.d/halo.fish` | writes it; fish loads it in every new shell |
| `mcp` | Claude Code's user settings | runs `claude mcp add --scope user halo -- halo mcp` |

Anything `--write` changes is copied to `<file>.halo-backup-<date>` first, and
a file holding an API key is made readable only by you. The app's
Integrations page shows the same destination, steps and an Apply button.
`halo crush-config` still prints Crush's block on its own; don't redirect it
over an existing `crush.json`, which would replace your other settings.

halo is also an MCP server, so Claude Code (or any MCP client) can check the
stack and ask the local models:

```bash
claude mcp add halo -- halo mcp                     # read-only tools, plus ask_slot
claude mcp add halo -- halo mcp --allow-mutations   # also start/stop, switch, load/unload
halo mcp --print-config                             # print the line above, and the JSON for other clients
```

Its tools: `halo_status`, `list_slots`, `catalog`, `ask_slot`, `telemetry`,
`memory_plan`, `bench_history`, `router_logs`, and with `--allow-mutations`
`start_router`, `stop_router`, `select_model`, `load_slot`, `unload`. Every
tool runs the `halo` CLI, so the same checks and locks apply.

## Using it from other machines

The router listens on 127.0.0.1. To use the models from a phone or another
computer, create an API key, then choose who can reach it:

```bash
halo apikey new phone        # prints the key; 'halo apikey show phone' again later
halo expose lan              # or: halo expose tailscale
halo expose local            # back to this machine only
```

halo refuses to listen beyond this machine without a key: llama-swap starts
processes on request, so an open port lets anyone load models here. Keys are
kept in `~/.config/halo/apikeys.env` (mode 600) and reach llama-swap as
environment variables, so `llama-swap.yaml` never contains them. halo itself,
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
  cache on only 10 of its 40 layers). Heavy models swap with each other, so
  the worst case is one heavy, one fast and every aux model at once.
- **Speculative decoding** guesses a few tokens cheaply and has the model
  check them in one pass. `auto` uses MTP layers when a model ships them.
  `ngram-mod` reuses text already in the context, costs no memory, and helps
  most when editing code. `draft:<id>` uses a small model of the same family
  (the same tokenizer); `halo models pull <slot>` downloads it into the slot's
  `draft/` folder, and `models clean` keeps it. The app's request log shows
  how many drafted tokens were accepted.
- **Server flags** per model: context, KV cache type (q8_0 halves the cache),
  micro-batch, parallel slots, threads, and extra `--flag value` items, all
  validated before they reach the command llama-swap runs. They are stored in
  `models.user.json`, so they survive catalog updates.
- **Update and rollback.** `halo update` records the commit it replaces;
  `halo update --rollback` rebuilds that commit, and running it again returns.

## More kinds of model

Slots are not only for chat:

```bash
halo slots add embed --kind embedding && halo models select embed nomic-embed-1.5
halo slots add rerank --kind rerank   && halo models select rerank bge-reranker-v2-m3
halo setup --whisper-only             # builds whisper.cpp's server with Vulkan
halo slots add ears --kind stt        && halo models select ears whisper-large-v3-turbo
halo setup --sd-only                  # builds stable-diffusion.cpp's server with Vulkan
halo slots add paint --kind image     && halo models select paint qwen-image-2.1-turbo
halo models pull all && halo restart
```

They live in an `aux` group that stays loaded beside your chat models, and are
served under their slot names at `/v1/embeddings`, `/v1/rerank`,
`/v1/audio/transcriptions` and `/v1/images/generations`. The desktop app's
Chat page has an Images tab for the last one. `halo slots` lists every slot,
and `halo slots rm <name>` removes one you added.

Newer image models ship in parts: a diffusion model, a text encoder and a VAE,
often from different repos. A catalog entry names them under `parts`
(`{"llm": {"repo": ..., "file": ...}, "vae": {...}}`); `halo models pull`
fetches each into the slot's directory, `models clean` keeps them, and the
model is served with `--diffusion-model`, `--llm` and `--vae` instead of
`--model`. A slot whose parts are not all on disk is not served.

## Profiles

```bash
halo profile save docked --note "256K context, big coder"
halo profile save battery --note "32K, small model"
halo profile show battery        # the difference from the current setup
halo profile load battery        # shows the difference, asks, autosaves first
halo config --set HALO_PROFILE_ON_BATTERY=battery --set HALO_PROFILE_ON_AC=docked
```

A profile holds `config.env`, slot choices (with speculative decoding), your
catalog additions and resolved quants. With the recorder running (`halo
monitor enable`), the last line makes halo switch profiles when you unplug and
plug back in, restarting a running router so the profile applies.

Profiles can be shared (`halo profile export <name> <file.tar.gz>`, `halo
profile import <file>`). An imported profile may only set halo's own settings
and slot choices — anything else is refused — and every load checks that
again, because the guard loads profiles with nobody watching.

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

The heat condition must hold for the whole sustain window, and the guard acts
again only after the GPU cools 5 °C below the limit. It waits for in-flight
requests, retries an unload the router refused, and never changes power
profiles or anything else system-wide; it only asks the router to unload.
`halo guard --once` checks right now.

## Configuring

```bash
halo config                                   # guided: context, idle TTL, budget, quant ceiling, port
halo config --show                            # every effective setting, and where it came from
halo config --set HALO_IDLE_TTL=3600          # without prompts; checked before anything is written
halo config --unset HALO_UBATCH               # back to the default
halo config --edit                            # the raw file in $EDITOR
```

Every setting is listed, with its type and presets, by `halo help config` and
`halo config --show`; the app's Settings page is built from the same table.

For the fastest 256K setup on a tuned 128 GB machine, these were measured on
a Flow Z13:

```bash
HALO_CTX_HEAVY=262144
HALO_CTX_FAST=262144
HALO_UBATCH=1024        # +13-18% prompt processing; 2048 was slower
HALO_IDLE_TTL=0         # never unload the one model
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
  `ask`.
- Commands that change things print JSON Lines as they go and end with
  `{"ev":"done","rc":N}`; downloads add `download_start`, `progress` and
  `download_end` events, benchmarks `bench_row`, `ctx_start` and `ctx_row`.
  `logs --json` prints one `{ts, prio, msg}` object per line.
- Exit codes: 0 ok, 1 error, 2 usage, **3** a confirmation was needed (pass
  `--yes`), **75** another halo command holds the lock. `halo state --json`
  names the holder; `HALO_LOCK_WAIT=<seconds>` waits for it instead.

The interactive commands all have non-interactive forms:

```bash
halo models select --set coder=qwen3-coder-next --set fast=qwen3.6-35b
halo config --set HALO_CTX_HEAVY=65536 --set HALO_IDLE_TTL=3600
halo config --unset HALO_UBATCH
halo models clean --yes
halo models rm reason --dry-run          # then --yes
halo export crush --write --yes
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
the difference, along with directories that no longer match a slot. It skips
any slot with no resolved list rather than guessing, and keeps draft models in
use. The app's Disk page previews and asks the same way.

The Hugging Face cache under `~/.cache/huggingface` is shown by `disk` but
never touched, since other tools share it. Clear it with `hf cache delete`.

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

The quant budget defaults to 60% of detected GTT, so `halo models refresh` will
automatically pick smaller quants on an untuned machine. What you lose is
co-residency: `coder` and `fast` can no longer both stay loaded, so llama-swap
unloads one to load the other. Switching costs a model load, not a failure.

If you later apply the tuning from `halo tune`, re-run `halo models refresh` and
it will pick larger quants on its own.

## Design notes

- Every generated chat command uses `--jinja`. Without it, tool-calling breaks
  in every agent client.
- mmap is used by default. `--no-mmap` reads the file into page cache and then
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
  tokens, which is where `--parallel 1` pays off. Measured on a Flow Z13:
  `qwen3.6-35b` 57 -> 79 t/s at draft length 2, `qwen3.5-122b` 24 -> 36 t/s
  at 3. Longer drafts were slower (the 122B managed 28 t/s at 6), so the
  catalog ships the measured best rather than vendor suggestions. No draft
  model is downloaded for MTP. Set `HALO_MTP=0` to turn it off everywhere, or
  choose per slot with `halo models spec`.
- Some models ship their MTP head as a separate file instead (every
  Qwen3.8-Flash-Next build: `mtp-<model>-Q8_0.gguf`). Catalog entries with
  `"mtp_sidecar": true` resolve, download and budget that head with the
  weights (Q8_0 preferred; `"mtp_quant"` picks another), and halo serves it
  with `--spec-type draft-mtp --spec-draft-model <head>`. Without the head on
  disk the model is served without MTP.
- `HALO_UBATCH` sets `--ubatch-size`. Unset, llama.cpp's default applies.
  A larger physical batch can speed prefill; measure with
  `llama-bench -ub 512,1024,2048` before changing it.
- The resolver never treats speculative-decoding sidecars (`MTP/`, `mtp-*`,
  `dspark*`, `dflash*`) as quants. They carry quant labels of their own, and
  counted as quants, a 2.5 GB MTP head would "fit" in place of a 100 GB
  model. An MTP head is only added beside the weights for `mtp_sidecar`
  entries.
- API keys reach llama-swap as `${env.HALO_KEY_*}` macros, loaded by the unit
  from `apikeys.env`, so the router config can be pasted into an issue
  without leaking a key. A macro whose variable is unset stops llama-swap
  from starting, rather than running with an empty key list.
- Values that end up on a command line llama-swap runs — model paths, extra
  flags, catalog `args` — are quoted or validated against a conservative
  pattern; a hand-edited override that fails validation is dropped, not
  passed on.
- `KillSignal=SIGINT`; `llama-server` has ignored SIGTERM on some builds.

## Catastrophic failure modes

Four things could genuinely ruin your day. All are mitigated, none is
eliminated.

**Filling the disk.** CachyOS defaults to btrfs, where a full filesystem is
not a soft failure: it can go effectively read-only and refuse even `rm` until
a balance is run, and a full root partition breaks logins, journald, and the
desktop session. Three models is 100+ GB. `models pull` refuses to start a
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
this machine load and run models. halo requires an API key first and keeps it
out of the config, but a bearer token is not a firewall: on an untrusted
network, use Tailscale rather than `lan`, and `halo expose local` when you are
done.

**Executing third-party binaries.** `setup` runs a prebuilt `llama-swap` from
GitHub releases with no signature verification, compiles upstream llama.cpp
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
bash tests/run_all.sh                         # every suite below, no network, a sandbox each
HALO_E2E=1 bash tests/test_e2e.sh             # real downloads (~3.6 GB, cached) and real models on the GPU
HALO_E2E=1 bash tests/test_e2e_rollback.sh    # update and rollback with three real llama.cpp builds
HALO_E2E=1 bash tests/test_sweep.sh           # every command and subcommand, for real, in a sandbox
```

| Suite | Covers |
|---|---|
| `test_config.sh` | the generated router config against golden files; `models clean` and `rm` safety |
| `test_json.sh` | the `--json` contract, non-interactive forms, exit codes, locking, download progress |
| `test_features.sh` | speculative decoding, server flags, slot kinds, the memory plan, API keys and exposure, export and `--write`, profiles, MCP, update and rollback |
| `test_resolve.py` | quant parsing and choice in `halo-resolve` |
| `test_metrics.py` | telemetry, the recorder and the guard, on a fake sysfs |
| `test_gui_smoke.py` | every page of the desktop app, headless, with clicks going through the real CLI and a fake router |
| `test_e2e.sh` | chat, draft speculative decoding, embeddings, rerank, speech, images, API keys, the GUI's chat client, MCP, the guard and a non-loopback router, on real hardware |
| `test_e2e_rollback.sh` | `update`, `update --check` and `update --rollback` with real builds |
| `test_sweep.sh` | every command and subcommand run for real (a full `setup`, benchmarks, Hub requests, loading models), with your binaries and weights hard-linked into a sandbox |

Every suite runs halo under its own config and data directories and its own
`HOME`, and the end-to-end tests run their own llama-swap on a free port, so
none of them touches your service, config, weights or other programs' files.

## Version history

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

**Fixes made before release**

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
