"""The board's frame around plugin pages.

A plugin answers with a whole HTML document of its own. The board keeps its content and puts it inside
the same shell as the board itself: the brand, the views and every plugin tab (a sidebar on a desk, a top bar on a tablet, a
bottom tab bar on a phone), the shared theme (theme.css: fonts and design tokens) and one set of content rules that give the
plugin's tables, cards, buttons, forms, chips and tab rows the board's look. Plugin pages may run no script of their own
(their CSP), so the frame has none either: plain links only. (server.py adds the board's own nonce script: OUT_JS to every page, FORM_JS to
one that has a form token field.)

frame(page_html, mount, plugins, sub) -> str. A page that is not a whole document (no <body>) is returned unchanged.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

THEME_PATH = Path(__file__).with_name("theme.css")

ICONS = {
    "todo": '<circle cx="12" cy="12" r="8.5"/><path d="M8.5 12.2l2.4 2.4 4.6-4.8"/>',
    "waiting": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "done": '<path d="M4 7h16M4 12h10M4 17h7"/><path d="M15 16.5l2 2 4-4.2"/>',
    "ask": '<path d="M20.5 11.6a8 8 0 0 1-11.7 7.1L4 20l1.4-4.4A8 8 0 1 1 20.5 11.6z"/>',
    "default": '<rect x="4" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.5"/>'
               '<rect x="4" y="13.5" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.5"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
}


def _icon(name):
    return ('<svg class="i" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' + ICONS.get(name, ICONS["default"]) + "</svg>")


FRAME_CSS = r"""
*, *::before, *::after { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; text-size-adjust: 100%; }
body.pf { margin: 0; background: var(--paper); color: var(--ink); font: 400 var(--t-md)/1.55 var(--sans); -webkit-font-smoothing: antialiased; font-kerning: normal; }
.pf :focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; border-radius: var(--r1); }
.pf svg.i { width: 20px; height: 20px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.9; stroke-linecap: round; stroke-linejoin: round; }
.pf-skip { position: absolute; left: 8px; top: -80px; background: var(--surface); color: var(--ink); padding: 10px 14px; border: 2px solid var(--focus); border-radius: var(--r1); z-index: 60; }
.pf-skip:focus { top: 8px; }
.pf-brand { display: flex; align-items: center; gap: 10px; min-height: 44px; color: var(--ink); text-decoration: none; font: 600 expanded 1.2rem/1 var(--display); letter-spacing: -.03em; }
.pf-mark { display: grid; place-items: center; color: var(--ink); flex: none; }
.pf-mark svg.i { width: 22px; height: 22px; stroke-width: 2.8; stroke-linecap: square; stroke-linejoin: miter; }
.pf-nav { display: flex; }
.pf-nav a { display: flex; align-items: center; gap: 10px; color: var(--ink-2); text-decoration: none; font-weight: 600; }
.pf-nav a[aria-current="page"] { color: var(--ink); }
.pf-nav a { position: relative; }
.pf-n { font: 700 var(--t-xs)/18px var(--sans); min-width: 20px; padding: 0 6px; text-align: center; border-radius: 999px; background: var(--go); color: var(--go-ink); }
.pf-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.pf-main { min-width: 0; }
.pf-in { max-width: 1180px; margin: 0 auto; padding: var(--s5) clamp(var(--s4), 3vw, var(--s7)) var(--s7); }

