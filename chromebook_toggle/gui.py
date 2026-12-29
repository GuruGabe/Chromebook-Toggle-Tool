# chromebook_toggle/gui.py
#
# Script:   gui.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  08-10-2026
# Modified: 12-29-2026
# Version:  1.3
#
# Purpose:
#   The tkinter GUI for the Chromebook Toggle Tool. Lets an IT admin pick an
#   action (disable / re-enable, and - only when settings.ini allows it -
#   deprovision) and an input method (typed/pasted serials, a
#   CSV file, or a Google Sheet), look devices up read-only, review exactly
#   what will happen, confirm, run the action through gam.exe, and see
#   verified before/after results. Version 1.3 gave Google Sheet mode the same
#   review and results screens as the other two (device_jobs.py). Version 1.2 added the Deprovision action
#   (permanent, hidden unless allow_deprovision is on, and always gated by a
#   typed confirmation), the Help menu, and the self-updater (update_ui.py).
#   This module wires together config.py,
#   serials.py, sheet_url.py, gam_runner.py, device_lookup.py, workflow.py,
#   logging_util.py (Tasks 1-7), and gam_calls.py (also Task 8, split out
#   from this file - see below) - all of those are already unit-tested in
#   isolation; this file itself is intentionally NOT covered by the same
#   kind of assert-based automated tests (asserting against tkinter widget
#   internals provides little real confidence) and was instead verified by
#   manually running the app.
#
# Notes:
#   THREADING / "CALLER OBLIGATION" SUMMARY - this is the single most
#   important design point in this file. Every gam.exe call (gam_runner.
#   run_gam) happens on a background thread (via threading.Thread) so the
#   window never freezes while gam is running. An exception that escapes a
#   background thread is invisible in the installed app (the "Working..." screen
#   would stay up forever), so the background methods here call only
#   device_jobs.py and the "..._or_none()" functions of gam_calls.py, which turn
#   every documented failure into a message.
#
#   THREAD-SAFETY OF TK WIDGETS/VARIABLES: tkinter is not thread-safe. Two
#   separate rules follow from that, both applied throughout this file:
#     (1) Any code that changes what is on screen (building/destroying
#         widgets, showing a messagebox) that runs as a result of
#         background-thread work is scheduled back onto the main thread via
#         self.root.after(0, ...) rather than called directly from the
#         background thread.
#     (2) Any value that lives in a tk.StringVar (the chosen action, the
#         pasted Sheet URL, etc.) is read out on the MAIN thread - before
#         the background thread is started - and handed to the background
#         function as a plain Python argument, rather than the background
#         thread calling .get() on a tk.StringVar itself.

import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import folder_ui  # 1.7: folders other people can change (see folder_check.py)
from . import (actions, config, device_jobs, dialogs, gam_calls, gam_runner, gam_signin, policy, serials,
               sheet_url, signin_ui, update_ui, version, workflow)

# Shown as the messagebox title and the window title, so every dialog this
# tool pops up is clearly identifiable to whoever is looking at the screen.
APP_TITLE = version.APP_NAME

# The three choices on the Action radio buttons. "deprovision" is only an
# on-screen choice: the real GAM action word comes from the reason list
# (actions.DEPROVISION_REASONS) and is worked out by _chosen_action().
CHOICE_DISABLE = "disable"
CHOICE_REENABLE = "reenable"
CHOICE_DEPROVISION = "deprovision"

# Red used for every warning about a permanent action.
_WARNING_COLOUR = "#B00000"


