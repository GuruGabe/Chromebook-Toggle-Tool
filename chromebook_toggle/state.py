# chromebook_toggle/state.py
#
# Script:   state.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  11-10-2026
# Modified: 11-10-2026
# Version:  1.0
#
# Purpose:
#   Remembers one small thing per person between runs: when the app last
#   checked for an update, so the automatic check at startup happens at most
#   once a day instead of on every launch. Kept apart from settings.ini on
#   purpose - settings.ini is an administrator's file that the app only
#   reads, while this is the app's own scratch note and is rewritten freely.
#
#   1.7: also the folder warning's two choices (folder_ui.py): whether it
#   is on, and the folders the person chose not to be warned about. Every
#   save keeps the other values in the file.
#
# Notes:
#   Nothing in this module may ever stop the app from starting. A missing,
#   unreadable or unwritable state file simply means "no check recorded", so
#   every function swallows its own file errors and falls back safely. The
#   worst outcome is one extra update check, never a crash.

import configparser
import os
import time

_SECTION = "State"
_KEY_LAST_CHECK = "last_update_check"
_KEY_FOLDER_WARNING = "folder_warning"              # 1.7: "true" / "false"
_KEY_FOLDER_IGNORE = "folder_warning_ignore"        # 1.7: folders, '|'-separated

# How long to wait between automatic checks.
CHECK_INTERVAL_SECONDS = 24 * 60 * 60


def _read(path):
    # The file's values as {key: text}; {} when there is no file or it cannot
    # be read. UTF-8 (1.7): a remembered folder can have any letter in its
    # name; a file an older version wrote (plain ASCII) reads the same.
    # interpolation=None: a '%' in a folder name is just a character.
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding="utf-8")
        return dict(parser.items(_SECTION)) if parser.has_section(_SECTION) else {}
    except (OSError, UnicodeError, configparser.Error):
        return {}


def _write(path, values):
    # Writes every value. True if it was saved; False (never an exception)
    # if it was not - see the module Notes.
    parser = configparser.ConfigParser(interpolation=None)
    parser[_SECTION] = values
    try:
        # The person's own app-data folder may not exist yet on a first run.
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            parser.write(handle)
        return True
    except (OSError, UnicodeError, ValueError):
        return False


def load_last_check(path):
    # Seconds-since-1970 of the last automatic check, or 0 if there is none
    # (no file, unreadable file, or a value that is not a number).
    try:
        return int(_read(path).get(_KEY_LAST_CHECK, "0"))
    except ValueError:
        return 0


def save_last_check(path, when=None):
    # Records "checked now" (keeping the file's other values). Returns True
    # if it was saved. A failure (for example a read-only folder) is
    # reported by the False return and is not an error - see the module
    # Notes.
    values = _read(path)
    values[_KEY_LAST_CHECK] = str(int(time.time() if when is None else when))
    return _write(path, values)


def load_folder_prefs(path):
    # (warning on?, [remembered folders]) - on, and none, when nothing is
    # saved or the file cannot be read. Only a clear "false" turns it off.
    values = _read(path)
    enabled = values.get(_KEY_FOLDER_WARNING, "true").strip().lower() != "false"
    ignored = [k for k in values.get(_KEY_FOLDER_IGNORE, "").split("|") if k.strip()]
    return enabled, ignored


def save_folder_prefs(path, enabled, ignored):
    # Saves the folder warning's two choices (keeping the file's other
    # values). True if saved.
    values = _read(path)
    values[_KEY_FOLDER_WARNING] = "true" if enabled else "false"
    values[_KEY_FOLDER_IGNORE] = "|".join(k for k in ignored if k)
    return _write(path, values)


def check_is_due(last_check, now=None, interval=CHECK_INTERVAL_SECONDS):
    # True when enough time has passed since last_check. A recorded time in
    # the FUTURE (the PC clock was changed) also counts as due, so a wrong
    # clock cannot switch update checks off forever.
    now = time.time() if now is None else now
    # 0 (or less) is how load_last_check() says "never checked" - always due.
    if last_check <= 0:
        return True
    if last_check > now:
        return True
    return (now - last_check) >= interval
