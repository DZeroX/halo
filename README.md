# halo

One command to manage a local LLM stack on an AMD Strix Halo machine
(Ryzen AI Max+ 395 / gfx1151) running CachyOS.

```
llama.cpp (Vulkan/RADV)  ->  llama-swap  ->  http://127.0.0.1:8080/v1
```

## What "userspace only" does and does not mean

`halo` never calls `sudo`, never writes outside `$HOME`, and installs no
packages. That was verified by running every command with a `sudo` that
refuses to execute, and checking for files created outside `$HOME`.

It does **not** mean the script cannot affect your machine. Running as your
own user, it can still:

- **Fill your disk.** Three models is 100+ GB. There is no free-space check
  before download.
- **Exhaust memory.** The service has a `MemoryHigh` cgroup brake, but GPU
  allocations through GTT are not reliably accounted against it. A model
  larger than available memory can still push the system into swap or invoke
  the kernel OOM killer, which kills processes system-wide.
- **Overheat a thin tablet.** Sustained inference on a Flow Z13 is a real
  thermal load. Nothing here limits power or temperature.
- **Execute third-party code.** This is the largest residual risk and it is
  not removable:
  - `setup` compiles llama.cpp from upstream source and runs it.
  - `setup` downloads a prebuilt `llama-swap` binary from GitHub releases and
    executes it. There is no signature verification.
  - `models pull` runs the Hugging Face CLI, which is pip-installed code.
  - GGUF files are parsed by llama.cpp, which has had parser CVEs.

  All of it runs with your user's full privileges: your SSH keys, your
  browser profile, your documents. "Userspace" is not a sandbox. If you want
  a real boundary, run the stack as a dedicated user or inside a container.

## It never writes outside $HOME

Everything lives under `$HOME`. `halo` does not call `sudo`, does not install
packages, does not write to `/etc`, and does not rebuild your initramfs. There
is nothing to roll back beyond deleting two directories.

| Written | |
|---|---|
| `~/.local/share/halo/` | the scripts themselves, llama.cpp source and binaries, llama-swap, models, and the optional Hugging Face venv |
| `~/.config/halo/` | catalog, selections, generated router config |
| `~/.config/systemd/user/halo-swap.service` | a **user** unit, not a system one |

To remove it completely:

```bash
U=~/.local/share/halo/uninstall.sh

bash $U                # asks before each group
bash $U --dry-run      # show what it would do, change nothing
bash $U --keep-models  # keep the weights, remove everything else
```

It deletes only under `$HOME`, only after you confirm, and never calls sudo.
If it finds system files left by a pre-release build — which did write to
`/etc` before that behaviour was removed — it reports them with the exact
revert commands and leaves them alone. Answering nothing, or hitting EOF, counts as "no".

System-level tuning is optional and printed, never applied:

```bash
halo tune     # shows what you could change, with rollback for each
```

## Confirming which copy you are running

Some pre-release builds copied the script straight to `~/.local/bin/halo`
rather than symlinking it, and extracting a new archive does **not** replace a
copy already on your PATH. If behaviour does not match this README, check:

```bash
halo version                        # should print the current version
readlink -f "$(command -v halo)"
type -a halo                        # more than one line means a stale copy
```

`bash install.sh` replaces a stale copy cleanly, symlink or not.

## Install

```bash
bash install.sh
halo setup
halo doctor
halo models select
halo models refresh
halo models pull all
halo start
```

`halo setup` is idempotent. It checks dependencies and reports missing ones
with the `pacman` line to run — it will not install them for you.

## Recommended but optional

Neither is required; both save time.

**`ccache`** — `sudo pacman -S ccache`. The first build takes about ten minutes
either way, but with ccache every subsequent `halo update` reuses cached object
files and finishes in well under a minute. `setup` passes `-DGGML_CCACHE=ON` when
it finds ccache and `OFF` when it does not, so the build is quiet either way.

