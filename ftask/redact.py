"""Streaming-mode redaction: the one place that decides what is safe to show on air.

The board is sometimes shown live (Twitch / YouTube). In streaming mode the server never sends the real text to the
browser: every string that reaches the page goes through `redact_text` (or one of the structured helpers below), so
nothing sensitive can leak through hover titles, link hrefs, alt text, copy buttons, the page title or toasts.

Design rules
  * fail safe: when in doubt, mask. False positives (a long slug masked) are fine, a leaked key is not.
  * only the sensitive part is replaced; labels stay ("Policy number: <mask>") so the card still reads.
  * idempotent: redacting already redacted text changes nothing.
  * deterministic and context free (except `names=True`, which is switched on per task by `is_outreach`).

Extra terms (people, companies, anything) can be hidden everywhere by listing them, one per line, in
~/.config/ftask/stream-hide.txt (or the file named by FTASK_STREAM_HIDE_FILE).
"""
from __future__ import annotations

import functools
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from . import osdep, paths

MASK = "•••• hidden on stream"
_B = "•"  # the mask starts with this; patterns refuse to match a value that already starts with it


# --------------------------------------------------------------------------------------------------------------
# helpers

def _sub(pattern, repl, flags=0):
    return (re.compile(pattern, flags), repl)


def _m(_match):
    return MASK


def _label_then_mask(match):
    """Keep everything up to the last group (the label), mask the last group."""
    whole = match.group(0)
    last = match.lastindex
    start = match.start(last) - match.start(0)
    return whole[:start] + MASK


# --------------------------------------------------------------------------------------------------------------
# URLs and paths

_URL = re.compile(r"""(?i)\b(?:https?|ftp)://[^\s<>"'`]+|\bwww\.[^\s<>"'`]+\.[a-z]{2,}[^\s<>"'`]*""")
_MAILTO = re.compile(r"(?i)\bmailto:[^\s<>\"'`]+")
_PLAIN_SEG = re.compile(r"^[A-Za-z][A-Za-z_-]{0,30}(?:\.[A-Za-z]{2,5})?$")
_PROFILE_SEGS = {"in", "pub", "u", "user", "users", "profile", "profiles", "people", "id", "ids", "account",
                 "accounts", "customer", "customers", "c", "channel", "company", "team", "teams", "member", "members"}
_TRAIL = ".,;:!?)]}>'\""


def redact_url(url: str) -> str:
    """Domain only. mailto: links are fully masked."""
    u = (url or "").strip()
    if not u:
        return u
    if re.match(r"(?i)mailto:", u):
        return MASK
    probe = u if re.match(r"(?i)[a-z][a-z0-9+.-]*://", u) else "http://" + u
    try:
        host = urlsplit(probe).hostname
    except ValueError:
        host = None
    return host or MASK


def _url_repl(m):
    raw = m.group(0)
    trail = ""
    while raw and raw[-1] in _TRAIL:
        trail = raw[-1] + trail
        raw = raw[:-1]
    probe = raw if re.match(r"(?i)[a-z][a-z0-9+.-]*://", raw) else "http://" + raw
    try:
        p = urlsplit(probe)
        host = p.hostname
        netloc_plain = host is not None and "@" not in p.netloc
        segs = [s for s in p.path.split("/") if s]
        keep_path = (netloc_plain and not p.query and not p.fragment and len(segs) <= 2
                     and all(_PLAIN_SEG.match(s) and s.lower() not in _PROFILE_SEGS for s in segs))
    except ValueError:
        return MASK + trail
    if not host:
        return MASK + trail
    return (host + ("/" + "/".join(segs) if keep_path and segs else "")) + trail


_PATH_ROOTS = r"(?:/home/|/Users/|/root(?:/|(?=[\s'\"`,;)]|$))|~/|[A-Za-z]:\\Users\\)"
_PATH = re.compile(r"(?<![\w/.:~\\-])" + _PATH_ROOTS + r"""[^\s'"`<>|;,()\[\]{}]*""")


def redact_path(path: str) -> str:
    """A path under a home directory becomes its file name; other paths are returned unchanged."""
    return _PATH.sub(_path_repl, path) if isinstance(path, str) else path


def _path_repl(m):
    p = m.group(0)
    tail = p.rstrip("/\\")
    parts = re.split(r"[\\/]", tail)
    # "/home/<user>" or "~" alone: only a user directory, nothing worth showing
    if re.match(r"(?i)(/home/|/Users/|[A-Za-z]:\\Users\\)[^/\\]*$", tail) or tail in ("/root", "~"):
        return MASK
    name = parts[-1]
    return name or MASK


# --------------------------------------------------------------------------------------------------------------
# patterns, in the order they run

_UP = "A-Z" + "".join(c for c in map(chr, range(0xC0, 0x250)) if c.isupper())
_LOW = "a-z" + "".join(c for c in map(chr, range(0xC0, 0x250)) if c.islower()) + "\u0300-\u036f"
_NAME_WORD = rf"(?:[{_UP}]['’])?[{_UP}][{_LOW}]+(?:[-'’]?[{_UP}][{_LOW}]+)*"      # also McDonald, MacLeod, O'Brien, José
_NAME = _NAME_WORD + r"(?:[ \t]+" + _NAME_WORD + r"){0,2}"

