"""The text of `halo help`: the overview, then one entry per topic (aliases
share one, separated by |). {B}, {R} and {D} are bold, reset and dim;
{VERSION} is halo's version; the overview also fills {ENDPOINT}, {AUTH},
{SLOTS} and {HOME_DIR}. Literal braces are doubled."""

OVERVIEW = """\
{B}halo {VERSION}{R} - local LLM stack for AMD Strix Halo on CachyOS

  {B}Setup{R}  (nothing outside $HOME is ever written)
    setup                Build llama.cpp, install the user service
    setup --with-hf      Same, plus the Hugging Face CLI in a private venv
    setup --whisper-only Build whisper.cpp for speech-to-text slots
    setup --sd-only      Build stable-diffusion.cpp for image and video slots
    setup --swarm-only   Install the studio (SwarmUI on ComfyUI, ROCm)
    doctor               Read-only report on this machine
    version              halo's version; --json adds llama.cpp and llama-swap
    tune                 Print optional system tuning; applies nothing
    update               Rebuild llama.cpp and refresh llama-swap, checked first
    config               Guided setup of context, TTL and budget
    config --show        Print every effective setting
    config --set K=V     Change settings without prompts (--unset K resets)
    gui                  The desktop app, with a system tray icon

  {B}Models{R}
    models list          Each slot: model, resolved quant, size, speed
    models options       Every candidate per slot, with scores
    models select [slot] Interactively choose a model for a slot
    models select <slot> <id>   Choose without prompts
    models refresh       Ask the Hub which quant fits, per selected model
    models discover [q]  Search the Hub for newer GGUF repos
    models info <repo>   What the Hub knows; 'models readme' for the card
    models search <name> Search by name, with details, then add to a slot
    models upgrades [q]  What still fits, and newer repos in your families
    models add <slot> <repo>   Add any Hugging Face GGUF repo
    models forget <id>   Remove a model you added
    models pull <slot>   Download a slot's model (or several), or 'all'
    models rm <slot>     Delete a slot's weights
    models disk          Show disk used per slot, plus free space
    models clean         Delete leftover weights (--dry-run to preview)

  {B}Running{R}
    start                Start the router (models load on first request)
    stop                 Stop it, freeing all memory
    restart              Regenerate config and unit, then restart
    status               Service state, slots, loaded models, memory
    state --json         Everything in one JSON document (what the app reads)
    load <slot>          Load a slot's model now; 'unload [slot|all]' frees it
    logs [n]             Follow the service log
    enable               Start at login (prints the lingering command)
    disable              Do not start at login
    bench [slot]         Measure tokens/sec
    bench-ctx [slot]     Compare speed at 32K/64K/128K/256K context
    bench history        Every recorded benchmark
    bench sweep [slot]   Find the fastest ubatch and KV cache type (--apply)

  {B}Using it{R}
    ask <slot> [prompt]  Ask a local model; the prompt can come on stdin
    image <prompt>       Make a picture (PNG in ~/Pictures/halo)
    video <prompt>       Make a clip with sound (in ~/Videos/halo)
    mode [text|image|video]   Which mode is loaded; switch ahead of time
    swarm                The image and video studio: SwarmUI on ComfyUI
    export <client>      Config for opencode, aider, continue, openwebui,
                         litellm, codex, qwen-code, claude-code, env, fish or
                         mcp; --write puts it in place
    completions <shell>  Tab completion for fish, bash or zsh
    opencode-config      The config 'export opencode' merges, printed
    mcp                  MCP server for Claude Code and other MCP clients
    expose [local|lan|tailscale]   Who can reach the router
    apikey new [name]    API keys, required on every request

  {B}Tuning{R}
    plan                 Do the selected models fit in GPU memory together?
    models quants <slot> Every quant with size, fit and decode speed
    models spec <slot> M Speculative decoding: auto, mtp, ngram-*, draft:<id>
    models flags <id>    Per-model llama-server flags (context, KV cache type)
    slots add <name>     Your own slots: embedding, rerank, speech, image, video
    profile save <name>  Snapshots of your setup; 'profile load' switches
    update --check       Updates available? 'update --rollback' undoes one

  {B}Monitoring{R}
    telemetry            GPU, power, temperatures, GTT, battery (--watch S)
    top                  Live screen: telemetry, loaded models, requests
    monitor enable       Record telemetry in the background, run the guard
    history              What the monitor recorded
    usage                Requests and tokens per model since the router started
    guard                Unload on sustained heat or low battery

  {B}Detailed help{R}
    halo help <command>              e.g. halo help bench-ctx, halo help uninstall
    halo help json                   --json, --yes and exit codes for scripts
    halo help models <subcommand>    e.g. halo help models clean
    halo <command> --help            same thing

  {B}Endpoint{R}
    {ENDPOINT}/v1   (OpenAI-compatible, {AUTH})
    Model names are the slot names: {SLOTS}

  {B}Removal{R}
    bash {HOME_DIR}/uninstall.sh
                         Remove everything halo created (asks first;
                         add --dry-run to preview, --keep-models to keep weights)
"""

