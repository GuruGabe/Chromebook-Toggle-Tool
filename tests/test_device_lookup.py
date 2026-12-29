# tests/test_device_lookup.py
# ASCII only. Tests device_lookup.parse_lookup_json against fixture JSON
# strings - no real gam.exe call is made here (device_lookup.py never shells
# out itself; that is gam_runner.py's job).
#
# PII NOTE: the single-device fixture below is based on a REAL live
# "gam info cros ... formatjson" call run against a real district device
# (serial 5CD1234ABC) to confirm formatjson's exact JSON key casing before
# this module was written - see device_lookup.py's module Notes for the
# full verification record. The real call's annotatedUser field contained a
# real staff member's email address; that real address is deliberately NOT
# reproduced here. "jdoe@example.com" below is a fake placeholder standing
# in for it, per the district's PII-in-shipped-code rule. Every other field
# in the single-device fixture (serial, status, orgUnitPath,
# annotatedAssetId, annotatedLocation, deviceId) is the real confirmed
# shape/values from that call, since none of those are personal information.
import unittest

from chromebook_toggle import device_lookup

# Real confirmed shape from a live read-only call (single device -> bare
# JSON object, not an array) - see device_lookup.py's module Notes for the
# full command and verification record. deviceId is included on purpose:
# it was NOT one of the fields requested in the live call's "fields" list,
# yet gam's real output included it anyway - this fixture exists to prove
# parse_lookup_json() tolerates an unrequested/unrecognized key rather than
# erroring out on it.
#
# Kept on a SINGLE line (not pretty-printed across multiple lines) on
# purpose: the confirmed real shape (per the NDJSON verification recorded in
# device_lookup.py's module Notes) is one compact JSON object per line, for
# one device exactly as much as for many, and parse_lookup_json() now parses
# raw_text line-by-line - a pretty-printed object spanning several lines
# would not match what gam actually prints and would not parse correctly
# under the current line-based parser.
SAMPLE_SINGLE_DEVICE_JSON = (
    '{"annotatedAssetId": "Building A", "annotatedLocation": "Building A", '
    '"annotatedUser": "jdoe@example.com", '
    '"deviceId": "8b1e6a5e-10a8-46b1-9cb0-1a620c76d0b5", '
    '"orgUnitPath": "/Devices/Deprovisioned", "serialNumber": "5cd1234abc", '
    '"status": "DEPROVISIONED"}'
)

# CONFIRMED SHAPE - NDJSON (newline-delimited JSON): this multi-device
# fixture was updated 08-10-2026 after a real failure report - Gabe pasted
# multiple serials / a multi-row CSV and hit "Extra data: line 2 column 1"
# every time, because the previous version of this fixture (and the parser
# it tested) assumed multiple devices came back as a JSON ARRAY. That
# assumption was wrong. A real read-only call against 3 real district devices
# (see device_lookup.py's module Notes for the full command and record)
# showed gam's real formatjson output is one independent JSON object per
# line, NOT an array. This fixture now mirrors that real shape: three
# lines, each a standalone JSON object, based on the real call's field
# values but with the two real staff email addresses replaced by the fake
# placeholders this project's tests always use (jdoe@example.com /
# asmith@example.com) - see the PII note at the top of this file.
SAMPLE_MULTI_DEVICE_JSON = """
{"annotatedAssetId": "Building A", "annotatedLocation": "Building A", "annotatedUser": "jdoe@example.com", "deviceId": "4c6df89f-6589-48d3-8d0a-76b779c88419", "orgUnitPath": "/Devices/Deprovisioned", "serialNumber": "5CD5678DEF", "status": "DEPROVISIONED"}
{"annotatedAssetId": "Building A Teacher Loaner", "annotatedLocation": "Building A", "annotatedUser": "jdoe@example.com", "deviceId": "2e9b3037-e5b4-4155-9967-13f8bfd9ce91", "orgUnitPath": "/Devices/Inactive", "serialNumber": "5CD9012GHI", "status": "DISABLED"}
{"annotatedAssetId": "Building A", "annotatedLocation": "Building A", "annotatedUser": "asmith@example.com", "deviceId": "4cabc4e9-5443-467f-bc2e-34bfb36e8bf1", "orgUnitPath": "/Devices/Deprovisioned", "serialNumber": "5CD3456JKL", "status": "DEPROVISIONED"}
"""

# Regression fixture: one malformed line among otherwise-valid NDJSON lines.
# Confirms parse_lookup_json()'s ONE-BAD-LINE-AMONG-GOOD-ONES decision (see
# the comment above that function in device_lookup.py) - the whole call
# fails loudly with ValueError rather than silently returning results for
# only the good lines, since a partial result set would look identical to
# "these serials were simply never in the batch" to any caller.
SAMPLE_MULTI_DEVICE_JSON_WITH_ONE_BAD_LINE = """
{"serialNumber": "5CD5678DEF", "status": "DEPROVISIONED", "orgUnitPath": "/Devices/Deprovisioned", "annotatedAssetId": "Building A", "annotatedLocation": "Building A", "annotatedUser": "jdoe@example.com"}
{this is not valid json at all}
{"serialNumber": "5CD3456JKL", "status": "DEPROVISIONED", "orgUnitPath": "/Devices/Deprovisioned", "annotatedAssetId": "Building A", "annotatedLocation": "Building A", "annotatedUser": "asmith@example.com"}
"""


