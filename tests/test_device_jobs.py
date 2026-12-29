# tests/test_device_jobs.py
# ASCII only. Tests device_jobs.py: looking serials up, running an action on
# exactly the reviewed devices, and reading a Google Sheet. A small stand-in for
# GAM answers from a made-up fleet the way the real one does - including the
# part that matters most: a serial number matches every device whose serial
# STARTS with it. No real gam.exe is ever run.
import csv
import json
import subprocess
import unittest
from unittest import mock

from chromebook_toggle import device_jobs, gam_runner, workflow


class FakeGam:
    # fleet: list of [device_id, serial, status].
    def __init__(self, fleet):
        self.fleet = [list(device) for device in fleet]
        self.calls = []
        self.acted_on = []
        # Tests set these to make GAM misbehave.
        self.fail_lookup_with = {}      # serial -> an exception or an error text
        self.action_outcome = None      # called after each action batch
        self.sheet = None               # (returncode, stdout, stderr)

    def __call__(self, gam_path, args, timeout_seconds=180):
        self.calls.append((args, timeout_seconds))
        if args[:2] == ["info", "cros"]:
            return self._info(args)
        if args[0] == "csv":
            return self._action(args)
        return subprocess.CompletedProcess(args, *self.sheet)

    def _info(self, args):
        if args[2] == "cros_sn":
            asked = args[3].split(",")
            for serial, trouble in self.fail_lookup_with.items():
                if serial in asked:
                    if isinstance(trouble, Exception):
                        raise trouble
                    return subprocess.CompletedProcess(args, 50, "", trouble)
            hits = [d for one in asked for d in self.fleet if d[1].startswith(one)]
            code = 0                    # GAM ends with 0 even when nothing matches
        else:
            asked = args[2].split(",")
            hits = [d for one in asked for d in self.fleet if d[0] == one]
            code = 0 if len(hits) == len(asked) else 50
        text = "".join(json.dumps({"deviceId": d[0], "serialNumber": d[1], "status": d[2],
                                   "orgUnitPath": "/Test", "annotatedUser": "user@example.com"}) + "\n" for d in hits)
        return subprocess.CompletedProcess(args, code, text, "Does not exist" if code else "")

    def _action(self, args):
        assert args[2:6] == ["gam", "update", "cros", "~DeviceId"], args
        with open(args[1], newline="", encoding="ascii") as handle:
            ids = [row["DeviceId"] for row in csv.DictReader(handle)]
        self.acted_on.append(ids)
        new = {"disable": "DISABLED", "reenable": "ACTIVE"}.get(args[7], "DEPROVISIONED")
        for device in self.fleet:
            if device[0] in ids:
                device[2] = new
        if self.action_outcome:
            return self.action_outcome(args, ids)
        return subprocess.CompletedProcess(args, 0, "", "")


