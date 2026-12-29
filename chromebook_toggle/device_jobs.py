# chromebook_toggle/device_jobs.py
#
# Script:   device_jobs.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  12-29-2026
# Modified: 12-29-2026
# Version:  1.0
#
# Purpose:
#   The work between the window (gui.py) and GAM (gam_runner.py): read a
#   Google Sheet, look a list of serial numbers up, run the action on exactly
#   the devices that were reviewed, and check what really happened. It has no
#   window code, so all of it is covered by tests/test_device_jobs.py.
#
# Why it exists (new in 1.8):
#   1. EXACT DEVICES. GAM finds a serial number by how it STARTS. Asking for a
#      serial with its last character missing returned 26 different
#      Chromebooks in a real, read-only check. So an action must never be sent
#      by serial number: one cut-off cell in a Google Sheet could disable a
#      whole batch. Here a serial must match a device EXACTLY to be used, and
#      the action is sent by Google's own device ID, which names one device.
#   2. LARGE LISTS. Everything runs in batches, so a list of several hundred
#      no longer runs into GAM's time limit or Windows' limit on how long a
#      command can be, and the window can show how far it has got.
#   3. NOTHING IS LOST WHEN GAM FAILS PART-WAY. If one batch cannot be looked
#      up, the others still are. If the action stops with an error, the
#      devices are still checked, because some may already have changed.

import os
import queue
import re
import threading
import time
from dataclasses import dataclass, field

from . import device_lookup, gam_calls, gam_runner

# How many devices go into one GAM command. GAM looks serials up one after
# another inside a command, so these are kept small enough to finish well
# inside the time limits below.
LOOKUP_BATCH = 40
ACTION_BATCH = 50

# How many lookups run at once. Lookups only read. Actions always run one
# batch at a time.
LOOKUPS_AT_ONCE = 3

# Time limits in seconds. An action gets a base time plus some for each device.
LOOKUP_TIMEOUT = 180
ACTION_TIMEOUT_BASE = 120
ACTION_TIMEOUT_EACH = 15

# Google can take a moment to show a new status. A device that does not show
# the expected one is checked a second time after this many seconds.
RECHECK_WAIT = 5

# A shorter value would match a large part of the fleet, and no Chromebook
# maker uses serial numbers this short.
SHORTEST_SERIAL = 5

# What a serial number can contain. A comma or space inside one would be read
# by GAM as two serial numbers.
_SERIAL_SHAPE = re.compile(r"[A-Z0-9][A-Z0-9._/-]*\Z")

# What Excel makes of a long serial number (or one like 5E12345) when the column
# is not Text: 1.23457E+11. The rest of the serial number is gone.
_EXCEL_NUMBER = re.compile(r"\d(\.\d+)?E\+\d+\Z")


# What GAM prints for a device it could not change (checked live):
#   CrOS Device: <device ID>, Disable Failed: Device not found.
# GAM still ends with code 0 then, so this line is the only place with the reason.
_DEVICE_FAILED = re.compile(r"CrOS Device: ([0-9A-Za-z-]+),.*? Failed: (.+)")

# How many of those reasons are shown; a long list would fill the window.
MOST_REASONS = 5


@dataclass
class Lookup:
    # The answer to look_up().
    devices: dict = field(default_factory=dict)   # serial -> device record (exact matches only)
    problems: dict = field(default_factory=dict)  # serial -> why it cannot be used
    warnings: list = field(default_factory=list)  # messages about the lookup as a whole


def _batches(items, size):
    # Splits a list into pieces of at most `size`.
    return [items[start:start + size] for start in range(0, len(items), size)]


def _in_parallel(function, items, at_once):
    # Runs function(item) for every item, `at_once` at a time, and yields the
    # answers in the order of the items. Python's own ThreadPoolExecutor is not
    # used because a program waits for its threads before it can end: closing
    # the window during a long lookup would leave the app running unseen. A
    # daemon thread ends with the program.
    answers = [queue.Queue(1) for _item in items]

    def work(first):
        for place in range(first, len(items), at_once):
            answers[place].put(function(items[place]))

    for first in range(min(at_once, len(items))):
        threading.Thread(target=work, args=(first,), daemon=True).start()
    for answer in answers:
        yield answer.get()


