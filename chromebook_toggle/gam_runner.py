# chromebook_toggle/gam_runner.py
#
# Script:   gam_runner.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  08-10-2026
# Modified: 12-29-2026
# Version:  1.2
#
# Version 1.1 (08-10-2026): Fixed a confirmed production bug in
#   build_csv_action_args() and build_gsheet_action_args() - both were
#   missing the "cros_sn" prefix on the ~Serial substitution token, which
#   caused every CSV/Sheet-driven disable/reenable action to silently
#   fail against every device (gam interpreted the substituted serial
#   number as a bare Google internal device ID instead, per
#   GamCommands.txt's <CrOSEntity> grammar). Found after Gabe ran a real
#   disable action against 8 real district Chromebooks that all reported
#   FAILED / stayed ACTIVE. See the comment blocks on both functions
#   below for the full root-cause writeup. Also extracted the "cros_sn"
#   literal into the CROS_SN_PREFIX module constant and used it in all
#   three builder functions (including build_lookup_args, which was
#   already correct) so this proven-buggy string can never again drift
#   out of sync between functions via a typo in only one of them.
#
# Version 1.2 (08-10-2026): Code review follow-up. Added explicit
#   encoding="utf-8", errors="replace" to run_gam()'s subprocess.run()
#   call - without it, stdout/stderr decoding fell back to Python's
#   platform-default encoding on Windows, which can raise
#   UnicodeDecodeError (a ValueError subclass, not OSError and not
#   TimeoutExpired) if gam.exe ever emits a byte sequence that codec
#   can't decode - plausible given this district's annotated-user/
#   location CrOS fields can legitimately contain non-ASCII staff/campus
#   names. That third exception type was not covered by this module's
#   CALLER OBLIGATION contract (which only documents TimeoutExpired and
#   OSError), so it could have escaped uncaught on a GUI background
#   thread and hung the "Working..." screen forever - the exact silent-
#   failure mode this module has otherwise been careful to avoid. Fixed
#   by closing off the exception entirely (errors="replace" substitutes
#   undecodable bytes rather than raising) instead of asking every
#   caller to add a third except clause. See run_gam()'s own comment and
#   the CALLER OBLIGATION note below for the updated reasoning.
#
# Purpose:
#   Builds gam.exe argument lists for this tool's two operations (read-only
#   status lookup, and the disable/reenable action) and runs gam.exe via
#   subprocess. Every command shape here is copied from C:\GAM7\GamCommands.txt
#   (v7.47.02), not guessed - see the line references in each function.
#
# Notes:
#   run_gam never raises on a nonzero gam exit code - callers decide what a
#   failure means for their situation (a lookup returning nothing found is
#   not the same kind of failure as gam.exe itself being unreachable, which
#   is what check_gam_available is for).
#
#   run_gam deliberately does NOT wrap the subprocess.run() call in a
#   try/except. Two exception types could realistically come out of it:
#     - subprocess.TimeoutExpired if gam.exe does not finish within
#       timeout_seconds (a big CSV/Sheet batch action taking longer than
#       expected). This is already a specific, well-documented exception
#       (it carries .cmd and .timeout) rather than a raw/uninformative
#       error - wrapping it would only relabel it, not add information.
#       What a timeout MEANS also differs by caller (a stuck lookup vs. a
#       stuck mass-disable are not the same situation to react to), which
#       matches this module's existing "callers decide what a failure
#       means" design for a nonzero exit code. So it is left to propagate
#       to the caller, same as a nonzero exit code is left to the caller
#       to interpret - just via an exception instead of a return value.
#     - OSError (e.g. PermissionError) if gam_path exists as a file but is
#       not actually executable. check_gam_available() is meant to be
#       called first and catches the much more common "gam.exe is not
#       there at all" case, but it only checks existence, not
#       executability, so this narrower case is still technically
#       reachable. It is left unhandled here for the same reason as
#       TimeoutExpired above: OSError is already a clear, specific
#       exception, and this module has no more useful message to add
#       beyond what Python already reports.
#
#   A THIRD exception type was considered and deliberately CLOSED OFF
#   instead of being left to propagate: subprocess.run's text-mode output
#   decoding can raise UnicodeDecodeError (a ValueError subclass, not
#   OSError and not TimeoutExpired) if gam.exe's stdout/stderr bytes are
#   not valid under whatever codec subprocess.run falls back to. Without
#   an explicit encoding=, that fallback is Python's platform-default
#   encoding on Windows, which is not guaranteed to be UTF-8 - and this is
#   not a hypothetical here, since CrOS fields this tool
#   requests (annotateduser, annotatedlocation) can legitimately contain
#   non-ASCII staff/campus names. Unlike TimeoutExpired and OSError above,
#   this exception type was NOT added to the CALLER OBLIGATION contract
#   below - instead run_gam() passes encoding="utf-8", errors="replace"
#   explicitly, which makes UnicodeDecodeError unreachable from this call
#   (undecodable bytes are substituted with U+FFFD instead of raising).
#   This was chosen over "add a third except clause to every caller"
#   because it closes the gap in exactly one place instead of depending on
#   every present and future caller remembering to add it.
#
#   CALLER OBLIGATION: because run_gam() deliberately does not catch
#   subprocess.TimeoutExpired or OSError (see above), every call site that
#   calls run_gam() MUST wrap that call in its own
#   try/except (subprocess.TimeoutExpired, OSError). This is not optional
#   polish - per the design (see gui.py, a later task), every run_gam()
#   call happens on a background thread so the GUI window does not freeze
#   while gam.exe is running. Python's default behavior for an exception
#   that escapes a background thread (threading.excepthook) is to print a
#   traceback to stderr and otherwise do nothing - the thread just ends.
#   Nobody sees that stderr output on a deployed EXE. If a caller does not
#   catch these exceptions itself, the practical result is the GUI stays
#   on a "Working..." screen forever with no error ever shown to the IT
#   admin - a silent failure, in direct violation of the district's
#   standing "never let a script silently fail" rule. Catching and
#   surfacing these two exception types (e.g. via a messagebox) is
#   entirely the calling code's responsibility; this module only promises
#   that it will not hide them by catching them first. (UnicodeDecodeError
#   is deliberately NOT part of this list - see above for why it cannot
#   occur here.)
#
#   This module never talks to a real gam.exe during automated tests -
#   tests\test_gam_runner.py mocks subprocess.run for every test that would
#   otherwise shell out for real (gam.exe operates against a real district
#   Google Workspace tenant).