/* phone: top bar, content, bottom tab bar (thumb reach) */
@media (max-width: 759px) {
  .pf-side { position: sticky; top: 0; z-index: 30; display: flex; align-items: center; padding: calc(var(--s2) + env(safe-area-inset-top)) var(--s4) var(--s2);
    background: var(--paper); border-bottom: 1px solid var(--rule); min-height: 52px; }
  .pf-brand { font-size: 1.1rem; }
  .pf-nav { position: fixed; left: 0; right: 0; bottom: 0; z-index: 40; height: calc(var(--tabbar) + env(safe-area-inset-bottom)); padding: 0 4px env(safe-area-inset-bottom);
    background: var(--surface); border-top: 1px solid var(--rule); justify-content: space-around; }
  .pf-nav a { flex: 1 1 0; flex-direction: column; justify-content: center; gap: 3px; font-size: .72rem; font-weight: 700; min-width: 0; padding: 6px 2px; }
  .pf-nav a span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
  .pf-nav a svg.i { width: 24px; height: 24px; }
  .pf-nav a[aria-current="page"] { color: var(--go-text); }
  .pf-n { position: absolute; top: 4px; left: calc(50% + 6px); font-size: .66rem; padding: 0 5px; min-width: 18px; line-height: 1.5; }
  .pf-in { padding: var(--s4) var(--s4) calc(var(--tabbar) + env(safe-area-inset-bottom) + var(--s6)); }
}
@media (max-width: 15em) { .pf-nav a { font-size: .54rem; } }   /* a phone with text at 200% */
/* tablet: one top bar */
@media (min-width: 760px) and (max-width: 1179px) {
  .pf-side { position: sticky; top: 0; z-index: 30; display: flex; align-items: center; gap: var(--s5); padding: var(--s2) var(--s4); background: var(--paper); border-bottom: 1px solid var(--rule); flex-wrap: wrap; }
  .pf-nav { gap: 2px; flex-wrap: wrap; }
  .pf-nav a { min-height: 44px; padding: 6px 12px; border-radius: var(--r2); }
  .pf-nav a svg.i { display: none; }
  .pf-nav a:hover { background: var(--sunken); color: var(--ink); }
  .pf-nav a[aria-current="page"] { background: var(--surface); box-shadow: var(--shadow-1), inset 0 0 0 1px var(--rule); }
}
[hidden] { display: none !important; }
/* desktop: the board's sidebar */
@media (min-width: 1180px) {
  body.pf { display: grid; grid-template-columns: 260px minmax(0, 1fr); min-height: 100dvh; }
  .pf-side { position: sticky; top: 0; height: 100dvh; overflow-y: auto; display: flex; flex-direction: column; gap: var(--s5);
    padding: var(--s5) var(--s3) var(--s4); border-right: 1px solid var(--rule); background: var(--sunken); }
  .pf-brand { padding: 0 var(--s3); }
  .pf-nav { flex-direction: column; gap: 2px; }
  .pf-nav a { min-height: 42px; padding: 8px 12px; border-radius: var(--r2); }
  .pf-nav a:hover { background: color-mix(in oklch, var(--ink) 5%, transparent); color: var(--ink); }
  .pf-nav a[aria-current="page"] { background: var(--surface); box-shadow: var(--shadow-1), inset 0 0 0 1px var(--rule); }
  .pf-nav a.pf-plugin:first-of-type { margin-top: var(--s3); }
}
@media (min-width: 1600px) { body.pf { grid-template-columns: 280px minmax(0, 1fr); } }
@media (min-width: 2200px) { html { font-size: 118.75%; } body.pf { grid-template-columns: 340px minmax(0, 1fr); } .pf-in { max-width: 1400px; margin: 0; } }
@media (max-height: 500px) and (max-width: 759px) { :root { --tabbar: 48px; } .pf-nav a { flex-direction: row; gap: 8px; } .pf-n { position: static; } }
"""

# The plugin's own CSS reads these names (every plugin shares them): point them at the board's tokens.
PLUGIN_VARS = r"""
:root { --fg: var(--ink); --muted: var(--ink-2); --mut: var(--ink-2); --bg: var(--paper); --card: var(--surface); --line: var(--rule-2);
  --accent: var(--link); --ok: var(--go-text); --warn: var(--ask-text); --bad: var(--hot); --surface2: var(--sunken); --fs-sm: var(--t-sm); }
