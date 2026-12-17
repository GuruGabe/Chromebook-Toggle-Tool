# chromebook_toggle/folder_check.py
#
# Script:   folder_check.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  12-14-2026
# Modified: 12-17-2026
# Version:  1.1
#
# Purpose:
#   Decides WHAT the folder warning checks and WHAT it says (the window
#   itself is folder_ui.py). On Windows, a moment after the app starts, the
#   folder this app runs from and the folder gam.exe runs from are checked
#   (folder_safety.py, read-only): can people other than administrators -
#   Everyone, Authenticated Users, Users, Domain Users... - change them?
#   For example C:\GAM7, GAM's own default folder, can be changed by every
#   signed-in user. Anyone who can change the folder can swap in their own
#   program, and it then runs with the GAM administrator's Google sign-in.
#   For this app there is one more reason: settings.ini sits in the app's
#   folder and decides, for example, whether Deprovision is offered.
#
# Notes:
#   Tk-free and network-free, so tests\test_folder_check.py can test every
#   rule. Nothing here changes a permission; the fix is text the person
#   (or IT) follows.

import ntpath   # gam_path and the app folder are Windows paths (the check is
                # Windows-only); ntpath keeps the tests the same on Linux/macOS
import os
import sys

from . import folder_safety, version


def targets(settings, app_folder, frozen=None, executable=None, script=None, isfile=os.path.isfile):
    # (label, folder, program) for each program the app runs: itself (the
    # .exe, or the entry script when run from source) and GAM. A gam_path
    # that is not a full path to an existing file is skipped (nothing to
    # check - the startup GAM check already says GAM is missing).
    if frozen is None:
        frozen = getattr(sys, "frozen", False)
    if frozen:
        me = ntpath.abspath(executable or sys.executable)
    else:
        me = ntpath.abspath(script or sys.argv[0])
    out = [(version.APP_NAME, app_folder, me)]
    gam = str(settings.get("gam_path", "") or "")
    if gam and ntpath.isabs(gam) and isfile(gam):
        out.append(("GAM", ntpath.dirname(gam), gam))
    return out


def check_all(target_list, check=None):
    # The findings for every target (folder_safety.check; 'check' is a
    # stand-in for tests). Never raises - folder_safety.check never does.
    check = check or folder_safety.check
    found = []
    for label, folder, program in target_list:
        finding = check(label, folder, program)
        if finding:
            found.append(finding)
    return found


def to_show(found, enabled, ignored):
    # The findings the STARTUP check shows: none when the warning is turned
    # off, and none for a folder the person chose not to be warned about
    # (a different folder still warns).
    if not enabled:
        return []
    return [f for f in found if folder_safety.key(f["folder"]) not in ignored]


def add_ignored(ignored, found):
    # "Don't warn me about these folders": the folders found, added once.
    out = list(ignored)
    for f in found:
        k = folder_safety.key(f["folder"])
        if k not in out:
            out.append(k)
    return out


def remove_ignored(ignored, found):
    # "Warn me about these at startup again".
    keys = [folder_safety.key(f["folder"]) for f in found]
    return [k for k in ignored if k not in keys]


def summary_text(found):
    # The warning window's text.
    return ("Other people who sign in to this computer can change the folder these "
            "programs run from:\n\n" + folder_safety.describe(found) +
            "\n\nAny of them could put their own program in its place. The next time "
            "you open it, their program would run as YOU - with GAM's Google "
            "administrator sign-in. They could also change settings.ini (for "
            "example, whether Deprovision is offered).\n\nHow to fix... shows two ways: "
            "install with Setup.exe (C:\\Program Files, which only administrators can "
            "change), or secure the folder yourself with a few commands.\n\nIf you "
            "accept the risk: 'Don't warn me about these folders' (a different folder "
            "still warns), or turn the warning off for good with Help > Warn at "
            "startup about folders other people can change.")


def fix_text(found, frozen, app_folder, registry=None, app_version=version.APP_VERSION):
    # The "How to fix" text, with this app's own advice for each program.
    #   registry - updater.windows_registry_install() (where Setup.exe put
    #              the app), or None.
    hints, notes = {}, {}
    name = version.APP_NAME
    if frozen:
        location = (registry or {}).get("location", "")
        if location and not folder_safety.key(location) == folder_safety.key(app_folder):
            hints[name] = ("this app is already installed in " + location + " (Setup.exe). "
                           "Use that copy (Start Menu), copy any settings you changed from "
                           "this copy's settings.ini into the installed one (as "
                           "administrator), and delete this copy: " + app_folder + ".")
        else:
            hints[name] = ("download ChromebookToggle-" + app_version + "-Setup.exe from "
                           "the Releases page and run it. 'Install for all users' puts it "
                           "in C:\\Program Files\\ChromebookToggle, which only "
                           "administrators can change; 'just me' puts it in your own "
                           "%LOCALAPPDATA%\\Programs, which only you can change. Copy any "
                           "settings you changed from this copy's settings.ini (or use the "
                           "installer's /GAMPATH, /SHEETEMAIL and /ALLOWDEPROV switches), "
                           "then delete this copy: " + app_folder + ".")
    gam = [f for f in found if f["label"] == "GAM"]
    if gam and ntpath.basename(gam[0]["folder"]).lower() == "gam7":
        notes["GAM"] = ("GAM's own Windows installer puts GAM in C:\\GAM7 today. The GAM "
                        "team is moving it to C:\\Program Files\\GAM7 (GAM issue #2091); "
                        "once that GAM version is out, reinstall or update GAM, set "
                        "gam_path in settings.ini to the new gam.exe, and this warning "
                        "stops. Until then:")
    elif gam:
        hints["GAM"] = ("move GAM to a folder only administrators can change - for "
                        "example C:\\Program Files\\GAM7 - and set gam_path in "
                        "settings.ini to the new gam.exe.")
    writes = ("Only administrators can change a secured folder. Afterwards:\n"
              "  - settings.ini there can only be edited as administrator (which is\n"
              "    what you want);\n"
              "  - a portable copy's updater needs 'Run as administrator';\n"
              "  - the audit logs of a portable copy go to your own app-data folder\n"
              "    instead (Help > Open the logs folder shows where); older logs stay\n"
              "    in the Logs folder next to the app.")
    closing = ("Check again any time: Help > Check for folders other people can "
               "change... If you accept the risk, turn the startup warning off there too.")
    return folder_safety.fix_text(name, found, hints, writes, notes, closing)
