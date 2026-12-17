# tests/test_folder_check.py
# ASCII only. folder_check.py (what the folder warning checks and says) and
# the per-person choices it keeps in state.ini (state.py). No window, no
# real permissions (tests/test_folder_safety.py does those).
import os
import tempfile
import unittest

from chromebook_toggle import folder_check, folder_safety, state, version

OPEN_GAM = {"label": "GAM", "folder": "C:\\GAM7", "program": "C:\\GAM7\\gam.exe",
            "groups": ["Authenticated Users"], "sids": ["S-1-5-11"], "where": "C:\\GAM7",
            "secure": "C:\\GAM7"}


class TestTargets(unittest.TestCase):
    def test_built_app_and_gam(self):
        t = folder_check.targets({"gam_path": "C:\\GAM7\\gam.exe"}, "C:\\Apps\\CT", frozen=True,
                                 executable="C:\\Apps\\CT\\ChromebookToggle.exe",
                                 isfile=lambda p: True)
        self.assertEqual(t[0][0], version.APP_NAME)
        self.assertTrue(t[0][2].endswith("ChromebookToggle.exe"))
        self.assertEqual(t[1], ("GAM", "C:\\GAM7", "C:\\GAM7\\gam.exe"))

    def test_from_source_uses_the_script(self):
        t = folder_check.targets({"gam_path": ""}, "C:\\src", frozen=False,
                                 script="C:\\src\\ChromebookToggle.py")
        self.assertEqual(len(t), 1)
        self.assertTrue(t[0][2].endswith("ChromebookToggle.py"))

    def test_missing_or_relative_gam_is_skipped(self):
        for gam in ("gam.exe", "C:\\nope\\gam.exe"):
            t = folder_check.targets({"gam_path": gam}, "C:\\x", frozen=True,
                                     executable="C:\\x\\a.exe", isfile=lambda p: False)
            self.assertEqual(len(t), 1, gam)

    def test_check_all(self):
        found = folder_check.check_all([("A", "C:\\a", ""), ("GAM", "C:\\GAM7", "")],
                                       check=lambda label, folder, program: OPEN_GAM if label == "GAM" else None)
        self.assertEqual(found, [OPEN_GAM])


class TestWhatIsShown(unittest.TestCase):
    def test_off_shows_nothing(self):
        self.assertEqual(folder_check.to_show([OPEN_GAM], False, []), [])

    def test_remembered_folder_is_quiet_but_a_new_one_warns(self):
        ignored = folder_check.add_ignored([], [OPEN_GAM])
        self.assertEqual(ignored, [folder_safety.key("C:\\GAM7")])
        self.assertEqual(folder_check.to_show([OPEN_GAM], True, ignored), [])
        other = dict(OPEN_GAM, folder="D:\\Tools")
        self.assertEqual(folder_check.to_show([OPEN_GAM, other], True, ignored), [other])
        self.assertEqual(folder_check.add_ignored(ignored, [OPEN_GAM]), ignored)    # once
        self.assertEqual(folder_check.remove_ignored(ignored, [OPEN_GAM]), [])

    def test_summary_mentions_settings_ini(self):
        text = folder_check.summary_text([OPEN_GAM])
        self.assertIn("settings.ini", text)
        self.assertIn("C:\\GAM7", text)


class TestFixText(unittest.TestCase):
    def app(self, folder="C:\\GAM7\\CT"):
        return dict(OPEN_GAM, label=version.APP_NAME, folder=folder,
                    program=folder + "\\ChromebookToggle.exe")

    def test_gam7_note(self):
        text = folder_check.fix_text([OPEN_GAM], False, "C:\\src")
        self.assertIn("#2091", text)
        self.assertIn("gam_path", text)
        self.assertIn("icacls", text)
        self.assertTrue(all(ord(ch) < 128 for ch in text))

    def test_gam_elsewhere_move_it(self):
        other = dict(OPEN_GAM, folder="D:\\Tools", program="D:\\Tools\\gam.exe", secure="D:\\Tools")
        text = folder_check.fix_text([other], False, "C:\\src")
        self.assertNotIn("#2091", text)
        self.assertIn("C:\\Program Files\\GAM7", text)

    def test_portable_copy_download_setup(self):
        text = folder_check.fix_text([self.app()], True, "C:\\GAM7\\CT", registry=None, app_version="1.7")
        self.assertIn("ChromebookToggle-1.7-Setup.exe", text)
        self.assertIn("C:\\Program Files\\ChromebookToggle", text)

    def test_installed_elsewhere_use_that_copy(self):
        text = folder_check.fix_text([self.app()], True, "C:\\GAM7\\CT",
                                     registry={"location": "C:\\Program Files\\ChromebookToggle"})
        self.assertIn("already installed in C:\\Program Files\\ChromebookToggle", text)

    def test_from_source_no_setup_advice(self):
        text = folder_check.fix_text([self.app()], False, "C:\\GAM7\\CT")
        self.assertNotIn("Setup.exe from", text)


class TestStatePrefs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cbt_state_")
        self.path = os.path.join(self.dir, "state.ini")

    def test_defaults_on_and_nothing_remembered(self):
        self.assertEqual(state.load_folder_prefs(self.path), (True, []))

    def test_round_trip_keeps_the_update_check(self):
        self.assertTrue(state.save_last_check(self.path, when=1234))
        folders = ["c:\\gam7", "d:\\100%done", "c:\\users\\jos\u00e9\\app"]
        self.assertTrue(state.save_folder_prefs(self.path, False, folders))
        self.assertEqual(state.load_folder_prefs(self.path), (False, folders))
        self.assertEqual(state.load_last_check(self.path), 1234)
        self.assertTrue(state.save_last_check(self.path, when=5678))
        self.assertEqual(state.load_folder_prefs(self.path), (False, folders))

    def test_an_old_ascii_file_still_reads(self):
        with open(self.path, "w", encoding="ascii") as handle:
            handle.write("[State]\nlast_update_check = 42\n")
        self.assertEqual(state.load_last_check(self.path), 42)
        self.assertEqual(state.load_folder_prefs(self.path), (True, []))

    def test_only_a_clear_false_turns_it_off(self):
        with open(self.path, "w", encoding="ascii") as handle:
            handle.write("[State]\nfolder_warning = maybe\n")
        self.assertEqual(state.load_folder_prefs(self.path)[0], True)

    def test_unwritable_reports_false(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        self.assertFalse(state.save_folder_prefs(os.path.join(blocker, "state.ini"), True, []))


if __name__ == "__main__":
    unittest.main()
