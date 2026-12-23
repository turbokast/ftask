#!/usr/bin/env python3
"""Make the demo GIF and the phone screenshots from the real board, with made-up tasks on a throwaway database.

    python3 docs/media/make_demo.py OUT_DIR        # needs Google Chrome and ffmpeg; never touches your own board

It drives the board in headless Chrome at phone size, takes a picture after each action, and lays the pictures out next to
what the agent sees in its terminal.
"""
import base64
import html
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="ftask-demo-")   # your own settings and plugin tabs stay out of the pictures

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import conftest  # noqa: E402,F401  the neutral settings the tests use
from chromecase import ChromeCase  # noqa: E402
from ftask import server  # noqa: E402

OUT = Path(sys.argv[1] if __name__ == "__main__" and len(sys.argv) > 1 else "demo-out").resolve()
W, H = 390, 780
SCALE = 0.83

EMAIL = "Hi Sam,\n\nThe new site is ready. We can switch it on this Thursday at 09:00.\n\nBest wishes,\nAlex"
TASKS = [
    {"project": "Website", "title": "Choose the launch day and approve the email", "key": "website/launch", "kind": "decide",
     "minutes": 2, "priority": 5, "why": "The new site is tested and ready. Sam's team needs one day's notice.",
     "steps": [{"text": "Which day should it go live?", "choices": ["Thursday (recommended)", "Friday", "Next week"]},
               {"text": "Approve this email to Sam", "value": EMAIL, "approve": True, "to": "sam@example.com",
                "subject": "The new site goes live"}]},
    {"project": "Website", "title": "Renew the domain", "key": "website/renew-domain", "kind": "pay", "minutes": 5, "priority": 10,
     "why": "The registrar needs your card. It lapses on Friday.",
     "steps": [{"text": "Open the registrar", "link": "https://registrar.example.com/domains"},
               {"text": "Enter this coupon at checkout", "value": "RENEW-2026"},
               {"text": "Pay and confirm in your bank's app"}]},
    {"project": "Mobile app", "title": "Record the checkout on your phone", "key": "mobile/checkout", "kind": "do", "minutes": 4,
     "priority": 30, "tried": "An emulator, but the reviewer asks for a real phone.",
     "why": "The store reviewer asked for a recording of a purchase.",
     "steps": [{"text": "Record the checkout from basket to receipt"},
               {"text": "Add the recording here", "upload": True, "accept": "video/*", "label": "Screen recording"}]},
    {"project": "Shop", "title": "Wait for the payment provider's check", "key": "shop/check", "waiting_on": "Payment provider (1 to 2 days)"},
]


