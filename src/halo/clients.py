"""Connecting clients: halo export <target> [--write], pi-config, and the
MCP server's entry point."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time

from . import jsonfmt, router
from . import slots as S
from .context import Halo

EXPORT_TARGETS = "pi opencode aider continue openwebui litellm env fish mcp codex qwen-code claude-code"


def model_label(h: Halo, slot: str) -> str:
    sel = S.selected_for_slot(h, slot)
    repo = S.model_field(h, sel, "repo") or ""
    label = sel
    if repo and repo != "null":
        label = repo.rsplit("/", 1)[-1]
        for suffix in ("-GGUF", "-gguf"):
            if label.endswith(suffix):
                label = label[: -len(suffix)]
                break
    return label


def export_rows(h: Halo) -> list[tuple[str, str, str, str]]:
    rows = []
    for sid in S.active_slots(h):
        if S.slot_model_path(h, sid) is None:
            continue
        g = S.slot_group(h, sid)
        ctx = h.var("HALO_CTX_FAST") if g == "fast" else "8192" if g == "aux" else h.var("HALO_CTX_HEAVY")
        sel = S.selected_for_slot(h, sid)
        o = S.model_override(h, sel, "ctx")
        if o.isdigit():
            ctx = o
        label = model_label(h, sid)
        quant = S.resolved_get(h, sel, "quant") or ""
        if quant:
            label = "%s (%s)" % (label, quant)
        rows.append((sid, "%s: %s" % (sid, label), ctx, S.slot_kind(h, sid)))
    return rows


def pi_agent_dir(h: Halo) -> str:
    """Pi's agent directory: PI_CODING_AGENT_DIR, else ~/.pi/agent."""
    d = h.environ.get("PI_CODING_AGENT_DIR") or ""
    if d == "~" or d.startswith("~/"):
        d = os.path.join(h.home, d[2:])
    return d or os.path.join(h.home, ".pi/agent")


def _thinking_switch(h: Halo, model_id: str) -> str:
    """The chat-template switch the model thinks with: "enable_thinking" when its
    sampling profiles set it or it is a Qwen model that is not a Qwen Coder (those
    never think); "reasoning_effort" when its profiles set that (Inkling 2); else ""."""
    m = h.models_by_id.get(model_id)
    sampling = m.get("sampling") if m else None
    found = ""
    if isinstance(sampling, dict):
        for prof in sampling.values():
            sw = S.thinking_switch(prof)
            if sw == "enable_thinking":
                return sw
            found = found or sw
    if found:
        return found
    low = model_id.lower()
    return "enable_thinking" if low.startswith("qwen") and "coder" not in low else ""