_SECRET_PREFIXED = (
    r"(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{6,}"
    r"|(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}"
    r"|whsec_[A-Za-z0-9]{8,}"
    r"|ph[cxs]_[A-Za-z0-9]{8,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abposr]-[A-Za-z0-9-]{8,}"
    r"|xapp-[A-Za-z0-9-]{8,}"
    r"|(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[A-Z0-9]{12,}"
    r"|AIza[0-9A-Za-z_\-]{20,}"
    r"|ya29\.[0-9A-Za-z_\-]{20,}"
    r"|glpat-[A-Za-z0-9_\-]{16,}"
    r"|npm_[A-Za-z0-9]{30,}"
    r"|SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"
    r"|EAA[A-Za-z0-9]{30,}"
    r"|shp(?:at|ss|ca|pa)_[A-Fa-f0-9]{16,}"
)

_STRIPE_PREFIXES = (
    "cus|pi|pm|cs|plink|acct|sub|sch|in|ii|il|ch|re|price|prod|evt|seti|si|txn|po|src|tok|card|ba|rcpt|cn|dp|ic|"
    "ipi|link|prctbl|promo|coupon|cbtxn|fee|fr|ibt|mbt|obj|payout|pf|bpc|bps|tr|trr|us|pmc|pmd|cpmt|ppage|"
    "cs_live|cs_test"
)

_LABELS = (
    r"account|acct|a/c|customer|cust|client|merchant|business|asset|pixel|catalog|waba|policy|reference|ref|case|"
    r"ticket|claim|company|order|invoice|tracking|licen[cs]e|member(?:ship)?|vat|utr|paye|duns|ein|passport|"
    r"mandate|application|booking|confirmation|nino|ni|national insurance|sort[ -]?code|iban|swift|bic|"
    r"ads?|google ads?|meta|facebook|fb|stripe|tax"
)

_DATE = (
    r"(?:\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?[A-Za-z]{3,9}\.?,?\s+\d{2,4}"
    r"|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{2,4})"
)

_POSTCODE = r"[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}"
_STREET_WORDS = (r"Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Close|Way|Court|Ct|Place|Pl|Terrace|Gardens|"
                 r"Crescent|Square|Boulevard|Blvd|Hill|Row|Mews|Park|Green|Grove|Walk")

_NOT_MASKED = r"(?!" + _B + r")"

