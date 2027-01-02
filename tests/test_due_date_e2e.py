"""What "today" is for a parked task: the day where they are, not the date in UTC, in a real headless Chrome."""
from datetime import datetime, timedelta, timezone

from test_board_page_e2e import CardCase

# One of the two always has another date than UTC, whenever the test runs.
ZONES = (("Pacific/Kiritimati", 14), ("Etc/GMT+12", -12))
BADGE = "(b => b && [b.textContent, b.classList.contains('due')])(document.querySelector('.card .badges [data-parked]'))"
IN_LIST = "[...document.querySelectorAll('.tag')].map(e => e.textContent).filter(s => /^(Due|From) /.test(s))"


class DueDateTests(CardCase):
    def test_the_open_card_and_the_list_say_the_same_day(self):
        for zone, hours in ZONES:
            here = datetime.now(timezone(timedelta(hours=hours))).date()
            for days, words, due in ((-1, "Due since ", True), (0, "Due today", True), (1, "From ", False)):
                with self.subTest(zone=zone, days=days):
                    day = here + timedelta(days=days)
                    self.make(waiting_on=f"date {day}")
                    self.open(self.KEY)
                    self.tab.call("Emulation.setTimezoneOverride", timezoneId=zone)
                    self.reload_tab(self.tab)
                    self.until(self.tab, BADGE)
                    self.assertEqual(self.js(BADGE), [words if days == 0 else words + str(day), due])
                    shown = self.js(IN_LIST)
                    self.assertEqual(len(shown), 1, shown)
                    self.assertTrue(shown[0].startswith(words), shown)

    def test_a_board_left_open_over_midnight(self):
        """The clock of the page goes on a day, and nothing else happens: no press, nothing from an agent."""
        self.make(waiting_on=f"date {datetime.now().date() + timedelta(days=1)}")
        self.open(self.KEY, script="const D = Date; window.__on = 0; window.Date = class extends D { constructor(...a) { a.length ? super(...a) : super(D.now() + __on); } "
                  "static now() { return D.now() + __on; } }; const every = window.setInterval; window.setInterval = (f, ms, ...a) => every(f, Math.min(ms, 2000), ...a);")
        self.until(self.tab, BADGE)
        self.assertEqual([self.js(BADGE)[1], self.js(IN_LIST)[0][:5]], [False, "From "])
        self.js("window.__on = 86400000")
        self.until(self.tab, f"({BADGE} || [])[0] === 'Due today' && {IN_LIST}[0] === 'Due today'")