class Base(unittest.TestCase):
    def gam(self, fleet):
        fake = FakeGam(fleet)
        patcher = mock.patch.object(gam_runner, "run_gam", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def review(self, serials, action="disable"):
        found = device_jobs.look_up("gam", serials)
        return workflow.build_review(serials, found.devices, action, found.problems)

    def act(self, rows, action="disable", **kwargs):
        after, warnings = device_jobs.run_action("gam", rows, action, sleep=lambda seconds: None, **kwargs)
        return workflow.build_results(rows, after, action), warnings


class TestExactDevices(Base):

    def test_a_cut_off_serial_never_changes_the_devices_it_matches(self):
        # The reason this module exists: GAM answers "5CD123" with both devices.
        fake = self.gam([["id1", "5CD1234AAA", "ACTIVE"], ["id2", "5CD1235BBB", "ACTIVE"]])
        rows = self.review(["5CD123"])
        self.assertFalse(rows[0].will_process)
        self.assertIn("cut off? 2 serial(s) start with it", rows[0].skip_reason)
        self.act(rows)
        self.assertEqual(fake.acted_on, [])

    def test_a_serial_number_excel_turned_into_a_number_is_explained(self):
        fake = self.gam([["id1", "123456789012", "ACTIVE"]])
        for value in ("1.23457E+11", "5E+12345"):
            rows = self.review([value])
            self.assertFalse(rows[0].will_process)
            self.assertIn("Excel", rows[0].skip_reason)
        self.assertEqual(device_jobs.serial_problem("5E12345"), "")     # a real one
        self.assertEqual(fake.acted_on, [])

    def test_a_serial_that_begins_another_serial_changes_only_itself(self):
        # Both are real, complete serials; one happens to start the other.
        fake = self.gam([["id1", "ABC123", "ACTIVE"], ["id2", "ABC1234", "ACTIVE"]])
        results, _warnings = self.act(self.review(["ABC123"]))
        self.assertEqual(fake.acted_on, [["id1"]])
        self.assertEqual([(r.serial, r.success) for r in results], [("ABC123", True)])
        self.assertEqual(fake.fleet[1][2], "ACTIVE")

    def test_two_live_devices_with_one_serial_are_left_alone(self):
        self.gam([["id1", "ABC123", "ACTIVE"], ["id2", "ABC123", "DISABLED"]])
        row = self.review(["ABC123"])[0]
        self.assertFalse(row.will_process)
        self.assertIn("2 devices have this serial number", row.skip_reason)

    def test_an_old_deprovisioned_record_does_not_hide_the_live_one(self):
        self.gam([["old", "ABC123", "DEPROVISIONED"], ["new", "ABC123", "ACTIVE"]])
        row = self.review(["ABC123"])[0]
        self.assertTrue(row.will_process)
        self.assertEqual(row.device_id, "new")

    def test_the_review_row_says_whose_device_it_is(self):
        self.gam([["id1", "ABC123", "ACTIVE"]])
        row = self.review(["ABC123"])[0]
        self.assertEqual((row.user, row.org_unit), ("user@example.com", "/Test"))


class TestLookUp(Base):

    def test_a_list_with_nothing_found_is_not_an_error(self):
        # GAM prints nothing and ends with 0; 1.7 called that unreadable output.
        self.gam([])
        found = device_jobs.look_up("gam", ["NOTREAL1"])
        self.assertEqual((found.devices, found.problems, found.warnings), ({}, {}, []))

    def test_values_that_cannot_be_serials_are_not_sent_to_gam(self):
        # "ABC" would match a large part of a fleet; a comma or space would be
        # read as two serials.
        fake = self.gam([["id1", "ABC123", "ACTIVE"]])
        found = device_jobs.look_up("gam", ["ABC", "TWO WORDS", "A,B12345", "", "S" + chr(0xE9) + "RIAL"])
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(found.problems), 5)

    def test_a_long_list_goes_in_batches_and_reports_progress(self):
        fleet = [["id%d" % n, "SER%05d" % n, "ACTIVE"] for n in range(130)]
        fake = self.gam(fleet)
        seen = []
        found = device_jobs.look_up("gam", [d[1] for d in fleet], lambda done, total: seen.append((done, total)))
        self.assertEqual(len(found.devices), 130)
        self.assertEqual([len(args[3].split(",")) for args, _limit in fake.calls].count(40), 3)
        self.assertEqual(seen, [(40, 130), (80, 130), (120, 130), (130, 130)])

    def test_one_failed_batch_does_not_lose_the_others(self):
        fleet = [["id%d" % n, "SER%05d" % n, "ACTIVE"] for n in range(100)]
        fake = self.gam(fleet)
        fake.fail_lookup_with["SER00050"] = subprocess.TimeoutExpired("gam", 180)
        found = device_jobs.look_up("gam", [d[1] for d in fleet])
        self.assertEqual(len(found.devices), 60)
        # The failed ones are not called "not found": that would be a guess.
        self.assertIn("Could not be looked up", found.problems["SER00050"])
        self.assertEqual(len(found.problems), 40)
        self.assertEqual(len(found.warnings), 1)

    def test_a_sign_in_problem_stops_after_the_first_batch(self):
        fake = self.gam([])
        fake.fail_lookup_with["SER00000"] = "ERROR: Authentication token is invalid"
        found = device_jobs.look_up("gam", ["SER%05d" % n for n in range(200)])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(found.devices, {})
        self.assertIn("Authentication token", found.warnings[0])
        self.assertEqual(len(found.problems), 200)

    def test_a_damaged_line_keeps_the_good_ones_and_is_reported(self):
        good = json.dumps({"serialNumber": "ABC123", "deviceId": "id1", "status": "ACTIVE"})
        answer = subprocess.CompletedProcess([], 0, good + "\n{broken\n", "")
        with mock.patch.object(gam_runner, "run_gam", return_value=answer):
            found = device_jobs.look_up("gam", ["ABC123", "DEF456"])
        self.assertEqual(list(found.devices), ["ABC123"])
        self.assertIn("Could not be looked up", found.problems["DEF456"])
        self.assertTrue(any("could not be read" in text for text in found.warnings))