"""

# One look for the common parts of every plugin page. Comes after the plugin's own CSS, so at equal specificity it wins.
CONTENT_CSS = r"""
.pf-main { font-size: var(--t-md); }
.pf-main .top > a[href="/"], .pf-main a.back-board { display: none; }       /* the frame has the way back */
.pf-main main { max-width: none; margin: 0; padding: 0; min-width: 0; }
.pf-in, .pf-in > * { min-width: 0; }
.pf-main h1 { font: 700 clamp(1.7rem, 1.35rem + 1.1vw, 2.2rem)/1.15 var(--display); letter-spacing: -.025em; margin: var(--s2) 0 var(--s2); color: var(--ink); }
.pf-main h1:has(~ h1) { display: none; }                      /* one main heading a page: a section's own title wins */
.pf-main h2 { font: 700 1.15rem/1.3 var(--sans); letter-spacing: -.01em; margin: var(--s6) 0 var(--s3); color: var(--ink); }
.pf-main h3 { font: 700 1.02rem/1.35 var(--sans); margin: var(--s4) 0 var(--s2); }
.pf-main p { max-width: 72ch; }
.pf-main .sub, .pf-main .hint, .pf-main .muted, .pf-main .why, .pf-main small { color: var(--ink-2); }
.pf-main .sub { font-size: var(--t-md); margin: 0 0 var(--s4); }
.pf-main a { color: var(--link); text-underline-offset: 3px; text-decoration-thickness: 1px; }
.pf-main .top { display: flex; gap: var(--s4); flex-wrap: wrap; align-items: center; min-height: 0; margin: 0 0 var(--s2); }
.pf-main .top a { min-height: 44px; display: inline-flex; align-items: center; font-weight: 600; }
/* tab rows inside a page (Overview, Website, ...): the board's filter row */
.pf-main nav.tabs { display: flex; flex-wrap: nowrap; max-width: 100%; min-width: 0; gap: var(--s2); border: 0; margin: var(--s3) 0 var(--s4); overflow-x: auto; scrollbar-width: none; padding-bottom: 2px; }
.pf-main nav.tabs::-webkit-scrollbar { display: none; }
.pf-main nav.tabs a { flex: none; display: inline-flex; align-items: center; min-height: 44px; padding: 6px 14px; border: 1px solid var(--rule-2); border-radius: 999px;
  color: var(--ink-2); text-decoration: none; font-weight: 600; font-size: var(--t-sm); margin: 0; white-space: nowrap; }
.pf-main nav.tabs a:hover { background: var(--sunken); color: var(--ink); }
.pf-main nav.tabs a[aria-current="page"] { background: var(--ink); color: var(--paper); border-color: var(--ink); }
/* filter rows of links (Key events, Everything, Emails...): the board's chips */
.pf-main .chips { display: flex; flex-wrap: wrap; gap: var(--s2); }
.pf-main .chips > a { display: inline-flex; align-items: center; gap: 6px; min-height: 44px; padding: 6px 14px; border: 1px solid var(--rule-2); border-radius: 999px;
  color: var(--ink-2); text-decoration: none; font-weight: 600; font-size: var(--t-sm); }
