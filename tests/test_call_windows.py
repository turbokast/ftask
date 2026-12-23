"""Call windows: a ring task shows in To do only while its call time is good."""
import json
import unittest

from helpers import TempDbCase

from ftask import store as st


class NormalizeTests(unittest.TestCase):
    def test_daily_and_dated_windows(self):
        self.assertEqual(st.normalize_call_windows(["08:00-08:30", "2026-12-17 14:00-14:30"]),
                         ["08:00-08:30", "2026-12-17 14:00-14:30"])

    def test_loose_spellings_are_tidied(self):
        self.assertEqual(st.normalize_call_windows("12:00 - 13:00, 16:30-18:30"), ["12:00-13:00", "16:30-18:30"])
        self.assertEqual(st.normalize_call_windows("08.00-08.30 or 12:00-13:00"), ["08:00-08:30", "12:00-13:00"])
        self.assertEqual(st.normalize_call_windows(["10:00-12:00", "10:00-12:00"]), ["10:00-12:00"])

    def test_empty_means_always(self):
        self.assertEqual(st.normalize_call_windows(None), [])
        self.assertEqual(st.normalize_call_windows(""), [])
        self.assertEqual(st.normalize_call_windows([]), [])

    def test_bad_windows_are_refused(self):
        for bad in (["8-8.30"], ["09:00-08:00"], ["25:00-26:00"], ["2026-02-30 10:00-11:00"], ["10:00"], [5],
                    ["10:00-11:00"] * 2 + [f"0{i}:00-0{i}:30" for i in range(8)]):
            with self.assertRaises(st.ValidationError, msg=repr(bad)):
                st.normalize_call_windows(bad)


class StoreAndCliTests(TempDbCase):
    def test_add_show_update_and_clear(self):
        self.ftask("add", "--project", "Calls", "--title", "Ring A", "--kind", "call", "--key", "c/a",
                   "--call-window", "08:00-08:30", "--call-window", "2026-12-17 14:00-14:30", check=0)
        t = json.loads(self.ftask("show", "c/a", "--json", check=0).stdout)
        self.assertEqual(t["call_windows"], ["08:00-08:30", "2026-12-17 14:00-14:30"])
        self.assertIn("call times: 08:00-08:30", self.ftask("show", "c/a", check=0).stdout)
        # re-add without the flag keeps them; JSON replaces them; '' clears them
        self.ftask("add", "--project", "Calls", "--title", "Ring A", "--key", "c/a", check=0)
        self.assertEqual(json.loads(self.ftask("show", "c/a", "--json", check=0).stdout)["call_windows"],
                         ["08:00-08:30", "2026-12-17 14:00-14:30"])
        self.ftask("add", "--json", "-", input=json.dumps({"project": "Calls", "title": "Ring A", "key": "c/a",
                                                           "call_windows": ["12:00-13:00"]}), check=0)
        self.assertEqual(json.loads(self.ftask("show", "c/a", "--json", check=0).stdout)["call_windows"], ["12:00-13:00"])
        self.ftask("add", "--project", "Calls", "--title", "Ring A", "--key", "c/a", "--call-window", "", check=0)
        self.assertEqual(json.loads(self.ftask("show", "c/a", "--json", check=0).stdout)["call_windows"], [])

    def test_a_task_without_windows_has_an_empty_list(self):
        self.ftask("add", "--project", "P", "--title", "Plain", "--key", "p/1", check=0)
        self.assertEqual(json.loads(self.ftask("show", "p/1", "--json", check=0).stdout)["call_windows"], [])

    def test_bad_window_is_refused_by_the_cli(self):
        p = self.ftask("add", "--project", "P", "--title", "x", "--call-window", "09:00-08:00", check=None)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("end must be after the start", p.stderr)


if __name__ == "__main__":
    unittest.main()