def _gam_error_text(result):
    # What GAM said when it failed, or a plain statement that it said nothing.
    text = (result.stderr or result.stdout or "").strip()
    return text[-1500:] or "GAM ended with code %d and printed no message." % result.returncode


def serial_problem(serial):
    # Why a value cannot be a serial number, or "" when it looks like one.
    if _EXCEL_NUMBER.match(serial):
        return "Changed by Excel - make the column Text, enter it again"
    if not _SERIAL_SHAPE.match(serial):
        return "Not a serial number (space or odd character)"
    if len(serial) < SHORTEST_SERIAL:
        return "Too short to be a serial number"
    return ""


def _match_exactly(serials_asked, found):
    # Sorts one batch's records into exact matches and problems.
    devices, problems = {}, {}
    for serial in serials_asked:
        exact = [record for record in found if record["serial"] == serial]
        if len(exact) > 1:
            # The same laptop can have an old, deprovisioned record as well as
            # its current one. Only a single live record is an unmistakable
            # answer.
            live = [record for record in exact if record["status"] != "DEPROVISIONED"]
            exact = live if len(live) == 1 else exact
        if len(exact) == 1 and exact[0]["device_id"]:
            devices[serial] = exact[0]
        elif exact:
            problems[serial] = ("%d devices have this serial number" % len(exact) if len(exact) > 1 else "GAM gave no device ID for it")
        else:
            longer = len([record for record in found if record["serial"].startswith(serial)])
            if longer:
                problems[serial] = "Not found - cut off? %d serial(s) start with it" % longer
    return devices, problems


def look_up(gam_path, serial_list, on_progress=None):
    # Looks every serial up (read-only) and returns a Lookup. A serial that is
    # in neither .devices nor .problems does not exist in Google Workspace.
    answer = Lookup()
    wanted = []
    for serial in serial_list:
        problem = serial_problem(serial)
        if problem:
            answer.problems[serial] = problem
        else:
            wanted.append(serial)
    batches = _batches(wanted, LOOKUP_BATCH)
    done = 0

    def one(batch):
        return batch, gam_calls.run_gam_or_none(
            gam_path, gam_runner.build_lookup_args(batch), LOOKUP_TIMEOUT)

    def record(batch, outcome):
        # Files one batch's answer. Returns False when nothing usable came back.
        nonlocal done
        result, error = outcome
        found = []
        if result is not None:
            found, unreadable = device_lookup.parse_devices(result.stdout)
            if unreadable:
                answer.warnings.append("%d line(s) of GAM's answer could not be read." % unreadable)
            if result.returncode != 0:
                error = _gam_error_text(result)
            elif unreadable:
                error = "part of GAM's answer could not be read"
        devices, problems = _match_exactly(batch, found)
        answer.devices.update(devices)
        answer.problems.update(problems)
        if error:
            # "Not found" would be a guess here: the lookup itself failed.
            for serial in batch:
                if serial not in devices and serial not in problems:
                    answer.problems[serial] = "Could not be looked up - try this one again"
            if error not in answer.warnings:
                answer.warnings.append(error)
        done += len(batch)
        if on_progress:
            on_progress(done, len(wanted))
        return bool(found) or not error

    # The first batch goes alone: when GAM is not signed in, every batch would
    # fail the same way, so there is no point in sending the rest.
    if batches and not record(*one(batches[0])):
        for batch in batches[1:]:
            for serial in batch:
                answer.problems[serial] = "Could not be looked up - try this one again"
        return answer
    for batch, outcome in _in_parallel(one, batches[1:], LOOKUPS_AT_ONCE):
        record(batch, outcome)
    return answer


def _failure_reasons(result, rows):
    # GAM's reason for each device it could not change, as "SERIAL: reason".
    serial_of = {row.device_id: row.serial for row in rows}
    text = (result.stdout or "") + "\n" + (result.stderr or "")
    return [serial_of[device_id] + ": " + reason.strip()
            for device_id, reason in _DEVICE_FAILED.findall(text) if device_id in serial_of]