.pf-main .chips > a:hover { background: var(--sunken); color: var(--ink); }
.pf-main .chips > a[aria-current], .pf-main .chips > a.on, .pf-main .chips > a.current { background: var(--ink); color: var(--paper); border-color: var(--ink); }
.pf-main .chips > a[aria-current] *, .pf-main .chips > a.on * { color: inherit; opacity: .8; }
/* cards and tiles */
.pf-main .card { background: var(--surface); border: 1px solid var(--rule); border-radius: var(--r3); padding: var(--s4); box-shadow: var(--shadow-1); }
.pf-main .cards { gap: var(--s3); }
.pf-main .card b { font: 700 1.6rem/1.15 var(--display); letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
/* tables: ruled, quiet header, numbers aligned; on a phone they scroll sideways inside their own box */
.pf-main table { width: 100%; border-collapse: separate; border-spacing: 0; background: var(--surface); border: 1px solid var(--rule); border-radius: var(--r3);
  overflow: hidden; font-size: var(--t-sm); box-shadow: var(--shadow-1); }
.pf-main th { white-space: nowrap; text-align: left; padding: 10px 12px; background: var(--sunken); color: var(--ink-3); font: 700 var(--t-xs)/1.3 var(--sans);
  text-transform: uppercase; letter-spacing: .05em; border: 0; }
.pf-main td { padding: 12px; border: 0; border-top: 1px solid var(--rule); vertical-align: top; line-height: 1.45; }
.pf-main tr:first-child td { border-top: 0; }
.pf-main .card > table { border: 0; box-shadow: none; border-radius: var(--r2); background: transparent; }   /* no box inside a box */
.pf-main .card:has(> table:only-child) { padding: var(--s2); }
.pf-main td.n, .pf-main .num, .pf-main td.money { font-variant-numeric: tabular-nums; white-space: nowrap; }
/* phone: a table with a header row becomes one small card per row ("label  value" lines); Hick and Fitts over sideways scrolling */
@media (max-width: 759px) {
  .pf-main table.pf-cards, .pf-main table.pf-cards tbody, .pf-main table.pf-cards tr, .pf-main table.pf-cards td { display: block; width: 100%; }
  .pf-main table.pf-cards { background: transparent; border: 0; box-shadow: none; border-radius: 0; min-width: 0 !important; width: 100% !important; }
  .pf-main table.pf-cards td { text-align: left !important; white-space: normal !important; width: auto !important; }
  .pf-main [class*="wrap"]:has(> table.pf-cards) { overflow: visible !important; }
  .pf-main table.pf-cards thead, .pf-main table.pf-cards tr:has(> th) { display: none; }
  .pf-main table.pf-cards tr { background: var(--surface); border: 1px solid var(--rule); border-radius: var(--r3); padding: var(--s2) var(--s4); margin: 0 0 var(--s3); box-shadow: var(--shadow-1); }
  .pf-main table.pf-cards td { border: 0; padding: 7px 0 7px calc(34% + var(--s3)); position: relative; min-height: 2.2em; overflow-wrap: anywhere; }
  .pf-main table.pf-cards td + td { border-top: 1px solid var(--rule); }
  .pf-main table.pf-cards td::before { content: attr(data-label); position: absolute; left: 0; top: 9px; width: 34%; font: 700 var(--t-xs)/1.35 var(--sans);
    text-transform: uppercase; letter-spacing: .05em; color: var(--ink-3); }
  .pf-main table.pf-cards td > * { max-width: 100%; }
  .pf-main table.pf-cards td:empty { display: none; }               /* no value: no line */
  .pf-main table.pf-cards td + td { border-top: 1px solid var(--rule); }
  .pf-main table.pf-cards td:not([data-label])::before, .pf-main table.pf-cards td[data-label=""]::before { content: none; }
  .pf-main table.pf-cards td:not([data-label]), .pf-main table.pf-cards td[data-label=""] { padding-left: 0; }
  .pf-main table:not(.pf-cards) { display: block; max-width: 100%; min-width: 0 !important; overflow-x: auto; overscroll-behavior-x: contain; }
}
/* chips and status words */
.pf-main .chip { display: inline-flex; align-items: center; gap: 5px; font: 700 var(--t-xs)/1.4 var(--sans); padding: 2px 9px; border-radius: 999px; border: 0;
  background: var(--sunken); color: var(--ink-2); white-space: nowrap; margin-left: 0; }
.pf-main .chip.ok, .pf-main .chip.good { background: var(--go-soft); color: var(--go-text); }
.pf-main .chip.warn, .pf-main .chip.due { background: var(--ask-soft); color: var(--ask-text); }
.pf-main .chip.bad { background: var(--hot-soft); color: var(--hot); }
/* buttons and fields */
.pf-main button, .pf-main .btn, .pf-main input[type=submit] {
  display: inline-flex; align-items: center; justify-content: center; gap: var(--s2); min-height: 44px; padding: 8px 16px; font: 600 var(--t-md)/1.2 var(--sans);
  color: var(--ink); background: var(--surface); border: 1px solid var(--rule-2); border-radius: var(--r2); cursor: pointer; text-decoration: none;
  transition: background-color .15s, border-color .15s; }
.pf-main button:hover, .pf-main .btn:hover { background: var(--sunken); border-color: var(--ctl); }
.pf-main button.pri, .pf-main .btn.pri, .pf-main button[type=submit].primary { background: var(--metal) border-box; border-color: transparent; color: var(--go-ink); }
.pf-main button.pri:hover, .pf-main .btn.pri:hover { filter: brightness(1.12); }
.pf-main button.danger { color: var(--hot); border-color: color-mix(in oklch, var(--hot) 45%, var(--rule-2)); background: var(--surface); }
.pf-main button[disabled] { opacity: .55; cursor: not-allowed; }
.pf-main input[type=text], .pf-main input[type=search], .pf-main input[type=email], .pf-main input[type=url], .pf-main input[type=number], .pf-main select, .pf-main textarea {
  font: inherit; color: var(--ink); background: var(--surface); border: 1px solid var(--rule-2); border-radius: var(--r2); min-height: 44px; padding: 8px 12px; max-width: 100%; }
.pf-main textarea { font-family: var(--mono); line-height: 1.55; }
.pf-main input:focus, .pf-main select:focus, .pf-main textarea:focus { border-color: var(--focus); outline: none; box-shadow: 0 0 0 3px color-mix(in oklch, var(--focus) 22%, transparent); }
.pf-main select:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }    /* Safari draws no shadow on a list box */
.pf-main input[type=search] { min-width: min(100%, 280px); }
.pf-main input[type=checkbox] { width: 22px; height: 22px; accent-color: var(--go); }
.pf-main label { color: var(--ink); }
/* messages, empty states, details */
.pf-main .msg { border: 0; border-radius: var(--r2); padding: 10px 14px; background: var(--sunken); }
.pf-main .msg.ok { background: var(--go-soft); color: var(--go-text); }
.pf-main .msg.warn { background: var(--ask-soft); color: var(--ask-text); }
.pf-main .msg.bad { background: var(--hot-soft); color: var(--hot); }
.pf-main .empty { color: var(--ink-2); padding: var(--s5) 0; }
.pf-main details > summary { cursor: pointer; font-weight: 600; min-height: 44px; display: flex; align-items: center; }
.pf-main pre, .pf-main code { font-family: var(--mono); }
.pf-main pre { background: var(--code-bg); border: 1px solid var(--rule); border-radius: var(--r2); padding: 10px 12px; overflow-x: auto; }
.pf-main ul, .pf-main ol { padding-left: 1.3em; }
.pf-main li { margin: 4px 0; }
.pf-main hr { border: 0; border-top: 1px solid var(--rule); margin: var(--s5) 0; }
@media (prefers-reduced-motion: reduce) { .pf *, .pf *::before, .pf *::after { transition-duration: .01ms !important; animation-duration: .01ms !important; } }
"""


def _parse(page: str):
    """(title, head styles, body attrs, body inner) of a whole document, or None."""
    m_body = re.search(r"<body\b([^>]*)>(.*)</body>", page, re.S | re.I)
    if not m_body:
        return None
    head = page[: m_body.start()]
    title = re.search(r"<title>(.*?)</title>", head, re.S | re.I)
    styles = re.findall(r"<style\b[^>]*>.*?</style>", head, re.S | re.I)
    metas = re.findall(r'<meta\s+http-equiv="refresh"[^>]*>', head, re.I)  # the Write tab's status page refreshes itself
    return (title.group(1).strip() if title else "Board"), styles, metas, m_body.group(2)


_TABLE = re.compile(r"<table\b.*?</table>", re.S | re.I)
_TH = re.compile(r"<th\b[^>]*>(.*?)</th>", re.S | re.I)
_TR = re.compile(r"<tr\b[^>]*>.*?</tr>", re.S | re.I)
_TD = re.compile(r"<td\b", re.I)
_TAGS = re.compile(r"<[^>]+>")


def label_cells(body: str) -> str:
    """Give every table cell its column's name (data-label), so a phone can show each row as a small card of
    'label: value' lines instead of a table squeezed into 390 px. Tables without a header row are left alone."""
    def one(m):
        t = m.group(0)
        heads = [html.escape(html.unescape(_TAGS.sub("", h)).strip(), quote=True) for h in _TH.findall(t)]
        if not heads:
            return t

        def row(r):
            n = [0]

            def cell(_):
                i = n[0]; n[0] += 1
                return f'<td data-label="{heads[i]}"' if i < len(heads) and heads[i] else "<td"
            return _TD.sub(cell, r.group(0))
        return '<table class="pf-cards"' + _TR.sub(row, t)[len("<table"):]
    return _TABLE.sub(one, body)


def nav_items(plugins, mount):
    """[(href, label, icon, current, is_plugin)]: the board's views, then every plugin tab."""
    items = [("/#view=todo", "To do", "todo", False, False), ("/#view=waiting", "Waiting", "waiting", False, False),
             ("/#view=done", "Done", "done", False, False)]
    for p in plugins:
        m = p["mount"]
        items.append((f"/x/{m}", p["label"], m if m in ICONS else "default", m == mount, True))
    return items