PASSES = [
    # --- private key blocks
    _sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", _m, re.S),
    # --- JWTs
    _sub(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*", _m),
    # --- vendor-prefixed secrets
    _sub(r"(?<![A-Za-z0-9])(?:" + _SECRET_PREFIXED + r")(?![A-Za-z0-9])", _m),
    # --- Authorization / Bearer / Basic
    _sub(r"(?i)\b(?:bearer|basic)\s+" + _NOT_MASKED + r"[A-Za-z0-9._~+/=\-]{8,}", _m),
    # --- --password foo, --api-key=foo, -p foo
    _sub(r"(?i)(--?(?:password|passwd|pass|token|secret|api[-_]?key|key|auth|client[-_]secret)(?:\s+|=))" + _NOT_MASKED
         + r"""("[^"\n]*"|'[^'\n]*'|[^\s'"]+)""", _label_then_mask),
    # --- key=value / "key": "value" / password is hunter2
    _sub(r"(?i)\b((?:api[_ \-]?key|apikey|(?:client|app|signing|webhook|access|private|secret|master|auth|encryption)"
         r"[_ \-]?(?:key|secret|token)|secret|token|password|passwd|pwd|passphrase|passcode|pass|pin|credentials?|"
         r"authorization|signature|key|otp|2fa code|recovery code|backup code|seed phrase)"
         r"""["']?(?:\s*[:=]\s*|\s+(?:is|was)\s+))""" + _NOT_MASKED + r"""("[^"\n]*"|'[^'\n]*'|[^\s,;&"'}\]]+)""",
         _label_then_mask),
    # --- UUIDs
    _sub(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", _m),
    # --- long hex, long base64 / token-looking runs (need a letter and a digit)
    _sub(r"\b[0-9a-fA-F]{24,}\b", _m),
    _sub(r"(?<![A-Za-z0-9_\-])(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])", _m),
    _sub(r"(?<![A-Za-z0-9+/])(?=[A-Za-z0-9+/]*\d)(?=[A-Za-z0-9+/]*[A-Za-z])(?=[A-Za-z0-9+/]*[+/])"
         r"[A-Za-z0-9+/]{40,}={0,2}", _m),
    # --- Stripe ids (need a digit or capital after the prefix so words like in_progress survive)
    _sub(r"(?<![A-Za-z0-9])(?:" + _STRIPE_PREFIXES + r")_(?:(?:live|test)_)?(?=[A-Za-z0-9]*[0-9A-Z])[A-Za-z0-9]{8,}(?![A-Za-z0-9])", _m),
    # --- Meta act_123 ids, Google Ads 123-456-7890
    _sub(r"(?i)\bact_\d{5,}\b", _m),
    _sub(r"(?<![\d-])\d{3}-\d{3}-\d{4}(?![\d-])", _m),
    # --- cards / IBAN / sort code / NI number / dates of birth
    _sub(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])", _m),
    _sub(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,4})?\b", _m),
    _sub(r"(?i)\b(sort[ -]?code\s*[:=#\-]?\s*)" + _NOT_MASKED + r"(\d{2}[- ]?\d{2}[- ]?\d{2})\b", _label_then_mask),
    _sub(r"(?<![\d-])\d{2}-\d{2}-\d{2}(?![\d-])", _m),
    _sub(r"(?i)\b[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z] ?\d{2} ?\d{2} ?\d{2} ?[A-D]\b", _m),
    _sub(r"(?i)\b((?:dob|d\.o\.b\.?|date of birth|birth ?date|born(?: on)?|birthday)\s*[:=\-]?\s*)" + _NOT_MASKED
         + r"(" + _DATE + r")", _label_then_mask),
    # --- labelled ids: "Policy number: HX12345", "company no 12345678", "customer id 123"
    _sub(r"(?i)\b((?:" + _LABELS + r")(?:\s+(?:no|num|number|id|ref|code|#))?\.?\s*[:=#]?\s*)" + _NOT_MASKED
         + r"((?=[^\s]*\d)[A-Za-z0-9](?:[A-Za-z0-9\-/_]|\.(?=[A-Za-z0-9]))*)", _label_then_mask),
    # --- reference formats: PP-L-123456, INV-2026-0001, HX12345678, SC123456
    _sub(r"\b[A-Z]{1,5}(?:-[A-Z0-9]{1,6})*-\d{4,}[A-Z0-9-]*\b", _m),
    _sub(r"\b[A-Z]{2,}\d{5,}[A-Z0-9]*\b", _m),
    # --- any long digit run: account numbers, company numbers, Meta business/asset ids, 10 digit Ads ids
    _sub(r"(?<![\d.])\d{8,}(?!\d)", _m),
    # --- addresses and postcodes
    _sub(r"\b\d{1,4}[A-Za-z]?(?:[-/]\d{1,4})?\s+[^\n]{3,90}?" + _POSTCODE + r"\b", _m),
    _sub(r"(?:[^,\n]{2,50},\s*){1,4}(?:[A-Za-z' .-]{2,30}\s)?" + _POSTCODE + r"\b", _m),
    _sub(r"\b" + _POSTCODE + r"\b", _m),
    _sub(r"\b\d{1,5}\s+(?:[A-Z][A-Za-z.'’-]*\s+){1,4}(?:" + _STREET_WORDS + r")\b\.?", _m),
    _sub(r"\b[A-Z]{2} \d{5}(?:-\d{4})?\b", _m),
    # --- phone numbers
    _sub(r"(?i)\b((?:phone|tel|telephone|mobile|mob|cell|whatsapp|fax)\s*(?:no\.?|number|#)?\s*[:=\-]?\s*)" + _NOT_MASKED
         + r"(\+?\d[\d\s().\-]{5,}\d)", _label_then_mask),
    _sub(r"(?<![\w+])\+\d{1,3}[\s.\-()]*(?:\d[\s.\-()]*){6,13}\d", _m),
    _sub(r"(?<![\w.])\(?0\d{2,4}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{3,4}(?!\d)", _m),
    _sub(r"(?<![\w.])\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)", _m),
]

# emails run before the secret passes below so that "key=me@example.com" is judged as an email, and so that a display
# name in front of <address> goes too
_EMAIL_ADDR = r"[A-Za-z0-9._%+'’=-]+(?:\s?\[at\]\s?|\s?\(at\)\s?|@)[A-Za-z0-9-]+(?:(?:\.|\s?\[dot\]\s?)[A-Za-z0-9-]+)+"
EMAIL_PASSES = [
    _sub(r"""(?:"[^"\n]{1,60}"|[A-Z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*){0,3})\s*<\s*""" + _EMAIL_ADDR + r"\s*>", _m),
    _sub(r"<\s*" + _EMAIL_ADDR + r"\s*>", _m),
    _sub(_EMAIL_ADDR, _m),
]

# people's names: only for tasks that look like outreach (greetings, titles, "reply to", "call", ...)
_CUES = (r"(?i:hi|hello|hey|hiya|dear|cc|attn|attention|reply to|reply from|replied to|"
         r"email to|email from|emailed|e-mail to|message to|messaged|dm|dmed|call|called|chase|chased|ping|pinged|"
         r"intro to|intro for|introduce|follow up with|follow-up with|meeting with|meet|met|speak to|speak with|"
         r"spoke to|spoke with|talk to|talked to|thanks|thank you|thank|ask|asked|tell|told|refer|referral from|"
         r"referred by|connect with|connected with|pitch to|pitched|contact|contacted|invite|invited)")
_HEADER_CUES = (r"From|To|Cc|CC|Bcc|Attn|Name|Contact|Recipient|Prospect|Lead|Client|Owner|Signed|Author|Sender|"
                r"Attendees|Speaker|Host|Guest|Buyer|Seller|Customer")
