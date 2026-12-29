# chromebook_toggle/serials.py
#
# Script:   serials.py
# Author:   Gabriel Clifton (built with Claude). Originally created for a K-12 Google Workspace and generalized for public sharing.
# Created:  08-07-2026
# Modified: 12-29-2026
# Version:  1.1
#
# Purpose:
#   Turns each of the tool's three input modes into the same shape: a
#   deduped, order-preserving list of upper-cased serial numbers. Also
#   writes the temporary one-column CSV file the action runs from.
#
# Notes:
#   Files AND Google Sheets are read here, by the same code (new in 1.8: a
#   sheet arrives as CSV text through GAM). The heading is matched whatever its
#   capitals, and files saved by Excel in its older formats are understood.
#
#   read_csv_serials() raises ValueError (never a raw OSError/traceback)
#   for every input-file problem it can hit: missing file, unreadable file,
#   no header row at all, or a header row present but missing a
#   Serial/SerialNumber column. This matches the "never let a script
#   silently fail" rule - the GUI (a later task) can catch ValueError and
#   show the IT admin one clear message regardless of which of these went
#   wrong.
#
#   write_temp_serial_csv() raises ValueError the same way if a serial in
#   the list cannot be written to the ascii-encoded temp file (e.g. a
#   smart quote or accented character that slipped past the upstream
#   normalization functions), and cleans up the partially-written temp
#   file before raising so a failed write never leaves a stray file under
#   %TEMP%. This matters because, per the plan's GUI design (a later
#   task), this function is called on a background thread with no
#   exception handling around the call site - an uncaught exception here
#   would die silently while the GUI is stuck on a "Working..." screen.

import codecs
import csv
import io
import os
import re
import tempfile

# Both header spellings this tool will recognize as "the serial number
# column", compared case-insensitively against each CSV's actual header
# row. Kept as a module-level tuple (not hardcoded inline) so a future task
# can extend accepted spellings in one place if needed.
_SERIAL_HEADER_NAMES = ("serial", "serialnumber", "serialno")

# What the first dropdown choice in the GUI means: "work out which column holds
# the serial numbers". Spelled once here so the GUI and the tests agree.
AUTO_COLUMN = "(detect automatically)"


def _normalize_header(name):
    # "Serial Number", "serial_number", " SerialNumber " and "serialNumber" all
    # become "serialnumber": lower case, with spaces, underscores and other
    # punctuation removed. GAM's own download header is serialNumber.
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def pick_serial_column(headers, preferred=""):
    # Which of these header names holds the serial numbers? The 'preferred'
    # name (for example the serial_column setting) wins when it is present
    # exactly or ignoring case/spacing; otherwise the first header that looks
    # like "Serial" / "SerialNumber". Returns "" when nothing fits.
    wanted = _normalize_header(preferred)
    if wanted:
        for name in headers:
            if name.strip() == preferred.strip():
                return name
        for name in headers:
            if _normalize_header(name) == wanted:
                return name
    for name in headers:
        if _normalize_header(name) in _SERIAL_HEADER_NAMES:
            return name
    return ""


def _unique(values):
    # Trims, capitalizes and removes repeats, keeping the first place of each.
    return list(dict.fromkeys(value.strip().upper() for value in values if value.strip()))


def parse_multiline_serials(text):
    # Typed or pasted serials: one per line, or separated by commas, semicolons,
    # tabs or spaces (a row copied out of a spreadsheet or an email). A serial
    # number never contains any of those.
    return _unique(re.split(r"[\s,;]+", text))


def _file_text(csv_path):
    # The text of a CSV file. Excel writes several kinds: "CSV UTF-8" starts with
    # a mark, "Unicode Text" is UTF-16, and plain "CSV" uses the PC's own code
    # page. The last one cannot fail, so it is the final choice.
    try:
        with open(csv_path, "rb") as handle:
            data = handle.read()
    except OSError as open_error:
        raise ValueError("Could not open CSV file '{0}': {1}".format(csv_path, open_error)) from open_error
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _rows(text, source):
    # The rows of CSV text, the heading row first. Excel uses semicolons in some
    # countries and tabs in "Unicode Text"; whichever separator the heading row
    # has most of is the one used. source is what error messages call the text.
    first_line = next((line for line in text.splitlines() if line.strip()), "")
    separator = max(",;\t", key=first_line.count)
    try:
        rows = [row for row in csv.reader(io.StringIO(text), delimiter=separator) if any(row)]
    except csv.Error as read_error:
        raise ValueError("Could not read {0}: {1}".format(source, read_error)) from read_error
    if not rows:
        raise ValueError("{0} has no header row".format(source))
    return rows


def headers_in_text(text, source):
    # The column headings, for the list a person picks from.
    return [name.strip() for name in _rows(text, source)[0] if name.strip()]


