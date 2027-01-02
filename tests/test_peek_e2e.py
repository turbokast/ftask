"""On air a file's picture is not in the page, and not fetched, until the human holds Shift and clicks; then it goes again (real headless Chrome)."""
import struct
import unittest
import zlib

import helpers  # noqa: F401
from chromecase import CHROME
from test_approve_e2e import ApproveUiCase


def png(w=320, h=200):
    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress((b"\0" + b"\xff\x40\x10" * w) * h)) + part(b"IEND", b""))


@unittest.skipUnless(CHROME, "Chrome is not installed")
class PeekTests(ApproveUiCase):
    MEDIA = "document.querySelectorAll('.peek img, .peek video, .peek audio').length"
    FETCHED = "performance.getEntriesByType('resource').filter(e => /\\/view/.test(e.name)).length"

    def on_air(self, name="cover.png", data=None):
        t = self.make()
        src = self.tmp / name
        src.write_bytes(data or png())
        self.store.attach_path(t["id"], str(src), by="agent")
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)      # focus events come only to a window that has the focus
        self.js("document.getElementById('stream-toggle').click()")
        self.until(self.tab, "!!document.querySelector('.peek')")
        self.js("performance.clearResourceTimings(); document.querySelector('.peek').scrollIntoView({block: 'center'}); new Promise(r => setTimeout(() => r(true), 700))")

    def click(self, shift):
        x, y = self.js("(r => [r.left + 40, r.top + 20])(document.querySelector('.peek').getBoundingClientRect())")
        for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
            self.tab.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="none" if kind == "mouseMoved" else "left", clickCount=1, modifiers=8 if shift else 0)

    def test_a_picture_is_not_loaded_before_the_peek_and_goes_after_it(self):
        self.on_air()
        self.assertEqual(self.js(self.MEDIA), 0)
        self.assertEqual(self.js(self.FETCHED), 0)
        self.click(shift=False)
        self.assertEqual(self.js(self.MEDIA), 0)
        self.click(shift=True)
        self.until(self.tab, "(i => !!i && i.naturalWidth === 320)(document.querySelector('.peek img'))")
        self.tab.call("Input.dispatchMouseEvent", type="mouseMoved", x=1, y=1)
        self.until(self.tab, self.MEDIA + " === 0")
        self.click(shift=True)                                # and once more
        self.until(self.tab, "(i => !!i && i.naturalWidth === 320)(document.querySelector('.peek img'))")

    def test_going_on_air_with_a_project_chosen_leaves_its_name_nowhere(self):
        self.make(project="Lead: Jane Fraser")
        self.open_board("#view=todo&project=Lead%3A+Jane+Fraser")
        self.until(self.tab, "document.body.innerText.includes('Fraser')")
        page = "(document.body.innerText + decodeURIComponent(location.href) + document.title)"
        self.js("document.getElementById('stream-toggle').click()")
        self.until(self.tab, "document.querySelectorAll('.projects .chip-btn').length === 2")
        self.assertNotIn("Fraser", self.js(page))
        self.js("[...document.querySelectorAll('.projects .chip-btn')].find(b => /^Lead/.test(b.textContent.trim())).click()")
        self.until(self.tab, "/project=Lead/.test(location.hash)")
        self.js("new Promise(r => setTimeout(() => r(true), 500))")
        self.assertIn("project=Lead", self.js("location.hash"))       # the masked name stays chosen
        self.reload_tab(self.tab)
        self.until(self.tab, "document.querySelectorAll('.projects .chip-btn').length === 2")
        self.assertIn("project=Lead", self.js("location.hash"))
        self.reload_tab(self.tab, "location.hash = '#view=todo&project=Lead%3A+Jane+Fraser'; ")
        self.until(self.tab, "document.querySelectorAll('.projects .chip-btn').length === 2")
        self.assertNotIn("Fraser", self.js(page))

    def test_no_name_is_left_on_air_while_the_list_is_still_on_its_way(self):
        self.make(project="Lead: Jane Fraser")
        self.open_board("#view=todo&project=Lead%3A+Jane+Fraser")
        self.until(self.tab, "document.body.innerText.includes('Fraser')")
        self.js("document.getElementById('q').value = 'Jane Fraser'; document.getElementById('q').dispatchEvent(new Event('input')); new Promise(r => setTimeout(() => r(true), 300))")
        others = "[...document.querySelectorAll('[id^=\"tab-\"][href]')].map(a => a.getAttribute('href')).filter(x => x[0] !== '#').join()"
        self.js("document.getElementById('tab-todo').insertAdjacentHTML('afterend', '<a id=\"tab-ask-test\" href=\"/x/ask\"></a>')")
        before = self.js(others)
        self.js("window.fetch = () => new Promise(() => {}); document.getElementById('stream-toggle').click(); new Promise(r => setTimeout(() => r(true), 300))")
        self.assertNotIn("Fraser", self.js("document.body.innerText + document.getElementById('q').value + decodeURIComponent([...document.querySelectorAll('a[href]')].map(a => a.href).join() + location.href) + document.title"))
        self.assertEqual(self.js(others), before)             # Ask and the other pages stay where they were
        self.assertIn("/x/ask", before)

    def test_back_on_air_and_going_off_air_leave_no_wrong_project(self):
        self.make(project="Lead: Jane Fraser")
        self.open_board("#view=todo&project=Lead%3A+Jane+Fraser")
        page = "(document.body.innerText + decodeURIComponent(location.href) + document.title)"
        self.until(self.tab, "document.body.innerText.includes('Fraser')")
        self.js("location.hash = '#view=todo'; new Promise(r => setTimeout(() => r(true), 300))")
        self.js("document.getElementById('stream-toggle').click()")
        self.until(self.tab, "document.querySelectorAll('.projects .chip-btn').length === 2")
        self.js("history.back(); new Promise(r => setTimeout(() => r(true), 600))")
        self.assertNotIn("Fraser", self.js(page))
        self.js("location.hash = '#view=todo&list=Jane+Fraser'; new Promise(r => setTimeout(() => r(true), 300))")
        self.assertNotIn("Fraser", self.js(page))
        self.js("[...document.querySelectorAll('.projects .chip-btn')].find(b => /^Lead/.test(b.textContent.trim())).click()")
        self.until(self.tab, "/project=Lead/.test(location.hash)")
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click()")
        self.until(self.tab, "document.querySelectorAll('.r-meta').length === 1 && document.body.innerText.includes('Fraser')")
        self.assertNotIn("hidden on stream", self.js(page))

    def test_the_focus_may_go_to_the_player_and_leaving_it_ends_the_peek(self):
        self.on_air("clip.mp4", b"\0\0\0\x18ftypmp42" + b"\0" * 64)
        self.assertEqual(self.js(self.FETCHED), 0)
        self.js("document.querySelector('.peek').focus(); document.querySelector('.peek').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', shiftKey: true})); true")
        self.assertEqual(self.js(self.MEDIA), 1)
        self.js("document.querySelector('.peek video').focus(); true")
        self.assertEqual(self.js("document.activeElement.tagName"), "VIDEO")
        self.assertEqual(self.js(self.MEDIA), 1)
        self.js("document.activeElement.blur(); true")
        self.assertEqual(self.js(self.MEDIA), 0)


if __name__ == "__main__":
    unittest.main()