def pi_doc(h: Halo, url: str | None = None, key: str = "") -> tuple[dict, str, str] | None:
    """Pi's models.json with a 'halo' provider, plus (first chat slot, live)
    for the notes; None when no chat model is downloaded."""
    from .swapconfig import vision_projector
    live = router.get(h, "/v1/models", 3)
    ids = [sl for sl in S.active_slots(h) if S.slot_kind(h, sl) == "chat" and S.slot_model_path(h, sl) is not None]
    if not ids:
        return None
    models = []
    for sid in ids:
        sel = S.selected_for_slot(h, sid)
        ctx = h.var("HALO_CTX_FAST") if S.slot_group(h, sid) == "fast" else h.var("HALO_CTX_HEAVY")
        o_ctx = S.model_override(h, sel, "ctx")
        if o_ctx.isdigit():
            ctx = o_ctx
        label = model_label(h, sid) or sid
        quant = S.resolved_get(h, sel, "quant") or ""
        if quant:
            label = "%s (%s)" % (label, quant)
        window = jsonfmt.loads(ctx)
        # A reply cannot be longer than the context it has to fit in.
        max_out = min(16384, window // 2) if isinstance(window, int) and window > 0 else 16384
        m = {"id": sid, "name": "%s: %s" % (sid, label), "reasoning": False,
             "input": ["text", "image"] if vision_projector(h, sid, sel) else ["text"],
             "contextWindow": window, "maxTokens": max_out,
             "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}
        switch = _thinking_switch(h, sel)
        if switch:
            # Served under a slot name, the model needs its thinking switch
            # named. A slot profile that pins it wins (llama-swap sets it
            # last), so a slot pinned off is not a reasoning model to Pi.
            # Models without a switch stay non-reasoning: Pi cannot turn
            # their thinking on or off. Pi drives enable_thinking itself
            # (qwen-chat-template). A reasoning_effort model (Inkling 2) thinks
            # unless a profile pins it off. Pi sends its /thinking level as the
            # OpenAI reasoning_effort field (low, medium, high), which
            # llama-server hands to the template over the profile's value;
            # /thinking off sends nothing, so the profile's effort applies.
            params = S.slot_profile_params(h, sid) or {}
            m["reasoning"] = not S.thinking_off(params)
            if switch == "enable_thinking":
                m["compat"] = {"thinkingFormat": "qwen-chat-template"}
        models.append(m)
    doc = {"$schema": "https://pi.dev/schemas/models.schema.json",
           "providers": {"halo": {"name": "halo (local)", "baseUrl": url or router.endpoint_url(h) + "/v1",
                                  "api": "openai-completions", "apiKey": key or "local", "models": models}}}
    return doc, ids[0], live


def cmd_pi_config(h: Halo, args: list[str]) -> None:
    o = h.out
    h.require_catalog()
    built = pi_doc(h)
    if built is None:
        raise o.die("no chat models downloaded. Run: halo models select, then halo models pull all")
    doc, first, live = built
    o.line(jsonfmt.pretty(doc))
    if sys.stdout.isatty():
        sys.stdout.flush()

        def notes():
            o.blank()
            o.note("Merge it into %s (with a backup):  halo export pi --write" % tilde(h, os.path.join(pi_agent_dir(h), "models.json")))
            o.note("That also makes halo/%s Pi's default model if you have none set." % first)
            if not live:
                o.note("Service not running; start it with: halo start")
        _to_stderr(o, notes)


def _to_stderr(_out, fn) -> None:
    """Run fn with the Out's writes going to stderr (bash's `{ ...; } >&2`)."""
    real = sys.stdout
    sys.stdout = sys.stderr
    try:
        fn()
    finally:
        sys.stdout.flush()
        sys.stdout = real


def tilde(h: Halo, path: str) -> str:
    return "~" + path[len(h.home):] if path.startswith(h.home) else path


def cmd_export(h: Halo, args: list[str]) -> None:
    o = h.out
    h.require_catalog()
    target = args[0] if args else ""
    write = len(args) > 1 and args[1] == "--write"
    targets = EXPORT_TARGETS.split()
    if not target:
        raise o.usage("usage: halo export <%s> [--write]" % "|".join(targets))
    if target not in targets:
        raise o.usage("unknown target '%s' (one of: %s)" % (target, EXPORT_TARGETS))
    url = router.endpoint_url(h) + "/v1"
    if not router.is_loopback(h.var("HALO_LISTEN", "127.0.0.1")):
        try:
            host = socket.gethostname().split(".")[0] or "localhost"
        except OSError:
            host = "localhost"
        url = "http://%s:%s/v1" % (host, h.var("HALO_PORT"))
    key = S.apikey_first(h)
    if not key and write:
        # The router always requires a key: write the real one, not a
        # placeholder that stops working when the router gets its key.
        from . import swapconfig
        name = swapconfig.ensure_api_key(h)
        if name:
            swapconfig.notice(h, swapconfig.created_key_note(name) + "; restart the router to use it: halo restart")
        key = S.apikey_first(h)
    rows = export_rows(h)
    if not rows and target != "mcp":
        raise o.die("no models downloaded yet. Run: halo models pull all")
    chat = [r[0] for r in rows if r[3] == "chat"]
    first = chat[0] if chat else ""
    second = first
    for s in chat:
        if s == first:
            continue
        if S.swap_key(h, s) == S.swap_key(h, first) and S.slot_group(h, s) == "fast":
            second = s
            break
    names = S.apikey_names(h)
    hint = ("Contains the API key '%s'; keep the file private." % names[0]) if key else (
        "No API key yet, so this shows the placeholder 'local'. 'halo restart' creates the key; "
        "then run this again, or use --write.")
    k = key or "local"
    mode, command, steps, content, path = "write", "", [], "", ""
    if target == "pi":
        path, mode = os.path.join(pi_agent_dir(h), "models.json"), "merge"
        built = pi_doc(h, url, key)
        if built is None:
            raise o.die("could not build the Pi config")
        content = jsonfmt.pretty(built[0])
        settings = tilde(h, os.path.join(pi_agent_dir(h), "settings.json"))
        steps = ["Pi reads custom providers from %s (PI_CODING_AGENT_DIR moves it)." % tilde(h, path),
                 "Apply adds the 'halo (local)' provider to that file, keeping your other providers, and makes "
                 "halo/%s the default model in %s only if you have none set." % (first, settings),
                 "Apply also registers halo's MCP server in %s (unless one named halo is there), so Pi can "
                 "make pictures and clips with generate_image and generate_video." % tilde(h, os.path.join(
                     pi_agent_dir(h), "mcp.json")),
                 "Run pi; switch between halo's slots with /model, or start on one with: pi --model halo/%s" % second]
    elif target == "opencode":
        path, mode = os.path.join(h.home, ".config/opencode/opencode.json"), "merge"
        content = jsonfmt.pretty({
            "$schema": "https://opencode.ai/config.json",
            "provider": {"halo": {"npm": "@ai-sdk/openai-compatible", "name": "halo (local)",
                                  "options": {"baseURL": url, "apiKey": k},
                                  "models": {r[0]: {"name": r[1], "limit": {"context": jsonfmt.loads(r[2]), "output": 16384}}
                                             for r in rows if r[3] == "chat"}}},
            "model": "halo/%s" % first, "small_model": "halo/%s" % second})
        steps = ["OpenCode reads its global settings from ~/.config/opencode/opencode.json (an opencode.json in a project adds to it).",
                 "Apply adds the 'halo' provider to that file, keeping everything else; it makes halo the default model only if you have none set.",
                 "Run opencode and pick a halo model with /models."]
    elif target == "aider":
        path, mode = os.path.join(h.home, ".aider.conf.yml"), "manual"
        content = ("# Aider settings for halo (%s)\nopenai-api-base: %s\nopenai-api-key: %s\nmodel: openai/%s\n"
                   "weak-model: openai/%s" % (url, url, k, first, second))
        steps = ["Aider reads ~/.aider.conf.yml, then .aider.conf.yml in your git repo, then in the current directory; later ones win.",
                 "Apply creates ~/.aider.conf.yml. If you already have one, add these five lines to it yourself.",
                 "Run aider in a repository: '%s' writes the code, '%s' does commit messages and summaries." % (first, second)]
    elif target == "continue":
        path, mode = os.path.join(h.home, ".continue/config.yaml"), "manual"
        lines = ["name: halo\nversion: 1.0.0\nschema: v1\nmodels:\n"]
        for sid, label, ctx, kind in rows:
            if kind in ("stt",) + S.GEN_KINDS:
                continue
            roles = "[chat, edit, apply]"
            if kind == "embedding":
                roles = "[embed]"
            if kind == "rerank":
                roles = "[rerank]"
            if kind == "chat" and sid == second and second != first:
                roles = "[chat, edit, apply, autocomplete]"
            lines.append('  - name: "%s"\n    provider: openai\n    model: %s\n    apiBase: %s\n    apiKey: %s\n    roles: %s\n'
                         % (label, sid, url, k, roles))
            if kind == "chat":
                lines.append("    defaultCompletionOptions:\n      contextLength: %s\n" % ctx)
        content = "".join(lines).rstrip("\n")
        steps = ["The Continue extension (VS Code, JetBrains) reads ~/.continue/config.yaml.",
                 "Apply creates it. If you already have one, copy the entries under 'models:' into your own 'models:' list.",
                 "Reload the editor window and pick a halo model in Continue's model menu."]
    elif target == "openwebui":
        path, mode = os.path.join(h.home, "open-webui.env"), "write"
        durl = url.replace("127.0.0.1", "host.docker.internal", 1)
        content = ("# Open WebUI connection to halo. Pass with: docker run --env-file ~/open-webui.env ...\n"
                   "# From inside a container, use host.docker.internal (add --add-host=host.docker.internal:host-gateway).\n"
                   "OPENAI_API_BASE_URL=%s\nOPENAI_API_KEY=%s\nENABLE_OLLAMA_API=false" % (durl, k))
        steps = ["Already running Open WebUI? Open Admin Panel > Settings > Connections, add an OpenAI API connection with URL "
                 "%s and key %s. No file needed." % (durl, k),
                 "Starting it fresh with Docker? Apply saves ~/open-webui.env, then run: docker run -d -p 3000:8080 --env-file "
                 "~/open-webui.env --add-host=host.docker.internal:host-gateway -v open-webui:/app/backend/data "
                 "ghcr.io/open-webui/open-webui:main",
                 "Open http://localhost:3000; halo's slots appear as models."]
    elif target == "litellm":
        path, mode = os.path.join(h.home, ".config/litellm/halo.yaml"), "manual"
        content = ("model_list:\n" + "".join(
            "  - model_name: %s\n    litellm_params:\n      model: openai/%s\n      api_base: %s\n      api_key: %s\n"
            % (sid, sid, url, k) for sid, _l, _c, _k in rows)).rstrip("\n")
        steps = ["Apply saves ~/.config/litellm/halo.yaml (or merge the model_list entries into a config you already use).",
                 "Run: litellm --config ~/.config/litellm/halo.yaml",
                 "Clients then use http://localhost:4000 with the slot names as model names."]
    elif target == "env":
        # HALO_* names, not OPENAI_*: set in every shell, OPENAI_* would send
        # every OpenAI tool (and its requests for the real OpenAI) to halo.
        path, mode = os.path.join(h.config_dir, "client.env"), "write"
        content = ("# Generated by halo export env. halo's endpoint for your scripts and tools.\n"
                   "export HALO_BASE_URL=%s\nexport HALO_API_KEY=%s\nexport HALO_MODEL=%s" % (url, k, first))
        steps = ["For bash or zsh. Apply saves ~/.config/halo/client.env.",
                 "Then add this line to ~/.bashrc or ~/.zshrc:  [ -f ~/.config/halo/client.env ] && . ~/.config/halo/client.env",
                 "New terminals have HALO_BASE_URL and HALO_API_KEY (Codex and Qwen Code read HALO_API_KEY). "
                 "OPENAI_* is left alone; for one tool: OPENAI_BASE_URL=$HALO_BASE_URL OPENAI_API_KEY=$HALO_API_KEY tool"]
    elif target == "fish":
        # Where install.sh and uninstall.sh put fish files: $XDG_CONFIG_HOME/fish.
        path, mode = os.path.join(os.path.dirname(h.config_dir), "fish", "conf.d", "halo.fish"), "write"
        content = ("# Generated by halo export fish. halo's endpoint for your scripts and tools.\n"
                   "set -gx HALO_BASE_URL %s\nset -gx HALO_API_KEY %s\nset -gx HALO_MODEL %s" % (url, k, first))
        steps = ["For fish. Apply saves %s; fish loads every file there when it starts, so nothing else to edit."
                 % tilde(h, path),
                 "Open a new terminal: HALO_BASE_URL and HALO_API_KEY are set (Codex and Qwen Code read HALO_API_KEY). "
                 "OPENAI_* is left alone; for one tool: env OPENAI_BASE_URL=$HALO_BASE_URL OPENAI_API_KEY=$HALO_API_KEY tool"]
    elif target == "codex":
        path, mode = os.path.join(h.home, ".codex/config.toml"), "manual"
        lines = ["# Codex CLI settings for halo (%s)" % url, 'model = "%s"' % first, 'model_provider = "halo"', "",
                 "[model_providers.halo]", 'name = "halo (local)"', 'base_url = "%s"' % url, 'wire_api = "responses"']
        if key:
            lines.append('env_key = "HALO_API_KEY"')
        content = "\n".join(lines)
        steps = ["Codex reads ~/.codex/config.toml (a .codex/config.toml in a project overrides it).",
                 "Apply creates it. If you already have one, add the model_provider line and the [model_providers.halo] "
                 "table yourself.",
                 ("Export the key first: export HALO_API_KEY=$(halo apikey show %s); then run codex." % names[0])
                 if key else "Run codex; it talks to halo's '%s' over the Responses API." % first]
    elif target == "qwen-code":
        path, mode = os.path.join(h.home, ".qwen/settings.json"), "merge"
        entries = []
        for sid, label, ctx, kind in rows:
            if kind != "chat":
                continue
            e = {"id": sid, "name": "halo " + label, "envKey": "HALO_API_KEY", "baseUrl": url,
                 "generationConfig": {"contextWindowSize": jsonfmt.loads(ctx)}}
            if S.selected_for_slot(h, sid).lower().startswith("qwen"):
                # Served under a slot name, a Qwen model needs its template named.
                e["capabilities"] = {"reasoning": {"profile": "qwen-chat-template"}}
            entries.append(e)
        content = jsonfmt.pretty({"env": {"HALO_API_KEY": k}, "modelProviders": {"openai": entries},
                                  "security": {"auth": {"selectedType": "openai"}}, "model": {"name": first}})
        steps = ["Qwen Code reads ~/.qwen/settings.json.",
                 "Apply adds halo's slots to its OpenAI-compatible models, keeping everything else; it makes '%s' "
                 "the default only if you have none set." % first,
                 "Run qwen and switch between halo's slots with /model."]
    elif target == "claude-code":
        path, mode = os.path.join(h.config_dir, "claude-code.env"), "write"
        base = url[: -len("/v1")] if url.endswith("/v1") else url
        content = ("# Generated by halo export claude-code. Points Claude Code at halo's Anthropic-compatible API.\n"
                   "export ANTHROPIC_BASE_URL=%s\nexport ANTHROPIC_AUTH_TOKEN=%s\nexport ANTHROPIC_MODEL=%s\n"
                   "export ANTHROPIC_SMALL_FAST_MODEL=%s" % (base, k, first, second))
        steps = ["Apply saves ~/.config/halo/claude-code.env.",
                 "Start Claude Code against halo with:  (. ~/.config/halo/claude-code.env && claude)",
                 "llama-server answers Anthropic's /v1/messages; local models are far weaker than Claude at "
                 "agentic coding, so expect simpler results."]
    elif target == "mcp":
        path, mode = "", "command"
        command = "claude mcp add --scope user halo -- %s mcp" % h.self_path
        content = jsonfmt.pretty({"mcpServers": {"halo": {"command": h.self_path, "args": ["mcp"]}}})
        hint = "Add --allow-mutations after 'mcp' to let the client start, stop and switch models."
        steps = ["Claude Code: Apply runs '%s' (or run it yourself). Restart Claude Code; /mcp lists halo." % command,
                 "Pi: run 'pi mcp add halo -- %s mcp', then /reload in a running session." % h.self_path,
                 "Other MCP clients (Cursor, ...): add the JSON below under their MCP servers setting.",
                 "Read-only by default; %s" % hint]
    exists = bool(path) and os.path.lexists(path) and os.path.exists(path)
    if write:
        export_apply(h, target, mode, path, content, command, exists, key)
        return
    shown = tilde(h, path)
    if h.json:
        if mode == "command":
            apply = "Run: %s" % command
        elif mode == "merge" and exists:
            apply = "Add halo to %s (backed up first)" % shown
        elif mode == "manual" and exists:
            apply = None
        elif exists:
            apply = "Replace %s (backed up first)" % shown
        else:
            apply = "Create %s" % shown
        o.line(jsonfmt.pretty({"target": target, "file": shown or None, "path": path or None, "exists": exists,
                               "mode": mode, "command": command or None, "steps": steps, "content": content,
                               "hint": hint or None, "apply": apply}))
        return
    o.line(content)
    if sys.stdout.isatty():
        sys.stdout.flush()

        def notes():
            o.blank()
            if path:
                o.note("Goes in: %s%s" % (shown, "  (exists)" if exists else ""))
            for st in steps:
                o.note("- " + st)
            o.note("Apply it with: halo export %s --write" % target)
        _to_stderr(o, notes)


def export_apply(h: Halo, target: str, mode: str, path: str, content: str, command: str, exists: bool,
                 key: str) -> None:
    import tempfile

    from .modelcmds import confirm
    o = h.out
    o.stream = True
    if mode == "command":
        if not shutil.which("claude", path=h.environ.get("PATH")):
            raise o.die("the claude CLI is not installed; add the JSON to your MCP client yourself")
        if not confirm(h, "Run: %s ?" % command):
            o.note("kept")
            return
        sys.stdout.flush()
        # An argument list, not command.split(): the path may hold spaces.
        argv = ["claude", "mcp", "add", "--scope", "user", "halo", "--", h.self_path, "mcp"]
        if subprocess.run(argv).returncode != 0:
            raise o.die("claude mcp add failed")
        o.ok("registered halo as an MCP server for Claude Code")
        return
    shown = tilde(h, path)
    if exists and mode == "manual":
        raise o.usage("%s already exists; halo will not rewrite it. Add the lines from 'halo export %s' yourself."
                      % (shown, target))
    if exists and mode == "write" and not _written_by_halo(path):
        if not confirm(h, "Replace %s? It was not written by halo; a backup is kept." % shown):
            o.note("kept")
            return
    elif not confirm(h, "%s %s?" % ("Update" if exists else "Create", shown)):
        o.note("kept")
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if exists:
        _backup(h, path)
    real = write_target(path)
    os.makedirs(os.path.dirname(real), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".halo-export.", dir=os.path.dirname(real))
    try:
        if mode == "merge" and exists:
            try:
                with open(path) as fh:
                    cur = jsonfmt.load(fh)
                if cur is None or cur is False:
                    raise ValueError
            except ValueError:
                raise o.die("%s is not plain JSON (comments?); add the halo provider yourself" % shown) from None
            new = jsonfmt.loads(content)
            try:
                if target == "pi":
                    if cur.get("providers") in (None, False):
                        cur["providers"] = {}
                    cur["providers"]["halo"] = new["providers"]["halo"]
                    if cur.get("$schema") in (None, False):
                        cur["$schema"] = new["$schema"]
                elif target == "qwen-code":
                    env = cur.get("env") if isinstance(cur.get("env"), dict) else {}
                    env["HALO_API_KEY"] = new["env"]["HALO_API_KEY"]
                    cur["env"] = env
                    mp = cur.get("modelProviders") if isinstance(cur.get("modelProviders"), dict) else {}
                    keep = [e for e in mp.get("openai") or [] if not (isinstance(e, dict) and
                                                                    e.get("envKey") == "HALO_API_KEY")]
                    mp["openai"] = keep + new["modelProviders"]["openai"]
                    cur["modelProviders"] = mp
                    sec = cur.get("security") if isinstance(cur.get("security"), dict) else {}
                    auth = sec.get("auth") if isinstance(sec.get("auth"), dict) else {}
                    auth.setdefault("selectedType", "openai")
                    sec["auth"] = auth
                    cur["security"] = sec
                    model = cur.get("model") if isinstance(cur.get("model"), dict) else {}
                    model.setdefault("name", new["model"]["name"])
                    cur["model"] = model
                elif target == "opencode":
                    cur.setdefault("provider", {})
                    if cur["provider"] is None:
                        cur["provider"] = {}
                    cur["provider"]["halo"] = new["provider"]["halo"]
                    for f in ("model", "small_model", "$schema"):
                        if cur.get(f) in (None, False):
                            cur[f] = new[f]
            except (TypeError, AttributeError, KeyError):
                raise o.die("could not merge into %s" % path) from None
            text = jsonfmt.pretty(cur) + "\n"
        else:
            text = content + "\n"
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        fd = -1
        os.chmod(tmp, 0o600 if key else 0o644)
        if exists and not key:
            try:
                os.chmod(tmp, os.stat(real).st_mode & 0o7777)
            except OSError:
                pass
        os.replace(tmp, real)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    o.ok("%s %s" % ("added halo to" if mode == "merge" and exists else "wrote", shown))
    if target == "pi":
        _pi_default_model(h, jsonfmt.loads(content)["providers"]["halo"]["models"][0]["id"])
        _pi_mcp(h)


def write_target(path: str) -> str:
    """Where writing path really lands. A config that is a symlink (dotfiles
    kept in git, GNU stow) is written through, so it stays a link."""
    return os.path.realpath(path) if os.path.islink(path) else path


def _replace(path: str, text: str, mode: int) -> str:
    """Replace path's contents with text via a temp file beside the real file
    (through a symlink); returns the file written."""
    import tempfile
    real = write_target(path)
    os.makedirs(os.path.dirname(real) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".halo-export.", dir=os.path.dirname(real) or ".")
    try:
        with os.fdopen(fd, "w") as fh:
            fd = -1
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, real)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return real


def _backup(h: Halo, path: str) -> None:
    backup = "%s.halo-backup-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    # Two writes in one second must not overwrite the first backup (the
    # one holding your original file).
    n = 1
    while os.path.lexists(backup):
        backup = "%s.halo-backup-%s-%d" % (path, time.strftime("%Y%m%d-%H%M%S"), n)
        n += 1
    shutil.copy2(path, backup)
    h.out.note("backup: %s" % tilde(h, backup))


def _pi_default_model(h: Halo, model_id: str) -> None:
    """Make halo/<model_id> Pi's startup model in settings.json, unless one
    is already set there."""
    o = h.out
    path = os.path.join(pi_agent_dir(h), "settings.json")
    shown = tilde(h, path)
    exists = os.path.isfile(path)
    cur: dict = {}
    if exists:
        try:
            with open(path) as fh:
                cur = jsonfmt.load(fh)
            if not isinstance(cur, dict):
                raise ValueError
        except (ValueError, OSError) as e:
            why = "is not plain JSON" if isinstance(e, ValueError) else "could not be read"
            o.note("%s %s; pick halo/%s in pi with /model, then Ctrl+S" % (shown, why, model_id))
            return
    if cur.get("defaultProvider") or cur.get("defaultModel"):
        o.note("kept Pi's default model (%s/%s)" % (cur.get("defaultProvider") or "?", cur.get("defaultModel") or "?"))
        return
    # models.json is already in place: a failure here is a note, not a crash.
    try:
        if exists:
            _backup(h, path)
        cur["defaultProvider"] = "halo"
        cur["defaultModel"] = model_id
        _replace(path, jsonfmt.pretty(cur) + "\n", os.stat(path).st_mode & 0o7777 if exists else 0o644)
    except OSError as e:
        o.note("could not update %s (%s); pick halo/%s in pi with /model, then Ctrl+S"
               % (shown, e.strerror or e, model_id))
        return
    o.ok("made halo/%s Pi's default model in %s" % (model_id, shown))


def pi_mcp_entry(h: Halo) -> dict:
    """halo's MCP server for Pi: ask_slot, generate_image, generate_video and
    the status tools. Generation takes minutes, longer than Pi's default
    60 s request timeout (halo-mcp also sends progress while it works)."""
    return {"command": h.self_path, "args": ["mcp"], "timeout": 3600,
            "description": "the local halo stack: ask local models, generate images and videos, check status"}


def _pi_mcp(h: Halo) -> None:
    """Register halo's MCP server in Pi's mcp.json, unless a server named
    halo is already there."""
    o = h.out
    path = os.path.join(pi_agent_dir(h), "mcp.json")
    shown = tilde(h, path)
    exists = os.path.isfile(path)
    cur: dict = {}
    if exists:
        try:
            with open(path) as fh:
                cur = jsonfmt.load(fh)
            if not isinstance(cur, dict):
                raise ValueError
        except (ValueError, OSError):
            o.note("%s is not plain JSON; add halo yourself: pi mcp add halo -- %s mcp" % (shown, h.self_path))
            return
    servers = cur.get("mcpServers") if isinstance(cur.get("mcpServers"), dict) else {}
    if "halo" in servers:
        o.note("kept the halo MCP server already in %s" % shown)
        return
    try:
        if exists:
            _backup(h, path)
        servers["halo"] = pi_mcp_entry(h)
        cur["mcpServers"] = servers
        _replace(path, jsonfmt.pretty(cur) + "\n", os.stat(path).st_mode & 0o7777 if exists else 0o644)
    except OSError as e:
        o.note("could not update %s (%s); run: pi mcp add halo -- %s mcp" % (shown, e.strerror or e, h.self_path))
        return
    o.ok("added halo's MCP server (generate_image, generate_video, ask_slot) to %s" % shown)


def _written_by_halo(path: str) -> bool:
    try:
        with open(path, errors="replace") as fh:
            first = fh.readline()
    except OSError:
        return False
    return "Generated by halo" in first or "Open WebUI connection to halo" in first


def cmd_mcp(h: Halo, args: list[str]) -> None:
    o = h.out
    if args and args[0] == "--print-config":
        o.line("claude mcp add --scope user halo -- %s mcp" % h.self_path)
        o.line("\n%s" % jsonfmt.pretty({"mcpServers": {"halo": {"command": h.self_path, "args": ["mcp"]}}}))
        return
    mcp = os.path.join(h.home_dir, "halo-mcp")
    if not os.path.isfile(mcp):
        raise o.die("halo-mcp not found beside halo. Re-run install.sh")
    env = dict(os.environ)
    env["HALO_BIN"] = h.self_path
    # The system interpreter in isolated mode, as the halo launcher runs:
    # nothing in the working directory or PYTHON* settings can shadow the
    # standard library.
    py = "/usr/bin/python3"
    if not os.access(py, os.X_OK):
        py = shutil.which("python3", path=h.environ.get("PATH")) or "python3"
    sys.stdout.flush()
    os.execve(py, [py, "-I", mcp, *args], env)