class Demo(ChromeCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        for t in TASKS:
            self.store.upsert(dict(t), actor=t["key"].split("/")[0] + "/agent")
        self.tab = self.phone()
        self.frames = []        # (picture of the phone, tap point or None, terminal lines, seconds)
        self.term = []

    def phone(self, dark=True):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Emulation.setDeviceMetricsOverride", width=W, height=H, deviceScaleFactor=2, mobile=True)
        tab.call("Emulation.setTouchEmulationEnabled", enabled=True)
        tab.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark" if dark else "light"},
                                                         {"name": "prefers-reduced-motion", "value": "reduce"}])
        s = self.srv.app.sessions.create()
        tab.call("Page.addScriptToEvaluateOnNewDocument", source=f"sessionStorage.setItem('ftask_session', {json.dumps(s)});")
        return tab

    def go(self, frag, ready):
        self.tab.call("Page.navigate", url="about:blank")
        self.tab.call("Page.navigate", url=f"http://localhost:{self.srv.server_address[1]}/{frag}")
        self.until(self.tab, "document.readyState==='complete' && " + ready)
        self.pause(500)

    def pause(self, ms):
        self.ev(self.tab, f"new Promise(r => setTimeout(() => r(1), {ms}))")

    def png(self):
        return base64.b64decode(self.tab.call("Page.captureScreenshot", format="png")["data"])

    def shot(self, name):
        (OUT / name).write_bytes(self.png())

    def frame(self, seconds, tap=None):
        self.frames.append((self.png(), tap, list(self.term), seconds))

    def find(self, text, sel="button, a, label, li"):
        """The smallest visible element whose own text starts with `text`, scrolled into view -> its centre."""
        r = self.ev(self.tab, """(() => { const t = %s; const all = [...document.querySelectorAll(%s)].filter(e => e.offsetParent
            && e.textContent.replace(/\\s+/g, ' ').trim().startsWith(t)); const e = all.sort((a, b) => a.textContent.length - b.textContent.length)[0];
            if (!e) return null; const q = e.getBoundingClientRect(); if (q.top < 80 || q.bottom > innerHeight - 90)
            e.scrollIntoView({block: 'center'}); const r = e.getBoundingClientRect();
            return [r.left + Math.min(r.width / 2, 120), r.top + r.height / 2]; })()""" % (json.dumps(text), json.dumps(sel)))
        if not r:
            self.fail(f"not on the page: {text}")
        return r

    def tap(self, text, sel="button, a, label, li", before=0.7, after=0.9):
        x, y = self.find(text, sel)
        self.pause(250)
        self.frame(before)
        self.frame(0.3, (x, y))
        for kind in ("mousePressed", "mouseReleased"):
            self.tab.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
        self.tab.call("Input.dispatchMouseEvent", type="mouseMoved", x=1, y=1)     # a finger leaves no hover behind
        self.pause(700)
        self.frame(after)


    # ---- the story

    def say(self, *lines):
        self.term += lines

    def test_story(self):
        self.say(("cmd", "ftask add --key website/launch ..."), ("out", "created k3m9xq [website/launch]"),
                 ("cmd", "ftask wait website/launch --for done"), ("dim", "waiting for you ..."))
        self.go("", "document.body.innerText.includes('Renew the domain')")
        self.ev(self.tab, "[...document.querySelectorAll('button')].filter(b => b.textContent.trim() === 'Got it').forEach(b => b.click()), 1")
        self.pause(400)
        self.shot("phone-1-todo.png")
        self.frame(1.2)
        self.tap("Choose the launch day and approve", "main *", before=0.1, after=1.6)
        self.shot("phone-2-question.png")
        self.tap("Thursday (recommended)", before=0.1, after=1.0)
        self.find("Approve as written", "li.approve-step button")
        self.pause(400)
        self.shot("phone-3-approve.png")
        self.frame(2.4)
        self.tap("Approve as written", "li.approve-step button", before=0.1, after=1.2)
        self.tap("Mark done", before=0.1, after=0.5)
        t = self.store.get("website/launch")
        self.assertEqual((t["status"], t["answers"][0], t["answers"][1]["decision"]), ("done", ["Thursday (recommended)"], "as_written"))
        self.term.pop()
        self.say(("ok", "done  Choose the launch day and approve ..."), ("cmd", "ftask show website/launch"),
                 ("out", "answer: Thursday (recommended)"))
        self.frame(1.8)
        self.pause(6000)        # the "Done" message goes away
        self.say(("cmd", "ftask approved website/launch 2 --text-only"), ("out", "Hi Sam, The new site is ready. ..."),
                 ("dim", "sends exactly that text"))
        self.frame(1.8)
        self.say(("cmd", 'ftask handled website/launch "Email sent, launch set"'))
        self.frame(2.6)
        self.go("#task=website/renew-domain", "document.body.innerText.includes('coupon')")
        self.shot("phone-4-steps.png")
        self.compose()

    # ---- the pictures

    def compose(self):
        """Lay each phone picture beside the terminal in one page, photograph it, and join them into a GIF and an MP4."""
        work = self.tmp / "scenes"
        work.mkdir()
        stage = self.new_tab("about:blank")
        stage.call("Page.enable")
        stage.call("Emulation.setDeviceMetricsOverride", width=960, height=720, deviceScaleFactor=2, mobile=False)
        listing = []
        for n, (png, tap, term, seconds) in enumerate(self.frames):
            (work / f"p{n}.png").write_bytes(png)
            page = work / f"s{n}.html"
            page.write_text(scene(f"p{n}.png", tap, term), encoding="utf-8")
            stage.call("Page.navigate", url=page.as_uri())
            self.until(stage, "document.readyState==='complete' && document.images[0].naturalWidth > 0")
            self.ev(stage, "document.fonts.ready.then(() => 1)")
            pic = work / f"f{n}.png"
            pic.write_bytes(base64.b64decode(stage.call("Page.captureScreenshot", format="png")["data"]))
            listing += [f"file '{pic}'", f"duration {seconds}"]
        listing.append(f"file '{pic}'")
        (work / "list.txt").write_text("\n".join(listing))
        src = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt")]
        subprocess.run(src + ["-vf", "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=full[p];"
                              "[b][p]paletteuse=dither=none:diff_mode=rectangle", str(OUT / "demo.gif")], check=True)
        subprocess.run(src + ["-vf", "fps=30,scale=1920:-2,format=yuv420p", "-c:v", "libx264", "-crf", "20", "-movflags", "+faststart",
                              str(OUT / "demo.mp4")], check=True)


