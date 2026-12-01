"""The llama-swap router config (llama-swap.yaml), generated from the slots.

Slots that select the same model collapse onto one entry: one process, one
copy in memory, one warm prompt cache, with each slot name as an alias that
carries its request profile. The text is written exactly as halo always has
(the golden files in tests/golden pin it byte for byte).
"""

from __future__ import annotations

import base64
import os
import re
import sys
import tempfile

from . import files, jsonfmt
from . import slots as S
from .context import Halo

LOCAL_KEY = "local"


def new_key() -> str:
    return "sk-" + base64.b64encode(os.urandom(36)).decode().translate(str.maketrans("", "", "/+=\n"))


def _lines(text: str) -> list[str]:
    """Lines with their own endings kept (any of \\r\\n, \\r, \\n)."""
    parts = re.split(r"(\r\n|\r|\n)", text)
    out = [parts[i] + parts[i + 1] for i in range(0, len(parts) - 1, 2)]
    return out + ([parts[-1]] if parts[-1] else [])


def _without(text: str, name: str) -> str:
    """text without the key lines for name."""
    return "".join(ln for ln in _lines(text) if not (re.match(S.KEY_LINE, ln.rstrip("\r\n"))
                                                       and re.match(S.KEY_LINE, ln.rstrip("\r\n")).group(1) == name))


def add_api_key(h: Halo, name: str) -> str:
    """Append a new key to apikeys.env (mode 600) and return it."""
    key = new_key()
    os.makedirs(h.config_dir, exist_ok=True)
    text = S.read_apikeys(h)
    # A same-named line (an empty HALO_KEY_x=, which counts as no key) is
    # replaced, never left beside the new one.
    text = _without(text, name)
    if text and not text.endswith("\n"):
        text += "\n"
    S.write_apikeys(h, text + "HALO_KEY_%s=%s\n" % (name, key))
    return key


def ensure_api_key(h: Halo) -> str:
    """The router always requires an API key, on this machine too: without
    one, llama-swap answers every request (with CORS open to any origin), so
    any web page you visit could drive it. With no key yet, create one named
    'local'; return its name, or '' when a key was already there."""
    if S.apikey_names(h):
        return ""
    # Never over a hand-written line, even one halo cannot use.
    filled = S.apikey_filled(h)
    name, n = LOCAL_KEY, 2
    while name in filled:
        name, n = "%s%d" % (LOCAL_KEY, n), n + 1
    add_api_key(h, name)
    return name


def created_key_note(name: str, why: str = "the router now requires a key, also on this machine") -> str:
    return ("created the API key '%s': %s. halo, the app and the guard use it by themselves; clients you set "
            "up by hand need it too: halo apikey show %s, or halo export <client> --write" % (name, why, name))


def notice(h: Halo, msg: str) -> None:
    """A warning that must not break a command's one JSON document: in --json
    mode outside an event stream it goes to stderr."""
    o = h.out
    if o.json and not o.stream:
        sys.stderr.write("warning: %s\n" % msg)
    else:
        o.warn(msg)


def write_upstream_keys(h: Halo) -> None:
    """The router's keys, one per line (mode 600), for the model servers'
    --api-key-file. Each server listens on its own loopback port; with the
    keys there, a web page or another local program that finds that port
    gets 401 instead of a model, and the router forwards the client's own
    Authorization header, so requests through it still pass."""
    items = S.apikey_items(h)
    keys = [v for _n, v in items]
    ignored = sorted(S.apikey_filled(h) - {n for n, _v in items})
    if ignored:
        notice(h, "apikeys.env: %s not used: a key must be printable ASCII without spaces, quotes or a "
                  "backslash, and not start with '#'" % ", ".join("HALO_KEY_" + n for n in ignored))
    if not keys:
        # An empty file would let llama-server run with no key at all (and
        # stop sd-server from starting): refuse instead.
        raise h.out.die("no usable API key in %s (an empty value?). Make one: halo apikey new" % h.apikeys_file)
    files.atomic_write(h.upstream_keys_file, "".join(k + "\n" for k in keys), prefix=".upstream.", mode=0o600)
    # The router's copy, plain NAME=value lines systemd reads one way only.
    files.atomic_write(h.router_env_file, "".join("HALO_KEY_%s=%s\n" % kv for kv in items),
                       prefix=".router.", mode=0o600)