import os
import subprocess

from . import actions, gam_signin

# GamCommands.txt:2515-2567 <CrOSFieldName> list - these are the fields this
# tool needs to build a review screen and compare before/after status.
# Kept as one module-level constant (rather than repeated inline) so the
# lookup args builder and the tests both reference the exact same field list.
#
# annotatedassetid (NOT annotatedasset) - this exact field name was verified
# against a live "gam info cros" call and GAM's own error message (which
# listed annotatedassetid as a valid choice and rejected annotatedasset), not
# assumed. It is a real, confirmed field name.
#
# deviceid is Google's own ID for the device. The action is sent by that ID
# (see build_csv_action_args).
LOOKUP_FIELDS = ("status,serialnumber,deviceid,annotatedassetid,annotatedlocation,"
                 "orgunitpath,annotateduser")

# GamCommands.txt:1096-1098 <CrOSEntity> ::= <CrOSIDList> |
# (cros_sn <SerialNumberList>) | ... - the literal token that tells gam
# "the value that follows is a serial number, not a bare device ID".
#
# Only LOOKUPS use it. GAM matches a serial by how it STARTS, so cros_sn
# ABC12 also means ABC123 and ABC124 - harmless when reading, dangerous when
# changing. Actions therefore go by device ID (see build_csv_action_args).
CROS_SN_PREFIX = "cros_sn"


def build_lookup_args(serial_list):
    # GamCommands.txt:2584 gam info cros <CrOSEntity> ... formatjson
    # GamCommands.txt:1096-1098 <CrOSEntity> ::= ... | (cros_sn <SerialNumberList>) | ...
    # GamCommands.txt:788 <SerialNumberList> ::= "<SerialNumber>(,<SerialNumber>)*"
    #   - a single gam call can look up many devices at once by joining
    #   their serials with commas, which is why this tool never needs to
    #   run one gam call per device. A scoped cros_sn lookup like this is
    #   used instead of a full-fleet "print cros" specifically because
    #   print cros pulls every device in the whole tenant - on a fleet of
    #   a few thousand devices that took noticeably longer than a targeted
    #   cros_sn lookup of just the serials actually in play.
    #
    #   ASSUMPTION, not enforced here: serial_list is non-empty. This
    #   function does not guard against an empty list - ",".join([]) would
    #   silently build cros_sn "" and only fail later with an uninformative
    #   gam.exe error, rather than a clear Python-side one. serials.py
    #   (Task 2) does NOT itself guarantee a non-empty result (an
    #   all-blank-lines paste or an all-blank CSV column both legitimately
    #   produce []); the emptiness check instead lives at the call site in
    #   gui.py's draft (Task 8) - "if mode != 'sheet' and not serial_list:
    #   warn and return" happens before build_lookup_args() is ever
    #   reached. No validation is added here to avoid duplicating a check
    #   that already exists one layer up, in the one place (the GUI) that
    #   can actually explain "no serials" to the person who typed them in.
    return [
        "info", "cros", CROS_SN_PREFIX, ",".join(serial_list),
        "fields", LOOKUP_FIELDS, "formatjson",
    ]


def build_id_lookup_args(device_ids):
    # Reads devices by Google's own device ID, which names exactly one device.
    # A value with no cros_sn in front of it IS a device ID to GAM
    # (GamCommands.txt: <CrOSEntity> ::= <CrOSIDList> | (cros_sn <SerialNumberList>)).
    return [
        "info", "cros", ",".join(device_ids),
        "fields", LOOKUP_FIELDS, "formatjson",
    ]