_NAME_STOP = {
    "The", "A", "An", "This", "That", "These", "Those", "My", "Your", "Our", "Their", "Him", "Her", "Them", "Me", "Us",
    "You", "It", "Everyone", "Anyone", "Someone", "Google", "Stripe", "Shopify", "Slack", "Notion", "Gmail", "Outlook", "Meta", "Facebook", "Instagram",
    "Twitter", "Linkedin", "LinkedIn", "Github", "GitHub", "Amazon", "Apple", "Microsoft", "Discord", "Cloudflare",
    "Companies", "House", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
    "December", "Today", "Tomorrow", "Yesterday", "Now", "Then", "Later", "Again", "Back", "Out", "Up", "Down", "All",
    "Each", "Both", "Any", "Some", "None", "Customer", "Client", "Support", "Ads", "Console", "Search", "Play", "Store", "Business", "Account", "Analytics", "Team", "Sales", "Press", "Page",
    "App", "Form", "Forms", "Centre", "Center", "Site", "Website", "Testers", "Users", "Customers", "Clients", "Claude", "Codex", "YouTube", "QuickBooks", "WhatsApp", "TikTok", "PayPal", "Trustpilot", "Etsy", "Railway",
    "If", "From", "On", "In", "At", "For", "And", "Or", "But", "So", "No", "Not", "Yes", "Where", "When", "What", "Who", "Why", "How", "Same", "Thank", "Thanks", "Two", "Three",
    "Office", "Script", "Details", "Invoice", "Reddit", "World", "Hello", "Sans", "Lens", "Shop", "There",
}
_NAME_CUE_RE = re.compile(r"\b(" + _CUES + r")\b([,:]?\s+)(" + _NAME + r")|\b(" + _HEADER_CUES + r")(\s*:\s*)(" + _NAME + r")")
_SIGNOFF_RE = re.compile(r"(?m)^((?:Best|Regards|Kind regards|Best wishes|Thanks|Cheers|Sincerely|Warm regards|Yours),?\s*\n\s*)("
                         + _NAME + r")\s*$")


_TITLE_RE = re.compile(r"\b((?i:dr|mr|mrs|ms|miss|prof)\.?)(\s+)(" + _NAME + r")")


def _name_cue_repl(m):
    g = (1, 2, 3) if m.group(1) is not None else (4, 5, 6)
    words = m.group(g[2]).split()
    keep = []
    while words and words[0] in _NAME_STOP:
        keep.append(words.pop(0))
    if not words:
        return m.group(0)
    return m.group(g[0]) + m.group(g[1]) + "".join(w + " " for w in keep) + MASK


def _signoff_repl(m):
    return m.group(1) + MASK


_OUTREACH_RE = re.compile(
    r"(?i)outreach|prospect|cold|lead|follow[- ]?up|repl(?:y|ies)|\bdm\b|\bdms\b|intro|linkedin|client|e-?mail|"
    r"enquir|inquir|referral|partner|pitch|interview|sales|contact|networking|call with|meeting|gmail|outlook|reddit|forum|"
    r"community|customer")


def is_outreach(task: dict) -> bool:
    """True for tasks that look like they involve writing to or talking about people."""
    bits = [str(task.get(k) or "") for k in ("project", "title", "key", "why", "created_by", "waiting_on")]
    if _OUTREACH_RE.search(" ".join(bits)):
        return True
    title = redact_text(str(task.get("title") or ""))       # "Call Jane Fraser" is about a person, whatever the project is called
    project = redact_text(str(task.get("project") or ""))
    return _on_air_title(title) != title or on_air_project(project) != project


_ASK_PREFIX = "Ask: "       # what the board puts before the title of a chat moved to Ask (ask.py): the word after it is no name


def _on_air_title(title, names=True):
    if isinstance(title, str) and title.startswith(_ASK_PREFIX):
        return _ASK_PREFIX + redact_text(title[len(_ASK_PREFIX):], names=names)
    return redact_text(title, names=names)


def on_air_project(project):
    """A project's name on air. It never depends on the task: the page matches a task's project with the names in the list of
    projects (`_by_project`), so both must read the same. A plain name stays readable; "Lead: Jane Fraser" loses the name."""
    return redact_text(project, names=True)


# --------------------------------------------------------------------------------------------------------------
# user supplied terms

def _hide_file() -> Path:
    env = os.environ.get("FTASK_STREAM_HIDE_FILE")
    if env is not None:
        return Path(env)
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return paths.config_dir() / "stream-hide.txt"


_hide_cache = {"key": None, "re": None}


def _hide_re():
    p = _hide_file()
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(p), None, None)
    if _hide_cache["key"] != key:
        terms = []
        if key[1] is not None:
            try:
                for line in osdep.read_text(p).splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        terms.append(line)
            except (OSError, UnicodeDecodeError):
                terms = []
        terms.sort(key=len, reverse=True)
        rx = None
        if terms:
            rx = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in terms) + r")(?!\w)", re.I)
        _hide_cache.update(key=key, re=rx)
    return _hide_cache["re"]


# --------------------------------------------------------------------------------------------------------------
# the central function
_ENDLESS = re.compile(r"\S{1000,}")      # masked before anything else looks at it ...
_LONG = re.compile(r"\S{300,}")          # ... and this once a link has been cut down to its address
_WIDE = re.compile(r"\s{101,}")