class ChromebookToggleApp(tk.Frame):

    def __init__(self, root, locations):
        super().__init__(root)
        self.root = root
        # locations (paths.Locations) says where settings.ini, the Logs
        # folder and the per-person state file are - see paths.py for why
        # the logs may live somewhere other than next to the app.
        self.locations = locations
        self.settings_path = locations.settings_path
        self.log_dir = locations.log_dir

        # config.load_settings() never raises - a missing/corrupt
        # settings.ini quietly falls back to sane defaults (see config.py's
        # own docstring), so no try/except is needed around this call.
        self.settings = config.load_settings(self.settings_path)
        # A machine-wide policy (registry / plist / /etc file, set by an
        # administrator with --set-deprovision or Group Policy) overrides
        # settings.ini for the permanent Deprovision action - see policy.py.
        policy.apply_to_settings(self.settings)

        # The self-updater's window half (prompts + progress box); all of its
        # real work lives in the Tk-free, unit-tested update modules.
        self.updates = update_ui.UpdateController(root, self.settings, locations)

        # The "GAM sign-in" window (renew GAM's Google sign-in without a
        # command line) - see signin_ui.py / gam_signin.py.
        self.signin = signin_ui.SigninController(root, self.settings)

        # 1.7: the warning when this app or GAM runs from a folder other
        # people can change (Windows) - see folder_ui.py / folder_check.py.
        self.folders = folder_ui.FolderController(root, self.settings, locations)

        # tk.StringVar objects back the radio buttons and entry fields on
        # the input screen. These are only ever read/written on the main
        # thread (see the module-level Notes above on why).
        self.mode_var = tk.StringVar(value="individual")
        self.action_var = tk.StringVar(value=CHOICE_DISABLE)
        # Which reason is picked in the Deprovision reason list (only used
        # when the Deprovision choice is selected).
        self.reason_var = tk.StringVar(value=actions.reason_text(actions.DEFAULT_DEPROVISION_ACTION))
        self.csv_path_var = tk.StringVar(value="")
        self.sheet_url_var = tk.StringVar(value="")
        # Which column holds the serial numbers. CSV mode: "detect
        # automatically" or a column from the chosen file. Sheet mode: starts as
        # GAM's own download heading, serialNumber, or the one in settings.ini.
        self.csv_column_var = tk.StringVar(value=serials.AUTO_COLUMN)
        self.csv_columns = []
        self.sheet_column_var = tk.StringVar(value=self.settings["serial_column"])
        self.sheet_columns = []
        self.sheet_column_status = None
        self.reason_row = None
        # The "40 of 120 done" text on the wait screen.
        self.progress_label = None
        # True while devices are being changed (see _on_close).
        self.changing = False

        # Widget references that need to be reached from other methods
        # (e.g. to disable the Look Up button) - set up in
        # _build_input_screen()/_refresh_input_widgets().
        self.lookup_button = None
        self.individual_text = None

        # CSV mode's path and Sheet mode's URL live in tk.StringVars
        # (self.csv_path_var/self.sheet_url_var above), which are NOT
        # destroyed when their widgets are torn down for a screen
        # transition - only the widgets bound to them are, so their
        # values naturally survive a Cancel back to the input screen.
        # Individual mode's typed/pasted serials, by contrast, live only
        # inside a plain tk.Text widget with no backing StringVar, so that
        # widget's content is deliberately mirrored into this plain string
        # every time the widget is about to be destroyed (see
        # _stash_individual_text()/_clear_screen() below) - otherwise a
        # user who pastes 50 serials, reviews, and clicks Cancel to fix
        # one typo would have to retype all 50 from scratch.
        self.individual_text_value = ""

        # Set once at startup by _check_gam_on_startup(); used to keep the
        # Look Up button disabled if gam.exe was never found, so the user
        # cannot even attempt a lookup that is guaranteed to fail.
        self.gam_available = True

        # review_rows holds the last review screen's ReviewRow list so the
        # Confirm step (which runs later, after the user has looked at the
        # review screen) knows exactly which serials to act on.
        self.review_rows = []

        self.pack(fill="both", expand=True, padx=10, pady=10)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_menu()
        self._check_gam_on_startup()
        self._build_input_screen()

        # The quiet startup check for a newer release: runs a moment after
        # the window appears so it never delays the first screen, and says
        # nothing unless an update exists (see update_ui.py).
        self.root.after(2000, self.updates.auto_check)
        # 1.7: the folder check, just after (quiet unless a folder other
        # people can change is found).
        self.root.after(2500, self.folders.auto_check)

    # ------------------------------------------------------------------
    # Help menu: update check, logs folder, About
    # ------------------------------------------------------------------
    def _build_menu(self):
        menubar = tk.Menu(self.root)
        gam_menu = tk.Menu(menubar, tearoff=False)
        gam_menu.add_command(label="GAM sign-in (renew Google sign-in)...", command=self.signin.open)
        menubar.add_cascade(label="GAM", menu=gam_menu)
        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(label="Check for updates now", command=self.updates.check_now)
        help_menu.add_command(label="Open the logs folder", command=self._open_logs_folder)
        help_menu.add_separator()
        # 1.7 (Windows only - adds nothing elsewhere): check now, and the
        # startup warning on / off.
        self.folders.add_menu_items(help_menu)
        help_menu.add_command(label="About " + APP_TITLE, command=self._show_about)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.root.config(menu=menubar)

    def _open_logs_folder(self):
        # Opens the folder the audit logs are written to, creating it first
        # if no run has made it yet (so the menu item always does something).
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(self.log_dir)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", self.log_dir])
            else:
                subprocess.Popen(["xdg-open", self.log_dir])
        except OSError as problem:
            messagebox.showerror(APP_TITLE, "Could not open the logs folder:\n" + self.log_dir + "\n\n" + str(problem))

    def _show_about(self):
        # A support-friendly summary: which version, where it reads its
        # settings, where it writes its logs, and whether Deprovision is on.
        messagebox.showinfo(
            "About " + APP_TITLE,
            APP_TITLE + " " + version.APP_VERSION + "\n\n"
            "A point-and-click window for disabling, re-enabling and (when an "
            "administrator allows it) deprovisioning Chromebooks through GAM.\n\n"
            "Settings file:  " + self.settings_path + "\n"
            "Logs folder:    " + self.log_dir + "\n"
            "GAM program:    " + self.settings["gam_path"] + "\n"
            "Deprovision:    " + ("available" if self.settings["allow_deprovision"] else "turned off") +
            " (set by " + self.settings.get("deprovision_source", "settings.ini") + ")\n\n"
            + version.releases_url(self.settings["update_repo"]))

    # ------------------------------------------------------------------
    # Screen-teardown helpers - used by every screen transition instead of
    # a bare destroy loop, so Individual mode's typed/pasted text is never
    # silently lost (see self.individual_text_value's comment in __init__).
    # ------------------------------------------------------------------
    def _stash_individual_text(self):
        # Copies whatever is currently in the Individual-mode text box
        # into self.individual_text_value, so it survives the widget
        # itself being destroyed for a screen transition. Safe to call
        # any time, from any screen: self.individual_text is None on any
        # screen that never built the widget, and .get() on a widget that
        # was already destroyed earlier in this same transition raises
        # tk.TclError, which is caught and ignored (nothing new to
        # capture - the value already stashed from that earlier moment is
        # still correct and is left alone).
        if self.individual_text is not None:
            try:
                self.individual_text_value = self.individual_text.get("1.0", "end")
            except tk.TclError:
                pass

    def _clear_screen(self):
        # Every screen transition in this app destroys every widget
        # currently in this frame, then builds the next screen's widgets
        # fresh (see _build_input_screen()'s own comment for why). This
        # single helper is used for every one of those transitions so the
        # stash above always happens first, no matter which screen is
        # being left.
        self._stash_individual_text()
        for widget in self.winfo_children():
            widget.destroy()

    # ------------------------------------------------------------------
    # Startup pre-flight check
    # ------------------------------------------------------------------
    def _check_gam_on_startup(self):
        # check_gam_available() only does a plain file-existence check (see
        # gam_runner.py's own docstring) - fast enough to call directly on
        # the main thread with no background thread needed.
        ok, message = gam_runner.check_gam_available(self.settings["gam_path"])
        self.gam_available = ok
        if not ok:
            # Per the task requirement: warn up front and do not let the
            # user proceed to a lookup that will just fail. The Look Up
            # button is also disabled (see _build_input_screen()) as a
            # second, belt-and-suspenders guard, and the lookup handler
            # re-checks gam availability again immediately before it would
            # actually shell out to gam.exe.
            messagebox.showerror(
                APP_TITLE,
                "GAM was not found, so this tool cannot look up or change "
                "any devices right now.\n\n" + message +
                "\n\nContact IT - this usually means GAM is not installed "
                "on this PC yet, the configured path in settings.ini is "
                "wrong, or a network drive GAM depends on is unavailable.",
            )

    # ------------------------------------------------------------------
    # Screen 1: choose action, input method, and enter/select input
    # ------------------------------------------------------------------
    def _build_input_screen(self):
        # Every screen transition in this app works the same way: destroy
        # every widget currently in this frame, then build the next
        # screen's widgets fresh. Simpler and far less error-prone than
        # trying to show/hide/reuse widgets across five very different
        # screen layouts. _clear_screen() (rather than a bare destroy
        # loop) also preserves Individual mode's typed text first - see
        # _stash_individual_text()'s own comment for why that matters.
        self._clear_screen()

        tk.Label(self, text=APP_TITLE, font=("Segoe UI", 14, "bold")).pack(anchor="w")

        # Safety net: if Deprovision was selected but settings.ini does not
        # (or no longer) allow it, fall back to the harmless default rather
        # than leaving a hidden destructive choice selected.
        if self.action_var.get() == CHOICE_DEPROVISION and not self.settings["allow_deprovision"]:
            self.action_var.set(CHOICE_DISABLE)

        action_frame = ttk.LabelFrame(self, text="Action")
        action_frame.pack(fill="x", pady=(10, 5))
        choices = ttk.Frame(action_frame)
        choices.pack(fill="x")
        ttk.Radiobutton(choices, text="Disable", variable=self.action_var, value=CHOICE_DISABLE,
                        command=self._refresh_reason_row).pack(side="left", padx=5)
        ttk.Radiobutton(choices, text="Re-enable", variable=self.action_var, value=CHOICE_REENABLE,
                        command=self._refresh_reason_row).pack(side="left", padx=5)
        if self.settings["allow_deprovision"]:
            # Only offered when an administrator has switched it on in
            # settings.ini (allow_deprovision = true). Deprovisioning cannot
            # be undone, so for everyone else the choice simply is not here.
            ttk.Radiobutton(choices, text="Deprovision (permanent)", variable=self.action_var,
                            value=CHOICE_DEPROVISION, command=self._refresh_reason_row).pack(side="left", padx=5)

        # The reason row is built every time but only SHOWN while the
        # Deprovision choice is selected (see _refresh_reason_row()).
        self.reason_row = ttk.Frame(action_frame)
        ttk.Label(self.reason_row, text="Reason:").pack(side="left", padx=5)
        ttk.Combobox(
            self.reason_row, textvariable=self.reason_var, state="readonly", width=38,
            values=[text for _word, text in actions.DEPROVISION_REASONS],
        ).pack(side="left", padx=5)
        tk.Label(
            self.reason_row, fg=_WARNING_COLOUR,
            text="PERMANENT - the device must be wiped and re-enrolled to be managed again.",
        ).pack(side="left", padx=5)
        self._refresh_reason_row()

        mode_frame = ttk.LabelFrame(self, text="Input Method")
        mode_frame.pack(fill="x", pady=5)
        ttk.Radiobutton(mode_frame, text="Individual (type/paste serials)", variable=self.mode_var,
                         value="individual", command=self._refresh_input_widgets).pack(anchor="w", padx=5)
        ttk.Radiobutton(mode_frame, text="CSV file", variable=self.mode_var,
                         value="csv", command=self._refresh_input_widgets).pack(anchor="w", padx=5)
        ttk.Radiobutton(mode_frame, text="Google Sheet", variable=self.mode_var,
                         value="sheet", command=self._refresh_input_widgets).pack(anchor="w", padx=5)

        # input_container holds whichever widgets the currently-selected
        # input mode needs (text box / CSV browse row / URL entry) -
        # rebuilt by _refresh_input_widgets() every time the mode changes.
        self.input_container = ttk.Frame(self)
        self.input_container.pack(fill="both", expand=True, pady=5)
        self._refresh_input_widgets()

        self.lookup_button = ttk.Button(self, text="Look Up Devices", command=self._on_look_up_clicked)
        self.lookup_button.pack(anchor="e", pady=(10, 0))
        if not self.gam_available:
            # Belt-and-suspenders per the task requirement: gam.exe was not
            # found at startup, so do not let the user even click Look Up -
            # the click handler's own re-check would catch this too, but
            # disabling the button here means the failure is visible before
            # the user wastes time filling in serials/a CSV/a URL first.
            self.lookup_button.configure(state="disabled")

    def _refresh_reason_row(self):
        # Shows the Deprovision reason list (and its permanence warning) only
        # while the Deprovision choice is selected.
        if self.reason_row is None:
            return
        if self.action_var.get() == CHOICE_DEPROVISION:
            self.reason_row.pack(fill="x", pady=(2, 4))
        else:
            self.reason_row.pack_forget()

    def _chosen_action(self):
        # The exact GAM action word for what is selected on screen: "disable",
        # "reenable", or - for Deprovision - the word for the reason picked
        # in the list. Called on the main thread only (it reads tk
        # variables), before any background thread starts.
        choice = self.action_var.get()
        if choice == CHOICE_DEPROVISION:
            return actions.action_for_reason_text(self.reason_var.get())
        return choice

    def _refresh_input_widgets(self):
        # Rebuild only the input-method-specific widgets, not the whole
        # screen, so switching modes does not lose the Action selection
        # above or require re-creating the mode radio buttons themselves.
        # Stash Individual mode's text FIRST, in case the widget about to
        # be destroyed below is the individual_text box itself (e.g. the
        # admin switches from Individual to CSV mode and back) - this is
        # in addition to _clear_screen()'s own stash, which only covers a
        # full screen transition, not a same-screen mode switch like this.
        self._stash_individual_text()
        for widget in self.input_container.winfo_children():
            widget.destroy()

        mode = self.mode_var.get()
        if mode == "individual":
            tk.Label(self.input_container, text="Serial numbers, one per line (commas and spaces work too):").pack(anchor="w")
            self.individual_text = tk.Text(self.input_container, height=10)
            self.individual_text.pack(fill="both", expand=True)
            if self.individual_text_value:
                # Restore whatever was typed/pasted before this widget was
                # last destroyed - e.g. after Cancel from the review
                # screen, or after switching to another mode and back.
                self.individual_text.insert("1.0", self.individual_text_value)
        elif mode == "csv":
            row = ttk.Frame(self.input_container)
            row.pack(fill="x")
            # state="readonly" - the path is only ever set via the Browse
            # button below, never hand-typed, so a mistyped path can never
            # reach read_csv_serials().
            ttk.Entry(row, textvariable=self.csv_path_var, state="readonly").pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="Browse...", command=self._browse_csv).pack(side="left", padx=(5, 0))
            column_row = ttk.Frame(self.input_container)
            column_row.pack(fill="x", pady=(8, 0))
            ttk.Label(column_row, text="Serial column:").pack(side="left")
            ttk.Combobox(
                column_row, textvariable=self.csv_column_var, state="readonly", width=34,
                values=[serials.AUTO_COLUMN] + self.csv_columns,
            ).pack(side="left", padx=(6, 0))
            tk.Label(
                self.input_container, justify="left", wraplength=550,
                text="Normally nothing to change: a column named serialNumber, Serial or "
                     "Serial Number is found automatically. If your file uses a different "
                     "heading, click Browse and pick the column that holds the serial numbers.",
            ).pack(anchor="w", pady=(5, 0))
        elif mode == "sheet":
            tk.Label(self.input_container, text="Paste the Google Sheet URL:").pack(anchor="w")
            ttk.Entry(self.input_container, textvariable=self.sheet_url_var).pack(fill="x")
            # The column that holds the serial numbers. It starts as GAM's own
            # download heading (or the one in settings.ini); another serial-like
            # heading is found by itself, and Check columns lists what is there.
            column_row = ttk.Frame(self.input_container)
            column_row.pack(fill="x", pady=(8, 0))
            ttk.Label(column_row, text="Serial column:").pack(side="left")
            suggestions = []
            for name in (self.sheet_column_var.get(), config.DEFAULT_SERIAL_COLUMN, "Serial", "SerialNumber"):
                if name and name not in suggestions:
                    suggestions.append(name)
            for name in self.sheet_columns:
                if name not in suggestions:
                    suggestions.append(name)
            ttk.Combobox(column_row, textvariable=self.sheet_column_var, width=30,
                         values=suggestions).pack(side="left", padx=(6, 6))
            ttk.Button(column_row, text="Check columns", command=self._check_sheet_columns).pack(side="left")
            self.sheet_column_status = tk.Label(self.input_container, text="", justify="left", wraplength=550)
            self.sheet_column_status.pack(anchor="w", pady=(2, 0))
            tk.Label(
                self.input_container,
                text="Open the tab that holds the serial numbers, then copy the address from the "
                     "browser. Every device is shown for review before anything changes. The sheet "
                     "must be shared with " + self.settings["sheet_acting_email"] +
                     " (the Workspace account this tool uses to read Google Sheets).",
                wraplength=550, justify="left",
            ).pack(anchor="w", pady=(5, 0))

    def _browse_csv(self):
        path = filedialog.askopenfilename(title="Select CSV file", filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if path:
            self.csv_path_var.set(path)
            # Offer the file's own column names, and choose the likely serial
            # column automatically (the person can change it).
            try:
                self.csv_columns = serials.read_csv_headers(path)
            except ValueError as problem:
                self.csv_columns = []
                self.csv_column_var.set(serials.AUTO_COLUMN)
                messagebox.showerror(APP_TITLE, str(problem))
            else:
                self.csv_column_var.set(serials.AUTO_COLUMN)
            self._refresh_input_widgets()

    def _check_sheet_columns(self):
        # Reads the sheet's column headings (read-only) and offers them in the
        # Serial column list. Everything tk-related is read here on the main
        # thread; the GAM call runs in the background.
        url_text = self.sheet_url_var.get().strip()
        try:
            file_id, gid = sheet_url.parse_sheet_url(url_text)
        except ValueError as problem:
            messagebox.showwarning(APP_TITLE, "Paste a Google Sheet URL first.\n\n" + str(problem))
            return
        ok, message = gam_runner.check_gam_available(self.settings["gam_path"])
        if not ok:
            messagebox.showerror(APP_TITLE, message)
            return
        preferred = self.sheet_column_var.get()
        if self.sheet_column_status is not None:
            self.sheet_column_status.config(text="Reading the sheet's columns...")
        self._run_in_background(lambda: self._sheet_columns_worker(file_id, gid, preferred))

    def _sheet_columns_worker(self, file_id, gid, preferred):
        # Background thread: reads the sheet (nothing is changed) for its headings.
        headers = []
        text, error = device_jobs.read_sheet(
            self.settings["gam_path"], self.settings["sheet_acting_email"], file_id, gid)
        if not error:
            try:
                headers = serials.headers_in_text(text, "The Google Sheet")
            except ValueError as problem:
                error = str(problem)
        self.root.after(0, lambda: self._show_sheet_columns(headers, error, preferred))

    def _show_sheet_columns(self, headers, error, preferred):
        if self.sheet_column_status is None or not self.sheet_column_status.winfo_exists():
            return
        if error:
            self.sheet_column_status.config(text=error, fg=_WARNING_COLOUR)
            return
        self.sheet_columns = headers
        guess = serials.pick_serial_column(headers, preferred)
        if guess:
            self.sheet_column_var.set(guess)
        self._refresh_input_widgets()
        if self.sheet_column_status is not None and self.sheet_column_status.winfo_exists():
            self.sheet_column_status.config(
                fg="black", text="Columns in the sheet: " + ", ".join(headers) + (
                    "\nUsing: " + guess if guess else
                    "\nNone of these looks like a serial number column - pick one in the list."))

    # ------------------------------------------------------------------
    # Look Up Devices button handler - resolves input, then either goes
    # to a background lookup. A Google Sheet is read first, then takes the same
    # path as typed serials and CSV files (new in 1.8).
    # ------------------------------------------------------------------
    def _on_look_up_clicked(self):
        # Read every tk.StringVar/widget value needed below on the main
        # thread now, before any background thread is started - see the
        # module-level Notes on why background code never touches tk
        # widgets/variables directly.
        mode = self.mode_var.get()
        action = self._chosen_action()

        # Second line of defence behind the hidden radio button: a permanent
        # action is refused outright unless settings.ini allows it, whatever
        # state the screen is in.
        if actions.is_deprovision(action) and not self.settings["allow_deprovision"]:
            messagebox.showerror(
                APP_TITLE,
                "Deprovisioning is turned off on this PC. An administrator can turn it on by "
                "running the program once with  --set-deprovision on  (or by setting "
                "allow_deprovision = true in:\n" + self.settings_path + ")")
            return

        note = ""                               # about rows without a serial number
        try:
            if mode == "individual":
                # parse_multiline_serials() never raises - blank lines are
                # simply dropped - so no try/except is needed for this
                # branch specifically, but it is still inside the shared
                # try below for the csv branch's sake.
                serial_list = serials.parse_multiline_serials(self.individual_text.get("1.0", "end"))
            elif mode == "csv":
                path = self.csv_path_var.get()
                if not path:
                    messagebox.showwarning(APP_TITLE, "Choose a CSV file first.")
                    return
                # read_csv_serials() raises ValueError for every input-file
                # problem it can hit (missing file, no header, wrong
                # header) - caught below with one clear message regardless
                # of which of those it was, per serials.py's own docstring.
                serial_list = serials.read_csv_serials(path, self.csv_column_var.get())
                note = serials.csv_row_note(path, self.csv_column_var.get())
            else:
                sheet_url_text = self.sheet_url_var.get().strip()
                if not sheet_url_text:
                    messagebox.showwarning(APP_TITLE, "Paste a Google Sheet URL first.")
                    return
                # Checked here so a wrong address is reported at once; the sheet
                # itself is read on the background thread.
                sheet = sheet_url.parse_sheet_url(sheet_url_text) + (self.sheet_column_var.get(),)
                serial_list = None
        except ValueError as value_error:
            messagebox.showerror(APP_TITLE, str(value_error))
            return

        if mode != "sheet" and not serial_list:
            messagebox.showwarning(APP_TITLE, "No serial numbers were found in that input.")
            return

        # Re-check gam availability immediately before doing anything that
        # would actually shell out to gam.exe - settings.ini/the PC's
        # environment could have changed since startup, and this is the
        # task's explicit requirement for the Look Up flow.
        ok, message = gam_runner.check_gam_available(self.settings["gam_path"])
        if not ok:
            messagebox.showerror(APP_TITLE, message)
            return

        # Switch to the "please wait" interstitial immediately - this
        # destroys the Look Up button (and every other screen-1 widget)
        # entirely via _clear_screen(), which is a stronger guard against
        # a fast double-click starting two overlapping lookups than merely
        # disabling the button would be, and also means the window is
        # never just sitting there looking unresponsive while gam.exe runs.
        self._show_looking_up_screen()
        if mode == "sheet":
            self._run_in_background(lambda: self._read_sheet_then_review(sheet, action))
        else:
            self._run_in_background(lambda: self._do_lookup_and_show_review(serial_list, action, note))

    # ------------------------------------------------------------------
    # Background thread: (Google Sheet ->) lookup -> review screen. The work
    # itself is in device_jobs.py, which has no window code and is unit-tested.
    # ------------------------------------------------------------------
    def _read_sheet_then_review(self, sheet, action):
        file_id, gid, column = sheet
        text, error = device_jobs.read_sheet(
            self.settings["gam_path"], self.settings["sheet_acting_email"], file_id, gid)
        if not error:
            try:
                # The starting value of the box is only a guess, so another
                # serial-like heading is accepted for it. A column a person
                # chose must exist.
                if column.strip() == self.settings["serial_column"]:
                    column = serials.pick_serial_column(
                        serials.headers_in_text(text, "The Google Sheet"), column) or column
                serial_list = serials.serials_in_text(text, "The Google Sheet", column)
                note = serials.row_note(text, "The Google Sheet", column)
                if not serial_list:
                    error = "The column '%s' of the Google Sheet has no serial numbers in it." % column
            except ValueError as problem:
                error = str(problem)
        if error:
            self._show_error_and_return_to_input(error)
            return
        self._do_lookup_and_show_review(serial_list, action, note)

    def _do_lookup_and_show_review(self, serial_list, action, note=""):
        found = device_jobs.look_up(self.settings["gam_path"], serial_list, self._report_progress)
        if found.warnings and not found.devices:
            # Nothing could be looked up at all: a sign-in or settings problem.
            self._show_error_and_return_to_input("Looking up devices failed:\n\n" + "\n\n".join(found.warnings))
            return
        review_rows, error = gam_calls.build_review_or_none(serial_list, found.devices, action, found.problems)
        if error:
            self._show_error_and_return_to_input(error)
            return
        # Marshal the screen change back onto the main thread - tkinter
        # widgets must only ever be created/changed from the main thread.
        notes = ([note] if note else []) + found.warnings
        self.root.after(0, lambda: self._show_review_screen(review_rows, action, notes))

    def _report_progress(self, done, total):
        # Called from a background thread after each batch.
        def show():
            if self.progress_label is not None and self.progress_label.winfo_exists():
                self.progress_label.config(text="%d of %d device(s) done..." % (done, total))
        self.root.after(0, show)

    def _make_table(self, columns):
        # A table with scrollbars. columns: (key, heading, width) - the first one
        # is the serial number. Returns the Treeview.
        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, pady=10)
        tree = ttk.Treeview(frame, columns=[key for key, _heading, _width in columns[1:]], show="tree headings")
        for place, (key, heading, width) in enumerate(columns):
            name = key if place else "#0"
            tree.heading(name, text=heading, anchor="w")
            tree.column(name, width=width, minwidth=60, stretch=place == len(columns) - 1)
        down = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        across = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=down.set, xscrollcommand=across.set)
        # The scrollbars are packed first so a small window shrinks the table,
        # never the scrollbars.
        down.pack(side="right", fill="y")
        across.pack(side="bottom", fill="x")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    def _show_warnings(self, warnings):
        # GAM's messages under a table, cut to a readable length.
        if warnings:
            tk.Label(self, fg=_WARNING_COLOUR, justify="left", wraplength=620,
                     text="NOTE: " + "\n".join(text.strip()[-400:] for text in warnings)).pack(anchor="w", pady=(4, 0))

    # ------------------------------------------------------------------
    # Screen 2: review/confirm, the same for every input method
    # ------------------------------------------------------------------
    def _show_review_screen(self, review_rows, action, warnings=()):
        self.review_rows = review_rows
        self._clear_screen()

        action_label = actions.label(action)
        destructive = actions.is_deprovision(action)
        title_options = {"fg": _WARNING_COLOUR} if destructive else {}
        tk.Label(self, text=action_label + " - Review", font=("Segoe UI", 14, "bold"),
                 **title_options).pack(anchor="w")
        if destructive:
            tk.Label(
                self, fg=_WARNING_COLOUR, wraplength=620, justify="left",
                text="PERMANENT: deprovisioned devices are removed from management and must be "
                     "wiped and re-enrolled to be managed again. Check every serial below before "
                     "you continue. (If a device should also be wiped, do that BEFORE "
                     "deprovisioning - a deprovisioned device no longer takes remote commands.)",
            ).pack(anchor="w", pady=(4, 0))

        # The buttons and the count are packed at the bottom BEFORE the table, so
        # they stay in view however small the window or long the list is.
        will_process_count = sum(1 for row in review_rows if row.will_process)
        button_row = ttk.Frame(self)
        button_row.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(button_row, text="Cancel", command=self._build_input_screen).pack(side="right", padx=(5, 0))
        if destructive:
            confirm_text = "Deprovision %d device(s)..." % will_process_count
        else:
            confirm_text = "Confirm - " + action_label
        ttk.Button(
            button_row, text=confirm_text, state="normal" if will_process_count > 0 else "disabled",
            command=lambda: self._on_confirm_list_action(action, will_process_count),
        ).pack(side="right")

        missing = sum(1 for row in review_rows if not row.found)
        skipped = len(review_rows) - will_process_count - missing
        tk.Label(
            self, text="%d of %d device(s) will be changed. Skipped: %d. Not found or not usable: %d."
                       % (will_process_count, len(review_rows), skipped, missing),
        ).pack(side="bottom", anchor="w")

        self._show_warnings(warnings)
        tree = self._make_table((
            ("serial", "Serial", 120), ("status", "Current Status", 110), ("will_process", "Will Process?", 270),
            ("asset", "Asset ID", 100), ("location", "Location", 110), ("user", "User", 150),
            ("org_unit", "Organizational Unit", 190)))
        # Serials that cannot be used come first: in a long list they would
        # otherwise be easy to miss. (False sorts before True.)
        for row in sorted(review_rows, key=lambda one: one.found):
            tree.insert("", "end", text=row.serial, values=(
                row.current_status or "(not found)",
                "Yes" if row.will_process else "Skip - " + row.skip_reason,
                row.asset_id, row.location, row.user, row.org_unit))

    # ------------------------------------------------------------------
    # Confirm button handler - switch to the Working screen immediately, then
    # hand off to a background thread.
    # ------------------------------------------------------------------
    def _on_confirm_list_action(self, action, device_count):
        if actions.is_deprovision(action):
            # Permanent: one more, typed, confirmation. Cancel leaves the review
            # screen as it is.
            if not dialogs.ask_typed_confirmation(
                    self.root, "Confirm deprovisioning",
                    "You are about to PERMANENTLY deprovision %d device(s) (reason: %s).\n\n"
                    "This cannot be undone. Each device will have to be wiped and re-enrolled "
                    "before it can be managed again, and it can change your device license "
                    "count." % (device_count, actions.reason_text(action)),
                    "Deprovision permanently"):
                return
        review_rows = self.review_rows
        self.changing = True
        self._show_working_screen()
        self._run_in_background(lambda: self._do_list_action(review_rows, action))

    def _show_looking_up_screen(self):
        self._show_wait_screen("Looking up devices - please wait...")

    def _show_working_screen(self):
        self._show_wait_screen("Working - do not close this window...")

    def _show_wait_screen(self, message):
        self._clear_screen()
        tk.Label(self, text=message, font=("Segoe UI", 12)).pack(pady=(40, 5))
        # A static "please wait" can look like a frozen program, so say up front
        # that the wait is normal, and show how far it has got after each batch.
        tk.Label(self, text="A large list can take several minutes - this is normal.").pack()
        self.progress_label = tk.Label(self, text="")
        self.progress_label.pack(pady=(10, 0))

    # ------------------------------------------------------------------
    # Background thread: confirmed action -> check -> log -> results screen
    # ------------------------------------------------------------------
    def _do_list_action(self, review_rows, action):
        # "Success" is never taken from GAM's own answer: device_jobs asks Google
        # for each device's status afterward, also when GAM reported an error or
        # ran out of time, because some devices may have changed by then.
        after, warnings = device_jobs.run_action(
            self.settings["gam_path"], review_rows, action, self._report_progress)
        results, error = gam_calls.build_results_or_none(review_rows, after, action)
        if error:
            self._show_error_and_return_to_input(error)
            return
        # A failed log write must not hide the results: they are shown with a
        # warning instead (see gam_calls.write_log_or_warning).
        log_path, log_error = gam_calls.write_log_or_warning(self.log_dir, action, results)
        self.root.after(0, lambda: self._show_results_screen(results, log_path, log_error, action, warnings))

    # ------------------------------------------------------------------
    # Screen 3: results
    # ------------------------------------------------------------------
    def _show_results_screen(self, results, log_path, log_error, action, warnings=()):
        self.changing = False
        self._clear_screen()
        tk.Label(self, text=actions.label(action) + " - Results", font=("Segoe UI", 14, "bold")).pack(anchor="w")

        success_count = sum(1 for row in results if row.success)
        others = [row.serial for row in results if not row.success]
        unknown = sum(1 for row in results if row.success is None)
        button_row = ttk.Frame(self)
        button_row.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(button_row, text="Done", command=self._build_input_screen).pack(side="right")
        if others:
            # Ready to paste back into the serial number box for another try.
            ttk.Button(button_row, text="Copy the %d other serial(s)" % len(others),
                       command=lambda: self._copy_text("\n".join(others))).pack(side="right", padx=(0, 5))

        text = "%d of %d device(s) succeeded." % (success_count, len(results))
        if unknown:
            text += (" UNKNOWN means the device could not be checked afterward - look at it in the "
                     "Google Admin console.")
        tk.Label(self, text=text, wraplength=620, justify="left").pack(anchor="w")
        if actions.is_deprovision(action) and success_count:
            tk.Label(
                self, wraplength=550, justify="left",
                text="Deprovisioned devices are no longer managed. To use one again it must be "
                     "wiped and re-enrolled in your domain.",
            ).pack(anchor="w", pady=(5, 0))
        self._show_warnings(warnings)
        if log_error:
            tk.Label(
                self, text="WARNING: the log file could not be written: " + log_error,
                wraplength=550, justify="left", fg=_WARNING_COLOUR,
            ).pack(anchor="w", pady=(5, 0))
        else:
            tk.Label(self, text="Log file: " + log_path, wraplength=550, justify="left").pack(anchor="w", pady=(5, 0))

        tree = self._make_table((
            ("serial", "Serial", 140), ("previous", "Previous Status", 130), ("new", "New Status", 130),
            ("result", "Result", 110)))
        for row in results:
            tree.insert("", "end", text=row.serial, values=(
                row.previous_status or "", row.new_status or "", workflow.result_word(row)))

    def _copy_text(self, text):
        # Puts text on the clipboard.
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------
    def _on_close(self):
        # Closing the window while devices are being changed would leave a list
        # half done, with no results and no log, so ask first.
        if self.changing and not messagebox.askyesno(
                APP_TITLE,
                "Devices are being changed right now. If you close the window, the rest of the list "
                "is not done, and there will be no results and no log file.\n\nClose anyway?",
                icon="warning", default="no"):
            return
        self.root.destroy()

    def _run_in_background(self, target):
        # daemon=True so a still-running background thread (e.g. gam.exe
        # genuinely hung) does not prevent the whole process from exiting
        # if the admin closes the window.
        threading.Thread(target=target, daemon=True).start()

    def _show_error_and_return_to_input(self, message):
        # Called from a background thread - marshal both the messagebox
        # and the screen rebuild back onto the main thread together, via a
        # single after() call, so the two always happen in order and
        # neither runs on the wrong thread.
        self.root.after(0, lambda: self._show_error_and_reset(message))

    def _show_error_and_reset(self, message):
        self.changing = False
        if gam_signin.signin_can_fix(message):
            # GAM's own sign-in is missing or expired. The person usually
            # cannot run "gam oauth update" by hand, so offer the window that
            # does it for them.
            if messagebox.askyesno(
                    APP_TITLE,
                    message + "\n\nThis looks like a GAM sign-in problem. Open the GAM sign-in "
                    "window to fix it now?"):
                self._build_input_screen()
                self.signin.open()
                return
        else:
            messagebox.showerror(APP_TITLE, message)
        self._build_input_screen()