**The tuning in `halo tune`** — raises GPU-addressable memory from roughly half
your RAM to 112 GiB. Without it you can run one large model at a time; with it,
`coder` and `fast` stay resident together and `qwen3.5-122b` fits at 4-bit.
See the section below for what running untuned actually costs.

## Running untuned

`halo` reads `/sys/module/ttm/parameters/pages_limit` to learn how much memory
the GPU can address, rather than assuming a tuned value. On a stock kernel TTM
defaults to roughly half of RAM, so a 128 GB Flow Z13 reports about **64 GiB**.

That is a real constraint, not a fatal one:

| Model | Size | Untuned (~64 GiB) |
|---|---|---|
| `qwen3.6-35b` | ~26 GB | comfortable |
| `qwen3-coder-next` | ~46-55 GB | fits alone |
| `qwen3.5-122b` | ~58 GB at 4-bit | needs tuning; untuned budget forces a 2-bit quant |

The quant budget defaults to 60% of detected GTT, so `halo models refresh` will
automatically pick smaller quants on an untuned machine. What you lose is
co-residency: `coder` and `fast` can no longer both stay loaded, so llama-swap
unloads one to load the other. Switching costs a model load, not a failure.

If you later apply the tuning from `halo tune`, re-run `halo models refresh` and
it will pick larger quants on its own.

## How model data is sourced

Two halves, deliberately split:

**Curated (`models.json`)** — anything needing judgement: parameter counts,
active parameters, measured tokens/sec on Strix Halo, published scores, and
whether a model needs a llama.cpp fork. Edit it freely; `halo setup` backs up
your version as `models.json.bak` before updating.

**Resolved live (Hugging Face API)** — anything mechanical: which quants a repo
actually ships and what they weigh. `halo models refresh` queries the Hub,
groups files by quantization, sums shards, and picks a quant that fits your
budget (60% of GTT by default).

**Two limits shape that choice, and both matter on this hardware.** Decode speed
is set by how many bytes must be read per parameter, so the quant is a direct
speed dial rather than only a quality knob.

- Selection stops at `HALO_QUANT_CEILING` (default `UD-Q5_K_XL`) instead of
  taking the largest quant that happens to fit. Q8_0 is roughly half the
  tokens/sec of Q4_K_M for quality gains most people cannot detect. Raise it
  with `HALO_QUANT_CEILING=Q8_0` if you want maximum fidelity.
- Unquantized formats (BF16, F16, F32) are excluded entirely. They are 2 bytes
  per parameter, and RADV reports no native BF16 on Strix Halo, so those
  tensors are converted at runtime as well.

Both are overridden by pinning: `HALO_QUANT_<slot>=BF16`.

```bash
halo models refresh              # resolve quants for selected models
HALO_QUANT_coder=Q6_K halo models refresh coder   # pin a specific quant
halo models discover             # find newer GGUF repos on the Hub
```

This is why quant filenames changing upstream no longer breaks `pull` — the
file list comes from the Hub, not a hardcoded glob.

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

## Slots, not models

`halo` thinks in **slots** — roles you fill, not fixed models:

| Slot | Purpose | Default |
|---|---|---|
| `coder` | Where real coding work goes; thinks first | Qwen3.6-35B-A3B (MTP) |
| `fast` | Low-latency edits, tool loops, agent turns; no thinking | Qwen3.6-35B-A3B (MTP) |
| `reason` | Harder problems; thinks at length | Qwen3.6-35B-A3B (MTP) |

By default all three slots are one model, loaded once. See "Speed-first
layout" below for why, and how the slots still behave differently.

Swap any of them:

```bash
halo models options       # every choice with size and measured speed
halo models select        # walk all three slots
halo models select fast   # just one
```

Your choice is saved to `~/.config/halo/slots.conf` and the router config
regenerates automatically. The API model name is always the *slot* name, so
changing the underlying model never breaks your editor config.

### Speed-first layout

The default is built for tokens per second at a 256K context:

- **One model, one process.** Slots that select the same model share a
  single `llama-server`. Nothing is swapped or reloaded, there is one warm
  prompt cache, and the weights are stored and downloaded once (in the
  first such slot's directory). It is preloaded when the service starts.
- **Slots become request profiles.** A catalog model can publish `sampling`
  presets, and each slot names one with `profile`. llama-swap applies them
  per request name, so the same loaded model answers:
  - `coder`: thinking on, Qwen's coding sampling (temperature 0.6)
  - `fast`: thinking off, so no 1-2K thinking tokens before each answer. A
    trivial request drops from about 17 seconds to about 1.
  - `reason`: thinking on, Qwen's general sampling (temperature 1.0)

  Profiles override the client's sampling, because greedy decoding
  (`temperature: 0`, which some clients send) makes these models loop while
  thinking. To control sampling yourself, request the model id
  (`qwen3.6-35b`), which passes your parameters through, or set
  `HALO_SLOT_PARAMS=0`.
- **Why Qwen3.6-35B-A3B.** It activates 3B parameters per token and only 10
  of its 40 layers use full attention, so the KV cache at 256K is about 5 GiB
  and it keeps its speed deep into the context. It embeds MTP layers:
  measured 57 -> 79 t/s on a Flow Z13.
- **Why Q5, not Q4.** UD-Q4_K_XL decodes 5% faster on its own, but its MTP
  drafts are accepted less often (72% vs 80%), so both land at about 78 t/s.
  Q5 is the same speed at higher quality.
- **Memory.** 26 GiB of weights plus about 5 GiB of KV at 256K leaves room
  for a large prompt cache (`HALO_CACHE_RAM`), which keeps several long agent
  sessions warm.

Selecting different models per slot still works exactly as before: a model
used by one slot, without profiles, gets its own process under the slot name.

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
  would mean 20 unauthenticated searches in a row and risk a rate limit. Pass
  terms to widen it: `halo models upgrades qwen3 glm`.

What it deliberately does **not** do is tell you which model is better. There is
no machine-readable source linking model quality to GGUF repos, so ranking
"improved" versions automatically would mean inventing a judgement. It surfaces
what is new and what fits; the choice stays yours.

### Finding more models

The shipped catalog is a starting point, not a limit. Any GGUF repo on Hugging
Face can be added:

```bash
halo models search devstral        # search by name, then pick one to add
halo models add coder unsloth/Some-Model-GGUF
halo models forget some-model      # remove one you added
```

`search` reports each result's parameter count, architecture, context length,
and licence from the Hub's parsed GGUF metadata, plus the largest quant that
fits your budget — or a warning when nothing does. Gated repos are flagged so
you know to accept their terms first. Details cost one API call per result, so
only the first 8 are enriched (`HALO_SEARCH_DETAIL` changes that). `add` verifies the repo
resolves to a usable quant before writing anything, so a typo fails immediately
rather than at download time.

Your additions live in `~/.config/halo/models.user.json`, which `halo setup`
never touches — the shipped `models.json` can be replaced without losing them.
A model you add with the same id as a shipped one overrides it.

Added models have no curated parameter counts or measured speeds, so they show
as "size unknown" until you run `halo bench` on them.

### Available options

The shipped catalog is a starting point, not a limit. Run `halo models options`
for the full, up-to-date list with parameters, speeds, and scores. A summary:

Every shipped option takes at least a 256K context. Entries that could not
(gpt-oss, GLM-4.7-Flash, Qwen3-14B) or that newer releases superseded
(Qwen3-Coder-30B, Qwen3-30B-2507, Qwen3-Next-80B) were removed in September
2026; `halo models add` brings any of them back.

**coder** — `qwen3-coder-next` (55G, ~47 t/s) · `laguna-s` (118B-A8B, 54G) ·
`qwen3.8-27b` (dense, MTP, slow) · `devstral-small-2` (24B dense, 384K ctx) ·
`seed-oss-36b` (36B dense, 512K ctx)

**fast** — `qwen3.6-35b` (26G, ~58 t/s, 79 with MTP; the default everywhere) ·
`nemotron-3.5-lightning` (28G, 1M ctx, MTP) · `laguna-xs` (22G) ·
`granite-4-small` (32B, 9B active, Mamba, 1M ctx)

**reason** — `qwen3.5-122b` (58G, 10B active, ~25 t/s, 36 with MTP) ·
`qwen3.8-flash-next` (125B-A6B, needs the IQ3_XXS pin and a higher budget; run
it alone) · `gemma-4-26b` (14G, QAT) · `gemma-4-31b` (17G, dense, QAT) · `none`

Options marked "NEEDS FORK" will not load on the stock Vulkan build, and
`halo` warns you when you pick one. None of the shipped options need a fork
now: Laguna's base support is in upstream llama.cpp, and only its DFlash
speculative decoding still requires poolside's fork.

Speeds are decode tokens/sec measured on an ASUS ROG Flow Z13 (Strix Halo,
128 GB, GTT raised to 112 GiB) with `llama-bench` tg128, plus end-to-end
server numbers with MTP where a model has it. Models without a speed have not
been run on it yet. A cooled mini-PC will be somewhat faster.

## Configuring

```bash
halo config          # guided: context, idle TTL, quant budget, port
halo config --show   # every effective setting
halo config --edit   # raw file
```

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

## Getting help

```bash
halo help                      # one-screen overview
halo help bench-ctx            # detail for one command
halo help models clean         # detail for a subcommand
halo bench-ctx --help          # same thing
```

Every command has a detailed topic with a synopsis, examples, and the
gotchas specific to it — 18 commands, 13 `models` subcommands, and the
uninstaller.

## Daily use

```bash
halo start / stop / restart
halo status        # service, slots, what is loaded, memory
halo logs
halo bench coder   # tokens/sec at the current context
halo bench-ctx     # compare 32K / 64K / 128K / 256K
halo enable        # start at login (also enables lingering)
```

Point any OpenAI-compatible client at `http://127.0.0.1:8080/v1` with any key:

```bash
aider --openai-api-base http://127.0.0.1:8080/v1 \
      --openai-api-key local --model coder
```

For Crush specifically, generate the provider block rather than hand-writing it:

```bash
halo crush-config                                  # review it
halo crush-config > ~/.config/crush/crush.json     # save it
```

Model ids and context sizes come from your actual configuration, so they
cannot drift. Re-run after `halo models select` or a context change.

With the default layout all three names are one loaded model, so switching
between them in your client costs nothing. If you give slots different models,
llama-swap loads and unloads on demand: `coder` and `reason` share the `heavy`
group so only one is resident, and `fast` can stay loaded alongside either.
Idle models unload after `HALO_IDLE_TTL` seconds (15 minutes by default).

## Freeing disk space

If you have switched quants at any point, run `halo models disk` first. Because
`hf download` never removes anything, a slot can hold two full quant sets, and
`halo models clean` is what removes the one no longer in use.



```bash
halo models disk         # what each slot uses, plus free space
halo models clean        # delete weights no longer in use
halo models rm coder     # delete one slot entirely
```

`hf download` never removes anything, so switching quants leaves the old files
in place — a slot can end up holding both a Q5 and an IQ4 set. `clean` compares
what is on disk against the resolved file list and removes the difference,
along with directories that no longer match a slot. It skips any slot with no
resolved list rather than guessing, and `--dry-run` previews.

The Hugging Face cache under `~/.cache/huggingface` is shown by `disk` but
never touched, since other tools share it. Clear it with `hf cache delete`.

## Choosing a context size

Prefill is the bottleneck on this hardware, and its cost scales with how much
context is already in the KV cache. What matters is not raw throughput but how
long a full context takes to ingest before the first token appears.

```bash
halo stop
halo bench-ctx coder          # or: halo bench-ctx coder 16384 32768
halo start
```

Each size loads the model again, so budget several minutes per size. Progress
is printed before and after each one, with how long it took, since llama-bench
itself stays silent until it finishes. Sizes that
do not fit are reported as such rather than crashing. The output gives prefill
rate, decode rate, and the time to fill that context:

```
  CONTEXT    PREFILL      DECODE       FILL TIME      NOTE
  32K        244 t/s      33.0 t/s     2m 14s         noticeable
  64K        198 t/s      31.0 t/s     5m 31s         painful
```

Pick the largest size whose wait you accept, then `halo config` and set
`HALO_CTX_HEAVY`. Smaller contexts also free GTT, which is what lets two models
stay resident at once.

## Design notes

- Every generated command uses `--jinja`. Without it, tool-calling breaks in
  every agent client.
- mmap is used by default. `--no-mmap` reads the file into page cache and then
  copies it into a second full-size buffer, which measured 1m48s versus 32s for
  a 55 GiB model on Strix Halo, and pushed the machine into swap. Set
  `HALO_NO_MMAP=1` only if you actually observe load thrash.
- KV cache stays f16. Quantizing it speeds decode after the context fills but
  slows prompt ingestion — the wrong trade for agent work.
- `--parallel 1` is deliberate. Speculative decoding inverts and roughly halves
  throughput at higher parallelism on this hardware.
- MTP speculative decoding is on for models whose GGUF embeds MTP layers
  (catalog field `"mtp"`, the draft length). The model drafts its own next
  tokens, which is where `--parallel 1` pays off. Measured on a Flow Z13:
  `qwen3.6-35b` 57 -> 79 t/s at draft length 2, `qwen3.5-122b` 24 -> 36 t/s
  at 3. Longer drafts were slower (the 122B managed 28 t/s at 6), so the
  catalog ships the measured best rather than vendor suggestions. No draft
  model is downloaded. Set `HALO_MTP=0` to turn it
  off everywhere; models without the field get exactly the same flags as
  before.
- `HALO_UBATCH` sets `--ubatch-size`. Unset, llama.cpp's default applies.
  A larger physical batch can speed prefill; measure with
  `llama-bench -ub 512,1024,2048` before changing it.
- The resolver ignores speculative-decoding sidecars (`MTP/`, `mtp-*`,
  `dspark*`, `dflash*`). They carry quant labels of their own, and counted
  as quants, a 2.5 GB MTP head would "fit" in place of a 100 GB model.
- `KillSignal=SIGINT`; `llama-server` has ignored SIGTERM on some builds.

## Catastrophic failure modes

Three things could genuinely ruin your day. All three are mitigated,
none is eliminated.

**Filling the disk.** CachyOS defaults to btrfs, where a full filesystem is
not a soft failure: it can go effectively read-only and refuse even `rm` until
a balance is run, and a full root partition breaks logins, journald, and the
desktop session. Three models is 100+ GB. `models pull` now refuses to start a
download that would leave under 5 GiB free. It does **not** monitor during the
download, so a concurrent disk filler can still get you.

**Memory exhaustion.** The service cgroup is a brake, not a wall — GPU
allocations through GTT are not reliably charged to it. A model larger than
available memory pushes the machine into swap and can invoke the kernel OOM
killer, which chooses its victim system-wide and may kill your compositor and
unsaved work with it. `models refresh` sizing quants to 60% of detected GTT is
the real protection here.

**Executing third-party binaries.** `setup` runs a prebuilt `llama-swap` from
GitHub releases with no signature verification, compiles upstream llama.cpp,
and `pull` uses pip-installed Hugging Face code. Any of these could be
compromised upstream, and all run with your full user privileges. This is not
fixable within the design; run as a dedicated user or in a container if the
risk matters to you.

Not on the list: hardware damage. Sustained inference is a real thermal load
on a Flow Z13, but the SoC throttles and shuts down long before anything is
harmed. You will get slow, not broken.

## Version history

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