TOPICS = {
    'setup': """\
{B}halo setup [--with-hf] [--with-whisper|--whisper-only] [--with-sd|--sd-only] [--with-swarm|--swarm-only]{R}

Prepares everything under $HOME. Never calls sudo, never writes outside your
home directory, never installs packages.

What it does, in order:
  1. Checks seven build tools and three header packages. Reports what is
     missing with the pacman line to run, then stops. It does not install.
  2. Clones llama.cpp at the tested commit pinned in upstream.lock.json and
     builds it with the Vulkan backend. 5-15 minutes.
  3. Downloads the pinned llama-swap release and checks its sha256.
  4. Writes the systemd {B}user{R} unit (~/.config/systemd/user).
  5. Installs the model catalog and generates the router config.
  6. Optionally builds whisper.cpp and stable-diffusion.cpp, and installs
     the image and video studio (below).

{B}Options{R}
  --with-hf   Also create a private venv at ~/.local/share/halo/venv and
              install the pinned huggingface_hub into it. Without this you must provide
              the CLI yourself (pipx install huggingface_hub).
  --with-whisper
              Also build whisper.cpp's server with Vulkan, for speech-to-text
              slots (halo slots add <name> --kind stt).
  --whisper-only
              Build only whisper.cpp, on an existing setup.
  --with-sd, --sd-only
              Also (or only) build stable-diffusion.cpp's server with Vulkan,
              for image and video slots (halo slots add <name> --kind image
              or --kind video).
  --with-swarm, --swarm-only
              Also (or only) install the image and video studio: ComfyUI with
              AMD's ROCm PyTorch for gfx1151, and SwarmUI on top of it (with a
              private .NET). About 9 GB under ~/.local/share/halo/studio, at
              the versions pinned in upstream.lock.json. See: halo help swarm

{B}Examples{R}
  halo setup                 {D}# build only; you supply the HF CLI{R}
  halo setup --with-hf       {D}# build and install the downloader too{R}
  halo setup --whisper-only  {D}# add speech to text later, no llama.cpp rebuild{R}
  halo setup --sd-only       {D}# add image and video generation later{R}
  halo setup --swarm-only    {D}# add the studio (SwarmUI on ComfyUI){R}

{B}Notes{R}
  Idempotent: safe to re-run after installing missing packages.
  Re-running on an existing setup rebuilds llama.cpp from the latest upstream
  commit, as 'halo update' does (without its checks and the other steps).
  HALO_LLAMA_CPP_REPO, HALO_WHISPER_REPO and HALO_SD_REPO build from another
  repository; those are followed as they are, not pinned.
  Your edited models.json is backed up with a timestamp before replacement.
  A systemd that cannot be reached (no user session) is reported as a warning;
  the unit is still written.
""",
    'doctor': """\
{B}halo doctor{R}

Read-only report. Changes nothing, useful at any time.

Reports:
  version and the resolved path of the halo you are running
  GTT available to the GPU, and whether it looks untuned
  whether amd_iommu=off is on the kernel command line
  which Vulkan driver is active (you want RADV)
  the tuned power profile
  whether llama-server, llama-bench and llama-swap exist
  whether llama-server accepts every flag the router config uses, and
  llama-swap accepts the config (Compatibility)
  catalog validity and how many models it holds
  which slots have weights downloaded, and their total size

{B}Examples{R}
  halo doctor
  halo doctor | grep fail    {D}# just the problems{R}
  halo doctor --json         {D}# one event per check, for scripts{R}

{B}Notes{R}
  [fail] on the three binaries before setup is normal.
  If the version line does not say {VERSION}, you are running an old copy;
  check with: type -a halo
""",
    'tune': """\
{B}halo tune{R}

Prints optional system-level tuning. Applies nothing. Read it, take what
you want, run those commands yourself.

Covers:
  1. Raising GPU-addressable memory (GTT). The largest single effect. Shows
     both the kernel-cmdline route and the modprobe.d route, and explains why
     the second needs an initramfs rebuild.
  2. BIOS: set the UMA frame buffer to 512 MB.
  3. Shrinking CachyOS's ZRAM so it stops competing with model loads.
  4. Setting the tuned profile to accelerator-performance.
  5. Whether amdvlk is installed and shadowing RADV.

Every item includes its rollback.

{B}Examples{R}
  halo tune
  halo tune | less           {D}# it is long{R}
  halo tune --json           {D}# the same items as data, with copyable commands{R}

{B}Notes{R}
  On a 128 GB machine, untuned GTT is about 62 GiB; tuned it is 112 GiB.
  That is the difference between one large model and two resident at once.
""",
    'update': """\
{B}halo update [--check|--rollback]{R}

Rebuilds llama.cpp from the latest upstream commit, downloads the latest
llama-swap release, rebuilds whisper.cpp and stable-diffusion.cpp from their
latest commits when setup installed them, moves the --with-hf venv to the
tested huggingface_hub, then regenerates the router config and restarts the
service if it was running. Nothing working is replaced until the new one is
checked: the new llama-server must accept every flag your router config uses,
the llama-swap download must match the sha256 GitHub publishes for it, and the
new llama-swap must accept your config. If a check fails, the installed
binaries stay and halo says why. A whisper.cpp or stable-diffusion.cpp that
does not build keeps its installed binary and does not fail the update.

  --check      say whether llama.cpp, llama-swap and the installed optional
               parts have updates, whether a rollback target exists, the
               tested versions pinned in upstream.lock.json, and whether the
               checkout install.sh ran from has changes not yet installed;
               changes nothing
  --rollback   rebuild the last commit that built (last-known-good). The
               commit being left becomes the new target, so a second
               rollback returns. Asks first; scripts pass --yes.

{B}Examples{R}
  halo update --check
  halo update
  halo update --rollback       {D}# a new llama.cpp broke something{R}

{B}Notes{R}
  The commit your binaries were built from is saved to
  ~/.local/share/halo/last-known-good.sha when an update moves to a new one
  (an update that brings nothing new keeps it). If upstream is broken, the
  build fails, your existing binaries are left untouched, and the rollback
  command is printed. What is installed is recorded in
  ~/.local/share/halo/upstream.installed.json.
  halo update does not install halo itself or its catalog: those come from
  install.sh. When the checkout it was installed from (recorded in
  ~/.local/share/halo/source) holds changes not yet installed, update and
  --check say so and print the install.sh to run.
  Install ccache first: rebuilds drop from ~10 minutes to under one.
""",
    'config': """\
{B}halo config [--show|--edit|--schema|--set K=V ...|--unset K ...]{R}

With no argument, walks you through the settings that matter, one at a time.
Each shows its current value and a few presets; press enter to keep, type a
number to pick a preset, or type any value directly.

Context sizes show an estimated fill time, since that wait is the practical
limit on how much context is useful.

  --show          print every effective setting and where it came from
                  (config.env, the environment, or the built-in default)
  --edit          open ~/.config/halo/config.env in $EDITOR instead
  --set K=V       set one or more settings without prompts; every value is
                  checked first, and nothing is written if one is invalid
  --unset K       remove a setting from config.env, back to its default
  --schema        every setting's type, presets and description (--json)

{B}Settings{R}
  HALO_PORT              listen port                        (default 8080)
  HALO_GTT_GIB           override GTT detection             (auto-detected)
  HALO_MEMORY_MAX        cgroup brake for the service       (GTT + 4G)
  HALO_THREADS           CPU threads                        (auto, nproc)
  HALO_CTX_HEAVY         context for coder and reason       (131072)
  HALO_CTX_FAST          context for the fast slot          (65536)
  HALO_IDLE_TTL          seconds before unloading           (900)
  HALO_NO_MMAP           1 disables mmap; much slower       (0)
  HALO_MTP               0 disables auto drafting (MTP, DSpark) (1)
  HALO_UBATCH            llama-server --ubatch-size         (llama.cpp's)
  HALO_CACHE_RAM         prompt cache in RAM, MiB           (llama.cpp's)
  HALO_SLOT_PARAMS       0 stops per-slot request profiles  (1)
  HALO_QUANT_BUDGET_GIB  per-model size ceiling             (60% of GTT)
  HALO_QUANT_<slot>      pin one slot to a quant            (unset)
  HALO_THINK_<slot>      thinking budget in tokens; -1 = unlimited,
                         0 = none (catalog: coder 1024, others unlimited).
                         Sent per request on shared models, as
                         --reasoning-budget on a model one slot uses; a
                         profile that turns thinking off ignores it.
  HALO_QUANT_CEILING     best quant refresh will pick       (UD-Q5_K_XL)
  HALO_CTX_SIZES         sizes bench-ctx tries              (32K-256K)
  HALO_SEARCH_DETAIL     results to enrich in search        (8)
  HALO_MEASURED_PP       prefill t/s for fill-time hints    (244)
  HALO_METRICS           1 adds --metrics to llama-server   (0)
  HALO_VISION            1 serves the vision projector      (0)
  HALO_PRELOAD           1 loads chat models at start       (0)
  HALO_LISTEN            bind address; see 'halo expose'    (127.0.0.1)
  HALO_UPSTREAM_PORT     first port for model processes     (5800)
  HALO_GEN_BACKEND       image/video engine: auto|comfyui|sdcpp  (auto)
  HALO_COMFY_PORT        the studio's ComfyUI port          (8188)
  HALO_SWARM_PORT        the studio's SwarmUI port          (7801)
  HALO_GUARD_TEMP_C      guard: unload above this GPU temp  (off)
  HALO_GUARD_SUSTAIN_S   guard: for this long               (30)
  HALO_GUARD_ON_BATTERY  guard: none|unload-heavy|unload-all (none)
  HALO_GUARD_BATTERY_PCT guard: at or below this battery %  (20)
  HALO_PROFILE_ON_AC     guard: profile to load on AC       (none)
  HALO_PROFILE_ON_BATTERY guard: profile to load on battery (none)

{B}Read from the environment, not config.env{R}
  HF_TOKEN               Hugging Face token. Raises the API rate limit and
                         allows gated repos. Also HUGGING_FACE_HUB_TOKEN.
  EDITOR                 editor 'halo config' opens         (nano)
  TMPDIR                 scratch space for benchmarks       (/tmp)
  XDG_CONFIG_HOME        moves ~/.config/halo
  XDG_DATA_HOME          moves ~/.local/share/halo

{B}Examples{R}
  halo config                    {D}# guided{R}
  halo config --show             {D}# what is in effect right now{R}
  halo config --edit             {D}# raw file{R}
  halo config --set HALO_CTX_HEAVY=65536 --set HALO_IDLE_TTL=3600
  halo config --unset HALO_UBATCH
  HALO_QUANT_coder=IQ4_XS halo models refresh coder   {D}# one-off, not saved{R}
  EDITOR=vim halo config --edit
  HF_TOKEN=hf_xxx halo models search llama            {D}# avoid rate limits{R}

{B}Notes{R}
  Anything set on the command line applies to that invocation only.
  Model choices live in slots.conf, not here; use 'halo models select'.
  HALO_VERSION is set by halo itself and exported so halo-resolve can
  report it; do not set it yourself.
""",
    'start|stop|restart': """\
{B}halo start | stop | restart{R}

Controls the llama-swap service. The router runs one mode at a time (text,
image or video; see 'halo help mode'), and starts in text mode with nothing
loaded: a model loads on its first request or with 'halo load'. With
HALO_PRELOAD=1 it preloads the chat models so the first request does not
wait: the one serving the fast group, the first one serving the heavy group
(by default the shared Qwen model and reason's Inkling) and any chat slot in
the aux group, all of them when the memory plan says text mode fits, else
the first. Embedding, rerank and speech slots load on demand and then stay in every mode; further heavy
models swap with each other; image and video slots load on demand and unload
the chat models first.
'halo start' (when the router is stopped, after 'halo setup' made the first
config) and 'halo restart' both write the router config, its key files and
the service unit from your settings first, and stop on a setting that is not
valid; restart also restarts a running router, so run it after changing
settings or upgrading. 'halo doctor' checks that the installed servers take
every flag the config uses.

{B}Examples{R}
  halo start
  halo restart               {D}# after changing config{R}
  halo stop                  {D}# free all GPU memory{R}

{B}Notes{R}
  'restart' regenerates both the router config and the systemd unit, so it is
  what applies a config change: contexts, flags, speculative decoding, the
  listen address and API keys. ('halo apikey' and 'halo expose' restart a
  running router themselves.)
  'start' returns as soon as systemd accepts the unit, slightly before the
  port accepts connections. Allow a second before the first request.
  'start' refuses if no models are downloaded.
  To free one model's memory without stopping everything: halo unload <slot>.
""",
    'status': """\
{B}halo status{R}

Service state, your slot assignments, what is loaded right now, and memory.

{B}Examples{R}
  halo status
  halo status --json | jq .running

{B}Notes{R}
  "Loaded right now" queries llama-swap directly and shows which slots each
  process serves. An empty list with the service running means nothing has
  been requested or loaded yet (the default: see HALO_PRELOAD), or, with
  HALO_PRELOAD=1, a preload is still in progress.
  With --json the router is asked even when systemd does not report the
  service (a llama-swap started by hand); "listening" says whether it
  answered. 'halo state --json' adds the lock holder, binaries and paths.
""",
    'logs': """\
{B}halo logs [n | -n N] [--no-follow] [--since TIME]{R}

Follows the service journal, starting with the last n lines (50 by
default). Ctrl-C to stop.

  --no-follow     print and exit instead of following
  --since TIME    (or --since=TIME) anything journalctl accepts: "1 hour
                  ago", "today", ...
  --json          one {{ts, prio, msg}} object per line

{B}Examples{R}
  halo logs
  halo logs 200              {D}# start with 200 lines of history{R}
  halo logs 50 --no-follow --since today

{B}Notes{R}
  This is where model load failures, crashes and per-request timings appear.
  halo keeps no log files of its own; everything goes to the systemd journal.
""",
    'enable|disable': """\
{B}halo enable | disable{R}

Whether the service starts when you log in.

{B}Examples{R}
  halo enable
  halo disable

{B}Notes{R}
  Without lingering the service stops when your last session closes. 'enable'
  prints the command to set that up; it will not run sudo for you.
""",
    'bench': """\
{B}halo bench [slot] [--save-pp]{R}
{B}halo bench history [slot]{R}
{B}halo bench sweep [slot] [--depth N] [--apply]{R}

Measures prompt processing and generation for one slot. Defaults to coder.
Every run, including bench-ctx, is added to a history at
~/.local/share/halo/bench.jsonl with the model, quant and llama.cpp commit,
so a regression after 'halo update' shows up as a drop in the history.

  --save-pp     store the measured prefill speed as HALO_MEASURED_PP, which
                the fill-time hints in 'halo config' use

'bench sweep' runs llama-bench for ubatch 512/1024/2048 with the f16 and
q8_0 KV cache, and ranks them by the time of a typical agent turn (an 8K
prompt read, 512 tokens written). --depth measures with that much context
already present (q8_0 pays off deep in the context); --apply stores the best
as the model's flags (halo models flags), for the next 'halo restart'.

{B}Examples{R}
  halo unload coder && halo bench coder
  halo bench fast --save-pp
  halo bench history coder

{B}Notes{R}
  llama-bench loads its own copy of the model, so benchmarking while the
  router holds it means two copies in memory. halo refuses if it detects that:
  'halo unload <slot>' first (or 'halo stop').
  Output is silent for several minutes, then prints a table. pp512 is prompt
  processing, tg128 is generation. --json emits one bench_row event per row.
""",
    'bench-ctx': """\
{B}halo bench-ctx [slot] [sizes...]{R}

Measures speed at several context depths, so you can choose one. Prefill cost
scales with how much context is already in the KV cache, and the number that
matters is how long a full context takes to ingest before the first token.

{B}Examples{R}
  halo unload coder
  halo bench-ctx                    {D}# coder at 32K, 64K, 128K, 256K{R}
  halo bench-ctx coder 32768 65536  {D}# just two sizes, much faster{R}
  halo bench-ctx fast

{B}Output{R}
  CONTEXT   PREFILL    DECODE     FILL TIME   NOTE
  32K       244 t/s    33.0 t/s   2m 14s      noticeable
  64K       198 t/s    31.0 t/s   5m 31s      painful

  FILL TIME is the wait before the first token on a full context. The NOTE
  column bands it: comfortable under a minute, noticeable to 3, painful to 7,
  impractical beyond.

{B}Notes{R}
  Each size loads the model again, so four sizes is 15+ minutes. Progress is
  printed before and after each one (--json: ctx_start and ctx_row events).
  Sizes that do not fit are reported as a row, with the reason, not a crash.
  Results go to the bench history too ('halo bench history').
  Apply your choice with 'halo config --set HALO_CTX_HEAVY=<tokens>', then
  'halo restart'. 'halo plan --ctx <tokens>' shows what it does to memory.
""",
    'models': """\
{B}halo models <subcommand>{R}

halo thinks in slots - roles you fill, not fixed models:
  coder    where real coding work goes; thinks first
  fast     low-latency edits, tool loops, agent turns; no thinking
  reason   harder problems; thinks at length
and any you add yourself, including embedding, rerank, speech-to-text,
image and video slots ('halo slots add').

The API model name is always the slot name, so changing the underlying model
never breaks your editor config. Slots selecting the same model share one
process and one download, and each applies its own request profile
(thinking on or off, sampling) when the model's catalog entry defines them.

{B}Subcommands{R}
  list       what each slot holds and whether it is downloaded
  options    every candidate per slot, with scores and speeds
  select     choose a model for a slot (menu, or <slot> <id>)
  search     search Hugging Face by name, with details
  info       what the Hub knows about one repo; 'readme' prints its card
  add        add any Hugging Face GGUF repo to a slot
  forget     remove a model you added
  refresh    ask the Hub which quant fits your memory budget
  quants     every quant of a slot's model: size, fit, decode speed
  upgrades   what still fits, and newer repos in your families
  discover   raw repo search, no details
  pull       download a slot's weights (and its draft model)
  spec       speculative decoding per slot: auto, mtp, n-gram, draft model
  flags      per-model llama-server settings (context, KV cache type, ...)
  rm         delete a slot's weights
  disk       disk used per slot, plus free space
  clean      delete weights no longer in use

Run 'halo help models <subcommand>' for detail on any of them.
""",
    'models-list|list': """\
{B}halo models list{R}

One row per slot: chosen model, resolved quant, size, download status, and
measured speed where known.

{B}Examples{R}
  halo models list
  halo models list --json | jq '.slots[] | {{slot, kind, selected, status}}'

{B}Notes{R}
  QUANT and SIZE show "-" and "?" until you run 'halo models refresh'.
  --json adds each slot's kind, group, serving process (swap_key) and path.
""",
    'models-options|options': """\
{B}halo models options{R}

Every candidate for every slot. The current choice is marked with *.

Each line shows total and active parameters, measured tokens/sec on Strix Halo
where known, published SWE-bench score, and whether it needs a llama.cpp fork.

{B}Examples{R}
  halo models options
  halo models options | grep -A9 '^fast'

{B}Notes{R}
  Scores marked * are self-reported by model authors, not official SWE-bench
  leaderboard submissions.
  Active parameters matter more than total on this hardware: an 80B-A3B MoE
  is far faster than a dense 30B.
""",
    'models-select|select': """\
{B}halo models select [slot]{R}
{B}halo models select <slot> <model-id>{R}
{B}halo models select --set slot=model-id [--set ...]{R}

Interactive picker. With no argument it walks every slot; press enter to
keep the current choice. With a model id, or --set, it selects without
asking; every pair is checked first, so a typo changes nothing. Any catalog
model can be picked for any slot this way.

{B}Examples{R}
  halo models select
  halo models select fast
  halo models select coder qwen3.6-35b-opus-abliterated
  halo models select --set coder=qwen4-35b-abliterated --set fast=qwen4-35b-abliterated

{B}Notes{R}
  Changing a slot does not delete the old weights. It warns and tells you the
  command; use 'halo models rm <slot>' or 'halo models clean'.
  Models needing poolside's llama.cpp fork are flagged on selection.
  Saved to ~/.config/halo/slots.conf.
""",
    'models-search|search': """\
{B}halo models search <name> [more terms]{R}

Searches Hugging Face for GGUF repos and reports what each one is. On a
terminal it then offers to add a result to a slot; otherwise use
'halo models add'.

For each result: parameter count, architecture, context length, licence, the
largest quant that fits your budget, download count and last-modified date.
Repos already in your catalog are marked. Gated repos are flagged.

{B}Examples{R}
  halo models search devstral
  halo models search qwen3 coder
  HALO_SEARCH_DETAIL=15 halo models search granite
  halo models search nomic embed --json     {D}# for scripts; never prompts{R}

{B}Notes{R}
  Details cost one API call per result, so only the first 8 are enriched.
  "does not fit your N GiB budget" means no quant in that repo is small
  enough; raise GTT or lower the context.
  Set HF_TOKEN (or log in with 'hf auth login') to raise the Hub's rate limit.
""",
    'models-add|add': """\
{B}halo models add <slot> <hf-repo> [id]{R}

Adds any Hugging Face GGUF repo to a slot.

{B}Examples{R}
  halo models add coder unsloth/Devstral-Small-2510-GGUF
  halo models add fast bartowski/Some-Model-GGUF my-model
  halo models add embed second-state/All-MiniLM-L6-v2-Embedding-GGUF   {D}# a slot you added{R}

{B}Notes{R}
  The repo is resolved against your memory budget before anything is written,
  so a typo or an unusable repo fails immediately rather than at download.
  Additions go to ~/.config/halo/models.user.json, which 'halo setup' never
  touches. An id already in the catalog is refused; pass your own id as the
  third argument. (To override a shipped model, edit models.user.json: an
  entry there with the same id replaces it.)
  Added models show "size unknown" (no curated parameter counts); 'halo
  bench' records their speed in the benchmark history.
  Adding does not select it: 'halo models select <slot> <id>'.
""",
    'models-forget|forget': """\
{B}halo models forget <id>{R}

Removes a model you added from the catalog. Shipped models cannot be removed.

{B}Examples{R}
  halo models forget devstral-small-2510

{B}Notes{R}
  Downloaded weights are untouched. Use 'halo models rm <slot>' for those.
""",
    'models-refresh|refresh': """\
{B}halo models refresh [slot...]{R}

Asks the Hub which quantizations each selected model actually ships, and picks
the highest-quality one that fits your memory budget (60% of GTT by default).

{B}Examples{R}
  halo models refresh
  halo models refresh coder
  halo config --set HALO_QUANT_coder=Q6_K && halo models refresh coder   {D}# pin{R}
  HALO_QUANT_BUDGET_GIB=20 halo models refresh        {D}# smaller, this once{R}

{B}Notes{R}
  Selection stops at HALO_QUANT_CEILING (UD-Q5_K_XL) rather than taking the
  largest thing that fits. Bytes per parameter set decode speed here, so Q8_0
  is about half the tokens/sec of Q4_K_M for quality gains that are very hard
  to hear. Raise it with HALO_QUANT_CEILING=Q8_0, or pin a quant outright.
  'halo models quants <slot>' compares them all first.
  Unquantized formats (BF16, F16, F32) are never chosen automatically. Decode
  here is bandwidth-bound, so 2 bytes per parameter roughly doubles the time
  per token for no audible quality gain over Q8_0 - and RADV on Strix Halo
  reports no native BF16, so those tensors are converted on the fly too. Pin
  one with HALO_QUANT_<slot>=BF16 if you really want it.
  This is why upstream filename changes do not break 'pull': the file list
  comes from the Hub, not a hardcoded pattern.
  Models that are not GGUF quant sets (whisper's .bin files, image and video
  models with their encoder and VAE parts) have their files named in the
  catalog and need no Hub lookup.
  A slot using a draft model (halo models spec) has that resolved too.
  Re-run after changing GTT or context size; the budget moves with them.
  Multimodal projector files are attached to every quant automatically.
""",
    'models-upgrades|upgrades': """\
{B}halo models upgrades [terms...]{R}

Two mechanical checks:
  1. Whether each selected model still fits your current memory budget.
  2. Newer repos in the families of your selected models.

{B}Examples{R}
  halo models upgrades
  halo models upgrades qwen3 glm devstral

{B}Notes{R}
  It finds {B}newer{R}, not {B}better{R}. No machine-readable source ranks model
  quality against GGUF repos, so nothing here decides for you.
  Only your selected families are searched by default; checking every
  catalogued term would risk a Hub rate limit.
""",
    'models-pull|pull': """\
{B}halo models pull <slot...|all>{R}

Downloads the resolved quant for the slots named, or every selected slot,
plus the draft model of any slot using one for speculative decoding, and
every part (text encoder, VAE, audio VAE) of an image or video model.

{B}Examples{R}
  halo models pull all
  halo models pull coder
  halo models pull coder --json | jq -c 'select(.ev == "progress")'

{B}Notes{R}
  Refuses to start a download that would leave under 5 GiB free, counting
  cumulatively across a multi-slot pull. CachyOS defaults to btrfs, where a
  full filesystem can go effectively read-only.
  Resolves the quant first if you have not run 'refresh'.
  Downloads are resumable; re-run after an interruption.
  Exits non-zero if anything it was asked for did not download.
  --json reports download_start, progress (bytes done and total) and
  download_end events; the desktop app shows them with speed and ETA.
""",
    'models-rm|rm': """\
{B}halo models rm <slot> [--dry-run] [--yes]{R}

Deletes all weights for a slot. Asks first on a terminal. Without a terminal
(scripts, the GUI) it refuses with exit code 3 unless you pass --yes.

{B}Examples{R}
  halo models rm reason --dry-run    {D}# what would go, and who uses it{R}
  halo models rm reason
  halo models rm reason --yes        {D}# from a script{R}

{B}Notes{R}
  Only declared slot names are accepted; paths are rejected.
  To remove only the stale half of a slot, use 'halo models clean'.
""",
    'models-disk|disk': """\
{B}halo models disk{R}

Disk used per slot, plus the Hugging Face cache and free space.

Shows the resolved quant and GGUF file count per slot. A slot holding more
files than its quant needs has leftovers from an earlier pull. Directories
that do not match a slot are listed as orphaned.

{B}Examples{R}
  halo models disk
  halo models disk --json

{B}Notes{R}
  ~/.cache/huggingface is reported but never touched; other tools share it.
  Clear it with 'hf cache rm <repo>' (or 'hf cache prune').
  Draft models live in a slot's draft/ folder and count towards that slot.
""",
    'models-clean|clean': """\
{B}halo models clean [--dry-run] [--yes]{R}

Deletes weights no longer in use: files left behind when you switch quants,
and directories that no longer match a slot. Asks first on a terminal;
scripts pass --yes, and get exit code 3 without it.

{B}Examples{R}
  halo models clean --dry-run
  halo models clean
  halo models clean --yes

{B}Notes{R}
  'hf download' never removes anything, so switching quants leaves both sets
  on disk. This is what removes the old one.
  A slot with no resolved file list is skipped, not guessed at, and so is a
  slot whose resolved files are not all downloaded yet (what is there may be
  what the router serves until you pull).
  Draft models in use (halo models spec), the parts of image and video
  models (encoders, VAEs) and the weights saved profiles use (all but
  autosave-* ones, unless HALO_PROFILE_ON_AC/_ON_BATTERY names them) are kept.
  In a directory that is no longer a slot, only weights go; other files are
  listed and left alone. Only folders this empties are removed.
  Deletion is confined to the models directory; LoRAs live elsewhere
  (~/.local/share/halo/loras) and are never touched.
""",
    'models-discover|discover': """\
{B}halo models discover [terms...]{R}

Raw repo search with no per-repo detail. Faster than 'search' but tells you
only the repo name, download count and date.

{B}Examples{R}
  halo models discover
  halo models discover qwen3-coder

{B}Notes{R}
  With no terms it searches every family in the catalog.
  Use 'halo models search' when you want to know what a model actually is.
""",
    'uninstall': """\
{B}bash ~/.local/share/halo/uninstall.sh [--dry-run] [--keep-models]{R}

Removes everything halo created. Asks before each group. Never calls sudo.

Groups: the router service; the telemetry recorder, the desktop entries and
halo's fish files (environment and tab completion);
downloaded models; program files (scripts, desktop app, llama.cpp,
whisper.cpp and stable-diffusion.cpp builds, the HF venv, bench and
telemetry history, chats, LoRAs); configuration (settings, slots, profiles,
API keys); the launcher on your PATH.

{B}Examples{R}
  bash ~/.local/share/halo/uninstall.sh --dry-run
  bash ~/.local/share/halo/uninstall.sh --keep-models

{B}Notes{R}
  Groups are separate, so you can drop 100 GB of weights and keep your config.
  Declining models also protects the parent directory from removal, and
  keeps your LoRAs with them.
  Pictures and clips in ~/Pictures/halo and ~/Videos/halo are yours: listed,
  never deleted.
  Config that 'halo export --write' put into other programs (including
  OpenCode's opencode.json) is listed at the end but left alone (except halo's own fish
  file, removed with the desktop entries); their .halo-backup-* files
  restore the old versions.
  If it finds /etc files from a pre-release build it reports them with revert
  commands and leaves them alone.
""",
    'opencode-config': """\
{B}halo opencode-config{R}

Prints halo's part of an OpenCode config for this endpoint, as JSON on
stdout: a 'halo' provider, the default models and halo's MCP server. The
same as 'halo export opencode', which also says where it goes and can merge
it into your ~/.config/opencode/opencode.json (or opencode.jsonc, when that
is the one you have) for you (--write, with a backup).

Model ids are your downloaded chat slots (embedding, rerank, speech, image
and video slots are left out). Each entry carries that slot's real context
size, so the numbers cannot drift from HALO_CTX_HEAVY and HALO_CTX_FAST, and
a reply is capped at half of it. Models with a thinking switch (their
sampling profiles set enable_thinking; Qwen Coder has none) are marked as
reasoning models. A slot's profile pins thinking on or off (coder and reason
think, fast does not), so switch slots with /models to switch thinking; a
slot pinned off is not a reasoning model to OpenCode. With
HALO_SLOT_PARAMS=0 each model thinks as its template does by default.
Inkling 2 sets thinking with reasoning_effort instead: its slots think (and
are reasoning models) unless a profile pins thinking off. With
HALO_VISION=1, slots with a vision projector accept images.

The id stays the slot name, because that is what llama-swap routes on. The
display name shows which model is actually behind it, so OpenCode's /models
picker reads "coder: Qwen3.6-35B-A3B-MTP (UD-Q5_K_XL)" rather than just
"coder".

{B}Examples{R}
  halo opencode-config | jq .provider.halo.models   {D}# just the model list{R}
  halo export opencode --write                      {D}# merge into your config{R}
  opencode models halo                              {D}# what OpenCode sees{R}

{B}Notes{R}
  Re-run after 'halo models select' or a context change to stay in sync.
  'export opencode --write' makes the first chat slot OpenCode's default
  model (and its fast twin the small model) only when none is set, and
  registers halo's MCP server (unless one named halo is there already) with
  a one-hour timeout, so OpenCode can call generate_image and
  generate_video.
  Do not redirect it over an existing opencode.json: that replaces your other
  providers. Use 'halo export opencode --write', which merges.
""",
    'help': """\
{B}halo help [command]{R}

With no argument, prints a one-screen overview of every command. With a
command name, prints detailed help for it: synopsis, examples, and the
gotchas specific to that command.

{B}Examples{R}
  halo help
  halo help bench-ctx
  halo help models clean         {D}# subcommands take two words{R}
  halo bench-ctx --help          {D}# equivalent{R}
  halo help uninstall            {D}# the uninstaller has a topic too{R}
""",
    'version': """\
{B}halo version{R}

Prints the version. 'halo doctor' also prints it alongside the resolved path
of the halo being run, which is what you want when behaviour does not match
the documentation. --json adds the llama.cpp commit, the rollback target and
the llama-swap version.

{B}Examples{R}
  halo version
  halo version --json
  readlink -f "$(command -v halo)"   {D}# which copy is on your PATH{R}
  type -a halo                         {D}# more than one line means a stale copy{R}
""",
    'ask': """\
{B}halo ask <slot> [prompt] [--system TEXT] [--max-tokens N] [--image FILE]{R}

One question to a local model through the router; the prompt can also come on
stdin. --json adds the reasoning, token counts and speed. --image (repeatable)
sends a picture; the model needs its vision projector, so set HALO_VISION=1
and restart first.

{B}Examples{R}
  halo ask fast "one-line summary of what MTP is"
  git diff | halo ask coder --system "Review this diff. Be brief."
  halo ask coder "What is wrong in this screenshot?" --image shot.png
""",
    'image': """\
{B}halo image <prompt> [--slot S] [--size WxH] [--steps N] [--cfg X] [--seed N]{R}
{B}           [--negative TEXT] [-n N] [--image FILE [--strength X]] [--ref FILE]{R}
{B}           [--lora NAME[:WEIGHT]] [-o PATH]{R}

Makes pictures with your image slot's model and saves each as a PNG with a
JSON file beside it recording the prompt, seed, model and settings. Files go
to ~/Pictures/halo unless -o names a file or a directory. Nothing is ever
replaced: an -o file name whose picture, .json or (with -n) NAME-N files
exist is refused before the job runs. The prompt can also come on stdin. Steps, guidance and size default to the model's own settings
from the catalog; --seed makes a result repeatable.

The router runs one mode at a time (text, image or video), so the first
picture unloads your chat models and loads the image model; asking a chat
slot later switches back. --image starts from a picture (img2img; --strength
0-1 says how far to move from it), --ref gives reference pictures to models
that edit (repeatable). -n makes up to 8 at once. --json prints the files.

--lora applies a LoRA from ~/.local/share/halo/loras/<slot>/ (repeatable;
the extension may be left out, WEIGHT defaults to 1). LoRAs add styles,
characters or content the model was not trained on; use ones made for the
slot's model.

{B}Examples{R}
  halo image "a lighthouse in a storm, oil painting"
  halo image "a red fox in snow" --size 1344x768 -n 4 -o ~/fox/
  halo image "make it night" --ref photo.png
  echo "a cozy reading nook" | halo image --seed 7
""",
    'video': """\
{B}halo video <prompt> [--slot S] [--size WxH] [--seconds S|--frames N] [--fps N]{R}
{B}           [--steps N] [--cfg X] [--seed N] [--negative TEXT] [--image FIRST]{R}
{B}           [--end-image LAST] [--no-audio] [--lora NAME[:WEIGHT]] [-o PATH]{R}

Makes a clip with your video slot's model, with a soundtrack when the model
makes one (describe the sound in the prompt). On ComfyUI (the studio's
engine, used when installed; see HALO_GEN_BACKEND) clips are MP4, silent with
--no-audio; on stable-diffusion.cpp clips with sound are AVI and --no-audio
writes a silent WebM. --image and --end-image always run on
stable-diffusion.cpp (ComfyUI would need the encoder's vision part, which the
uncensored one lacks). Files go to ~/Videos/halo with a JSON file
beside each, unless -o names a file or a directory (never replacing a file,
its .json included). --image animates a
picture (the first frame); --end-image sets the last one. --lora works as
for images, from the video slot's LoRA folder. Length and size
default to the model's settings from the catalog; a few seconds of video
take minutes, and progress shows while it works.

Like images, video is a mode of its own: the first clip unloads whatever
else is loaded and gives the video model the whole machine.

{B}Examples{R}
  halo video "a corgi surfing at sunset, waves and gulls"
  halo video "the waves start to move" --image beach.png --seconds 4
  halo video "time-lapse of clouds over mountains" --no-audio -o clouds.webm
""",
    'mode': """\
{B}halo mode [text|image|video]{R}

The router runs one mode at a time and gives it the whole machine: text (your
chat models, one heavy and one fast, beside the small embedding, rerank and
speech models), image or video. A request for a model of another mode
switches by itself, unloading the current mode first. With no argument, prints
the loaded mode (or idle; studio while halo swarm's ComfyUI is loaded); with
one, switches now, so the first request does not wait for the load. --json
adds the loaded model ids.

{B}Examples{R}
  halo mode
  halo mode video       {D}# before a batch of clips{R}
  halo mode text        {D}# back to coding{R}
""",
    'apikey|expose': """\
{B}halo apikey [list] | new [name] | show <name> | revoke <name>{R}
{B}halo expose [local|lan|tailscale]{R}

The router listens on 127.0.0.1 by default. 'expose lan' serves every network
interface, 'expose tailscale' only the Tailscale address. The router always
requires an API key, on this machine too: llama-swap starts processes on
request, so anything that can reach it could make this machine load models.
With no key, halo creates one named 'local' when it writes the router config;
revoking the last key replaces it with a new one ('local', or 'local2' if a
hand-written line holds that name).

Keys are stored in ~/.config/halo/apikeys.env (mode 600). halo reads that file
one way only and writes the keys it found to router.env, which the service
loads into llama-swap's environment, and upstream.keys, which the model servers
behind it require, so their own ports refuse requests without a key (both mode
600; the router config never contains a key). A key is printable ASCII without
spaces, quotes or a backslash. Clients send 'Authorization: Bearer <key>'
(spelled exactly so) or 'x-api-key: <key>'. halo's own requests, the GUI, the
guard and 'halo export' use the first key automatically. Key and access changes
restart a running router so they apply at once.

{B}Examples{R}
  halo apikey new phone
  halo expose lan
  halo export env             {D}# client settings including the key{R}
  halo apikey revoke phone
  halo expose local

{B}Notes{R}
  Firewall rules are printed, never applied. Tailscale must be installed and
  up ('sudo tailscale up'); halo never runs it.
""",
    'export': """\
{B}halo export <client> [--write]{R}
  clients: opencode aider continue openwebui litellm env fish mcp codex
           qwen-code claude-code

Configuration for another program, built from your actual slots, contexts
and API key. By default it is printed, followed (on a terminal) by where it
goes and what to do with it. --json returns {{target, file, path, exists,
mode, command, steps, content, hint, apply}}.

--write puts it there, after asking (scripts pass --yes):
  opencode,         merged into your existing JSON file: only halo's
  qwen-code         provider is added (your default model is kept);
                    opencode also gets halo's MCP server
  aider, continue,  created if missing; an existing file is never
  litellm, codex    rewritten, add the printed lines yourself
  claude-code       ~/.config/halo/claude-code.env: ANTHROPIC_* variables
                    for Claude Code, using llama-server's Anthropic API
  env, fish, ...    written (fish: ~/.config/fish/conf.d/halo.fish, which
                    fish loads by itself)
  mcp               runs: claude mcp add --scope user halo -- halo mcp
Anything changed is backed up beside it first (<file>.halo-backup-<date>).

{B}Examples{R}
  halo export opencode              {D}# see it, and where it goes{R}
  halo export opencode --write      {D}# put it there{R}
  halo export fish --write          {D}# HALO_BASE_URL, HALO_API_KEY in every new fish shell{R}
""",
    'mcp': """\
{B}halo mcp [--allow-mutations]{R}
{B}halo mcp --print-config{R}

A Model Context Protocol server on stdio, so MCP clients (Claude Code,
OpenCode, ...) can see the stack, ask the local models and make pictures and
clips: status, slots, catalog, ask_slot, generate_image, generate_video,
telemetry, memory_plan, bench_history, router_logs. With --allow-mutations
it can also start and stop the router, switch models, load and unload.
Every tool runs this CLI, so the same checks and locks apply.

It speaks MCP 2025-11-25 (and the older versions a client asks for).
Requests run concurrently, so ping and quick tools answer while a model is
writing; tools that change things still run one at a time. A cancelled
request stops its halo process. Results come as text and as structured
content. halo's state, catalog, memory plan and router log are also
resources: halo://state, halo://catalog, halo://plan, halo://logs.

{B}Examples{R}
  claude mcp add --scope user halo -- halo mcp
  halo export opencode --write     {D}# OpenCode, with halo's models{R}
  halo mcp --print-config
""",
    'slots': """\
{B}halo slots [list]{R}
{B}halo slots add <name> [--kind chat|embedding|rerank|stt|image|video] [--group heavy|fast|aux] [--purpose TEXT]{R}
{B}halo slots rm <name>{R}

Add your own API model names. Embedding, rerank and speech-to-text slots go
in the 'aux' group, which stays loaded beside your chat models. Image and
video slots are modes of their own (see halo help mode): loading one unloads
the chat models and gives it the whole machine. Speech needs whisper.cpp
(halo setup --whisper-only), images and video need stable-diffusion.cpp
(halo setup --sd-only). The catalog has models for each
kind (nomic-embed-1.5, qwen3-embedding-0.6b, bge-reranker-v2-m3,
whisper-large-v3-turbo, whisper-base-en, minimax-h3-image, sd-turbo,
hyperflow-h3-flash, ltx-2.5-distilled).

{B}Examples{R}
  halo slots add embed --kind embedding
  halo models select embed nomic-embed-1.5 && halo models pull embed
  halo slots add ears --kind stt && halo models select ears whisper-large-v3-turbo
  halo slots add image --kind image && halo models select image minimax-h3-image
  halo slots add video --kind video && halo models select video hyperflow-h3-flash
""",
    'profile': """\
{B}halo profile [list] | save <name> [--note TEXT] | show|diff <name> | load <name>{R}
{B}halo profile rm <name> | export <name> <file.tar.gz> | import <file> [name]{R}

Named snapshots of config.env, slot choices (with speculative decoding),
your catalog additions and resolved quants. 'load' shows the difference,
asks, and saves the current setup as an autosave profile first. The guard can
switch profiles with the power source: HALO_PROFILE_ON_AC and
HALO_PROFILE_ON_BATTERY (needs 'halo monitor enable').

{B}Examples{R}
  halo profile save docked --note "256K context, big coder"
  halo profile load battery
  halo config --set HALO_PROFILE_ON_BATTERY=battery --set HALO_PROFILE_ON_AC=docked
""",
    'plan': """\
{B}halo plan [--ctx N]{R}

Whether the selected models fit in GPU memory: weights, plus a KV cache
estimated from each GGUF header at the context it is served with (hybrid
models keep a cache on only some layers), plus a compute buffer allowance.
The router runs one mode at a time, so each is sized on its own: text is one
heavy model, one fast model and the small aux models (heavy models swap with
each other); image and video are their largest model, at its measured peak
where the catalog has one, plus the small aux models. The worst mode is what
has to fit. --ctx tries another context size.
""",
    'models-quants|quants': """\
{B}halo models quants <slot|hf-repo>{R}

Every quant a repository offers: size, whether it fits your budget, and decode
speed, measured where you benchmarked it, otherwise estimated from the
measured speed of another quant (decode is memory-bound, so speed scales with
1/bytes).

{B}Examples{R}
  halo models quants coder
  halo config --set HALO_QUANT_coder=UD-Q4_K_XL && halo models refresh coder
""",
    'models-spec|spec': """\
{B}halo models spec [slot [auto|mtp|none|ngram-mod|ngram-cache|ngram-simple|ngram-map-k|draft:<id>]]{R}

Speculative decoding per slot: a cheap guess at the next tokens that the model
checks in one pass, for faster decoding with the same output.
  auto        MTP when the model ships MTP layers, else the model's catalog
              drafter (DSpark for Inkling 2), which 'halo models pull' fetches
              into the slot's draft/ folder (the default)
  ngram-*     reuse text already in the context; no extra memory, best for
              code edits that repeat what is already there
  draft:<id>  a small model from the same family (same tokenizer); 'halo
              models pull <slot>' downloads it into the slot's draft/ folder
  none        off

{B}Examples{R}
  halo models spec
  halo models spec coder ngram-mod
  halo models spec <slot> draft:<id> && halo models pull <slot>
                  {D}# only for a model with the draft's tokenizer; Qwen3.6 uses MTP{R}
""",
    'models-flags|flags': """\
{B}halo models flags <model-id> [--set key=value ...] [--unset key ...]{R}

llama-server settings for one model, whichever slot serves it:
  ctx, ubatch, parallel, threads, cache_type_k, cache_type_v (f16, q8_0, ...),
  extra (more flags, e.g. "--no-warmup --top-k 20")
Values are validated; extra accepts only --flag [value] items. Stored in
models.user.json, so they survive catalog updates, and they win over the
catalog's own defaults (qwen4-35b-abliterated ships a q8_0 KV cache). With no
arguments it lists your overrides and the KV cache type in effect.

{B}Examples{R}
  halo models flags qwen4-35b-abliterated --set cache_type_k=q8_0 --set cache_type_v=q8_0
  halo models flags qwen4-35b-abliterated --unset ctx
""",
    'state': """\
{B}halo state --json{R}

One JSON snapshot of everything: version, service, slots, what is loaded,
memory, the lock holder, binaries, paths. The GUI paints from it; scripts can
too.

{B}Examples{R}
  halo state --json | jq .lock
""",
    'load|unload': """\
{B}halo load <slot>{R}
{B}halo unload [slot|all]{R}

Load a slot's model now, instead of on the first request, or unload one (or
everything) to free memory without stopping the router.

{B}Examples{R}
  halo load coder
  halo unload all

{B}Notes{R}
  Slots that share a model share one process: unloading one unloads it for
  all of them, and halo says which.
""",
    'telemetry|top': """\
{B}halo telemetry [--watch SECONDS]{R}
{B}halo top [SECONDS]{R}

GPU busy, power, clock and temperature, GTT in use, CPU temperature, fans,
AC and battery, platform profile and memory, read from sysfs without root.
'top' refreshes a full screen with what is loaded and request totals.

{B}Examples{R}
  halo telemetry
  halo telemetry --watch 2 --json     {D}# one JSON object every 2 s{R}
  halo top
""",
    'monitor|history|guard': """\
{B}halo monitor [enable|disable|status]{R}
{B}halo history [--since SECONDS] [--points N]{R}
{B}halo guard [--once]{R}

'monitor enable' installs and starts a second user unit, halo-monitor.service,
that records telemetry and router request totals every 5 s to
~/.local/share/halo/telemetry.sqlite (full detail for a day, one row a minute
for 30 days) and runs the guard. 'history' reads it back.

The guard unloads models through the router, and tells you with a desktop
notification, when:
  HALO_GUARD_TEMP_C         the GPU stays above this for HALO_GUARD_SUSTAIN_S
  HALO_GUARD_ON_BATTERY     on battery at or below HALO_GUARD_BATTERY_PCT:
                            none, unload-heavy (the heavy chat models and
                            any image or video model), or unload-all
It waits for in-flight requests and for a picture or clip being made, and
never changes power profiles or anything system-wide.

{B}Examples{R}
  halo config --set HALO_GUARD_TEMP_C=92
  halo monitor enable
  halo history --since 86400
  halo guard --once              {D}# check right now{R}
""",
    'swarm': """\
{B}halo swarm [open|start|stop|status] [--no-browser]{R}

The image and video studio: SwarmUI on ComfyUI, for working by hand. Once it
is installed, halo image, halo video, the app's tabs and MCP run on its
ComfyUI too, which is faster here than stable-diffusion.cpp (that stays for
other models, --ref, and video from a first or last frame; HALO_GEN_BACKEND
chooses). The studio adds
editing, inpainting, upscaling, control and ComfyUI's whole node editor.

  open    (the default) get it ready and open it in the browser
  start   the same, without the browser
  stop    stop SwarmUI and unload ComfyUI
  status  what is installed and running (--json for scripts)

Opening it links your image and video weights into the studio (nothing is
copied), loads ComfyUI through the router, which unloads the text, image and
video models first (it is a mode of its own), then starts SwarmUI at
http://127.0.0.1:7801.

{B}In SwarmUI{R}
  Pictures: the Generate tab, with your image model. It uses halo's
  uncensored text encoder; SwarmUI downloads nothing.
  Video: the Comfy Workflow tab, workflows under halo/ (HyperFlow text,
  picture, and first-and-last-frame to video, at halo's 4 steps).
  Pictures are saved to ~/Pictures/halo/swarmui.

{B}Examples{R}
  halo setup --swarm-only    {D}# install it (about 9 GB){R}
  halo swarm                 {D}# open it{R}
  halo swarm stop            {D}# free the GPU for text again{R}

{B}Notes{R}
  ComfyUI stays loaded until another mode is asked for or you stop it; it
  has no idle timeout, as SwarmUI talks to it directly (on HALO_COMFY_PORT,
  8188), not through the router.
  On this machine, at full power: a 1024x1024 MiniMax-H3 picture takes
  about 16 s on ComfyUI (11 s when the prompt repeats) against 19 s on
  stable-diffusion.cpp; a 5 s HyperFlow clip about 2.8 against 5.8 minutes.
  halo patches ComfyUI to read halo's GGUF weights (comfyui_nodes/halo_nodes.py).
  SwarmUI's settings are its own: change them in its Server tab.
""",
    'gui': """\
{B}halo gui [--tray] [--page PAGE] [--install-desktop] [--autostart on|off] [--quit]{R}

The desktop app. Everything it does goes through this CLI, so the same locks,
checks and confirmations apply. Closing the window keeps it in the system
tray; quit from the tray menu or with --quit.

  --tray              start hidden in the tray
  --page PAGE         open on a page: dashboard, slots, chat, catalog, hub,
                      activity, disk, logs, config, profiles, access,
                      telemetry, bench, doctor, tune, setup, integrations, help
  --install-desktop   add halo to the application menu
  --autostart on|off  start in the tray at login, or stop doing that
  --quit              quit the running app (it asks first if work is running)

{B}Notes{R}
  Needs PyQt6 (pacman -S python-pyqt6 qt6-svg; without qt6-svg it uses the
  desktop's style); halo prints that line, never runs it.
  Appearance (sidebar menu): light, dark, following the system, or the
  desktop's own style. HALO_GUI_THEME=light|dark|system|native overrides it.
""",
    'models-info|info|models-readme|readme': """\
{B}halo models info <hf-repo>{R}
{B}halo models readme <hf-repo>{R}

What the Hub knows about a repository: parameters, architecture, context,
licence, downloads, gated status, and every quant with whether it fits your
budget. 'readme' prints its model card as Markdown.

{B}Examples{R}
  halo models info unsloth/Qwen3.6-35B-A3B-GGUF
  halo models readme unsloth/Qwen3.6-35B-A3B-GGUF | less
""",
    'json': """\
{B}--json, --yes, --quiet{R}  (accepted by every command, anywhere)

  --json    Read commands print exactly one JSON document. Commands that
            change things print JSON Lines events as they go, such as
            {{"ev":"ok","msg":"..."}} or {{"ev":"progress","done":N,"total":N}}, and
            end with {{"ev":"done","rc":N}}. Errors are {{"ev":"error",...}}.
  --yes     answer yes to confirmations
  --quiet   leave out the dimmed notes

{B}Exit codes{R}
  0 ok   1 error   2 usage   3 needs --yes   75 another halo command holds
  the lock (halo state --json says which, and since when). Set
  HALO_LOCK_WAIT=<seconds> to wait for the lock instead of failing at once.

{B}Examples{R}
  halo models list --json | jq '.slots[] | {{slot, selected, status}}'
  halo models pull coder --json | jq -c 'select(.ev == "progress")'
""",
    'completions': """\
{B}halo completions fish|bash|zsh{R}

Prints a tab-completion script for that shell: commands, subcommands and
their options, plus your current slot, model and profile names (asked from halo
when you press Tab, so they are never stale).

  fish   install.sh puts it in ~/.config/fish/completions/halo.fish
         already; to redo it:  halo completions fish > ~/.config/fish/completions/halo.fish
  bash   add to ~/.bashrc:     source <(halo completions bash)
  zsh    add to ~/.zshrc:      source <(halo completions zsh)
""",
    'usage': """\
{B}halo usage{R}

What the router has served since it started, per model process: requests,
tokens in and out, tokens answered from the prompt cache, average speed, and
how many of MTP's drafted tokens were accepted. The slots each process
serves are named. llama-swap keeps this in memory (its last 999 requests),
so it starts again at zero when the router restarts.

  --json   {{since, models: [{{model, slots, requests, errors, input_tokens,
           output_tokens, cache_tokens, tokens_per_second, draft_tokens,
           draft_accepted, draft_acceptance}}]}}
""",
}