def build_csv_action_args(csv_path, action):
    # "gam csv <file> gam ..." runs the command once for each row of the file;
    # ~DeviceId is replaced by that row's DeviceId column.
    #
    # WHY THE DEVICE ID AND NOT THE SERIAL NUMBER (changed in 1.8)
    #   GAM searches for a serial number by how it starts. In a real, read-only
    #   check, a serial with its last character missing matched 26 devices, and
    #   "update cros cros_sn <that> action disable" would act on every one of
    #   them. A device ID can only ever mean one device.
    #
    # WHY NOT "cros_sn ~DeviceId"
    #   The word after "cros" decides how GAM reads the value: with cros_sn it
    #   is a serial number, without it a device ID. An early version of this
    #   tool sent a SERIAL without cros_sn; GAM looked for a device with that ID,
    #   found none, and nothing changed. Keep the column and the form together.
    #
    # DEPROVISIONING: GAM also requires acknowledge_device_touch_requirement
    # after the action word; actions.extra_gam_args() supplies it for those
    # actions only. Each GAM call touches one device, so GAM's own limit
    # (max_to_deprov, 1 by default) is never exceeded.
    return [
        "csv", csv_path,
        "gam", "update", "cros", "~DeviceId", "action", action,
    ] + list(actions.extra_gam_args(action))


def build_sheet_read_args(sheet_acting_email, file_id, gid):
    # READ-ONLY: prints one tab of a Google Sheet as CSV text. "targetname -"
    # sends it to the screen (which this tool captures) instead of to a file.
    # sheet_acting_email is the Workspace account GAM reads the sheet as; id:
    # before the tab number means "the tab with this gid".
    return [
        "user", sheet_acting_email, "get", "drivefile", "id:" + file_id,
        "csvsheet", "id:" + gid, "targetname", "-",
    ]


def _no_window():
    # On Windows, a program without a console of its own (the installed app) makes
    # Windows open one for every console program it starts. Closing that black
    # window would stop GAM half-way, so it is not opened at all.
    if os.name == "nt":
        return {"creationflags": gam_signin.CREATE_NO_WINDOW}
    return {}


def run_gam(gam_path, args, timeout_seconds=180):
    # gam_path is prepended as args[0] so the caller only ever has to think
    # about gam's own arguments (from the build_*_args functions above),
    # never about where gam.exe is installed on this particular PC.
    return subprocess.run(
        [gam_path] + args,
        # capture_output=True + text=True: get gam's stdout/stderr back as
        # decoded strings (not raw bytes) so callers (device_lookup.py's
        # JSON parsing, a later task) can use them directly.
        capture_output=True,
        text=True,
        # encoding="utf-8", errors="replace": WITHOUT this, text=True
        # falls back to Python's platform-default encoding on Windows
        # (not guaranteed UTF-8) to decode gam.exe's stdout/stderr, which
        # can raise UnicodeDecodeError if gam ever emits a byte sequence
        # that codec cannot decode - plausible here since this district's
        # CrOS annotateduser/annotatedlocation fields can legitimately
        # contain non-ASCII staff/campus names. UnicodeDecodeError is a
        # ValueError subclass, NOT OSError and NOT TimeoutExpired, so it
        # was not covered by this module's CALLER OBLIGATION contract
        # (see the module Notes above) and could have escaped uncaught on
        # a GUI background thread, hanging the "Working..." screen
        # forever with no error ever shown - the exact silent-failure
        # mode this module is otherwise careful to avoid. Explicitly
        # forcing UTF-8 with errors="replace" (substitute undecodable
        # bytes with U+FFFD instead of raising) closes off that exception
        # entirely, rather than requiring every caller to add a third
        # except clause on top of TimeoutExpired/OSError.
        encoding="utf-8",
        errors="replace",
        # A batch action against a large CSV/Sheet can legitimately take a
        # while; 180 seconds gives it room without letting a truly hung
        # gam.exe process block the GUI's background thread forever.
        timeout=timeout_seconds,
        # Nobody can answer a question GAM asks here, so it gets an empty
        # answer at once instead of waiting until the time limit.
        stdin=subprocess.DEVNULL,
        # check=False: never raise CalledProcessError on a nonzero exit
        # code. Per this module's Notes above, a nonzero gam.exe exit code
        # is not automatically a "this call failed" signal to every caller
        # (e.g. it means something different for a lookup that found
        # nothing than for an action that could not run at all) - so the
        # caller inspects result.returncode itself and decides.
        check=False,
        **_no_window(),
    )


def check_gam_available(gam_path):
    # Pre-flight check per the design's fail-fast requirement: confirm
    # gam.exe actually exists at the configured path BEFORE the GUI lets
    # anyone attempt a lookup or an action. A missing exe usually means the
    # network-shared config path this PC depends on is unreachable, or GAM
    # was never installed on this particular PC.
    #
    # This is deliberately a plain existence check only (os.path.isfile),
    # nothing more - it does not attempt to run gam.exe (e.g. "gam version")
    # to confirm it actually works, since that would itself be a real
    # subprocess call outside what this narrow pre-flight check is meant to
    # do; a gam.exe that exists but is broken in some other way will still
    # surface clearly the first time run_gam() is actually used.
    if not os.path.isfile(gam_path):
        return False, "gam.exe was not found at: " + gam_path
    return True, "OK"