def scene(png, tap, term):
    rows = "".join(f'<p class="{k}">{"<b>$</b> " if k == "cmd" else ""}{html.escape(t)}</p>' for k, t in term)
    ring = f'<i style="left:{tap[0]:.0f}px;top:{tap[1]:.0f}px"></i>' if tap else ""
    return f"""<!doctype html><meta charset="utf-8"><style>
* {{ box-sizing: border-box; margin: 0; }}
body {{ width: 960px; height: 720px; overflow: hidden; background: #000; font-family: "Mona Sans", system-ui, sans-serif; color: #f4f6f7; }}
.side {{ position: absolute; left: 44px; top: 0; height: 720px; width: 490px; display: flex; flex-direction: column; justify-content: center; gap: 14px; }}
h2 {{ font-size: 15px; font-weight: 600; color: #9aa3a9; }}
.term {{ background: linear-gradient(165deg, #1a1f22, #0d1011 46%, #0a0c0d); border: 1px solid #272d31; color: #e3e8ea; border-radius: 12px; padding: 22px 24px; height: 380px; font: 14.5px/1.5 ui-monospace, "DejaVu Sans Mono", monospace; }}
.term p {{ margin-bottom: 9px; overflow-wrap: anywhere; }}
.term b {{ color: #9aa3a9; font-weight: 400; }} .out {{ color: #c3cace; }} .dim {{ color: #9aa3a9; }} .ok {{ color: #f0c793; }}
.phone {{ position: absolute; right: 48px; top: 26px; width: {W * SCALE + 20:.0f}px; height: {H * SCALE + 20:.0f}px; border-radius: 40px; background: linear-gradient(150deg, #8e989d, #23292c 30%, #0d1011 70%, #59636a); padding: 10px; }}
.screen {{ width: {W * SCALE:.0f}px; height: {H * SCALE:.0f}px; border-radius: 31px; overflow: hidden; }}
.in {{ position: relative; width: {W}px; height: {H}px; transform: scale({SCALE}); transform-origin: 0 0; }}
img {{ width: {W}px; height: {H}px; display: block; }}
i {{ position: absolute; width: 56px; height: 56px; margin: -28px 0 0 -28px; border-radius: 50%; background: rgb(156 196 245 / .28); border: 2px solid #a9c4f7; }}
</style><div class="side"><h2>Your agent, on your computer</h2><div class="term">{rows}</div></div>
<div class="phone"><div class="screen"><div class="in"><img src="{png}" alt="">{ring}</div></div></div>"""


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    unittest.main(argv=sys.argv[:1])
