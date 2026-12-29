# tests/test_serial_column.py
#
# The serial-number column: GAM's own download header is "serialNumber", GAM
# matches a ~Column substitution against a Sheet header EXACTLY, and the person
# can choose a different column. The GAM output samples below were captured from
# a real GAM 7.51.00 (csvtest on a local file), not invented.

import os
import tempfile
import unittest

from chromebook_toggle import config, serials

class TestSheetText(unittest.TestCase):
    # A Google Sheet arrives as CSV text and is read by the same code as a file.
    SHEET = "Asset Tag,Serial Number,Room\r\n1,aaa111,12\r\n2,,13\r\n3,AAA111,14\r\n4,bbb222,15\r\n"

    def test_the_starting_column_is_gams_own_header(self):
        self.assertEqual(config.default_settings()["serial_column"], "serialNumber")

    def test_the_heading_is_found_whatever_its_capitals_and_spaces(self):
        self.assertEqual(serials.serials_in_text(self.SHEET, "The sheet", "serialNumber"), ["AAA111", "BBB222"])
        self.assertEqual(serials.headers_in_text(self.SHEET, "The sheet"), ["Asset Tag", "Serial Number", "Room"])

    def test_a_named_column_that_is_missing_is_never_swapped_for_another(self):
        with self.assertRaises(ValueError) as caught:
            serials.serials_in_text(self.SHEET, "The sheet", "Old Serials")
        self.assertIn("The sheet has no column named 'Old Serials'", str(caught.exception))
        self.assertIn("Asset Tag, Serial Number, Room", str(caught.exception))

    def test_rows_that_are_left_out_are_counted(self):
        note = serials.row_note(self.SHEET, "The sheet")
        self.assertIn("1 row(s) have no serial number", note)        # asset tag 2
        self.assertIn("1 row(s) repeat a serial number", note)       # aaa111 and AAA111
        self.assertEqual(serials.row_note("Serial,Room\r\nA1,1\r\n,\r\n , \r\nB2\r\n", "The sheet"), "")
        self.assertIn("2 row(s) have no serial number", serials.row_note("Room,Serial\r\n1,A1\r\n2\r\n3,\r\n", "x"))

    def test_blank_text_is_an_error_not_an_empty_list(self):
        with self.assertRaises(ValueError):
            serials.serials_in_text("", "The sheet")


class TestPickSerialColumn(unittest.TestCase):
    def test_prefers_the_named_column(self):
        self.assertEqual(serials.pick_serial_column(["Asset", "Serial", "SerialNumber"], "SerialNumber"), "SerialNumber")

    def test_matches_ignoring_case_and_spacing(self):
        self.assertEqual(serials.pick_serial_column(["Serial Number", "x"], "serialNumber"), "Serial Number")
        self.assertEqual(serials.pick_serial_column(["serial_number"], ""), "serial_number")

    def test_falls_back_to_anything_serial_like(self):
        self.assertEqual(serials.pick_serial_column(["status", "SERIAL"], "nonsense"), "SERIAL")

    def test_nothing_fits(self):
        self.assertEqual(serials.pick_serial_column(["status", "orgUnitPath"], "serialNumber"), "")


class TestCsvColumn(unittest.TestCase):
    def _csv(self, text):
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        path = os.path.join(folder, "t.csv")
        with open(path, "w", newline="", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def _bytes(self, data):
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        path = os.path.join(folder, "t.csv")
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def test_files_saved_by_excel_in_its_other_formats(self):
        # Plain "CSV" in the PC's code page: 0xE9 is an accented e, which is not
        # valid UTF-8. Up to 1.7 this file could not be read at all.
        self.assertEqual(serials.read_csv_serials(self._bytes(b"Serial,User\r\nabc123,Ren\xe9e\r\n")), ["ABC123"])
        # "Unicode Text": UTF-16 with tabs.
        self.assertEqual(serials.read_csv_serials(self._bytes("Serial\tUser\r\nabc123\tx\r\n".encode("utf-16"))), ["ABC123"])
        # Semicolons, as Excel writes in some countries.
        self.assertEqual(serials.read_csv_serials(self._bytes(b"User;Serial\r\nx;abc123\r\n")), ["ABC123"])

    def test_a_short_row_is_skipped(self):
        path = self._csv("Room,Serial\n1,AAA111\n2\n\n3,BBB222\n")
        self.assertEqual(serials.read_csv_serials(path), ["AAA111", "BBB222"])

    def test_gams_own_download_header_works_automatically(self):
        path = self._csv("serialNumber,status\nabc1,ACTIVE\ndef2,ACTIVE\n")
        self.assertEqual(serials.read_csv_serials(path), ["ABC1", "DEF2"])

    def test_headers_listed_for_the_dropdown(self):
        path = self._csv("Asset Tag,Serial No,Room\n1,AAA,2\n")
        self.assertEqual(serials.read_csv_headers(path), ["Asset Tag", "Serial No", "Room"])

    def test_unusual_header_found_automatically_or_chosen(self):
        path = self._csv("Asset Tag,Serial No,Room\n1,aaa,2\n")
        self.assertEqual(serials.read_csv_serials(path), ["AAA"])           # "Serial No" is recognised
        self.assertEqual(serials.read_csv_serials(path, "Asset Tag"), ["1"])  # but the person may pick another
        self.assertEqual(serials.read_csv_serials(path, serials.AUTO_COLUMN), ["AAA"])

    def test_chosen_column_must_exist_and_error_lists_columns(self):
        path = self._csv("a,b\n1,2\n")
        with self.assertRaises(ValueError) as caught:
            serials.read_csv_serials(path, "zzz")
        self.assertIn("a, b", str(caught.exception))

    def test_no_serial_like_column_error_lists_columns(self):
        path = self._csv("a,b\n1,2\n")
        with self.assertRaises(ValueError) as caught:
            serials.read_csv_serials(path)
        self.assertIn("a, b", str(caught.exception))


class TestSettingRoundTrip(unittest.TestCase):
    def test_serial_column_setting_loads_and_blank_falls_back(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        path = os.path.join(folder, "settings.ini")
        with open(path, "w") as handle:
            handle.write("[Settings]\nserial_column = Serial Number\n")
        self.assertEqual(config.load_settings(path)["serial_column"], "Serial Number")
        with open(path, "w") as handle:
            handle.write("[Settings]\nserial_column =\n")
        self.assertEqual(config.load_settings(path)["serial_column"], "serialNumber")


if __name__ == "__main__":
    unittest.main()