def _badge(mount, badges) -> str:
    n = (badges or {}).get(mount) or 0
    return f'<b class="pf-n">{int(n)}<i class="pf-sr"> new</i></b>' if n else ""


def frame(page: str, mount: str, plugins, path: str = "", badges=None, look: str = "") -> str:
    parsed = _parse(page)
    if not parsed:
        return page
    title, styles, metas, body = parsed
    body = label_cells(body)
    cur_attr, plug_attr = ' aria-current="page"', ' class="pf-plugin"'
    nav = "".join(
        f'<a href="{html.escape(href)}"{cur_attr if cur else ""}{plug_attr if plug else ""}>'
        f"{_icon(icon)}<span>{html.escape(label)}</span>{_badge(href.rsplit('/', 1)[-1] if plug else '', badges)}</a>"
        for href, label, icon, cur, plug in nav_items(plugins, mount))
    theme = THEME_PATH.read_text(encoding="utf-8")
    # a link to the page you are on is noise (Hick): the plugin's own link to itself at the top of its root page
    here = path.split("?")[0].rstrip("/") or f"/x/{mount}"
    role = "" if re.search(r"<main\b|role=.?main\b", body, re.I) else " role=\"main\""
    self_link = (f'.pf-main .top > a[href="{html.escape(here)}"], .pf-main .top > a[href="{html.escape(here)}/"] {{ display: none; }}'
                 if re.fullmatch(r"/x/[a-z0-9/_.-]*", here) else "")
    return ("<!doctype html>\n<html lang=\"en-GB\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1, viewport-fit=cover\">\n"
            "<meta name=\"color-scheme\" content=\"light dark\">\n" + "".join(metas) +
            f"<title>{title}</title>\n"
            "<link rel=\"preload\" href=\"/fonts/mona-sans.woff2\" as=\"font\" type=\"font/woff2\" crossorigin>\n"
            f"<style>{theme}{FRAME_CSS}</style>\n" + "\n".join(styles) + f"\n<style>{PLUGIN_VARS}{CONTENT_CSS}{self_link}{look}</style>\n</head>\n"
            "<body class=\"pf\">\n<a class=\"pf-skip\" href=\"#pf-main\">Skip to the content</a>\n"
            "<header class=\"pf-side\"><a class=\"pf-brand\" href=\"/\"><span class=\"pf-mark\">" + _icon("check") + "</span>ftask</a>"
            f"<nav class=\"pf-nav\" aria-label=\"Views\">{nav}</nav></header>\n"
            f"<div class=\"pf-main\" id=\"pf-main\"{role}><div class=\"pf-in\">{body}</div></div>\n</body>\n</html>\n")