class TestParseDevices(unittest.TestCase):

    def test_parses_single_device_object(self):
        # A bare JSON object (one device) must come back as a one-entry
        # dict keyed by the UPPER-CASED serial, with every sub-key renamed
        # to the snake_case names the rest of this tool's modules expect.
        result = {d["serial"]: d for d in device_lookup.parse_devices(SAMPLE_SINGLE_DEVICE_JSON)[0]}
        self.assertIn("5CD1234ABC", result)
        entry = result["5CD1234ABC"]
        self.assertEqual(entry["status"], "DEPROVISIONED")
        self.assertEqual(entry["org_unit_path"], "/Devices/Deprovisioned")
        self.assertEqual(entry["annotated_asset_id"], "Building A")
        self.assertEqual(entry["annotated_location"], "Building A")
        self.assertEqual(entry["annotated_user"], "jdoe@example.com")

    def test_parses_multi_device_ndjson(self):
        # Exercises the CONFIRMED real shape: multiple devices come back as
        # newline-delimited JSON (one object per line), not a JSON array.
        # See the fixture's comment above and device_lookup.py's module
        # Notes for the live verification record this replaced the old,
        # wrong, JSON-array fixture with.
        result = {d["serial"]: d for d in device_lookup.parse_devices(SAMPLE_MULTI_DEVICE_JSON)[0]}
        self.assertEqual(
            set(result.keys()), {"5CD5678DEF", "5CD9012GHI", "5CD3456JKL"}
        )
        self.assertEqual(result["5CD9012GHI"]["status"], "DISABLED")
        self.assertEqual(
            result["5CD9012GHI"]["org_unit_path"], "/Devices/Inactive"
        )
        self.assertEqual(
            result["5CD3456JKL"]["annotated_user"], "asmith@example.com"
        )

    def test_missing_keys_default_to_empty_string_not_a_crash(self):
        # A device entry that is missing one of the sub-keys this tool
        # normally asks for (e.g. a stripped-down fields= list, or a future
        # GAM version that renames/omits something) must not raise - it
        # should come back as "" for that field, same as .get(key, "") does.
        sparse_json = '{"serialNumber": "ZZZ999"}'
        result = {d["serial"]: d for d in device_lookup.parse_devices(sparse_json)[0]}
        entry = result["ZZZ999"]
        self.assertEqual(entry["status"], "")
        self.assertEqual(entry["org_unit_path"], "")
        self.assertEqual(entry["annotated_asset_id"], "")
        self.assertEqual(entry["annotated_location"], "")
        self.assertEqual(entry["annotated_user"], "")

    def test_null_serial_number_is_dropped_not_stored_as_literal_none(self):
        # Regression test for a code-review finding: entry.get("serialNumber",
        # "") only falls back to "" when the key is ABSENT. A line with a
        # literal "serialNumber": null (valid JSON; gam has not been observed
        # to actually produce this, but nothing guarantees it never will) makes
        # .get() return None instead, and the old str(None) code path turned
        # that into the literal text "NONE" after .upper() - a phantom device
        # key that would have sailed right past the "if not serial: continue"
        # guard, since "NONE" is a non-empty, truthy string. Also proves a
        # good line elsewhere in the same NDJSON block is unaffected - the
        # null-serial line is simply dropped, not treated as a parse failure.
        ndjson_with_null_serial = (
            '{"serialNumber": null, "status": "ACTIVE"}\n'
            '{"serialNumber": "ZZZ999", "status": "DISABLED"}'
        )
        result = {d["serial"]: d for d in device_lookup.parse_devices(ndjson_with_null_serial)[0]}
        self.assertNotIn("NONE", result)
        self.assertEqual(set(result.keys()), {"ZZZ999"})

    def test_the_device_id_is_kept(self):
        # The action is sent by this ID (see gam_runner.build_csv_action_args).
        device = device_lookup.parse_devices(SAMPLE_SINGLE_DEVICE_JSON)[0][0]
        self.assertEqual(device["device_id"], "8b1e6a5e-10a8-46b1-9cb0-1a620c76d0b5")

    def test_one_damaged_line_keeps_the_others_and_is_counted(self):
        devices, unreadable = device_lookup.parse_devices(SAMPLE_MULTI_DEVICE_JSON_WITH_ONE_BAD_LINE)
        self.assertEqual([d["serial"] for d in devices], ["5CD5678DEF", "5CD3456JKL"])
        self.assertEqual(unreadable, 1)

    def test_no_text_means_no_device_matched(self):
        for nothing in ("", "\n \n", None):
            self.assertEqual(device_lookup.parse_devices(nothing), ([], 0))

    def test_lines_that_are_not_devices_are_counted(self):
        text = 'ERROR: something\n42\n["5CD1234ABC"]\n{"status": "ACTIVE"}\n'
        self.assertEqual(device_lookup.parse_devices(text), ([], 4))

    def test_action_target_status_mapping(self):
        # GamCommands.txt:2468-2478 - disable/reenable are the only two
        # actions this tool uses; their resulting status values are
        # DISABLED (disable) and ACTIVE (reenable) per the CrOSFieldName
        # status enum.
        self.assertEqual(device_lookup.ACTION_TARGET_STATUS["disable"], "DISABLED")
        self.assertEqual(device_lookup.ACTION_TARGET_STATUS["reenable"], "ACTIVE")


if __name__ == "__main__":
    unittest.main()