def write_swap_config(h: Halo) -> None:
    os.makedirs(h.config_dir, exist_ok=True)
    created = ensure_api_key(h)
    if created:
        notice(h, created_key_note(created))
    # Render before the key files: if it fails, router.env, upstream.keys and
    # the config stay a pair (a key ensure_api_key just made waits for the
    # next write).
    text = render(h)
    write_upstream_keys(h)
    for sub in ("output", "dgl", "models"):
        os.makedirs(os.path.join(h.sd_work_dir, sub), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".llama-swap.", dir=h.config_dir)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)
        os.replace(tmp, h.swap_config)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise



def render(h: Halo) -> str:
    o = h.out
    # Quoted: a home folder with a space in it must not split the command.
    server = "'%s'" % S.sq(os.path.join(h.bin_dir, "llama-server"))
    threads = h.var("HALO_THREADS")
    ttl = h.var("HALO_IDLE_TTL")

    # llama.cpp replaced --no-mmap with --load-mode; 'none' reads the file
    # without memory-mapping it.
    mmap_flag = "\n      --load-mode none" if h.var("HALO_NO_MMAP", "0") == "1" else ""
    ubatch_flag = ""
    ub = h.var("HALO_UBATCH")
    if ub:
        if not re.fullmatch(r"[0-9]+", ub):
            raise o.die("HALO_UBATCH must be a number, got '%s'" % ub)
        ubatch_flag = "\n      --ubatch-size " + ub
    metrics_flag = "\n      --metrics" if h.var("HALO_METRICS", "0") == "1" else ""
    cram_flag = ""
    cram = h.var("HALO_CACHE_RAM")
    if cram:
        if not re.fullmatch(r"-1|[0-9]+", cram):
            raise o.die("HALO_CACHE_RAM must be MiB, 0 or -1, got '%s'" % cram)
        cram_flag = "\n      --cache-ram " + cram

    ready = [s for s in S.active_slots(h) if S.slot_model_path(h, s) is not None]

    keys: list[str] = []
    key_slots: dict[str, list[str]] = {}
    key_ctx: dict[str, int] = {}
    key_group: dict[str, str] = {}
    key_slot0: dict[str, str] = {}
    for slot in ready:
        key = S.swap_key(h, slot)
        if key not in key_slots:
            keys.append(key)
            key_slots[key] = []
            key_ctx[key] = 0
            key_group[key] = "heavy"
            key_slot0[key] = slot
        key_slots[key].append(slot)
        g = S.slot_group(h, slot)
        if g == "fast":
            ctx = h.var("HALO_CTX_FAST")
            key_group[key] = "fast"
        elif g == "aux":
            ctx = "8192"
            key_group[key] = "aux"
        else:
            ctx = h.var("HALO_CTX_HEAVY")
        # A shared process gets the largest context any of its slots asks for.
        try:
            if int(ctx) > key_ctx[key]:
                key_ctx[key] = int(ctx)
        except ValueError:
            pass

    out: list[str] = []
    w = out.append
    w("# Generated by halo %s. Do not edit; run 'halo models select'.\n" % h.version)
    w("healthCheckTimeout: 600\n")
    w("logLevel: info\n")
    up = h.var("HALO_UPSTREAM_PORT")
    if re.fullmatch(r"[1-9][0-9]*", up):
        w("startPort: %s\n" % up)
    # Only keys with a value: llama-swap refuses a config with an empty one.
    names = [n for n, _v in S.apikey_items(h)]
    if names:
        w("apiKeys:\n")
        for k in names:
            w('  - "${env.HALO_KEY_%s}"\n' % k)
    if any(k != key_slot0[k] for k in keys):
        w("includeAliasesInList: true\n")
    w("\n")
    w("models: {}\n" if not keys else "models:\n")

    heavy: list[str] = []
    fast: list[str] = []
    aux: list[str] = []

    def plain_aliases(slots: list[str]) -> None:
        w("    aliases:\n")
        for s in slots:
            w('      - "%s"\n' % s)

    for key in keys:
        slot = key_slot0[key]
        sel = S.selected_for_slot(h, slot)
        ctx = str(key_ctx[key])
        path = S.sq(S.slot_model_path(h, slot) or "")
        {"fast": fast, "aux": aux}.get(key_group[key], heavy).append(key)

        o_ctx = _match(S.model_override(h, sel, "ctx"), r"[0-9]+")
        o_ub = _match(S.model_override(h, sel, "ubatch"), r"[0-9]+")
        o_ck = S.model_cache_type(h, sel, "k")
        o_cv = S.model_cache_type(h, sel, "v")
        o_par = _match(S.model_override(h, sel, "parallel"), r"[1-9][0-9]?")
        o_thr = _match(S.model_override(h, sel, "threads"), r"[1-9][0-9]*")
        kind = S.slot_kind(h, slot)
        o_extra = _checked_flags(h, S.model_override(h, sel, "extra"), S.server_for_kind(kind),
                                 "the extra flags set for %s" % sel)
        if o_ctx:
            ctx = o_ctx
        e_ubatch = ("\n      --ubatch-size " + o_ub) if o_ub else ubatch_flag
        e_extra = ("\n      " + o_extra) if o_extra else ""

        # halo's own address and port come after every flag a user or catalog
        # can add, so they always win.
        if kind == "stt":
            w('  "%s":\n' % key)
            w("    cmd: >\n")
            w("      '%s'\n" % S.sq(os.path.join(h.bin_dir, "whisper-server")))
            w("      --model '%s'\n" % path)
            w("      --inference-path /v1/audio/transcriptions\n")
            w("      --threads %s%s\n" % (o_thr or threads, e_extra))
            w("      --host 127.0.0.1\n")
            w("      --port ${PORT}\n")
            w('    proxy: "http://127.0.0.1:${PORT}"\n')
            w('    checkEndpoint: "/"\n')
            w("    ttl: %s\n" % ttl)
            if key != slot:
                plain_aliases(key_slots[key])
            continue
        if kind in S.GEN_KINDS:
            margs = _checked_flags(h, S.model_field(h, sel, "args") or "", "sd-server", "the catalog args of %s" % sel)
            m_flags = ("\n      " + margs) if margs else ""
            m_model = "--model '%s'" % path
            parts = S.resolved_parts(h, sel)
            if parts:
                m_model = "--diffusion-model '%s'" % path
                pdir = os.path.join(h.model_dir, S.slot_dir_of(h, S.slot_model_path(h, slot) or ""))
                for prole, _prepo, pf in parts:
                    pp = S.part_path(pdir, pf)
                    flag = S.PART_FLAGS.get(prole)
                    if pp is None or flag is None:
                        continue
                    m_model += "\n      %s '%s'" % (flag, S.sq(pp))
            w('  "%s":\n' % key)
            w("    cmd: >\n")
            w("      '%s'\n" % S.sq(os.path.join(h.bin_dir, "sd-server")))
            w("      %s\n" % m_model)
            w("      --lora-model-dir '%s'\n" % S.sq(S.lora_dir(h, slot)))
            w("      --threads %s%s%s\n" % (o_thr or threads, m_flags, e_extra))
            # Its own folders under halo's, not $HOME; no media viewer (it
            # serves any file it can read; halo never uses it); the router's
            # keys. "/" is the one path it answers without a key.
            w("      --output-dir '%s'\n" % S.sq(os.path.join(h.sd_work_dir, "output")))
            w("      --dgl-dir '%s'\n" % S.sq(os.path.join(h.sd_work_dir, "dgl")))
            w("      --model-dir '%s'\n" % S.sq(os.path.join(h.sd_work_dir, "models")))
            w("      --no-media-view\n")
            w("      --api-key-file '%s'\n" % S.sq(h.upstream_keys_file))
            w("      --listen-ip 127.0.0.1\n")
            w("      --listen-port ${PORT}\n")
            w('    proxy: "http://127.0.0.1:${PORT}"\n')
            w('    checkEndpoint: "/"\n')
            w("    ttl: %s\n" % ttl)
            if key != slot:
                plain_aliases(key_slots[key])
            continue
        if kind in ("embedding", "rerank"):
            kind_flag = "--rerank" if kind == "rerank" else "--embeddings"
            w('  "%s":\n' % key)
            w("    cmd: >\n")
            w("      %s\n" % server)
            w("      --model '%s'\n" % path)
            w("      --n-gpu-layers 99\n")
            w("      %s\n" % kind_flag)
            w("      --ctx-size %s\n" % (o_ctx or "8192"))
            w("      --parallel %s\n" % (o_par or "4"))
            w("      --threads %s%s%s%s\n" % (o_thr or threads, e_ubatch, metrics_flag, e_extra))
            w("      --api-key-file '%s'\n" % S.sq(h.upstream_keys_file))
            w("      --host 127.0.0.1\n")
            w("      --port ${PORT}\n")
            w('    proxy: "http://127.0.0.1:${PORT}"\n')
            w("    ttl: %s\n" % ttl)
            if key != slot:
                plain_aliases(key_slots[key])
            continue

        spec_flags = S.spec_flags_for(h, key_slots[key])
        # A model only one slot uses runs under the slot's name with no
        # request filters, so its thinking budget goes on the command line.
        think_flag = ""
        if key == slot and S.slot_kind(h, slot) == "chat":
            tb = S.slot_think_budget(h, slot)
            if tb:
                think_flag = "\n      --reasoning-budget " + tb
        w('  "%s":\n' % key)
        w("    cmd: >\n")
        w("      %s\n" % server)
        w("      --model '%s'\n" % path)
        proj = vision_projector(h, slot, sel)
        if proj:
            w("      --mmproj '%s'\n" % S.sq(proj))
        w("      --n-gpu-layers 99\n")
        w("      --flash-attn on\n")
        w("      --jinja%s\n" % mmap_flag)
        w("      --ctx-size %s\n" % ctx)
        w("      --cache-type-k %s\n" % (o_ck or "f16"))
        w("      --cache-type-v %s\n" % (o_cv or "f16"))
        w("      --parallel %s\n" % (o_par or "1"))
        w("      --threads %s%s%s%s%s%s%s\n" % (o_thr or threads, e_ubatch, cram_flag, metrics_flag, spec_flags,
                                              think_flag, e_extra))
        # The router's keys: llama-server answers any web origin (CORS *),
        # so without them a page could use the model on its own port.
        w("      --api-key-file '%s'\n" % S.sq(h.upstream_keys_file))
        w("      --host 127.0.0.1\n")
        w("      --port ${PORT}\n")
        w('    proxy: "http://127.0.0.1:${PORT}"\n')
        w("    ttl: %s\n" % ttl)
        # What /v1/models advertises. llama-swap would read it from the
        # server's /props, which the server's key now keeps from it. The
        # context is per request: --ctx-size split over --parallel, unless
        # the cache is unified.
        w("    capabilities:\n")
        n_ctx = advertised_ctx(ctx, o_par or "1", e_extra)
        if n_ctx:
            w("      context: %d\n" % n_ctx)
        w("      in: [text%s]\n" % (", image" if proj else ""))
        w("      out: [text]\n")
        if key == slot:
            continue
        plain: list[str] = []
        with_params: list[tuple[str, str]] = []
        for s in key_slots[key]:
            params = S.slot_profile_params(h, s)
            if params:
                with_params.append((s, jsonfmt.compact(params)))
            else:
                plain.append(s)
        if plain:
            plain_aliases(plain)
        if with_params:
            w("    filters:\n")
            w("      setParamsByID:\n")
            for s, p in with_params:
                w('        "%s": %s\n' % (s, p))

    w("\n")
    w(render_routing(h, keys, key_slots, heavy, fast, aux))

    preload = preload_keys(h, keys, key_slots, key_group)
    if preload:
        w("\n")
        w("hooks:\n")
        w("  on_startup:\n")
        w("    preload:\n")
        for k in preload:
            w('      - "%s"\n' % k)
    return "".join(out)