def _check_status(gam_path, device_ids):
    # The current records of these devices (read-only): device ID -> record.
    # Asked for by device ID, so the answer cannot include another device.
    current = {}
    errors = []
    for batch in _batches(device_ids, ACTION_BATCH):
        result, error = gam_calls.run_gam_or_none(
            gam_path, gam_runner.build_id_lookup_args(batch), LOOKUP_TIMEOUT)
        if result is not None:
            for device in device_lookup.parse_devices(result.stdout)[0]:
                current[device["device_id"]] = device
            if result.returncode != 0 and any(one not in current for one in batch):
                error = _gam_error_text(result)
        if error and error not in errors:
            errors.append(error)
    return current, errors


def run_action(gam_path, review_rows, action, on_progress=None, sleep=time.sleep):
    # Runs the action on the review rows marked will_process, then asks Google
    # what status each device really has.
    #
    # Returns (after, warnings): `after` maps serial -> device record as it is
    # NOW, for workflow.build_results(). The status check ALWAYS runs, also
    # when GAM reported an error or ran out of time, because devices may have
    # changed before it stopped.
    rows = [row for row in review_rows if row.will_process]
    warnings = []
    reasons = []
    done = 0
    for batch in _batches(rows, ACTION_BATCH):
        path, error = gam_calls.write_temp_csv_or_none([row.device_id for row in batch], "DeviceId")
        if error:
            warnings.append("Could not prepare the action: " + error)
            break
        try:
            result, error = gam_calls.run_gam_or_none(
                gam_path, gam_runner.build_csv_action_args(path, action),
                ACTION_TIMEOUT_BASE + ACTION_TIMEOUT_EACH * len(batch))
        finally:
            try:
                os.remove(path)
            except OSError:
                # The file holds device IDs only; Windows clears it with the
                # other temporary files.
                pass
        if error:
            # GAM did not finish or could not start: do not send more.
            warnings.append(error)
            break
        failed = _failure_reasons(result, batch)
        reasons += failed
        if result.returncode != 0 and not failed:
            # One device's failure can give this too, so the rest still run.
            text = _gam_error_text(result)
            if text not in warnings:
                warnings.append(text)
        done += len(batch)
        if on_progress:
            on_progress(done, len(rows))

    if reasons:
        more = len(reasons) - MOST_REASONS
        warnings.append("\n".join(["GAM's reason:"] + reasons[:MOST_REASONS]
                                  + (["... and %d more" % more] if more > 0 else [])))

    target = device_lookup.ACTION_TARGET_STATUS[action]
    current, errors = _check_status(gam_path, [row.device_id for row in rows])
    late = [row.device_id for row in rows
            if row.device_id not in current or current[row.device_id]["status"] != target]
    if late:
        sleep(RECHECK_WAIT)
        again, errors = _check_status(gam_path, late)
        current.update(again)
    if errors:
        warnings.append("Checking the devices afterward had a problem: " + "\n".join(errors))
    return ({row.serial: current[row.device_id] for row in rows if row.device_id in current},
            warnings)


def read_sheet(gam_path, acting_email, file_id, gid):
    # Reads one tab of a Google Sheet as CSV text (read-only).
    # Returns (text, error); exactly one of them is empty.
    result, error = gam_calls.run_gam_or_none(
        gam_path, gam_runner.build_sheet_read_args(acting_email, file_id, gid), LOOKUP_TIMEOUT)
    if error:
        return "", error
    if result.returncode != 0:
        said = _gam_error_text(result)
        if "Sheet ID" in said and "Not Found" in said:
            # GAM found the file but not the tab.
            return "", ("That Google Sheet has no tab with the number %s. Open the sheet, click the "
                        "tab that holds the serial numbers, then copy the address from the "
                        "browser's address bar and paste it here." % gid)
        return "", ("GAM could not read the Google Sheet. Check that it is shared with %s.\n\n%s"
                    % (acting_email, said))
    if not (result.stdout or "").strip():
        return "", "That tab of the Google Sheet is empty."
    return result.stdout, ""
