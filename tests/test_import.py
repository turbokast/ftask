"""`ftask import` (bringin.py): the download of a hosted board, put on this one."""
import contextlib
import io
import json
import os
import sys
import tracemalloc
import unittest
import zipfile
from unittest import mock

from helpers import TempDbCase
from ftask import bringin, cli
from ftask import store as st


def export(store, out, change=lambda tasks: None, skip=(), more=()):
    """As a hosted board writes it (its bundle.export)."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        tasks = []
        for t in store.list(None):
            t = dict(store.get(t["id"]), events=store.task_events(t["id"]))
            for f in t["files"]:
                f["in_this_zip"] = f"files/{t['id']}/{f['id']}-{f['name']}"
                if f["name"] not in skip:
                    z.write(f["path"], f["in_this_zip"])
                del f["path"]
            tasks.append(t)
        change(tasks)
        z.writestr("tasks.json", json.dumps(tasks, ensure_ascii=False))
        for name, text in more:
            z.writestr(name, text)


class ImportTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.old = st.Store(self.tmp / "old" / "tasks.db")
        self.s, self.zip = st.Store(self.db), str(self.tmp / "ftask-export.zip")
        o = self.old
        o.upsert({"project": "Shop", "title": "Day", "key": "shop/day", "minutes": 3, "kind": "decide", "line": "shop", "steps": [
            {"text": "Which day?", "choices": ["Tue", "Fri"]}, {"text": "The logo", "upload": True}]}, actor="shop/a")
        o.ingest("shop/day", io.BytesIO(b"png"), name="logo é.png", step_index=1, direction="founder", by="founder")
        o.ingest("shop/day", io.BytesIO(b"pdf"), name="quote.pdf", by="shop/a", label="The quote")
        o.set_answer("shop/day", 0, ["Fri"], actor="founder")
        o.add_message("shop/day", "Friday is best", actor="founder")
        o.upsert({"project": "Shop", "title": "Mail", "key": "shop/mail", "steps": [{"text": "Approve", "value": "Dear Ann", "approve": True, "to": "a@b.example"}]}, actor="shop/a")
        o.set_approval("shop/mail", 0, "as_written", actor="founder")
        o.add_reply("shop/day", "Friday it is", actor="shop/a")
        o.upsert({"project": "Books", "title": "Old", "key": "books/old", "steps": ["Do it"]}, actor="b")
        o.set_status("books/old", "done", actor="founder")

    def bring(self, **kw):
        export(self.old, self.zip, **kw)
        return bringin.bring_in(self.s, self.zip)

    def nothing_came(self):
        self.assertEqual(self.s.list(None), [])
        self.assertEqual([p for p in self.data_dir.rglob("*") if "files" in p.parts and p.is_file()], [])
        self.assertEqual(self.s.version(), 0)

    def test_everything_is_as_it_was(self):
        """Also on a board with tasks, events and files of its own, whose numbers are others."""
        self.s.upsert({"project": "Mine", "title": "Here", "key": "here"}, actor="x")
        for i in range(3):
            self.s.ingest("here", io.BytesIO(b"%d" % i), name=f"{i}.txt", by="x")
        mine = self.s.get("here")
        r = self.bring()
        self.assertEqual((r["tasks"], r["files"], r["here"], r["missing"], r["changed"], r["no_key"]), (3, 2, 0, [], [], []))
        self.assertEqual(self.s.get("here"), mine)
        skip = {"files", "thread", "answers"}
        for key in ("shop/day", "shop/mail", "books/old"):
            a, b = self.old.get(key), self.s.get(key)
            self.assertEqual({k: v for k, v in a.items() if k not in skip}, {k: v for k, v in b.items() if k not in skip})
            self.assertEqual([(m["kind"], m["text"], m["at"], m["by"]) for m in a["thread"]], [(m["kind"], m["text"], m["at"], m["by"]) for m in b["thread"]])
            self.assertEqual([(e["kind"], e["at"], e["actor"]) for e in self.old.task_events(key)], [(e["kind"], e["at"], e["actor"]) for e in self.s.task_events(key)])
            self.assertEqual(len(a["files"]), len(b["files"]))
            for f, g in zip(a["files"], b["files"]):
                self.assertEqual({k: v for k, v in f.items() if k not in ("id", "path")}, {k: v for k, v in g.items() if k not in ("id", "path")})
                with open(f["path"], "rb") as x, open(g["path"], "rb") as y:
                    self.assertEqual(x.read(), y.read())
        self.assertEqual(self.s.get("shop/day")["answers"], {0: ["Fri"]})
        a, b = (x.get("shop/mail")["answers"][0] for x in (self.old, self.s))
        self.assertEqual(a["decision"], b["decision"])
        if a.get("seq"):
            self.assertEqual(next(e["kind"] for e in self.s.task_events("shop/mail") if e["seq"] == b["seq"]), next(e["kind"] for e in self.old.task_events("shop/mail") if e["seq"] == a["seq"]))
        for e in self.s.task_events("shop/day"):
            if "file_id" in e["detail"]:
                self.assertEqual(self.s.get_file(e["detail"]["file_id"])["name"], e["detail"]["name"])

    def test_twice_adds_nothing_twice_and_changes_nothing(self):
        self.bring()
        self.s.add_message("shop/day", "one more", actor="founder")
        before, v = self.s.get("shop/day"), self.s.version()
        r = self.bring()
        self.assertEqual((r["tasks"], r["files"], r["here"]), (0, 0, 3))
        self.assertEqual((self.s.get("shop/day"), self.s.version()), (before, v))

    def test_the_board_goes_on_from_there(self):
        self.bring()
        self.assertEqual(self.s.upsert({"project": "Shop", "title": "Day", "key": "shop/day", "why": "new"}, actor="shop/a")["action"], "updated")
        self.s.ingest("shop/day", io.BytesIO(b"2"), name="quote.pdf", by="shop/a", label="The quote", dedupe=True)
        self.s.set_status("shop/day", "done", actor="founder")
        self.assertEqual(self.s.get("shop/day")["status"], "done")

    def test_a_key_that_another_task_has(self):
        self.s.upsert({"project": "Mine", "title": "Here", "key": "shop/day"}, actor="x")
        r = self.bring()
        self.assertEqual(r["no_key"], ["Day"])
        self.assertEqual(self.s.get("shop/day")["title"], "Here")
        self.assertIsNone(self.s.get(self.old.get("shop/day")["id"])["key"])

    def test_a_board_of_several_people(self):
        def team(tasks):
            t = next(t for t in tasks if t["key"] == "shop/day")
            t["steps"][0].update({"for": "everyone", "see": "now"})
            t["asked"] = {"0": {"who": "everyone", "answers": [{"person": {"id": "x", "name": "Ben"}, "chosen": ["Tue"]}]}}
            next(e for e in t["events"] if e["kind"] == "message")["by_name"] = "Ben"
        self.bring(change=team)
        t = self.s.get("shop/day")
        self.assertNotIn("for", t["steps"][0])
        self.assertIn("Step 1, Ben: Tue", t["note"])
        self.assertEqual(t["thread"][0]["text"], "Ben: Friday is best")

    def test_what_is_missing_or_changed_is_said(self):
        r = self.bring(skip=("quote.pdf",))
        self.assertEqual((r["tasks"], r["files"], r["missing"]), (3, 1, ["quote.pdf"]))
        self.assertEqual([f["name"] for f in self.s.get("shop/day")["files"]], ["logo é.png"])

    def mail_with_a_file(self, key="shop/offer", **more):
        """An approved mail with an agent's file beside it: what the human had before them when they approved."""
        self.old.upsert({"project": "Shop", "title": f"Offer {key}", "key": key, "steps": [{"text": "Approve", "value": "Dear Ann", "approve": True, "to": "a@b.example"}], **more}, actor="shop/a")
        self.old.ingest(key, io.BytesIO(b"the price"), name=key.replace("/", "-") + ".pdf", by="shop/a")
        self.old.set_approval(key, 0, "as_written", actor="founder")
        self.assertTrue(self.old.approvals(key)[0]["ready"])

    def test_an_approval_does_not_outlive_the_file_it_was_given_with(self):
        """As when an agent replaces or removes a file on a board: nobody may send on an approval of something else."""
        other = lambda tasks: [f.update(sha256="0" * 64) for t in tasks for f in t["files"] if f["name"] == "shop-offer.pdf"]
        for how in ({"skip": ("shop-offer.pdf",)}, {"change": other}):
            with self.subTest(how=list(how)):
                self.setUp()
                self.mail_with_a_file()
                r = self.bring(**how)
                self.assertEqual(r["again"], ["Offer shop/offer"])
                a = self.s.approvals("shop/offer")[0]
                self.assertEqual((a["decision"], a["ready"]), ("stale", False))
                self.assertFalse(self.s.take_send("shop/offer", 0, actor="shop/a")["ok"])
                t = self.s.get("shop/offer")
                self.assertEqual((t["steps_done"], t["answers"][0]["why"]), ([], "file"))
                self.assertEqual(self.s.task_events("shop/offer")[-1]["detail"]["approvals_cleared"], [1])
                self.assertTrue(self.s.approvals("shop/mail")[0]["ready"])          # a task without that file keeps its own
                self.s.set_approval("shop/offer", 0, "as_written", actor="founder")
                self.assertTrue(self.s.approvals("shop/offer")[0]["ready"])

    def test_an_approval_stays_when_its_files_are_as_they_were_or_the_file_was_the_humans(self):
        self.mail_with_a_file()
        self.old.upsert({"project": "Shop", "title": "Both", "key": "shop/both", "steps": [{"text": "Approve", "value": "Dear Bo", "approve": True}, {"text": "A photo", "upload": True}]}, actor="shop/a")
        self.old.ingest("shop/both", io.BytesIO(b"x"), name="photo.png", step_index=1, direction="founder", by="founder")
        self.old.set_approval("shop/both", 0, "as_written", actor="founder")
        r = self.bring(skip=("photo.png",))
        self.assertEqual((r["missing"], r["again"]), (["photo.png"], []))
        for key in ("shop/offer", "shop/both"):
            self.assertTrue(self.s.approvals(key)[0]["ready"])
            self.assertEqual(len(self.s.task_events(key)), len(self.old.task_events(key)))

    def test_a_mail_that_was_sent_stays_sent_and_a_closed_task_asks_again_too(self):
        self.mail_with_a_file("shop/sent")
        self.old.mark_used("shop/sent", 0, actor="shop/a")
        self.mail_with_a_file("shop/closed")
        self.old.set_status("shop/closed", "done", actor="founder")
        r = self.bring(skip=("shop-sent.pdf", "shop-closed.pdf"))
        self.assertEqual(r["again"], ["Offer shop/closed"])
        a = self.s.approvals("shop/sent")[0]
        self.assertEqual((a["decision"], bool(a["used"])), ("as_written", True))
        self.assertFalse(self.s.approvals("shop/closed")[0]["ready"])
        self.assertEqual(self.s.get("shop/closed")["status"], "done")

    def test_many_lost_files_do_not_read_the_whole_history_each(self):
        """All of it is in one write, and the board waits for that."""
        for i in range(3):
            self.mail_with_a_file(f"shop/m{i}")
        seen, real = [], st.Store._used_events
        with mock.patch.object(st.Store, "_used_events", staticmethod(lambda c, task_id=None: seen.append(task_id) or real(c, task_id))):
            r = self.bring(skip=("shop-m0.pdf", "shop-m1.pdf", "shop-m2.pdf"))
        self.assertEqual(len(r["again"]), 3)
        self.assertLessEqual({self.s.get(f"shop/m{i}")["id"] for i in range(3)}, set(seen))
        self.assertLess(seen.count(None), 10)              # only what the rehearsal reads once, whatever the number of tasks

    def test_the_command_says_what_is_to_be_decided_again(self):
        self.mail_with_a_file()
        export(self.old, self.zip, skip=("shop-offer.pdf",))
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err), mock.patch.object(bringin, "_human", return_value=True):
            self.assertEqual(cli.main(["--db", self.db, "import", self.zip]), 3)
        self.assertIn("not in the download: shop-offer.pdf", err.getvalue())
        self.assertIn("to be decided again, because an agent's file on it is missing or not as it was (reopen the task first if it is closed): Offer shop/offer", err.getvalue())

    def test_a_command_never_comes_in(self):
        def evil(tasks):
            tasks[0].update(notify_cmd="touch /tmp/x", claimed_by="me")
            next(t for t in tasks if t["key"] == "books/old")["steps"] = [{"text": "Press", "link": "javascript:alert(1)"}]
        self.bring(change=evil)
        for t in self.s.list(None):
            self.assertEqual((t["notify_cmd"], t["claimed_by"]), ("", ""))
        self.assertEqual(self.s.get("books/old")["steps"], [{"text": "Press"}])

    def test_no_name_in_it_chooses_a_place(self):
        def evil(tasks):
            for t in tasks:
                for f in t["files"]:
                    f.update(name="../../../evil.sh", stored_path="../../evil.sh")
        self.bring(change=evil)
        for f in self.s.get("shop/day")["files"]:
            self.assertEqual(os.path.dirname(f["path"]), str(self.data_dir / "files" / self.s.get("shop/day")["id"]))

    def test_a_bad_file_adds_nothing(self):
        def one(**kw):
            return lambda tasks: tasks[0].update(kw)
        event = lambda **kw: lambda tasks: tasks[0]["events"][0].update(kw)  # noqa: E731
        for change in (one(id="../x"), one(id=None), one(status="gone"), one(events=None), one(files=[1]), one(steps="x"), one(created_at="soon"), one(title=["x"]), one(minutes="3"),
                       one(answers={"9": ["x"]}), one(answers={"0": [1]}), one(answers={"0": {"decision": "x"}}), one(answers={"0": {"decision": "stale", "words": 1}}),
                       one(answers={"0": {"decision": "as_written", "earlier": {"decision": "stale", "words": ["x"]}}}), one(answers={"0": {"decision": "as_written", "earlier": "x"}}), one(priority=10 ** 40), event(seq="1"), event(detail=None), event(at=None), event(kind=""),
                       lambda tasks: tasks.append(tasks[0]), lambda tasks: tasks.append(3)):
            with self.assertRaises(st.ValidationError):
                self.bring(change=change)
            self.nothing_came()
        for data in (b"", b"rubbish", open(self.zip, "rb").read()[:-40]):
            with open(self.zip, "wb") as f:
                f.write(data)
            with self.assertRaisesRegex(st.ValidationError, "not a download"):
                bringin.bring_in(self.s, self.zip)
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("other.txt", "x")
        with self.assertRaisesRegex(st.ValidationError, "no tasks.json"):
            bringin.bring_in(self.s, self.zip)
        with self.assertRaisesRegex(st.ValidationError, "cannot read"):
            bringin.bring_in(self.s, self.zip + ".gone")
        self.nothing_came()

    def test_damage_or_a_full_disk_halfway_adds_nothing(self):
        export(self.old, self.zip)
        with open(self.zip, "rb") as f:
            raw = bytearray(f.read())
        with zipfile.ZipFile(self.zip) as z:
            i = next(i for i in z.infolist() if i.filename.endswith("quote.pdf"))
        raw[i.header_offset + 30 + len(i.filename.encode())] ^= 255
        with open(self.zip, "wb") as f:
            f.write(raw)
        with self.assertRaisesRegex(st.ValidationError, "damaged"):
            bringin.bring_in(self.s, self.zip)
        self.nothing_came()
        export(self.old, self.zip)
        with mock.patch.object(bringin, "_write", side_effect=OSError(28, "No space left on device")), self.assertRaisesRegex(st.StorageError, "disk is full"):
            bringin.bring_in(self.s, self.zip)
        self.nothing_came()
        with mock.patch.object(bringin.fs, "free_space", return_value=1), self.assertRaisesRegex(st.StorageError, "not enough disk space"):
            bringin.bring_in(self.s, self.zip)
        self.nothing_came()

    def test_an_event_that_would_stop_the_board_adds_nothing(self):
        t = lambda tasks: next(t for t in tasks if t["key"] == "shop/day")  # noqa: E731
        for kind, detail in (("carried", {}), ("read", {"upto": "x"}), ("read", {"upto": [1]}), ("seen", {"upto": "9"}), ("moved", {"ask": 3}), ("moved", {}), ("answer", {"index": float("nan")})):
            with self.subTest(kind=kind, detail=detail), self.assertRaises(st.ValidationError):
                self.bring(change=lambda tasks: t(tasks)["events"].append({"seq": 99, "at": "2027-01-01T00:00:00Z", "actor": "a", "kind": kind, "detail": detail}))
            self.nothing_came()

    def test_what_is_not_what_it_should_be_is_refused_in_words(self):
        day = lambda **kw: lambda tasks: next(t for t in tasks if t["key"] == "shop/day").update(kw)  # noqa: E731
        zip_name = lambda tasks: next(t for t in tasks if t["files"])["files"][0].update(in_this_zip=["x"])  # noqa: E731
        for change in (day(answers=["x"]), day(asked=["x"]), day(asked={"0": {"answers": 3}}), day(asked={"0": {"answers": [{"person": {"name": "B"}, "chosen": 3}]}}), day(answers={"\u00b2": ["x"]}), zip_name):
            with self.assertRaises(st.ValidationError):
                self.bring(change=change)
            self.nothing_came()

    def zip_of(self, tasks, notes=None, how=zipfile.ZIP_DEFLATED):
        with zipfile.ZipFile(self.zip, "w", how) as z:
            z.writestr("tasks.json", tasks)
            if notes is not None:
                z.writestr("project-notes.json", notes)

    def refused(self, words, error=st.ValidationError):
        with self.assertRaisesRegex(error, words):
            bringin.bring_in(self.s, self.zip)
        self.nothing_came()

    def test_a_small_zip_that_unpacks_to_very_much_is_not_parsed(self):
        export(self.old, self.zip)
        with zipfile.ZipFile(self.zip) as z:
            good = z.read("tasks.json").decode()
        padded = "[" + " " * 300_000 + "]"
        with mock.patch.object(bringin, "MAX_JSON", 200_000), mock.patch.object(bringin, "MAX_MARKS", 5_000):
            self.assertLess(len(good), 200_000)
            parsed, loads = [], json.loads
            with mock.patch.object(bringin.json, "loads", lambda s, **kw: parsed.append(len(s)) or loads(s, **kw)):
                for bomb in (padded, "[" + "[]," * 5_000 + "[]]", "[" + "{}," * 5_000 + "{}]"):
                    self.zip_of(bomb)
                    self.refused("too big for ftask import: tasks.json")
                    self.zip_of(good, notes=bomb)
                    self.refused("too big for ftask import: project-notes.json")
                self.assertEqual(parsed, [])
            self.zip_of(good, notes="[1, 2]")
            self.assertEqual(bringin.bring_in(self.s, self.zip)["notes"], 2)

    def test_a_size_that_is_not_true_or_another_packing_is_not_believed(self):
        """The zip says 100 bytes and holds 50 MB; and bzip2 and lzma, which unpack a small piece to any size at once."""
        self.zip_of("[" + " " * 50_000_000 + "]")
        with open(self.zip, "rb") as f:
            raw = bytearray(f.read())
        at = raw.rindex(b"PK\1\2")
        sizes, packing = raw[at + 24:at + 28], raw[at + 10:at + 12]
        raw[at + 24:at + 28] = (100).to_bytes(4, "little")
        with open(self.zip, "wb") as f:
            f.write(raw)
        tracemalloc.start()
        try:
            self.refused("damaged")
            self.assertLess(tracemalloc.get_traced_memory()[1], 15_000_000)
        finally:
            tracemalloc.stop()
        self.assertEqual(packing, b"\x08\0")
        raw[at + 24:at + 28] = sizes
        for other in (12, 14):
            raw[at + 10:at + 12] = raw[8:10] = other.to_bytes(2, "little")
            with open(self.zip, "wb") as f:
                f.write(raw)
            self.refused("packed in a way ftask does not use")

    def test_one_event_or_answer_is_no_bigger_than_a_board_makes(self):
        day = lambda tasks: next(t for t in tasks if t["key"] == "shop/day")  # noqa: E731
        for change in (lambda tasks: day(tasks)["events"][0]["detail"].update(more=["x" * 1000] * 2200), lambda tasks: day(tasks).update(answers={"0": ["x" * 2_200_000]})):
            with self.assertRaisesRegex(st.ValidationError, "is too big"):
                self.bring(change=change)
            self.nothing_came()
        text = "é" * st.LIMITS["step_value"]           # the longest text that a board takes, approved
        self.old.upsert({"project": "Shop", "title": "Long", "key": "shop/long", "steps": [{"text": "Approve", "value": text, "approve": True}]}, actor="shop/a")
        self.old.set_approval("shop/long", 0, "as_written", actor="founder")
        self.bring()
        self.assertEqual(self.s.get("shop/long")["steps"][0]["value"], text)

    def test_damaged_project_notes_add_nothing_either(self):
        """They are read first: found after the tasks were in, it would say that nothing came."""
        export(self.old, self.zip, more=[("project-notes.json", "{")])
        self.refused("project-notes.json cannot be read")

    def test_too_little_memory_is_said(self):
        export(self.old, self.zip)
        for where in (mock.patch.object(bringin, "_rehearse", side_effect=MemoryError), mock.patch.object(st.Store, "snapshot", side_effect=MemoryError)):
            with where:
                self.refused("needs more memory", st.StorageError)

    @unittest.skipUnless(sys.platform == "linux", "only Linux holds a program to it")
    def test_the_import_is_held_to_an_amount_of_memory(self):
        import resource
        was = resource.getrlimit(resource.RLIMIT_AS)
        with bringin._held():
            self.assertLessEqual(resource.getrlimit(resource.RLIMIT_AS)[0], bringin.MAX_MEMORY)
            with self.assertRaises(MemoryError):
                bytearray(bringin.MAX_MEMORY + 1)
        self.assertEqual(resource.getrlimit(resource.RLIMIT_AS), was)

    def test_chats_that_a_board_could_not_show_are_refused(self):
        """One long chat carried on in many asks, and one with very many messages and replies: a small zip, and much more on the board."""
        at = {"at": "2027-01-01T00:00:00Z"}
        say = lambda n, kind, text: {"seq": n, **at, "actor": "founder" if kind == "message" else "a", "kind": kind, "detail": {"text": text}}  # noqa: E731

        def carried(tasks):
            a, b = tasks[:2]
            a["events"] = [say(1000 + i, "message", "x" * 1_000_000) for i in range(6)]
            b["events"] = [{"seq": 2000 + i, **at, "actor": "founder", "kind": "carried", "detail": {"task": a["id"], "start": 0, "end": 1999, "upto": 1999}} for i in range(25)]

        def long(tasks):
            tasks[0]["events"] = [say(1000 + i, "message" if i < 6000 else "reply", "x") for i in range(12000)]
        for change in (carried, long):
            with self.assertRaisesRegex(st.ValidationError, "the chats in it are more"):
                self.bring(change=change)
            self.nothing_came()

        def busy(tasks):            # a long chat as people have them comes in: 1,500 messages, each brought, read, answered and handled
            tasks[0]["events"] = [say(i * 4 + j, k, "x") if k != "seen" else {"seq": i * 4 + j, **at, "actor": "a", "kind": k, "detail": {"upto": i * 4}}
                                  for i in range(1000, 2500) for j, k in enumerate(("message", "seen", "reply", "handled"))]
        self.assertEqual(self.bring(change=busy)["tasks"], 3)

    def test_ctrl_c_just_after_the_write_leaves_the_files_of_what_came_in(self):
        write = bringin._write

        def then_stopped(store, *a):
            write(store, *a)
            if store is self.s:
                raise KeyboardInterrupt
        with mock.patch.object(bringin, "_write", then_stopped), self.assertRaises(KeyboardInterrupt):
            self.bring()
        files = self.s.get("shop/day")["files"]
        self.assertEqual((len(self.s.list(None)), len(files)), (3, 2))
        self.assertTrue(all(os.path.exists(f["path"]) for f in files))

    def test_tasks_without_a_key_are_not_named_as_having_lost_one(self):
        def none(tasks):
            for t in tasks:
                t["key"] = None
        self.assertEqual(self.bring(change=none)["no_key"], [])

    def test_a_zip_of_another_kind_is_refused_in_words(self):
        export(self.old, self.zip)
        with open(self.zip, "rb") as f:
            raw = bytearray(f.read())
        raw[raw.rindex(b"PK\1\2") + 6] = 99          # the version that is needed to open it
        with open(self.zip, "wb") as f:
            f.write(raw)
        self.refused("not a whole zip")

    def test_control_characters_go_from_a_long_text_too(self):
        text = "a\x07\udc00é" * 50_000
        self.assertEqual(bringin._clean([{"k\x07": text}]), [{"k": "aé" * 50_000}])

    def test_a_number_that_is_not_there_becomes_the_one_before(self):
        n = bringin._Numbers()
        n.order, n.seqs = [3, 5, 9], {3: 11, 5: 12, 9: 13}
        self.assertEqual([n.seq(x) for x in (1, 3, 4, 5, 8, 9, 99)], [0, 11, 11, 12, 12, 13, 13])

    def test_control_characters_go(self):
        self.bring(change=lambda tasks: next(t for t in tasks if t["key"] == "shop/day").update(title="A\x1b[2Jb"))
        self.assertEqual(self.s.get("shop/day")["title"], "A[2Jb")

    def test_only_the_human_brings_it_in(self):
        export(self.old, self.zip)
        tty = mock.Mock(isatty=lambda: True, write=lambda x: None, flush=lambda: None)
        run = lambda: cli.main(["--db", self.db, "import", self.zip])  # noqa: E731
        with mock.patch.object(bringin.auth, "configured", return_value=False), mock.patch.object(bringin.sys, "stderr", tty):
            self.assertEqual(run(), 2)
        with mock.patch.object(bringin.auth, "configured", return_value=True), mock.patch.object(bringin.sys, "stderr", tty), mock.patch.object(bringin.auth, "verify", lambda p: p == "right"):
            with mock.patch.object(bringin.sys, "stdin", mock.Mock(isatty=lambda: False)):
                self.assertEqual(run(), 2)
            with mock.patch.object(bringin.sys, "stdin", tty), mock.patch.object(bringin.getpass, "getpass", return_value="wrong"):
                self.assertEqual(run(), 2)
            self.nothing_came()
            with mock.patch.object(bringin.sys, "stdin", tty), mock.patch.object(bringin.getpass, "getpass", return_value="right"), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run(), 0)
        self.assertEqual(len(self.s.list(None)), 3)

    def test_the_command(self):
        export(self.old, self.zip, more=[("project-notes.json", json.dumps([{"project": "Shop"}]))])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(bringin, "_human", return_value=True):
            self.assertEqual(cli.main(["--db", self.db, "import", self.zip]), 0)
            self.assertEqual(cli.main(["--db", self.db, "import", self.zip]), 0)
        self.assertIn("3 tasks and 2 files are on your board now", out.getvalue())
        self.assertIn("project-notes.json", out.getvalue())
        self.assertIn("Nothing new in it", out.getvalue())


if __name__ == "__main__":
    unittest.main()