def advertised_ctx(ctx: str, par: str, extra: str) -> int:
    """The context one request gets, as llama-server will run: the extra
    flags come last on its command line, so they win. --ctx-size split over
    --parallel, unless the KV cache is unified. 0 when it cannot be known
    here (--fit-ctx, or a size of 0, which means the model's own)."""
    toks = []
    for t in extra.split():
        # --flag=value spells the same as --flag value.
        toks += t.split("=", 1) if t.startswith("-") and "=" in t else [t]
    unified = False
    for i, t in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        if t in ("--ctx-size", "-c"):
            ctx = nxt
        elif t in ("--parallel", "-np"):
            par = nxt
        elif t in ("--kv-unified", "-kvu"):
            unified = True
        elif t in ("--no-kv-unified", "-no-kvu"):
            unified = False
        elif t in ("--fit-ctx", "-fitc"):
            return 0
    if not (ctx.isdigit() and par.isdigit()) or int(ctx) == 0:
        return 0
    n, p = int(ctx), max(1, int(par))
    return n if unified or p == 1 else n // p


def is_helper(h: Halo, slots: list[str]) -> bool:
    """A router process that stays loaded in every mode: an embedding, rerank
    or speech model in the aux group."""
    return all(S.slot_kind(h, s) in ("embedding", "rerank", "stt") and S.slot_group(h, s) == "aux" for s in slots)