class TestInParallel(unittest.TestCase):

    def test_answers_keep_their_order_and_the_threads_never_hold_the_program_open(self):
        import threading
        import time
        daemons = []

        def slow_first(number):
            daemons.append(threading.current_thread().daemon)
            time.sleep(0.05 if number == 0 else 0)
            return number * 10
        self.assertEqual(list(device_jobs._in_parallel(slow_first, list(range(7)), 3)), [0, 10, 20, 30, 40, 50, 60])
        self.assertEqual(daemons, [True] * 7)
        self.assertEqual(list(device_jobs._in_parallel(slow_first, [], 3)), [])


class TestRunAction(Base):

    def fleet(self, count):
        return [["id%d" % n, "SER%05d" % n, "ACTIVE"] for n in range(count)]

    def test_only_the_devices_marked_yes_are_sent(self):
        fake = self.gam([["id1", "AAA111", "ACTIVE"], ["id2", "BBB222", "DISABLED"], ["id3", "CCC333", "DEPROVISIONED"]])
        results, warnings = self.act(self.review(["AAA111", "BBB222", "CCC333", "GONE99"]))
        self.assertEqual(fake.acted_on, [["id1"]])
        self.assertEqual([workflow.result_word(r) for r in results], ["SUCCESS"])
        self.assertEqual(warnings, [])

    def test_a_long_list_goes_in_batches_with_a_time_limit_that_grows(self):
        fleet = self.fleet(120)
        fake = self.gam(fleet)
        seen = []
        results, _warnings = self.act(self.review([d[1] for d in fleet]),
                                      on_progress=lambda done, total: seen.append((done, total)))
        self.assertEqual([len(ids) for ids in fake.acted_on], [50, 50, 20])
        self.assertEqual(seen, [(50, 120), (100, 120), (120, 120)])
        self.assertTrue(all(r.success for r in results))
        limits = [limit for args, limit in fake.calls if args[0] == "csv"]
        self.assertEqual(limits, [870, 870, 420])

    def test_after_a_timeout_the_devices_are_still_checked(self):
        # Up to 1.7 this went back to the first screen with no results and no
        # log, although devices had changed.
        fleet = self.fleet(60)
        fake = self.gam(fleet)

        def too_slow(args, ids):
            raise subprocess.TimeoutExpired("gam", 1)
        fake.action_outcome = too_slow
        results, warnings = self.act(self.review([d[1] for d in fleet]))
        self.assertEqual(len(fake.acted_on), 1)         # nothing more is sent
        self.assertEqual([workflow.result_word(r) for r in results],
                         ["SUCCESS"] * 50 + ["FAILED"] * 10)
        self.assertIn("did not finish in time", warnings[0])

    def test_an_error_code_does_not_stop_the_other_batches(self):
        fleet = self.fleet(60)
        fake = self.gam(fleet)
        fake.action_outcome = lambda args, ids: subprocess.CompletedProcess(args, 50, "", "one device failed")
        results, warnings = self.act(self.review([d[1] for d in fleet]))
        self.assertEqual(len(fake.acted_on), 2)
        self.assertTrue(all(r.success for r in results))
        self.assertEqual(warnings, ["one device failed"])

    def test_gams_reason_for_a_device_is_shown_with_its_serial(self):
        # GAM's real wording; it ends with code 0 although the device failed.
        fleet = self.fleet(7)
        fake = self.gam(fleet)

        def refuse(args, ids):
            for device in fake.fleet:
                device[2] = "ACTIVE"
            said = "".join("CrOS Device: %s, Disable Failed: Not allowed.\n" % one for one in ids)
            return subprocess.CompletedProcess(args, 0, said, "")
        fake.action_outcome = refuse
        results, warnings = self.act(self.review([d[1] for d in fleet]))
        self.assertEqual({workflow.result_word(r) for r in results}, {"FAILED"})
        self.assertIn("SER00000: Not allowed.", warnings[0])
        self.assertIn("... and 2 more", warnings[0])
        self.assertNotIn("SER00006", warnings[0])

    def test_a_device_that_cannot_be_checked_is_unknown_not_failed(self):
        fake = self.gam([["id1", "AAA111", "ACTIVE"], ["id2", "BBB222", "ACTIVE"]])
        rows = self.review(["AAA111", "BBB222"])

        def one_disappears(args, ids):
            del fake.fleet[1]
            return subprocess.CompletedProcess(args, 0, "", "")
        fake.action_outcome = one_disappears
        results, warnings = self.act(rows)
        self.assertEqual([workflow.result_word(r) for r in results], ["SUCCESS", "UNKNOWN"])
        self.assertIn("Checking the devices afterward had a problem", warnings[-1])

    def test_a_status_that_is_late_is_checked_a_second_time(self):
        fake = self.gam([["id1", "AAA111", "ACTIVE"]])
        rows = self.review(["AAA111"])

        def not_yet(args, ids):
            fake.fleet[0][2] = "ACTIVE"
            return subprocess.CompletedProcess(args, 0, "", "")
        fake.action_outcome = not_yet
        waits = []

        def wait(seconds):
            waits.append(seconds)
            fake.fleet[0][2] = "DISABLED"
        after, warnings = device_jobs.run_action("gam", rows, "disable", sleep=wait)
        self.assertEqual(waits, [device_jobs.RECHECK_WAIT])
        self.assertEqual(after["AAA111"]["status"], "DISABLED")
        self.assertEqual(warnings, [])

    def test_the_temporary_file_is_removed_even_after_a_timeout(self):
        import os
        fake = self.gam([["id1", "AAA111", "ACTIVE"]])
        paths = []

        def too_slow(args, ids):
            paths.append(args[1])
            raise subprocess.TimeoutExpired("gam", 1)
        fake.action_outcome = too_slow
        self.act(self.review(["AAA111"]))
        self.assertFalse(os.path.exists(paths[0]))