@functools.lru_cache(maxsize=8192)
def _redact_cached(text: str, names, hide_key, hide_on: bool = True) -> str:
    # some patterns below take time that grows with the square of an unbroken run, and hold every other thread up meanwhile
    out = _WIDE.sub(lambda m: m.group(0)[:100], _ENDLESS.sub(_m, text))
    hide = _hide_re() if hide_on else None
    if hide is not None:
        out = hide.sub(MASK, out)
    out = _MAILTO.sub(_m, out)
    out = _LONG.sub(_m, _URL.sub(_url_repl, out))
    out = _PATH.sub(_path_repl, out)
    for rx, repl in EMAIL_PASSES:
        out = rx.sub(repl, out)
    for rx, repl in PASSES:
        out = rx.sub(repl, out)
    if names:
        out = _SIGNOFF_RE.sub(_signoff_repl, out)
        out = _NAME_CUE_RE.sub(_name_cue_repl, out)
        out = _TITLE_RE.sub(_name_cue_repl, out)
        if names is not True:                                # the names this task hides somewhere: hidden wherever else it says them
            out = _hide_names(out, names)
    return out


_WORD = re.compile(r"[^\W_]+")
_BETWEEN = re.compile(r"[\s_'’\-\u0300-\u036f]+")
_MOST_WORDS = 8


@functools.lru_cache(maxsize=1024)
def _by_words(names):
    """The names as tuples of words: a whole name in any case (JANE FRASER, jane_fraser.pdf), a single word only as written, or "Will"
    would take every "will"."""
    split = [tuple(_WORD.findall(n)) for n in names]
    return frozenset(tuple(w.lower() for w in ws) if len(ws) > 1 else ws for ws in split if 0 < len(ws) <= _MOST_WORDS)


def _hide_names(text, names):
    """At most _MOST_WORDS look-ups a word, however many names there are."""
    known = _by_words(names)
    most, first = max(map(len, known), default=0), {ws[0].lower() for ws in known}
    words, out, at, i = list(_WORD.finditer(text)), [], 0, 0
    while i < len(words):
        if words[i].group(0).lower() not in first:
            i += 1
            continue
        n = 1
        while n < most and i + n < len(words) and _BETWEEN.fullmatch(text, words[i + n - 1].end(), words[i + n].start()):
            n += 1
        while n and (tuple(w.group(0).lower() for w in words[i:i + n]) if n > 1 else (words[i].group(0),)) not in known:
            n -= 1
        if n:
            out += (text[at:words[i].start()], MASK)
            at = words[i + n - 1].end()
        i += n or 1
    return "".join(out) + text[at:]


@functools.lru_cache(maxsize=8192)
def _names_in(text: str) -> frozenset:
    """The names that `names=True` would hide in this text: what stands after "Reply to", "Dr", a greeting."""
    text = _WIDE.sub(lambda m: m.group(0)[:100], _ENDLESS.sub(" ", text))      # the patterns are slow on endless runs, and hold up every other request
    found = set()
    for rx in (_SIGNOFF_RE, _NAME_CUE_RE, _TITLE_RE):
        for m in rx.finditer(text):
            words = m.group(m.lastindex).split()
            label = ":" in m.group(m.lastindex - 1)          # "Contact: Update footer": one word after a label may be any word
            while words and words[0] in _NAME_STOP:
                words.pop(0)
            while words and words[-1] in _NAME_STOP:          # "Call Jane Fraser Monday"
                words.pop()
            if len(words) > 1 or (words and not label):
                found.add(" ".join(words))
            if len(words) > 2:                               # "Call Jane Fraser Renewal"
                found.add(" ".join(words[:2]))
    return frozenset(found)


def _strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            yield from _strings(v)


def _task_names(task: dict):
    """What to pass on as `names` for a task about a person: the names found anywhere in it, or True when there are none."""
    found = set()
    for k, v in task.items():
        if k not in ("key", "notify_cmd", "created_by"):
            for s in _strings(v):
                found |= _names_in(s[len(_ASK_PREFIX):] if s.startswith(_ASK_PREFIX) else s)
    return frozenset(found) or True


def redact_text(text, *, names: bool = False, hide: bool = True):
    """Return `text` with everything sensitive replaced by MASK. Non-strings are returned unchanged. `hide=False` leaves
    out the human's own stream-hide terms (they are about what is shown on air, not about what a text is)."""
    if not isinstance(text, str) or not text:
        return text
    _hide_re()  # refresh the cache key before it is used as part of the lru key
    return _redact_cached(text, names if isinstance(names, frozenset) else bool(names), _hide_cache["key"], bool(hide))


# --------------------------------------------------------------------------------------------------------------
# "is this a credential in the wrong box?" (a secret's name or note, chat, task notes, own answers)

CREDENTIAL_REFUSAL = ("This looks like a password, key or token. Agents read this box; use \"Save a secret\" for anything "
                      "secret, and type something else here.")