def mode_of(h: Halo, slots: list[str]) -> str:
    """The mode a router process belongs to: image or video for generation
    slots, text for everything else."""
    kinds = {S.slot_kind(h, s) for s in slots}
    for k in S.GEN_KINDS:
        if k in kinds:
            return k
    return "text"


def render_routing(h: Halo, keys: list[str], key_slots: dict[str, list[str]], heavy: list[str], fast: list[str],
                   aux: list[str]) -> str:
    """llama-swap's matrix router: one mode at a time. Text is one heavy
    model plus one fast model; image and video each run on their own and
    take the whole machine. The small aux models (embedding, rerank, speech)
    may stay loaded in every mode."""
    if not keys:
        return ""
    names = {k: "m%d" % (i + 1) for i, k in enumerate(keys)}
    gen: dict[str, list[str]] = {m: [k for k in keys if mode_of(h, key_slots[k]) == m] for m in S.GEN_KINDS}
    in_gen = {k for m in S.GEN_KINDS for k in gen[m]}
    # Only the small helper kinds stay loaded in every mode; a chat model in
    # the aux group is part of text mode, which keeps it resident there.
    always = [k for k in aux if k not in in_gen and is_helper(h, key_slots[k])]
    text_aux = [k for k in aux if k not in in_gen and k not in always]

    def alt(members: list[str]) -> list[str]:
        members = [k for k in members if k not in in_gen]
        if not members:
            return []
        if len(members) == 1:
            return [names[members[0]]]
        return ["(" + " | ".join(names[k] for k in members) + ")"]

    def expr(terms: list[str]) -> str:
        return " & ".join(terms + [names[k] for k in always])

    sets: list[tuple[str, str]] = []
    text = alt(heavy) + alt(fast) + [names[k] for k in text_aux]
    if text or always:
        sets.append(("text", expr(text)))
    for m in S.GEN_KINDS:
        if gen[m]:
            sets.append((m, expr(alt_any(gen[m], names))))
    out: list[str] = []
    w = out.append
    w("routing:\n")
    w("  router:\n")
    w("    use: matrix\n")
    w("    settings:\n")
    w("      # One mode at a time: text (one heavy and one fast model), image or video.\n")
    w("      # Asking for a model of another mode unloads the current one.\n")
    # halo guard's 'unload-heavy' reads this line: the heavy chat models and
    # the image and video models.
    big = [k for k in heavy if k not in in_gen] + [k for m in S.GEN_KINDS for k in gen[m]]
    w("      # heavy:%s\n" % "".join(' "%s"' % k for k in big))
    w("      matrix:\n")
    w("        vars:\n")
    for k in keys:
        w('          %s: "%s"\n' % (names[k], k))
    w("        sets:\n")
    for name, e in sets:
        w('          %s: "%s"\n' % (name, e))
    return "".join(out)