class TestReadSheet(Base):

    def read(self, *answer):
        self.fake = self.gam([])
        self.fake.sheet = answer
        return device_jobs.read_sheet("gam", "admin@example.com", "FILE", "7")

    def test_the_text_of_the_tab_comes_back(self):
        self.assertEqual(self.read(0, "Serial\r\nABC123\r\n", "User: ..."), ("Serial\r\nABC123\r\n", ""))
        self.assertEqual(self.fake.calls[0][0],
                         ["user", "admin@example.com", "get", "drivefile", "id:FILE", "csvsheet", "id:7", "targetname", "-"])

    def test_a_wrong_tab_says_how_to_get_the_right_address(self):
        # GAM's real message for a tab that does not exist, names replaced.
        text, error = self.read(51, "", "User: admin@example.com, Drive File: Name, Sheet ID: 7, Not Downloaded: Not Found")
        self.assertEqual(text, "")
        self.assertIn("no tab with the number 7", error)

    def test_a_sheet_that_is_not_shared_names_the_account(self):
        _text, error = self.read(50, "", "User: admin@example.com, Drive File/Folder ID: FILE, Download Failed: Does not exist")
        self.assertIn("shared with admin@example.com", error)
        self.assertIn("Does not exist", error)

    def test_an_empty_tab_is_reported(self):
        self.assertIn("empty", self.read(0, "\r\n", "")[1])


if __name__ == "__main__":
    unittest.main()
