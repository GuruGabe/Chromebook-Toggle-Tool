# tests/test_folder_safety.py
# ASCII only. folder_safety.py: which folders people other than
# administrators can change. Synthetic permissions (SDDL text, as Windows
# reports it) on every system; on Windows also a real folder made in the
# profile, opened to Authenticated Users with icacls and secured again with
# the commands the app shows (with the person running the test in place of
# Administrators - the test is not run as administrator).
import getpass
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest

from chromebook_toggle import folder_safety as fs

# Real permissions seen on a Windows 11 computer (12-14-2026).
GAM7 = ("O:BAD:(A;OICIID;FA;;;BA)(A;OICIID;FA;;;SY)(A;OICIID;0x1200a9;;;BU)"
        "(A;ID;0x1301bf;;;AU)(A;OICIIOID;SDGXGWGR;;;AU)")
GAM7_EXE = "O:BAD:(A;ID;FA;;;BA)(A;ID;FA;;;SY)(A;ID;0x1200a9;;;BU)(A;ID;0x1301bf;;;AU)"
PF = ("O:BAD:PAI(A;;0x1301bf;;;SY)(A;OICIIO;GA;;;SY)(A;;0x1301bf;;;BA)(A;OICIIO;GA;;;BA)"
      "(A;;0x1200a9;;;BU)(A;OICIIO;GXGR;;;BU)(A;OICIIO;GA;;;CO)(A;;0x1200a9;;;AC)")
PF_APP = ("O:BAD:AI(A;ID;FA;;;SY)(A;OICIIOID;GA;;;SY)(A;ID;FA;;;BA)(A;OICIIOID;GA;;;BA)"
          "(A;ID;0x1200a9;;;BU)(A;OICIIOID;GXGR;;;BU)(A;OICIIOID;GA;;;CO)")
MINE = ("O:S-1-5-21-1-2-3-1001D:(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)"
        "(A;OICIID;FA;;;S-1-5-21-1-2-3-1001)")


def fake(table):
    return lambda path: table.get(fs.key(path), "")


