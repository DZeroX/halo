"""Every halo command, and where the GUI offers it.

tests/test_gui_smoke.py reads the command table from halo.cli (COMMANDS,
MODELS_SUBCOMMANDS) and fails if any command is missing here, so the GUI cannot fall behind the CLI.
Values are (page id, what to use there).
"""

PARITY = {
    # top-level commands
    "setup": ("setup", "Run setup (with or without --with-hf)"),
    "doctor": ("doctor", "Run again"),
    "update": ("setup", "Update now"),
    "config": ("config", "Settings form, Apply, Reset, config.env editor"),
    "models": ("slots", "Slots, Catalog, Hub and Disk pages"),
    "start": ("dashboard", "Start (also in the tray)"),
    "stop": ("dashboard", "Stop (also in the tray)"),
    "restart": ("dashboard", "Restart (also in the tray, Slots and Settings)"),
    "enable": ("dashboard", "Start at login"),
    "disable": ("dashboard", "Start at login (unticked)"),
    "status": ("dashboard", "Service card, Models card, System card"),
    "state": ("dashboard", "Used for every page's first paint"),
    "logs": ("logs", "Service journal tab: lines, follow, level, filter"),
    "usage": ("logs", "Requests tab: every recent request with tokens, speed and MTP acceptance"),
    "load": ("dashboard", "Load now (also per slot in the tray)"),
    "unload": ("dashboard", "Unload / Unload all (also in the tray)"),
    "bench": ("bench", "Run bench, history tab"),
    "bench-ctx": ("bench", "Run bench-ctx with context sizes"),
    "tune": ("tune", "Every item with Copy buttons"),
    "crush-config": ("integrations", "Crush: destination, steps, Apply, Copy"),
    "export": ("integrations", "Every client: where it goes, steps, Apply (--write), Copy, Save as"),
    "mcp": ("integrations", "MCP server target"),
    "ask": ("chat", "Chat and Compare slots"),
    "apikey": ("access", "API keys: new, copy, revoke"),
    "expose": ("access", "Who can reach the router"),
    "plan": ("slots", "Memory plan line and dialog"),
    "slots": ("slots", "Add slot…, Actions → Remove this slot"),
    "profile": ("profiles", "Save, load, delete, import, export, diff"),
    "gui": ("help", "This window"),
    "telemetry": ("telemetry", "Live charts; Dashboard cards; tray tooltip"),
    "top": ("telemetry", "Live charts and Dashboard"),
    "monitor": ("telemetry", "Start or stop recording"),
    "history": ("telemetry", "Last hour / 24 hours / 7 days"),
    "guard": ("config", "Guard settings; runs inside the recorder"),
    "version": ("setup", "This installation card"),
    "help": ("help", "Every topic"),
    # models subcommands
    "models list": ("slots", "Slots table"),
    "models options": ("catalog", "Catalog table and model card"),
    "models select": ("slots", "Model drop-down per slot; Catalog → Use in slot; tray Slots menu"),
    "models search": ("hub", "Search tab"),
    "models add": ("hub", "Add to slot…"),
    "models forget": ("catalog", "Forget"),
    "models refresh": ("slots", "Resolve / Resolve quants"),
    "models discover": ("hub", "Discover tab"),
    "models upgrades": ("hub", "Upgrades tab"),
    "models pull": ("slots", "Download / Download all; progress on Activity"),
    "models rm": ("slots", "Remove weights (dry run, then confirm)"),
    "models disk": ("disk", "Disk table and free space"),
    "models clean": ("disk", "Clean up leftovers (dry run, then confirm)"),
    "models info": ("hub", "Repository details pane"),
    "models readme": ("hub", "Model card"),
    "models quants": ("slots", "Actions → Compare quants…"),
    "models spec": ("slots", "Actions → Speculative decoding…; Spec column"),
    "models flags": ("slots", "Actions → Server flags…"),
}

# Internal commands that are not user features.
INTERNAL = {"_regen", "_complete", "completions"}  # internal, or shell-only
