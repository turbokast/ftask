"""Unit tests for the streaming-mode redaction function (ftask/redact.py)."""
import os
import tempfile
import time
import unittest

from helpers import ROOT  # noqa: F401  (puts the repo on sys.path)
from ftask import redact as R
from ftask.redact import MASK, redact_path, redact_task, redact_text, redact_url

# fake secrets are assembled from pieces so no secret scanner mistakes this file for a leak
SK = "sk_" + "live_" + "51HxAbCdEf1234567890QwErTy"
RK = "rk_" + "live_" + "AbCdEfGhIjKl1234567890"
PK = "pk_" + "live_" + "AbCdEfGhIjKl1234567890"
PHC = "phc_" + "AbCdEfGhIjKlMnOp1234567890"
GHP = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
XOX = "xoxb-" + "1234567890-0987654321-AbCdEfGhIj"
AKIA = "AKIA" + "IOSFODNN7EXAMPLE"
JWT = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"


class Redact(unittest.TestCase):
    def gone(self, text, *secrets, names=False):
        out = redact_text(text, names=names)
        for s in secrets:
            self.assertNotIn(s, out, f"{s!r} leaked in {out!r}")
        self.assertIn(MASK, out)
        self.assertEqual(redact_text(out, names=names), out, "redaction must be idempotent")
        return out

    # ---- emails
    def test_emails(self):
        out = self.gone("write to jordan.blake@example.co.uk today", "jordan", "example.co.uk")
        self.assertTrue(out.startswith("write to ") and out.endswith(" today"))
        self.gone("Jo Blake <jo@oak-tree.com>", "jo@", "Jo Blake", "oak-tree")
        self.gone("a.b+tag@sub.domain.org", "a.b+tag")
        self.gone("name [at] example [dot] com", "name [at]")

    def test_mailto(self):
        self.gone("click mailto:someone@example.com?subject=hi", "someone")

    # ---- keys, tokens, secrets
    def test_prefixed_keys(self):
        for key in (SK, RK, PK, PHC, GHP, XOX, AKIA, JWT):
            self.gone(f"use {key} for it", key)
        self.gone("sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz", "AbCdEfGhIj")
        self.gone("whsec_" + "AbCdEfGhIjKl123456", "AbCdEfGhIj")

    def test_key_value_pairs(self):
        self.gone("token=abc123def", "abc123def")
        self.gone("API_KEY: hunter2hunter2", "hunter2")
        self.gone('{"password": "correct horse battery"}', "correct horse")
        self.gone("the password is swordfish", "swordfish")
        self.gone("Authorization: Bearer abcdefghijkl1234", "abcdefghijkl1234")
        self.gone("run with --api-key=zzTopSecret99", "zzTopSecret99")
        self.gone("--password hunter22", "hunter22")
        keep = redact_text("password: abc12345")
        self.assertTrue(keep.startswith("password: "), "the label stays so the step still reads")

    def test_long_hex_and_base64(self):
        self.gone("sha a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0 done", "a1b2c3d4e5f6")
        self.gone("secret AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "AbCdEfGhIjKlMnOp")
        self.gone("wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEYabc12", "wJalrXUtnFEMI")
        self.gone("550e8400-e29b-41d4-a716-446655440000", "550e8400")

    def test_private_key_block(self):
        pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu\n-----END RSA PRIVATE KEY-----"
        self.gone("key:\n" + pem, "MIIBOg")

    # ---- ids
    def test_stripe_ids(self):
        for sid in ("cus_Nabc123XYZ4567", "pi_3Nabc123XYZ4567", "cs_live_a1b2c3d4e5f6g7", "plink_1Nabc123XYZ45",
                    "acct_1Nabc123XYZ45", "sub_1Nabc123XYZ45", "price_1Nabc123XYZ45"):
            self.gone(f"see {sid} in Stripe", sid)

    def test_stripe_lookalike_words_survive(self):
        self.assertEqual(redact_text("in_progress and price_list and pi_value"), "in_progress and price_list and pi_value")

    def test_google_ads_ids(self):
        self.gone("Google Ads customer 123-456-7890 is paused", "123-456-7890")
        self.gone("customer id 1234567890", "1234567890")

    def test_meta_ids(self):
        self.gone("Meta business 123456789012345", "123456789012345")
        self.gone("ad account act_1234567890", "1234567890")
        self.gone("asset id: 98765", "98765")

    def test_policy_reference_case_company_numbers(self):
        self.gone("Policy number: HX12345678", "HX12345678")
        self.gone("case PP-L-123456 opened", "PP-L-123456")
        self.gone("company number 12345678", "12345678")
        self.gone("Companies House SC123456", "SC123456")
        self.gone("ref INV-2026-0001", "INV-2026-0001")
        self.assertTrue(redact_text("Policy number: HX12345678").startswith("Policy number: "))

    def test_bank_details_ni_dob(self):
        self.gone("sort code 12-34-56", "12-34-56")
        self.gone("pay 20-45-67 acc 12345678", "20-45-67", "12345678")
        self.gone("IBAN GB82 WEST 1234 5698 7654 32", "WEST 1234")
        self.gone("NI number AB 12 34 56 C", "AB 12 34 56")
        self.gone("DOB: 12/03/1985", "1985")
        self.gone("born 3 March 1985", "March 1985")
        self.gone("card 4242 4242 4242 4242", "4242 4242")

    def test_postcodes_and_addresses(self):
        out = self.gone("Unit 5, Foo House, Bar Street, Manchester M1 1AE", "Foo House", "Bar Street", "M1 1AE")
        self.gone("10 Downing Street, London SW1A 2AA", "Downing", "SW1A")
        self.gone("posted to EC1A 1BB", "EC1A")
        self.gone("221 Baker Street", "Baker")
        self.assertNotIn("Manchester M1", out)

    # ---- phones
    def test_phone_numbers(self):
        for ph in ("+44 7911 123456", "07911 123456", "020 7946 0958", "(415) 555-0132", "+1 415-555-0132", "01632 960001"):
            self.gone(f"call {ph} now", ph.replace("(", "").split()[-1])
        self.gone("Tel: 12345 678", "12345")

    # ---- URLs and paths
    def test_urls_show_domain_only(self):
        self.assertEqual(redact_url("https://console.cloud.google.com/billing?account=123&token=abc"), "console.cloud.google.com")
        self.assertEqual(redact_url("https://user:pw@example.com/x"), "example.com")
        self.assertEqual(redact_url("mailto:me@example.com"), MASK)
        out = redact_text("open https://ads.google.com/aw/overview?ocid=123456&__u=998877 now")
        self.assertEqual(out, "open ads.google.com now")
        out = redact_text("see https://dashboard.stripe.com/customers/cus_Nabc123XYZ4567 please")
        self.assertNotIn("cus_", out)
        self.assertNotIn("customers", out)
        out = redact_text("https://linkedin.com/in/jane-doe-12345")
        self.assertEqual(out, "linkedin.com")
        out = redact_text("(see https://play.google.com/console).")
        self.assertEqual(out, "(see play.google.com/console).")

    def test_url_with_id_in_path(self):
        self.assertEqual(redact_text("https://x.example.com/a/12345/b"), "x.example.com")

    def test_paths_under_home(self):
        self.assertEqual(redact_path("/home/you/work/shop/notes/PLAN.md"), "PLAN.md")
        self.assertEqual(redact_text("file at /home/you/.local/share/founder-tasks/files/abc123/cover.pdf ok"), "file at cover.pdf ok")
        self.assertEqual(redact_text("see ~/work/notes.txt"), "see notes.txt")
        self.assertEqual(redact_text("FTASK_DB=/home/you/x/tasks.db"), "FTASK_DB=tasks.db")
        self.assertEqual(redact_path("/home/you"), MASK)
        self.assertEqual(redact_path("/usr/share/doc/readme"), "/usr/share/doc/readme")  # not under a home dir

    # ---- names (outreach contexts only)
    def test_names_after_cues(self):
        out = redact_text("Hi Sarah Jones, thanks for the call. Reply to Bob Smith.", names=True)
        self.assertNotIn("Sarah", out)
        self.assertNotIn("Bob", out)
        self.assertEqual(redact_text("Hi Sarah Jones", names=False), "Hi Sarah Jones")
        self.assertEqual(redact_text("Call Google support", names=True), "Call Google support")

    def test_is_outreach(self):
        self.assertTrue(R.is_outreach({"project": "Outreach", "title": "x"}))
        self.assertTrue(R.is_outreach({"project": "P", "title": "Reply to the prospect"}))
        self.assertFalse(R.is_outreach({"project": "Books", "title": "Upload the cover"}))

    # ---- misc
    def test_harmless_text_is_untouched(self):
        for t in ("Resubmit the Play Store listing", "~10 min", "Open the listing editor (3 steps)", "Added 2 days ago",
                  "Review rejected: screenshots under 1080px", "1,000 users", "2026-10-29 at 10:30", ""):
            self.assertEqual(redact_text(t), t)

    def test_non_strings_pass_through(self):
        self.assertIsNone(redact_text(None))
        self.assertEqual(redact_text(5), 5)

    def test_hide_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "hide.txt")
            with open(p, "w") as fh:
                fh.write("# comment\nAcme Corp\nJane Doe\n")
            old = os.environ.get("FTASK_STREAM_HIDE_FILE")
            os.environ["FTASK_STREAM_HIDE_FILE"] = p
            try:
                self.assertEqual(redact_text("Ping jane doe at ACME CORP"), f"Ping {MASK} at {MASK}")
                self.assertEqual(redact_text("Acmeville"), "Acmeville")
            finally:
                if old is None:
                    os.environ.pop("FTASK_STREAM_HIDE_FILE")
                else:
                    os.environ["FTASK_STREAM_HIDE_FILE"] = old

    def test_task_structure(self):
        t = {"id": "abc123", "key": "o/p/k", "project": "Proj", "title": "Email jo@example.com", "why": "key " + SK,
             "minutes": 5, "priority": 10, "status": "open", "waiting_on": None, "note": "ring 07911 123456", "note_at": None,
             "created_by": "p/claude", "created_at": "2026-01-01T00:00:00Z", "updated_at": "x", "done_at": None,
             "notify_cmd": "curl -H 'X-Key: " + SK + "' x", "upload": False, "accept": None, "upload_label": None,
             "steps": [{"text": "Paste", "value": SK, "link": "https://a.example.com/x?y=" + SK},
                       {"text": "Pick", "choices": ["a@example.com", "b@example.com"], "multi": True}],
             "steps_done": [1], "answers": {1: ["b@example.com", "my own cus_Nabc123XYZ4567"]},
             "files": [{"id": 1, "task_id": "abc123", "name": "x.pdf", "path": "/home/you/.local/f/abc123/x.pdf",
                        "sha256": "a" * 64, "mime": "application/pdf", "size": 3, "label": "mail jo@example.com",
                        "direction": "agent", "step_index": None, "uploaded_by": "x", "created_at": "t"}]}
        r = redact_task(t)
        self.assertEqual(r["id"], "abc123")
        self.assertEqual(r["key"], MASK)
        self.assertEqual(r["steps"][0]["value"], MASK)
        self.assertEqual(r["steps"][0]["link"], "a.example.com")
        self.assertEqual(r["files"][0]["path"], "x.pdf")
        self.assertEqual(r["files"][0]["sha256"], "")
        self.assertEqual(r["picked"], {1: [1]})
        self.assertNotIn("cus_N", r["own"][1])
        self.assertEqual(r["notify_cmd"], MASK)
        self.assertEqual(r["steps_done"], [1])
        self.assertNotIn(SK, repr(r))
        self.assertNotIn("example.com/", repr(r).replace("a.example.com", ""))
        self.assertEqual(t["steps"][0]["value"], SK, "the input is never modified")

    def test_outreach_task_masks_the_name_in_the_title_and_project_too(self):
        # on a task the redactor judges to be about a person (is_outreach), a name after a cue is masked in the body;
        # the title and project (the most visible lines of the card on air) must mask it the same way, or it leaks
        # there while it is hidden in the steps below it. Uses a cue the name-redactor recognises ("Call"/"Reply to").
        t = {"id": "t1", "key": "o/p/k", "project": "Outreach", "title": "Call Jane Fraser about the renewal",
             "created_by": "p/claude", "steps": [{"text": "Reply to Jane Fraser"}], "answers": {}, "steps_done": [], "files": []}
        self.assertTrue(R.is_outreach(t))
        r = redact_task(t)
        self.assertNotIn("Jane Fraser", r["title"])
        self.assertNotIn("Jane Fraser", r["steps"][0]["text"])      # the body is masked; the title now matches it

    def test_a_title_that_names_a_person_makes_the_task_about_them(self):
        t = {"id": "t3", "key": "o/p/k", "project": "Books", "title": "Call Jane Fraser", "created_by": "p/claude",
             "steps": [{"text": "Call Jane Fraser after lunch"}], "answers": {}, "steps_done": [], "files": []}
        self.assertNotIn("Fraser", repr(redact_task(t)))
        for plain in ("Call the bank", "Ask Google Play Support", "Ask: Make the page wider", "Upload the new cover"):
            self.assertEqual(redact_task(dict(t, title=plain, steps=[]))["title"], plain)
        self.assertNotIn("Fraser", redact_task(dict(t, title="Ask: Call Jane Fraser"))["title"])

    def test_a_name_hidden_in_one_place_is_hidden_everywhere_on_the_task(self):
        def on_air(**kw):
            return repr(redact_task({"id": "t4", "key": "k", "project": "Outreach", "title": "T", "created_by": "a", "steps": [], "answers": {}, "files": [], **kw}))
        steps = [{"text": "Reply to Jane Fraser"}]
        for title in ("Jane Fraser renewal", "Renewal for Jane Fraser", "Email Jane Fraser", "Send Jane Fraser the email"):
            self.assertNotIn("Fraser", on_air(title=title, steps=steps))
        self.assertNotIn("Fraser", on_air(project="Books", title="Call Jane Fraser Monday", why="Jane Fraser wants the cover.", waiting_on="Jane Fraser",
                                          steps=[{"text": "Send Jane Fraser the file", "choices": ["Jane Fraser", "Nobody"]}],
                                          thread=[{"by": "a", "text": "Jane Fraser rang"}],
                                          events=[{"task_id": "t4", "kind": "created", "detail": {"title": "Jane Fraser"}}]))
        self.assertIn("Frasers", on_air(title="Reply to Fraser", why="The Frasers"))       # whole words only

        for name in ("Jane McDonald", "Fiona MacLeod", "Jane O'Brien", "Jane O’Brien", "Anna Smith-Jones"):
            got = on_air(title="Renewal for " + name, why=name.upper() + " asked", steps=[{"text": "Reply to " + name}])
            for part in name.replace("’", "'").split() + [name.upper()]:
                self.assertNotIn(part, got.replace("’", "'"))
        self.assertNotIn("Fraser", on_air(title="Call Jane Fraser Renewal", why="Jane Fraser asked"))
        self.assertNotIn("Fraser", on_air(title="Renewal for Jane Fraser", steps=[{"text": "Reply to Jane Fraser Ltd"}]))
        self.assertIn("they will", on_air(title="Reply to Will", why="they will pay"))
        self.assertIn("Update the page", on_air(title="Contact: Update footer", why="Update the page"))

    def test_many_names_and_endless_runs_do_not_hold_the_board_up(self):
        def seconds(why):
            began = time.process_time()
            redact_task({"id": "t6", "key": "k", "project": "Outreach", "title": "T", "created_by": "a", "steps": [{"text": "x", "value": why}], "why": why, "answers": {}, "files": []})
            return time.process_time() - began
        names = " ".join("Call Q%s Z%s." % (("".join(chr(97 + int(d)) for d in str(i)),) * 2) for i in range(8000))
        self.assertLess(seconds(names), 3)                    # 5.6 with one pattern of all names
        self.assertNotIn("Qhjjj", repr(redact_task({"id": "t7", "key": "k", "project": "Outreach", "title": "Zhjjj, Qhjjj Zhjjj", "created_by": "a", "steps": [{"text": names}], "answers": {}, "files": []})["title"]))
        for run in ("Thanks" + "\n" * 20000 + "x", "Call " + "Aa-" * 20000):
            began = time.process_time()
            R._names_in(run)
            self.assertLess(time.process_time() - began, 1)

    def test_names_with_accents_or_other_spaces_and_a_name_known_from_the_project(self):
        base = {"id": "t8", "key": "k", "project": "Books", "title": "T", "created_by": "a", "steps": [], "answers": {}, "files": []}
        for name in ("José García", "Siobhán Walsh", "Zoë Smith", "Łukasz Nowak"):
            got = repr(redact_task(dict(base, title="Call " + name, steps=[{"text": name + " rang"}])))
            for part in name.split():
                self.assertNotIn(part[1:], got)
        got = repr(redact_task(dict(base, title="Call Jane Fraser", why="Jane  Fraser and Jane\nFraser, jane_fraser_cv.pdf")))
        self.assertNotIn("fraser", got.lower())
        self.assertNotIn("Fraser", repr(redact_task(dict(base, project="Dr Jane Fraser", title="Jane Fraser website", steps=[{"text": "Jane Fraser page"}]))))

    def test_names_that_begin_alike_are_no_slower(self):
        t = {"id": "t9", "key": "k", "project": "Outreach", "title": "T", "created_by": "a", "answers": {}, "files": [],
             "steps": [{"text": "x", "value": " ".join("Call Jane B" + "b" * i for i in range(1, 600))}], "thread": [{"by": "a", "text": "%d " % i + "Jane " * 4000} for i in range(50)]}
        began = time.process_time()
        redact_task(t)
        self.assertLess(time.process_time() - began, 6)          # it was 33

    def test_ordinary_words_after_a_cue_are_no_names(self):
        for title in ("Contact Form is broken", "Call Centre rota", "Invite Testers", "Meet App Store deadline", "Ask Why it failed", "Thanks If it works", "Met Office forecast", "Contact Details", "Ask Reddit"):
            self.assertEqual(redact_task({"id": "t5", "key": "k", "project": "Contact Form", "title": title, "created_by": "a", "steps": [], "answers": {}, "files": []})["title"], title)
        self.assertEqual(R.on_air_project("Contact Form"), "Contact Form")

    def test_a_project_reads_the_same_on_every_task_and_in_the_list_of_projects(self):
        # the page filters by comparing the two: a name masked in one place only would leak there and empty the filter
        for project in ("Lead: Jane Fraser", "Call Jane Fraser", "Books"):
            tasks = [{"id": str(i), "key": "k", "project": project, "title": title, "created_by": "a", "steps": [], "answers": {}, "files": []}
                     for i, title in enumerate(("Pay the bill", "Reply to the client"))]
            r = R.mask_payload({"tasks": tasks, "counts": {project: {"open": 2}}, "older": {"done": {project: {"done": 1}}}})
            self.assertEqual({t["project"] for t in r["tasks"]}, set(r["counts"]))
            self.assertEqual(set(r["counts"]), set(r["older"]["done"]))
            self.assertNotIn("Fraser", repr(r))

    def test_ordinary_task_title_still_reads_on_air(self):
        # a task that is not about a person keeps its title and project readable (patterns only, never plain words)
        t = {"id": "t2", "key": "b/p/k", "project": "Books", "title": "Upload the new cover",
             "created_by": "p/claude", "steps": [], "answers": {}, "steps_done": [], "files": []}
        self.assertFalse(R.is_outreach(t))
        r = redact_task(t)
        self.assertEqual(r["title"], "Upload the new cover")
        self.assertEqual(r["project"], "Books")


if __name__ == "__main__":
    unittest.main()
