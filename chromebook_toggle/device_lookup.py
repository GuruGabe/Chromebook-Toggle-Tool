# chromebook_toggle/device_lookup.py
#
# Script:   device_lookup.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  08-10-2026
# Modified: 12-29-2026
# Version:  2.0
#
# Purpose:
#   Turns the text that "gam info cros ... formatjson" prints into plain
#   Python device records, and says which device status each action is
#   supposed to produce. This module never runs GAM - gam_runner.py does that.
#
# Notes (all confirmed with real, read-only GAM calls):
#   - GAM prints ONE JSON OBJECT PER LINE, not a JSON list, even for many
#     devices. Its progress messages go to stderr, never into this text.
#   - The key names are the Google Admin SDK's: serialNumber, status,
#     orgUnitPath, annotatedAssetId, annotatedLocation, annotatedUser and
#     deviceId.
#   - No text at all is a NORMAL answer: it means no device matched (GAM still
#     ends with exit code 0). Up to 1.7 this was reported as an error, so one
#     mistyped serial showed "Could not understand gam's output" instead of
#     "not found".
#   - GAM looks serial numbers up by how they START: asking for ABC12 also
#     returns ABC123 and ABC124. This module only reports what came back;
#     device_jobs.py decides which records are exact matches.
#   - A line that is not a device record is COUNTED, not fatal (new in 1.8).
#     One damaged line no longer throws away every other device's answer; the
#     caller shows the count, so nothing is dropped silently.

import json

from . import actions

# The device status that means "the action worked", for each GAM action word.
# The values live in actions.py, the one place that defines the actions; this
# name is kept because workflow.py reads it from here.
ACTION_TARGET_STATUS = actions.TARGET_STATUS


def _text(entry, key):
    # A field's value as text. GAM leaves out fields a device does not have,
    # and "null" is valid JSON, so both become an empty string.
    return str(entry.get(key) or "").strip()


def parse_devices(raw_text):
    # Returns (devices, unreadable): a list with one dictionary per device, in
    # GAM's order, and how many lines could not be read as a device.
    devices = []
    unreadable = 0
    for line in (raw_text or "").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            # json.JSONDecodeError is a kind of ValueError.
            unreadable += 1
            continue
        # Serial numbers are compared in capitals everywhere in this tool, so
        # they are stored that way whatever case GAM printed.
        serial = _text(entry, "serialNumber").upper() if isinstance(entry, dict) else ""
        if not serial:
            # A list, a bare number, or a record with no serial number cannot
            # be matched to anything the person asked for.
            unreadable += 1
            continue
        devices.append({
            "serial": serial,
            "device_id": _text(entry, "deviceId"),
            "status": _text(entry, "status"),
            "org_unit_path": _text(entry, "orgUnitPath"),
            "annotated_asset_id": _text(entry, "annotatedAssetId"),
            "annotated_location": _text(entry, "annotatedLocation"),
            "annotated_user": _text(entry, "annotatedUser"),
        })
    return devices, unreadable
