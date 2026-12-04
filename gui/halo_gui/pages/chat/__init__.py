"""Chat with the local models, and compare slots side by side.

Requests go straight to the router's OpenAI-compatible API, streamed. With
"Slot profile" the request names the slot, so the catalog's sampling profile
for that slot applies (llama-swap overrides the client's sampling for slot
aliases). With "Custom" it names the serving process directly, so the
sliders here take effect.
"""

import functools

from PyQt6.QtWidgets import QTabWidget

from ... import widgets as W
from .. import Page
from .chat_tab import ChatTab
from .common import Stream
from .compare import CompareTab
from .generate import GenTab, ImagesTab, VideoTab

__all__ = ["ChatPage", "ChatTab", "CompareTab", "GenTab", "ImagesTab", "Stream", "VideoTab"]


class ChatPage(Page):
    id = "chat"
    title = "Chat"
    icon = "dialog-messages"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.note = W.dim_label("")
        self.add(self.note)
        self.tabs = QTabWidget()
        self.chat = ChatTab(self)
        self.compare = CompareTab(self)
        self.tabs.addTab(self.chat, "Chat")
        self.tabs.addTab(self.compare, "Compare slots")
        self.images = ImagesTab(self)
        self.tabs.addTab(self.images, "Images")
        self.video = VideoTab(self)
        self.tabs.addTab(self.video, "Video")
        self.mode = W.dim_label("", wrap=False)
        self.mode_btns = {m: W.button(m.capitalize(), functools.partial(self.switch_mode, m)) for m in
                          ("text", "image", "video")}
        self.add(W.hbox(W.dim_label("Mode (one at a time; switching unloads the others):", wrap=False),
                               self.mode, *self.mode_btns.values(), None))
        self.add(self.tabs, 1)
        ctx.store.state_changed.connect(lambda _s: self.refresh())

    def refresh(self):
        if not self.ctx.store.active:
            self.note.setText("The router is not running. Start it on the Dashboard; the first message then loads "
                              "the model.")
        else:
            self.note.setText("Answers stream from %s." % ((self.ctx.store.state or {}).get("service") or {}).get(
                "url", ""))
        self.chat.fill_slots()
        self.compare.fill_slots()
        self.images.fill_slots()
        self.video.fill_slots()
        self.mode.setText("<b>%s</b>" % self.current_mode())

    def current_mode(self):
        """text, image, video or idle, from what the router has loaded."""
        running = [r.get("model") for r in ((self.ctx.store.state or {}).get("running") or {}).get("running") or []]
        # halo swarm's ComfyUI is a mode of its own.
        modes = ["studio"] if "comfyui" in running else []
        for s in self.ctx.store.slots():
            if s.get("swap_key") in running:
                kind = s.get("kind") or "chat"
                m = kind if kind in ("image", "video") else "text" if kind == "chat" else None
                if m and m not in modes:
                    modes.append(m)
        return " + ".join(modes) if modes else ("idle" if self.ctx.store.active else "router stopped")

    def switch_mode(self, mode):
        self.ctx.run(["mode", mode], "Switch to %s mode" % mode, on_done=lambda _j: self.ctx.store.refresh())

    def on_show(self, slot=None):
        self.refresh()
        if slot:
            self.tabs.setCurrentIndex(0)
            self.chat.fill_slots(slot)