# Shapes of a credential, written in the syntax Python and JavaScript share: the page gets this very list
# (see CREDENTIAL_SHAPES_JSON) so that the check before sending and the check on the server cannot drift apart.
# The long-run rule (the seventh) lets one thing through: a run that is, from end to end, plain lower-case words (16 letters at most) and
# dates (month 01-12, day 01-31), a date with or without its time, joined by single dashes. That is how agents name their reports
# (2026-12-22-1238-weekly-sales-report-summary); one capital, underscore, odd digit or longer word anywhere and the run is judged as before.
# The rule after it (letters, digits, + and /) stops at a dash, so of a report's full path it sees /projects/shop/reports/weekly/2026:
# folders in plain lower-case words (and /Users, where a Mac keeps them), then the year of such a date, pass there too.
_DAY = r"(?:19|20)[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])"
_DATED = _DAY + r"(?:-(?:[01][0-9]|2[0-3])[0-5][0-9])?"
_PLAIN_PART = r"(?:" + _DATED + r"|[a-z]{1,16})"
_DATED_NAME = _PLAIN_PART + r"(?:-" + _PLAIN_PART + r")*(?![A-Za-z0-9_\-])"
_DATED_PATH = r"/?(?:Users/)?(?:[a-z]{1,16}/)+" + _DAY + r"(?![A-Za-z0-9+])"          # what follows the date is a run of its own, judged by itself
# (pattern, ignore case, dot matches newline)
CREDENTIAL_SHAPES = [
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", False, False),
    (r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*", False, False),
    (r"(?<![A-Za-z0-9])(?:" + _SECRET_PREFIXED + r")(?![A-Za-z0-9])", False, False),
    (r"\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=\-]{16,}", True, False),
    (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", True, False),
    (r"\b[0-9a-fA-F]{24,}\b", False, False),
    (r"(?<![A-Za-z0-9_\-])(?!" + _DATED_NAME + r")(?=[A-Za-z0-9_\-]*[0-9])(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])", False, False),
    (r"(?<![A-Za-z0-9+/])(?!" + _DATED_PATH + r")(?=[A-Za-z0-9+/]*[0-9])(?=[A-Za-z0-9+/]*[A-Za-z])(?=[A-Za-z0-9+/]*[+/])[A-Za-z0-9+/]{40,}={0,2}", False, False),
    # the Twitch shape (client id / secret: 30 lower-case letters and digits) and anything like it: a long run of lower-case
    # letters and digits with both, which no word or name is
    (r"(?<![a-z0-9])(?=[a-z0-9]*[0-9])(?=[a-z0-9]*[a-z])[a-z0-9]{20,}(?![a-z0-9])", False, False),
]
_CREDENTIAL_RX = [re.compile(p, (re.I if i else 0) | (re.S if d else 0)) for p, i, d in CREDENTIAL_SHAPES]
# A link is ordinary text in a chat message (Google Docs, Notion and Loom ids look like tokens): free-text boxes check what is left
# when links are taken out. A token inside a link's query string is not caught that way; that is the price of allowing links.
CREDENTIAL_URL = r"https?://[^\s<>\"'`]+"
_URL_RX = re.compile(CREDENTIAL_URL)
CREDENTIAL_SHAPES_JSON = json.dumps({"shapes": [[p, ("i" if i else "") + ("s" if d else "")] for p, i, d in CREDENTIAL_SHAPES],
                                     "url": CREDENTIAL_URL, "name_whole": [0, 1, 2, 4], "name_split": r"[/._-]+"})


def looks_like_credential(text, *, strict: bool = False) -> bool:
    """True when `text` looks like a password, key or token. Meant for boxes agents read.
    Default (chat messages, task notes, own answers): the shapes of a credential only, links left out, so an email address, a link
    or a phone number is fine. `strict` (a secret's note, where nothing but a short label belongs): also anything the
    streaming-mode redaction would mask, minus the human's own hide terms. A secret's name has `name_looks_like_credential`."""
    if not isinstance(text, str) or not text:
        return False
    if strict:
        return any(rx.search(text) for rx in _CREDENTIAL_RX) or redact_text(text, hide=False) != text
    bare = _URL_RX.sub(" ", text)
    return any(rx.search(bare) for rx in _CREDENTIAL_RX)


_NAME_WORDS = re.compile(r"[/._-]+")
_NAME_WHOLE = (0, 1, 2, 4)  # private key, JWT, vendor-prefixed (it has underscores in it) and UUID shapes are judged on the whole name (indices into CREDENTIAL_SHAPES, also sent to the page)


def name_looks_like_credential(name) -> bool:
    """A secret's name is a few readable words joined by - . _ and /, so a long name such as cloudflare-r2-access-key-id-production
    is fine: the long-run rules are applied to each word, and only the shapes that contain separators on the whole name."""
    if not isinstance(name, str) or not name:
        return False
    if any(_CREDENTIAL_RX[i].search(name) for i in _NAME_WHOLE):
        return True
    for word in _NAME_WORDS.split(name):
        if word and (any(rx.search(word) for rx in _CREDENTIAL_RX) or redact_text(word, hide=False) != word):
            return True
    return False


# --------------------------------------------------------------------------------------------------------------
# structured redaction (what the HTTP layer calls)

_PASS_KEYS = {"id", "task_id", "seq", "at", "created_at", "updated_at", "done_at", "note_at", "status", "kind",
              "version", "minutes", "priority", "size", "step", "step_index", "steps_done", "direction", "mime",
              "multi", "upload", "changed", "notified", "index", "done", "ok", "code", "n", "max_upload",
              "free_bytes", "reserve_bytes", "ask", "moved_to", "nonce"}
# the values of `kind` that this program itself writes; any other (a kind of work the human named for their defaults) is words
KNOWN_KINDS = {"decide", "approve", "sign-in", "pay", "call", "console", "read", "post", "do", "notice",       # of a task (store.KINDS)
               "created", "updated", "note", "note-same", "step", "answer", "upload", "attached", "detached", "open", "done", "cancelled", "reopened",
               "waiting", "message", "reply", "delivered", "routed", "seen", "handled", "wanted", "taken", "used", "sending", "copied",
               "claimed", "released", "asked-of", "deferred", "promoted", "moved", "carried", "kept", "starting", "start-failed"}


def _passes(k, v) -> bool:
    """May this value go on air as it is? A `step` is a number, except in what an agent says it is doing (Store.take): that is words."""
    return k in _PASS_KEYS and not (isinstance(v, str) and (k == "step" or (k == "kind" and v not in KNOWN_KINDS)))


def on_air_name(who):
    """Who did it, on air: the human and the board itself by name, any agent only as "agent" (a label can be a name or an address)."""
    return who if not who or who in ("founder", "human") or not isinstance(who, str) or re.fullmatch(r"board/[a-z-]+", who) else "agent"


def redact_file(f: dict, *, names: bool = False) -> dict:
    out = {}
    for k, v in f.items():
        if k in ("path", "stored_path"):
            out[k] = redact_text(os.path.basename(v), names=names) if isinstance(v, str) else v
        elif k == "sha256":
            out[k] = ""
        elif k == "task_key":
            out[k] = MASK if v else v
        elif _passes(k, v):
            out[k] = v
        else:
            out[k] = mask_payload(v, names=names)
    return out


def _redact_steps(steps, names):
    out = []
    for s in steps or []:
        if not isinstance(s, dict):
            out.append(redact_text(s, names=names))
            continue
        n = {}
        for k, v in s.items():
            if k == "value":
                n[k] = MASK if v not in (None, "") else v
            elif k == "link":
                n[k] = redact_url(v) if v else v
            elif k == "choices":
                n[k] = [redact_text(c, names=names) for c in v]
            elif k in ("to", "subject"):   # an approve step: who the text goes to and its subject line
                n[k] = MASK if v else v
            elif k in ("approve", "not_before"):
                n[k] = v
            elif k == "brief":              # a call brief names people, numbers and businesses: none of it on air
                n[k] = {"hidden": True}
            elif _passes(k, v):
                n[k] = v
            else:
                n[k] = mask_payload(v, names=names)
        out.append(n)
    return out


def _redact_approval(a: dict) -> dict:
    """The human's decision on an approve step, stream-safe: the decision and its time stay, their texts and the hash do not."""
    return {k: ("" if k == "sha256" and v else MASK if k in ("text", "words") and v else _redact_approval(v) if isinstance(v, dict) else v)
            for k, v in a.items()}


BOARD_KEY = "ftask/make-it-yours/"       # store.BOARD_KEY: the page must know the board's own card on air too


def redact_task(t: dict) -> dict:
    """A stream-safe copy of a task dict (as `Store.get` / `Store.snapshot` produce it)."""
    names = is_outreach(t) and _task_names(t)
    out = {}
    for k, v in t.items():
        if k == "key":
            out[k] = BOARD_KEY if (v or "").startswith(BOARD_KEY) else MASK if v else v  # agent-made slugs that often carry a person or company name
        elif k == "project":
            out[k] = on_air_project(v)
        elif k == "title":
            out[k] = _on_air_title(v, names) if names else redact_text(v)      # readable, but no name that is hidden in the steps below it
        elif k == "created_by":
            out[k] = redact_text(v, names=names)
        elif k == "steps":
            out[k] = _redact_steps(v, names)
        elif k == "answers":
            out[k] = {i: (_redact_approval(xs) if isinstance(xs, dict) else [redact_text(x, names=names) for x in xs])
                      for i, xs in (v or {}).items()}
        elif k == "files":
            out[k] = [redact_file(f, names=names) for f in v or []]
        elif k in ("notify_cmd", "note"):  # the saved note is private text: the page says it is hidden, so no word of it goes on air
            out[k] = MASK if v else v
        elif k == "thread":
            out[k] = [mask_payload(dict(m, by=on_air_name(m.get("by"))), names=names) for m in v or []]
        elif _passes(k, v):
            out[k] = v
        elif k in ("picked", "own"):
            out[k] = v
        else:
            out[k] = mask_payload(v, names=names)
    # which choices are ticked, by position, and the human's own text (masked): the page works on positions so
    # it never needs the real choice text back
    picked, own = {}, {}
    for i, xs in (t.get("answers") or {}).items():
        if isinstance(xs, dict):   # an approval, not a list of chosen options
            continue
        steps = t.get("steps") or []
        opts = (steps[int(i)].get("choices") or []) if 0 <= int(i) < len(steps) and isinstance(steps[int(i)], dict) else []
        picked[i] = [opts.index(x) for x in xs if x in opts]
        extra = [x for x in xs if x not in opts]
        if extra:
            own[i] = redact_text(" ".join(extra), names=names)
    out["picked"], out["own"] = picked, own
    return out


def _is_task(d):
    return isinstance(d, dict) and "steps" in d and "project" in d and "title" in d


def _is_file(d):
    return isinstance(d, dict) and "mime" in d and "name" in d and ("stored_path" in d or "path" in d or "size" in d)


_REV_KEY = secrets.token_bytes(32)                       # until the board sets its own (server.App, Store.rev_key)
SEEN_FIELDS = ("text", "value", "link", "to", "subject", "not_before", "choices")


def step_rev(step) -> str:
    """A mark for a step's exact content that says nothing about it (keyed per board). A page on air holds only masked
    text, so it sends this back to say which version it showed."""
    return hmac.new(_REV_KEY, json.dumps([step.get(k) for k in SEEN_FIELDS]).encode(), "sha256").hexdigest()[:32]


def step_mark(step) -> str:
    """Which step a file is for: 16 hex digits for all the step asks (also the file and its label), then 16 for its words,
    label, value, link, options and sort of file. Keyed like step_rev, so on air it says nothing about them. store.marked_step finds the step again."""
    def half(*v):
        return hmac.new(_REV_KEY, json.dumps(["file", *v]).encode(), "sha256").hexdigest()[:16]
    words = [step.get("text"), step.get("label")]
    return half([step.get(k) for k in SEEN_FIELDS], *words, step.get("accept")) + half(*words, *(step.get(k) for k in ("value", "link", "choices", "accept")))


def mark_steps(steps, to=None):
    """Each step that asks for a file gets its `mark`; when another one on the task asks for the same (store.twins), also `among`: a mark for the
    whole list, because only the steps around it say which of them it is. `to`: the steps that get them (the masked ones), else `steps` themselves."""
    from .store import twins                                # not at the top: store imports this module
    same = twins(steps)
    among = list_mark(steps) if same else None
    for i, (s, m) in enumerate(zip(steps, steps if to is None else to)):
        if s.get("upload"):
            m["mark"] = step_mark(s)
            if i in same:
                m["among"] = among


def list_mark(steps) -> str:
    """16 hex digits for all the steps of a task in their order, with everything in them (a name can stand in the brief alone), but not the marks themselves."""
    whole = [{k: v for k, v in s.items() if k not in ("mark", "among")} for s in steps]
    return hmac.new(_REV_KEY, json.dumps(["list", whole], sort_keys=True).encode(), "sha256").hexdigest()[:16]


def with_marks(snap):
    """The list for the page: each step that asks for a file comes with its mark, which goes back with a file chosen there."""
    for t in snap["tasks"]:
        mark_steps(t["steps"])
    return snap


def _with_revs(masked, task):
    for m, step in zip(masked.get("steps") or [], task.get("steps") or []):
        if isinstance(m, dict) and isinstance(step, dict):
            m["rev"] = step_rev(step)
    if isinstance(masked.get("steps"), list):
        mark_steps(task["steps"], masked["steps"])
    return masked


def _by_project(counts: dict) -> dict:
    """{project: {status: n}} with the project names made safe; two that then read the same are added up."""
    out = {}
    for proj, c in counts.items():
        bucket = out.setdefault(on_air_project(proj), {})
        for s, n in c.items():
            bucket[s] = bucket.get(s, 0) + n
    return out


_MARK = re.compile(r"[0-9a-f]{32}")


def mask_payload(o, *, names: bool = False):
    """Deep, fail-safe redaction of an API response: tasks and files get their structured treatment, every other
    string is run through `redact_text`. Only keys in _PASS_KEYS keep their strings verbatim."""
    if isinstance(o, list):
        return [mask_payload(x, names=names) for x in o]
    if isinstance(o, dict):
        if _is_task(o):
            return _with_revs(redact_task(o), o)
        if _is_file(o):
            return redact_file(o, names=names)
        if "tasks" in o and "counts" in o and isinstance(o["counts"], dict):
            out = {k: mask_payload(v, names=names) for k, v in o.items() if k not in ("counts", "older")}
            out["counts"] = _by_project(o["counts"])
            if isinstance(o.get("older"), dict):
                out["older"] = {k: _by_project(v) for k, v in o["older"].items()}
            return out
        if "task_id" in o and "kind" in o and "detail" in o:
            if o["kind"] in ("taken", "starting", "start-failed"):         # on air: that an agent is on it, never which, on what, or what went wrong
                o = dict(o, detail={})
            if isinstance(o["detail"], dict):      # the note, and what it was before
                o = dict(o, detail={k: MASK if k in ("note", "previous") and v else v for k, v in o["detail"].items()})
            names = names or True  # history rows alone carry no task context, so they get the stricter name handling
        return {k: (MASK if k in ("key", "task_key") and isinstance(v, str) and v
                    else on_air_name(v) if k in ("actor", "note_by", "claimed_by") and not isinstance(v, (dict, list))
                    else v if k == "once" and isinstance(v, str) and _MARK.fullmatch(v)      # the page's own random mark: how it knows their message arrived
                    else v if _passes(k, v) and not isinstance(v, (dict, list)) else mask_payload(v, names=names))
                for k, v in o.items()}
    if isinstance(o, str):
        return redact_text(o, names=names)
    return o
