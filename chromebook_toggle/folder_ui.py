# chromebook_toggle/folder_ui.py
#
# Script:   folder_ui.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  12-14-2026
# Modified: 12-14-2026
# Version:  1.0
#
# Purpose:
#   The window side of the folder warning (what is checked and what it says
#   is in the Tk-free folder_check.py): the check a moment after startup,
#   the Help menu's "Check for folders other people can change..." and
#   "Warn at startup about folders other people can change", the warning
#   window and the "How to fix" window.
#
# Notes:
#   WINDOWS ONLY. On macOS and Linux nothing is checked and the menu items
#   are not added.
#
#   THE PERSON DECIDES. "Remind me next time" just closes the window. "Don't
#   warn me about these folders" remembers the folders found (a different
#   folder still warns). The Help menu switch turns the startup warning off
#   or back on. Both are kept per person in state.ini (see state.py), never
#   in settings.ini, which is the administrator's file.
#
#   THREAD RULE: Tk widgets are touched only on the main thread. Reading the
#   permissions (a network folder can be slow) runs on a background thread
#   that only fills in a list; the main thread looks for the result every
#   200 ms.

import sys
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, scrolledtext, ttk

from . import folder_check, folder_safety, state, updater, version

WARNING_TITLE = version.APP_NAME + " - A folder other people can change"
FIX_TITLE = version.APP_NAME + " - How to fix a folder other people can change"


class FolderController:

    def __init__(self, root, settings, locations, log=None):
        self.root = root
        self.settings = settings
        self.locations = locations
        self.log = log or (lambda text: None)
        self.enabled, self.ignored = state.load_folder_prefs(locations.state_path)
        self.enabled_var = None              # the Help menu tick box (add_menu_items)

    # ---- menu -------------------------------------------------------------------
    def add_menu_items(self, help_menu):
        # Windows only: the check and the on/off switch, then a separator.
        if not sys.platform.startswith("win"):
            return
        help_menu.add_command(label="Check for folders other people can change...",
                              command=self.check_now)
        self.enabled_var = tk.BooleanVar(value=self.enabled)
        help_menu.add_checkbutton(label="Warn at startup about folders other people can change",
                                  variable=self.enabled_var, command=self._toggle)
        help_menu.add_separator()

    def _toggle(self):
        self.enabled = bool(self.enabled_var.get())
        self._save()

    def _save(self):
        if not state.save_folder_prefs(self.locations.state_path, self.enabled, self.ignored):
            self.log("Folder warning: could not save the choice to " + self.locations.state_path)

    # ---- checks -----------------------------------------------------------------
    def auto_check(self):
        # A moment after startup (gui.py schedules it). Quiet when safe.
        if sys.platform.startswith("win") and self.enabled:
            self._start(auto=True)

    def check_now(self):
        if sys.platform.startswith("win"):
            self._start(auto=False)

    def _start(self, auto):
        target_list = folder_check.targets(self.settings, self.locations.app_dir)
        result = []

        def work():
            try:
                result.append(folder_check.check_all(target_list))
            except Exception:                 # folder_safety never raises; belt and braces
                result.append([])

        def wait(tries=0):
            if result:
                self._done(result[0], target_list, auto)
            elif tries < 300:                 # give up after a minute
                self.root.after(200, lambda: wait(tries + 1))
        threading.Thread(target=work, daemon=True).start()
        self.root.after(200, wait)

    def _done(self, found, target_list, auto):
        for f in found:
            self.log("Folder check: %s (%s) can be changed by %s - found on %s"
                     % (f["label"], f["program"] or f["folder"], ", ".join(f["groups"]), f["where"]))
        if auto:
            shown = folder_check.to_show(found, self.enabled, self.ignored)
            if shown:
                self._warning_window(shown, auto=True)
            return
        if not found:
            messagebox.showinfo(
                version.APP_NAME,
                "No problem found: only administrators (or you alone) can change the "
                "folders these programs run from:\n\n"
                + "\n".join("  %s: %s" % (label, program) for label, _f, program in target_list))
            return
        self._warning_window(found, auto=False)

    # ---- windows ----------------------------------------------------------------
    def _text_window(self, title, text, size, fixed=False):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.geometry(size)
        box = scrolledtext.ScrolledText(win, wrap="none" if fixed else "word",
                                        font=("Consolas", 10) if fixed else None)
        box.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        box.insert("1.0", text)
        box.configure(state="disabled")
        buttons = ttk.Frame(win)
        buttons.pack(fill="x", padx=8, pady=(0, 8))
        return win, buttons

    def _warning_window(self, found, auto):
        win, buttons = self._text_window(WARNING_TITLE, folder_check.summary_text(found), "760x420")
        ttk.Button(buttons, text="How to fix...",
                   command=lambda: self._fix_window(found)).pack(side="left")
        if auto:
            def ignore():
                self.ignored = folder_check.add_ignored(self.ignored, found)
                self._save()
                win.destroy()
            ttk.Button(buttons, text="Remind me next time", command=win.destroy).pack(side="right")
            ttk.Button(buttons, text="Don't warn me about these folders",
                       command=ignore).pack(side="right", padx=(0, 8))
            return
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right")
        quiet = [f for f in found if folder_safety.key(f["folder"]) in self.ignored]
        if quiet or not self.enabled:
            def again():
                self.ignored = folder_check.remove_ignored(self.ignored, found)
                self.enabled = True
                if self.enabled_var is not None:
                    self.enabled_var.set(True)
                self._save()
                win.destroy()
            ttk.Button(buttons, text="Warn me about these at startup again",
                       command=again).pack(side="right", padx=(0, 8))

    def _fix_window(self, found):
        frozen = getattr(sys, "frozen", False)
        text = folder_check.fix_text(found, frozen, self.locations.app_dir,
                                     updater.windows_registry_install() if frozen else None)
        win, buttons = self._text_window(FIX_TITLE, text, "900x600", fixed=True)

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(folder_safety.all_commands(found))
            messagebox.showinfo(version.APP_NAME, "The commands are on the clipboard. Paste "
                                "them into Command Prompt opened with 'Run as administrator'.",
                                parent=win)
        ttk.Button(buttons, text="Copy the commands", command=copy).pack(side="left")
        ttk.Button(buttons, text="Releases page (Setup.exe)",
                   command=lambda: webbrowser.open(version.releases_url(
                       self.settings.get("update_repo", version.DEFAULT_UPDATE_REPO)))).pack(
                           side="left", padx=(8, 0))
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side="right")