class TestRules(unittest.TestCase):
    def test_rights(self):
        self.assertTrue(fs.rights_mask("0x1301bf") & fs.DELETE)
        self.assertEqual(fs.rights_mask("0x1200a9") & fs.CHANGE_MASK, 0)
        self.assertTrue(fs.rights_mask("SDGXGWGR") & fs.GENERIC_WRITE)
        self.assertEqual(fs.rights_mask("GXGR") & fs.CHANGE_MASK, 0)
        self.assertEqual(fs.rights_mask("0xZZ"), 0)

    def test_groups(self):
        self.assertEqual(fs.broad_group("AU"), "Authenticated Users")
        self.assertEqual(fs.broad_group("S-1-5-21-1-2-3-513"), "Domain Users")
        for not_others in ("BA", "SY", "CO", "S-1-5-21-1-2-3-1001", "S-1-5-21-1-2-3-512"):
            self.assertEqual(fs.broad_group(not_others), "", not_others)

    def test_real_permissions(self):
        self.assertEqual(fs.risky_groups(GAM7, fs.CHANGE_MASK), ["Authenticated Users"])
        self.assertEqual(fs.risky_groups(PF, fs.CHANGE_MASK), [])
        self.assertEqual(fs.risky_groups(PF_APP, fs.CHANGE_MASK), [])
        self.assertEqual(fs.risky_groups(MINE, fs.CHANGE_MASK), [])

    def test_deny_and_read_only_entries_are_not_findings(self):
        self.assertEqual(fs.risky_groups("D:(D;;FA;;;AU)(A;;0x1200a9;;;AU)", fs.CHANGE_MASK), [])

    def test_folder_above_counts_only_its_own_entry(self):
        self.assertEqual(fs.risky_groups("D:(A;OICIIO;GW;;;WD)", fs.ABOVE_MASK, False), [])
        self.assertEqual(fs.risky_groups("D:(A;;LC;;;AU)", fs.ABOVE_MASK, False), [])

    def test_check_finds_the_folder_to_secure(self):
        table = {fs.key("C:\\GAM7"): GAM7, fs.key("C:\\GAM7\\App"): GAM7,
                 fs.key("C:\\GAM7\\App\\App.exe"): GAM7_EXE}
        found = fs.check("App", "C:\\GAM7\\App", "C:\\GAM7\\App\\App.exe", read=fake(table))
        self.assertEqual(found["groups"], ["Authenticated Users"])
        self.assertEqual(found["secure"], "C:\\GAM7")
        self.assertEqual(found["sids"], ["S-1-5-11"])

    def test_check_program_files_is_safe(self):
        table = {fs.key("C:\\Program Files"): PF, fs.key("C:\\Program Files\\App"): PF_APP,
                 fs.key("C:\\Program Files\\App\\App.exe"): PF_APP}
        self.assertIsNone(fs.check("App", "C:\\Program Files\\App",
                                   "C:\\Program Files\\App\\App.exe", read=fake(table)))

    def test_errors_mean_no_finding(self):
        self.assertIsNone(fs.check("App", "C:\\nowhere", read=fake({})))
        self.assertIsNone(fs.check("App", "C:\\x", read=lambda path: 1 / 0))

    def test_commands(self):
        cmds = fs.secure_commands("C:\\GAM7")
        self.assertEqual(cmds[0], 'icacls "C:\\GAM7" /setowner *S-1-5-32-544 /T /C')
        self.assertEqual(cmds[-1], 'icacls "C:\\GAM7\\*" /reset /T /C')
        self.assertEqual(len(cmds), 5)

    def test_one_folder_two_programs_commands_once(self):
        a = {"label": "GAM", "folder": "C:\\GAM7", "program": "C:\\GAM7\\gam.exe",
             "groups": ["Authenticated Users"], "sids": ["S-1-5-11"], "where": "C:\\GAM7",
             "secure": "C:\\GAM7"}
        b = dict(a, label="App", folder="C:\\GAM7\\App", program="C:\\GAM7\\App\\App.exe")
        self.assertEqual(fs.all_commands([a, b]).count("/setowner"), 1)
        self.assertIn("covers it too", fs.fix_text("App", [a, b], {}))
        text = fs.fix_text("App", [a, b], {})
        self.assertTrue(all(ord(ch) < 128 for ch in text))


@unittest.skipUnless(os.name == "nt", "real permissions: Windows only")
class TestRealFolder(unittest.TestCase):
    def test_open_then_secured(self):
        icacls = os.path.join(os.environ["SystemRoot"], "System32", "icacls.exe")
        root = tempfile.mkdtemp(prefix="cbt_fs_", dir=os.path.expanduser("~"))
        try:
            outer = os.path.join(root, "Outer")
            app = os.path.join(outer, "App")
            os.makedirs(app)
            exe = os.path.join(app, "App.exe")
            open(exe, "w").close()
            self.assertIsNone(fs.check("App", app, exe), "a new folder in the profile is safe")
            subprocess.run([icacls, outer, "/grant", "*S-1-5-11:(OI)(CI)M"], capture_output=True, check=True)
            found = fs.check("App", app, exe)
            self.assertIsNotNone(found)
            self.assertIn("Authenticated Users", found["groups"])
            self.assertEqual(fs.key(found["secure"]), fs.key(outer))
            me = os.environ.get("USERDOMAIN", "") + "\\" + getpass.getuser()
            for line in fs.secure_commands(outer, found["sids"])[1:]:    # not /setowner (admin)
                argv = [icacls] + [a.replace("*S-1-5-32-544:", me + ":")
                                   for a in shlex.split(line, posix=False)[1:]]
                argv = [a[1:-1] if a.startswith('"') and a.endswith('"') else a for a in argv]
                self.assertEqual(subprocess.run(argv, capture_output=True).returncode, 0, line)
            self.assertIsNone(fs.check("App", app, exe), "no finding after securing")
        finally:
            subprocess.run([icacls, root, "/reset", "/T", "/C", "/Q"], capture_output=True)
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