def _serial_cells(text, source, column):
    # One column of CSV text, a cell for each row that has something in it.
    # Raises ValueError when there is no such column. column is a heading, or None
    # (or AUTO_COLUMN) to find the serial number column by its name.
    rows = _rows(text, source)
    headings = [name.strip() for name in rows[0]]
    listed = ", ".join(name for name in headings if name)
    if column and column.strip() and column != AUTO_COLUMN:
        chosen = pick_serial_column(headings, column)
        if _normalize_header(chosen) != _normalize_header(column) or not chosen:
            # pick_serial_column falls back to any serial-like heading. That is
            # right for a guess, not for a column a person asked for by name.
            raise ValueError("{0} has no column named '{1}'. Its columns are: {2}".format(
                source, column.strip(), listed))
    else:
        chosen = pick_serial_column(headings)
        if not chosen:
            raise ValueError(
                '{0} must have a "Serial" or "SerialNumber" column header (or choose the '
                "column that holds the serial numbers). Its columns are: {1}".format(source, listed))
    place = headings.index(chosen)
    # A short row (its last cells are empty) has no value there.
    return [row[place].strip() if len(row) > place else ""
            for row in rows[1:] if any(cell.strip() for cell in row)]


def serials_in_text(text, source, column=None):
    # The serial numbers in one column of CSV text (see _serial_cells).
    return _unique(_serial_cells(text, source, column))


def row_note(text, source, column=None):
    # What a person should know about rows that do not become a device of their
    # own: "" or one line for the review screen. Without it a list of 30 devices
    # with 2 empty serial numbers simply shows 28.
    cells = _serial_cells(text, source, column)
    empty = sum(1 for cell in cells if not cell)
    repeats = len(cells) - empty - len(_unique(cells))
    parts = []
    if empty:
        parts.append("%d row(s) have no serial number, so those devices are NOT in this list" % empty)
    if repeats:
        parts.append("%d row(s) repeat a serial number and are listed once" % repeats)
    return "%s: %s." % (source, "; ".join(parts)) if parts else ""


def _file_label(csv_path):
    # What error messages call a file.
    return "CSV file '{0}'".format(csv_path)


def read_csv_headers(csv_path):
    # The headings of a file, for the "Serial column" list.
    return headers_in_text(_file_text(csv_path), _file_label(csv_path))


def read_csv_serials(csv_path, column=None):
    # The serial numbers in a file. ValueError for anything that is wrong.
    return serials_in_text(_file_text(csv_path), _file_label(csv_path), column)


def csv_row_note(csv_path, column=None):
    # row_note() for a file. Call it after read_csv_serials() worked.
    return row_note(_file_text(csv_path), "The CSV file", column)


def write_temp_serial_csv(serial_list, heading="Serial"):
    try:
        # delete=False because the caller (the gam subprocess, wired up in
        # a later task) needs to open this file by path after we close it
        # here; the caller is responsible for deleting it once the gam
        # command has finished running.
        temp_file = tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".csv",
            prefix="chromebook_toggle_",
            delete=False,
            newline="",
            encoding="ascii",
        )
    except OSError as create_error:
        # Covers the temp directory being unwritable/full - unlikely on a
        # normal district PC, but a clear message beats a raw traceback if
        # it ever happens (e.g. a locked-down TEMP folder via GPO).
        raise ValueError(
            "Could not create a temporary CSV file: {0}".format(create_error)
        ) from create_error

    try:
        writer = csv.writer(temp_file)
        # Same header GAM expects on the CSV/Sheet-mode path, so Individual
        # -entry mode can be handed to the identical gam batch-csv command
        # (wired up in a later task) without any special-casing.
        writer.writerow([heading])
        for serial in serial_list:
            # The file was opened with encoding="ascii" (see below), so
            # writerow() raises UnicodeEncodeError the moment it hits a
            # non-ASCII character. This is genuinely reachable in
            # practice: parse_multiline_serials() only strips/uppercases
            # (it does not filter to ASCII), so a serial pasted from Word/
            # Outlook/a scanned inventory sheet can carry a smart quote or
            # accented character straight through; read_csv_serials()
            # opens with utf-8-sig too, so a hand-edited or garbled CSV's
            # Serial column can carry non-ASCII bytes through untouched as
            # well. Per the plan's GUI design (a later task), this
            # function runs on a background thread with no exception
            # handling around the call site - an uncaught exception here
            # would die silently while the GUI sits on a "Working..."
            # screen forever, which is exactly the "never let a script
            # silently fail" rule this module's docstring promises to
            # uphold.
            writer.writerow([serial])
    except UnicodeError as write_error:
        # Close the handle before removing it - on Windows, os.remove()
        # fails with PermissionError on a file that is still open.
        temp_file.close()
        # Do not leave a partially-written temp CSV orphaned under
        # %TEMP% just because one serial in the list was bad; clean up
        # before reporting the failure. exist_ok-style tolerance is not
        # needed here since the file was just created by this same
        # function and is not shared with any other process yet.
        os.remove(temp_file.name)
        # Re-raise as ValueError, naming the specific offending serial,
        # matching the pattern already established in config.py's
        # save_settings() for its own ascii-encoded write.
        raise ValueError(
            "Could not write serial '{0}' to temporary CSV file - it "
            "contains a non-ASCII character: {1}".format(serial, write_error)
        ) from write_error
    finally:
        # Always close, even if writing raised partway through, so the
        # temp file handle is not leaked. Closing an already-closed file
        # (the UnicodeError branch above already closed it) is a no-op,
        # not an error.
        temp_file.close()

    return temp_file.name
