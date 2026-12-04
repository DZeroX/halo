"""Shell completions: halo completions fish|bash|zsh.

Generated from the command table, so a new command completes without
editing anything here. Slot, model, profile and topic names come from
`halo _complete <what>` when you press Tab, so they are always current.
"""

from __future__ import annotations

import os

from .context import Halo

SUBS = {
    "apikey": "list new show revoke",
    "bench": "history sweep --save-pp",
    "config": "--show --edit --schema --set --unset",
    "expose": "local lan tailscale",
    "monitor": "enable disable status",
    "profile": "list save show diff load rm export import",
    "slots": "list add rm",
    "update": "--check --rollback",
    "setup": "--with-hf --with-whisper --whisper-only --with-sd --sd-only --with-swarm --swarm-only",
    "swarm": "open start stop status --no-browser",
    "logs": "--no-follow --since -n",
    "history": "--since --points",
    "telemetry": "--watch",
    "guard": "--once",
    "mcp": "--allow-mutations --print-config",
    "plan": "--ctx",
    "ask": "--system --max-tokens --image",
    "gui": "--tray --page --install-desktop --autostart --quit",
    "unload": "all",
    "completions": "fish bash zsh",
}
# Options offered after the first argument: command (or "command sub") -> options.
LATER = {
    "export": "--write",
    "ask": "--system --max-tokens --image",
    "bench sweep": "--depth --apply",
    "profile save": "--note",
    "slots add": "--kind --group --purpose",
    "models rm": "--dry-run",
    "models clean": "--dry-run",
    "models select": "--set",
    "models flags": "--set --unset",
}
# Values for an option that takes one of a fixed set.
VALUES = {
    "--kind": "chat embedding rerank stt image video",
    "--group": "heavy fast aux",
}
# Which names an argument takes: command (or "models sub") -> kind.
ARG_KIND = {
    "load": "slots", "unload": "slots", "bench": "slots", "bench-ctx": "slots", "ask": "slots",
    "models pull": "slots", "models rm": "slots", "models refresh": "slots", "models quants": "slots",
    "models spec": "slots", "models select": "slots", "models add": "slots",
    "models flags": "models", "models forget": "models",
    "export": "targets", "help": "topics", "bench sweep": "slots",
    "profile show": "profiles", "profile diff": "profiles", "profile load": "profiles", "profile rm": "profiles",
    "profile export": "profiles",
}


def names(h: Halo, kind: str) -> list[str]:
    if kind == "slots":
        return list(h.slots)
    if kind == "models":
        return list(h.models_by_id)
    if kind == "profiles":
        d = os.path.join(h.config_dir, "profiles")
        try:
            return sorted(e.name for e in os.scandir(d) if e.is_dir() and not e.name.startswith("."))
        except OSError:
            return []
    if kind == "targets":
        from .clients import EXPORT_TARGETS
        return EXPORT_TARGETS.split()
    if kind == "topics":
        from .helptext import TOPICS
        return sorted({n for labels in TOPICS for n in labels.split("|") if not n.startswith("models-")})
    if kind == "commands":
        from .cli import COMMANDS
        return [c for c in COMMANDS if c and not c.startswith(("-", "_"))]
    if kind == "models-subs":
        from .cli import MODELS_SUBCOMMANDS
        return list(MODELS_SUBCOMMANDS)
    if kind == "spec-modes":
        from .views import SPEC_MODES
        return [m for m in SPEC_MODES if not m.startswith("draft:")] + ["draft:"]
    return []


def cmd_complete(h: Halo, args: list[str]) -> None:
    """halo _complete <kind> | <words...>: candidates, one per line."""
    if not args:
        return
    if args[0] == "words":
        for n in candidates(h, args[1:] or [""]):
            h.out.line(n)
        return
    for n in names(h, args[0]):
        h.out.line(n)


def candidates(h: Halo, words: list[str]) -> list[str]:
    """What may come next after the words typed so far (the last is partial)."""
    words = [w for w in words if w not in ("--json", "--yes", "--quiet")]
    done = words[:-1]
    if not done:
        return names(h, "commands")
    cmd = done[0]
    if done[-1] in VALUES and len(done) > 1:
        return VALUES[done[-1]].split()
    if cmd == "models":
        if len(done) == 1:
            return names(h, "models-subs")
        sub = done[1]
        key = "models " + sub
        if sub == "spec" and len(done) == 3:
            return names(h, "spec-modes")
        out: list[str] = []
        if key in ARG_KIND and (len(done) == 2 or sub == "pull"):
            out += names(h, ARG_KIND[key])
        if sub == "pull" and len(done) == 2:
            out.append("all")
        return out + LATER.get(key, "").split()
    if cmd == "help" and len(done) == 2 and done[1] == "models":
        return names(h, "models-subs")
    if len(done) == 1:
        out = SUBS.get(cmd, "").split()
        if cmd in ARG_KIND:
            out = names(h, ARG_KIND[cmd]) + out
        return out
    key = cmd + " " + done[1]
    if len(done) == 2 and key in ARG_KIND:
        return names(h, ARG_KIND[key]) + LATER.get(key, "").split()
    if key in LATER:
        return LATER[key].split()
    return LATER.get(cmd, "").split()


FISH = """# halo completions for fish. Generated by: halo completions fish
function __halo_complete
    set -l words (commandline -opc) (commandline -ct)
    halo _complete words $words[2..-1] 2>/dev/null
end
complete -c halo -f -a '(__halo_complete)'
"""

BASH = """# halo completions for bash. Generated by: halo completions bash
_halo() {
    local IFS=$'\\n'
    COMPREPLY=($(compgen -W "$(halo _complete words "${COMP_WORDS[@]:1:COMP_CWORD}" 2>/dev/null)" -- "${COMP_WORDS[COMP_CWORD]}"))
}
complete -F _halo halo
"""

ZSH = """#compdef halo
# halo completions for zsh. Generated by: halo completions zsh
_halo() {
    local -a items
    items=("${(@f)$(halo _complete words "${(@)words[2,CURRENT]}" 2>/dev/null)}")
    compadd -a items
}
compdef _halo halo
"""


def cmd_completions(h: Halo, args: list[str]) -> None:
    o = h.out
    shell = args[0] if args else ""
    scripts = {"fish": FISH, "bash": BASH, "zsh": ZSH}
    if shell not in scripts:
        raise o.usage("usage: halo completions fish|bash|zsh")
    o.write(scripts[shell])