def alt_any(members: list[str], names: dict[str, str]) -> list[str]:
    if len(members) == 1:
        return [names[members[0]]]
    return ["(" + " | ".join(names[k] for k in members) + ")"]


def preload_keys(h: Halo, keys: list[str], key_slots: dict[str, list[str]], key_group: dict[str, str]) -> list[str]:
    """Chat processes to load at boot: the first of the fast group, the first
    of the heavy group, and any in the aux group. Those groups stay resident
    together (two heavy processes would only swap each other out), so all of
    them load when the memory plan's worst case for the processes in this
    config fits; otherwise just the first."""
    chat = [k for k in keys if any(S.slot_kind(h, s) == "chat" for s in key_slots[k])]
    picks = []
    for group in ("fast", "heavy"):
        first = next((k for k in chat if key_group[k] == group), None)
        if first:
            picks.append(first)
    picks += [k for k in chat if key_group[k] == "aux"]
    if len(picks) > 1:
        from .plan import plan_doc
        try:
            doc = plan_doc(h, "", set(keys))
            # Only the text mode is preloaded, so only it has to fit. A chat
            # model whose KV cache the plan cannot size (no GGUF header to
            # read) counts it as 0, so the sum proves nothing: load one.
            fits = (doc["modes"].get("text", 0) <= doc["gtt"]
                    and not any(k["key"] in picks and k["mode"] == "text" and k["kind"] == "chat"
                                and k["kv"] is None for k in doc["keys"]))
        except (OSError, ValueError):
            fits = False
        if not fits:
            picks = picks[:1]
    return picks


def vision_projector(h: Halo, slot: str, sel: str) -> str | None:
    """With HALO_VISION=1: the model's downloaded mmproj file, if any."""
    if h.var("HALO_VISION", "0") != "1":
        return None
    path = S.slot_model_path(h, slot)
    if not path:
        return None
    d = os.path.join(h.model_dir, S.slot_dir_of(h, path))
    for f in S.resolved_files(h, sel):
        if "mmproj" in f.lower():
            p = S.part_path(d, f)
            if p:
                return p
    return None


def _checked_flags(h: Halo, flags: str, server: str, what: str) -> str:
    """`flags` when they are allowed tuning flags for `server`; otherwise ''
    and a warning naming the flag. Hand-edited or imported values get here
    without the check 'halo models flags' makes."""
    if not flags:
        return ""
    problem = S.extra_flags_problem(flags, server)
    if problem:
        notice(h, "left out %s: %s" % (what, problem))
        return ""
    return flags


def _match(v: str, pattern: str) -> str:
    return v if re.fullmatch(pattern, v) else ""
