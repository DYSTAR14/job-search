"""Filtering, extraction and scoring rules for scraped LinkedIn posts.

Posts come in as one raw text blob per card (author line, headline, relative
timestamp and post body all mixed together, exactly as LinkedIn renders it).
Fields are read from labeled lines first ("Role: Java Developer", "Exp: 4-7
yrs"). The job title comes from the "Role:" line or the headline after
"hiring", read by grammar (titles.headline_title), else from the best job-noun
phrase in the post, and then the post is flagged for checking.
"""

import hashlib
import html
import logging
import re
import unicodedata
from collections import Counter

import titles

# "s?" throughout: recruiters commonly use plural labels ("Locations:",
# "Roles:") especially when listing multiple options on one line.
LABEL_LINE_PATTERNS = {
    "role": r"(?:job\s+)?(?:roles?|positions?|titles?|designations?)\s*[:\-]\s*(.+)",
    "experience": r"(?:(?:total|overall|minimum|min\.?|required|work|professional)\s+)?(?:exp(?:erience)?s?(?:\s+required)?)\s*[:\-]\s*(.+)",
    # "Total Experience: 8 Years / Relevant Experience: 5 Years" - the relevant
    # figure is what the role needs, so it is preferred (see extract_labeled_fields)
    "experience_relevant": r"(?:relevant|rel\.?)\s+exp(?:erience)?s?\s*[:\-]\s*(.+)",
    "location": r"(?:locations?|loc)\s*[:\-]\s*(.+)",
    "company": r"(?:company(?:\s+name)?|organi[sz]ation|employer)\s*[:\-]\s*(.+)",
    "notice_period": r"notice\s*periods?\s*[:\-]\s*(.+)",
}

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Real TLDs that merely START with com/org/net - must not be trimmed below.
_LONG_TLDS_STARTING_COM = {"community", "company", "computer", "commbank", "compare"}


def clean_email(raw):
    """EMAIL_RE over-captures in running text: a sentence-ending dot
    ("hr@firm.com.") or the next word glued on with no space
    ("career@firm.comFeel"). Both produce a wrong address that would be
    copied straight into an application."""
    email = raw.rstrip(".,;:!?)-_")
    local, _, domain = email.rpartition("@")
    labels = domain.split(".")
    last = labels[-1]
    low = last.lower()
    if low not in {"com", "org", "net"} and low not in _LONG_TLDS_STARTING_COM:
        for tld in ("com", "org", "net"):
            if low.startswith(tld) and len(last) > len(tld):
                labels[-1] = last[: len(tld)]
                break
    return f"{local}@{'.'.join(labels)}"


GENERIC_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.in",
    "outlook.com", "hotmail.com", "live.com", "msn.com", "rediffmail.com",
    "icloud.com", "proton.me", "protonmail.com", "aol.com", "zoho.com",
    "ymail.com", "mail.com",
}
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}


def company_from_email(email):
    """Best-effort company name from a work-email domain
    (hr@tekskills.in -> "Tekskills"). None for free-mail providers."""
    if not email or "@" not in email:
        return None
    domain = email.rsplit("@", 1)[1].lower()
    if domain in GENERIC_MAIL_DOMAINS:
        return None
    labels = domain.split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL:
        name = labels[-3]
    elif len(labels) >= 2:
        name = labels[-2]
    else:
        return None
    return name.replace("-", " ").title() or None

# Anchors on the first "hiring" and takes the rest of that line, rather than
# a fixed allowed-character class - headlines commonly use "|" as a visual
# separator ("We're Hiring | Senior Backend Java Developers"), which a
# restrictive charset would refuse to capture, causing the match to fall
# through to a LATER, unrelated "hiring" mention (e.g. a #Hiring hashtag at
# the bottom of the post) instead of the real headline.
FALLBACK_ROLE_ANCHOR_RE = re.compile(r"\bhiring\b(?:\s+for)?", re.IGNORECASE)
# Separators include en/em dashes ("8–12 Years") - recruiters use them as
# often as a plain hyphen, and without them those ranges were never parsed
# at all (ceiling filter and in-band score bonus silently skipped).
EXP_RANGE_RE = re.compile(r"(?<![\d.])(\d{1,2})(?:\.\d)?\s*(?:\+\s*)?(?:-|–|—|to|\+)\s*(\d{1,2})?(?:\.\d)?\s*\+?\s*(?:yrs?|years?)", re.IGNORECASE)  # also "6+ to 10 years"

COMPANY_SUFFIX_RE = re.compile(
    r"\b(pvt\.?\s*ltd\.?|private\s+limited|llp|inc\.?|llc|limited|ltd\.?|corp\.?|corporation)\b",
    re.IGNORECASE,
)


LEADING_SYMBOLS_RE = re.compile(r"^[^A-Za-z]+")


def extract_labeled_fields(text):
    fields = {}
    for line in text.splitlines():
        # Bulk-recruiter posts almost always prefix labeled lines with an
        # emoji/bullet ("📍 Location: Bangalore", "🔹 Exp: 4-7 yrs") - strip
        # it so the label regexes (anchored at line start) still match.
        line = LEADING_SYMBOLS_RE.sub("", line.strip())
        if not line:
            continue
        for key, pattern in LABEL_LINE_PATTERNS.items():
            if key in fields:
                continue
            m = re.match(pattern, line, re.IGNORECASE)
            if m:
                value = m.group(1).strip()
                if key == "role" and not (titles.headline_title(value) or titles.is_labeled_title(value)):
                    continue  # "Position: Full-Time": not the title; a later "Role:" line may be
                if key == "location":
                    # Narrative posts often run a location straight into the
                    # next sentence on the same line ("Remote, India
                    # preferred. 5+ years experience") - cut at the first
                    # sentence boundary so we don't swallow unrelated facts.
                    value = re.split(r"(?<=\S)\.\s", value)[0]
                fields[key] = clean_field_value(value.strip().rstrip(".,"))
    relevant = fields.pop("experience_relevant", None)
    if relevant:
        total = fields.get("experience")
        fields["experience"] = f"{relevant} ({total} total)" if total else relevant
    email_match = EMAIL_RE.search(text)
    if email_match:
        fields["email"] = clean_email(email_match.group(0))
    return fields


def _rest_of_line(text, start):
    line_end = text.find("\n", start)
    return text[start : line_end if line_end != -1 else len(text)], (line_end if line_end != -1 else len(text))


def hiring_lines(text):
    """The text after each of the first three "hiring" words: the rest of
    that line, or the next line with text when nothing follows on it
    ("#HIRING 📢" with the title on the next line)."""
    lines = []
    for n, m in enumerate(FALLBACK_ROLE_ANCHOR_RE.finditer(text)):
        if n >= 3:
            break
        tail, line_end = _rest_of_line(text, m.end())
        pos = line_end + 1
        for _ in range(4):
            if len(re.findall(r"[A-Za-z]", tail)) >= 4 or pos > len(text):
                break
            tail, line_end = _rest_of_line(text, pos)
            pos = line_end + 1
            anchor = FALLBACK_ROLE_ANCHOR_RE.search(tail)
            if anchor:  # "We are Hiring for: Java Backend Developer" on the next line
                tail = tail[anchor.end():]
        if len(re.findall(r"[A-Za-z]", tail)) >= 4:
            lines.append(tail.strip())
    return lines


def hiring_headline(text):
    """The first "hiring" line that is not a hashtag cloud ("#Hiring #Backend
    #Developer ... We're hiring: Backend Engineer (Node.js)"), or None."""
    lines = hiring_lines(text)
    return next((l for l in lines if not titles.is_tag_cloud(l)), lines[0] if lines else None)


MISSING_AMP_RE = re.compile(r"(?<=\s)amp;(?=\s)")


def normalize_entities(text):
    """Decode HTML entities (twice, for double-encoded "&amp;amp;") and
    repair "amp;" whose "&" was already lost upstream
    ("Java 17 amp; Java 21" -> "Java 17 & Java 21")."""
    for _ in range(2):
        text = html.unescape(text)
    # NFKC folds "styled" Unicode letters back to plain ones: posts written as
    # "𝗪𝗘’𝗥𝗘 𝗛𝗜𝗥𝗜𝗡𝗚 | 𝗣𝗬𝗧𝗛𝗢𝗡 𝗘𝗡𝗚𝗜𝗡𝗘𝗘𝗥 | 𝟲+ 𝗬𝗘𝗔𝗥𝗦" (mathematical bold) were
    # invisible to every regex here, and real Bangalore jobs were dropped.
    text = unicodedata.normalize("NFKC", text)
    return MISSING_AMP_RE.sub("&", text)


COMPANY_PLACEHOLDER_RE = re.compile(
    r"\b(?:confidential|leading|reputed|top|well[\s-]?known|mnc|clients?|undisclosed|stealth|multiple|various"
    r"|product[\s-]based|mid[\s-]?size\w*|not\s+disclosed|tbd|n/?a|hidden|our|the\s+company)\b",
    re.IGNORECASE,
)
# First word of a sentence, not a company name: "We are hiring", "Our client is ..."
NOT_COMPANY_START_RE = re.compile(
    r"^(?:we|we're|i|i'm|our|this|it|there|here|company|team|everyone|someone|they|you|a|an|the|hiring|urgent|immediate)\b",
    re.IGNORECASE,
)
COMPANY_IS_HIRING_RE = re.compile(
    r"(?m)^[^\w\n]*([A-Z][\w&.\-]*(?:\s+[A-Z&][\w&.\-]*){0,4})\s+is\s+(?:hiring|looking\s+(?:for|to)|seeking|recruiting|expanding)\b"
)
# The "Feed post <poster> • 3rd+ 21h Join" header LinkedIn renders above a
# post when it is shown as a feed item (78 historical descriptions began with it).
FEED_HEADER_RE = re.compile(
    r"\A\s*Feed post\b.{0,160}?\b(?:1st|2nd|3rd\+?)\s*(?:\d+\s*[mhdw]\b)?\s*(?:Follow|Join|Connect|Message)?\s*",
    re.DOTALL,
)
# Same header when the poster's one-line bio sits between the degree marker
# and the timestamp: "Feed post / Name / • 3rd+ / <bio> / 4h • / Connect / <post>".
FEED_HEADER_BIO_RE = re.compile(
    r"\A\s*Feed post\b.{0,300}?\b(?:1st|2nd|3rd\+?)\b.{0,400}?\b\d+\s*[mhdw]\b\s*•?\s*(?:Follow|Join|Connect|Message)\b\s*",
    re.DOTALL,
)


def strip_feed_header(text):
    """(text without the feed-post header, poster name or '')."""
    m = FEED_HEADER_BIO_RE.match(text) or FEED_HEADER_RE.match(text)
    if not m:
        return text, ""
    poster = re.sub(r"\s+", " ", m.group(0))
    poster = re.sub(r"^\s*Feed post\s*", "", poster)
    poster = re.split(r"\s*[•·]", poster)[0].strip()
    return text[m.end():], poster[:60]


def clean_company(value):
    """A usable company name from a "Company:" value or an "X is hiring"
    sentence, or '' for placeholders ("Leading MNC", "Confidential") and
    anything that reads like a sentence rather than a name."""
    if not value:
        return ""
    value = re.sub(r"[#*_]+", "", value)
    value = re.split(r"\s+[|•]\s+|\s+-\s+|[\n,;]", value)[0]
    value = re.sub(r"^[^\w]+|[^\w).]+$", "", value).strip()
    if not (2 <= len(value) <= 45) or len(value.split()) > 6:
        return ""
    if COMPANY_PLACEHOLDER_RE.search(value) or NOT_COMPANY_START_RE.match(value) or titles.NOUN_ANYWHERE_RE.search(value):
        return ""
    return value


def company_from_text(text):
    """"<Company> is hiring ..." near the top of a post, or ''."""
    m = COMPANY_IS_HIRING_RE.search(text[:600])
    if not m:
        return ""
    name = clean_company(m.group(1))
    if name and re.search(rf"{re.escape(name)}\s*\n(?:\s*\n)*\s*\u2022?\s*(?:1st|2nd|3rd)", text):
        return ""
    return name


HEADLINE_YEARS_RE = re.compile(
    r"(?<![\d.])\d{1,2}(?:\.\d)?\s*\+?\s*(?:(?:-|–|—|to)\s*\d{1,2}(?:\.\d)?\s*\+?\s*)?(?:years|yrs)", re.IGNORECASE
)
EXP_MIN_RE = re.compile(r"(?:minimum|min\.?|at\s+least)\s+(?:of\s+)?(\d{1,2})(?:\.\d)?\s*\+?\s*(?:yrs?|years?)", re.IGNORECASE)
# A lone "8 Years" (not part of a range): only trusted inside a labeled
# "Experience:" value - in free text it is usually about one specific skill.
EXP_SINGLE_RE = re.compile(r"(?<![\d.\-–—])(\d{1,2})(?:\.\d)?\s*(?:yrs?|years?)\b", re.IGNORECASE)
EXP_RANGE_UNITS_TWICE_RE = re.compile(
    r"(\d{1,2})\s*(?:yrs?|years?)\s*(?:-|–|—|to)\s*(\d{1,2})\s*(?:yrs?|years?)", re.IGNORECASE
)
EXP_UP_TO_RE = re.compile(r"up\s*to\s*(\d{1,2})\s*(?:yrs?|years?)", re.IGNORECASE)
EXP_RELEVANT_RE = re.compile(r"\(?\s*(\d{1,2})\s*(?:yrs?|years?)\s*(?:of\s+)?relevant", re.IGNORECASE)
EXP_MONTHS_RE = re.compile(r"\d{1,2}(?:\s*[-–—]\s*\d{1,2})?\s*months?\b", re.IGNORECASE)
EXP_FRESHER_RE = re.compile(r"\bfreshers?\b|\bentry[\s-]?level\b|\bfresh\s+graduates?\b|\bgraduates?\s+only\b", re.IGNORECASE)
EXP_ALSO_EXPERIENCED_RE = re.compile(r"\bexperienced\b|\band\s+(?:above|more)\b|\d\s*\+?\s*(?:yrs?|years?)", re.IGNORECASE)
EXP_YEARS_WORD_RE = re.compile(r"\b(?:yrs?|years?)\b", re.IGNORECASE)


def experience_bands(text_or_none, labeled=False):
    """Every (low, high) experience band stated in text; high is None for
    open-ended ones ("5+ years", "minimum 2 years"). `labeled` means the text
    is the value of an "Experience:" line, which also allows a lone "8 Years"
    and a months-only value ("6 Months", "3-6 Months" = a fresher post, band
    (0, 0))."""
    if not text_or_none:
        return []
    bands = [(int(a), int(b) if b else None) for a, b in EXP_RANGE_RE.findall(text_or_none)]
    if bands:
        return bands
    # "2 Years - 5 Years": the unit is written twice, so EXP_RANGE_RE misses it
    bands = [(int(a), int(b)) for a, b in EXP_RANGE_UNITS_TWICE_RE.findall(text_or_none)]
    if bands:
        return bands
    m = EXP_UP_TO_RE.search(text_or_none)
    if m:  # "up to 8 years" is a ceiling, not a requirement of 8
        return [(0, int(m.group(1)))]
    # A labeled value that STARTS with years - "10 Years (Minimum 2 Years in
    # Agentic AI)" - is a 10-year role; the bracket is a sub-requirement. (A
    # "Relevant" figure still wins, below.)
    if labeled and not EXP_RELEVANT_RE.search(text_or_none):
        lead = re.match(r"\s*(\d{1,2})(?:\.\d)?\s*(?:yrs?|years?)\b", text_or_none, re.IGNORECASE)
        if lead:
            return [(int(lead.group(1)), int(lead.group(1)))]
    m = EXP_MIN_RE.search(text_or_none)
    if m:
        return [(int(m.group(1)), None)]
    if labeled:
        # "Experience: Freshers | Master's Degree" - a fresher post. But
        # "Freshers and Experienced" welcomes both, so that one is left alone.
        if EXP_FRESHER_RE.search(text_or_none) and not EXP_ALSO_EXPERIENCED_RE.search(text_or_none):
            return [(0, 0)]
        if EXP_MONTHS_RE.search(text_or_none) and not EXP_YEARS_WORD_RE.search(text_or_none):
            return [(0, 0)]
        # "12 Years (8 Years Relevant)": the relevant figure is what counts
        rel = EXP_RELEVANT_RE.search(text_or_none)
        if rel:
            return [(int(rel.group(1)), int(rel.group(1)))]
        # otherwise the first number only
        return [(int(n), int(n)) for n in EXP_SINGLE_RE.findall(text_or_none)][:1]
    return []


def parse_experience_years(text_or_none, labeled=False):
    bands = experience_bands(text_or_none, labeled)
    if not bands:
        return None, None
    # hi is None for open-ended "5+ years" - there is no stated maximum, so
    # callers must not treat it as an upper bound.
    return bands[0]


# Matches the action-bar button labels LinkedIn always appends at the very
# end of a post's rendered text ("Like\nComment\nRepost\nSend") - UI chrome,
# not part of the actual post content.
TRAILING_ACTION_BAR_RE = re.compile(
    r"\n+Like\s*\n+Comment\s*\n+Repost\s*\n+Send\s*$", re.IGNORECASE
)
MORE_TOGGLE_RE = re.compile(r"\s*…\s*more\s*", re.IGNORECASE)
BLANK_LINES_RE = re.compile(r"\n{3,}")


ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u2800]")
# The reaction/comment count LinkedIn renders after the post body ("#TCS 4",
# "...@firm.com 36", or a bare "2" on its own last line). All 42 posts in one
# audited scan ended with one of these, plus zero-width spacer lines.
TRAILING_COUNT_RE = re.compile(
    r"(?:(?<=[^\s:\-\u2013\u2014])[ \t]+|\n+[ \t]*)\d{1,5}(?:[ \t]*(?:comments?|reposts?|likes?))*\s*$",
    re.IGNORECASE,
)


def clean_description(text):
    """Strip LinkedIn's UI chrome out of a post's raw body text so it reads
    as an actual job description rather than a DOM dump.
    """
    cleaned = ZERO_WIDTH_RE.sub("", text)
    cleaned = TRAILING_ACTION_BAR_RE.sub("", cleaned.rstrip())
    cleaned = MORE_TOGGLE_RE.sub(" ", cleaned)
    # Reactions and comments render as separate trailing numbers ("4\n1"),
    # so strip repeatedly until nothing more comes off.
    for _ in range(4):
        stripped = TRAILING_COUNT_RE.sub("", cleaned.rstrip())
        if stripped == cleaned.rstrip():
            break
        cleaned = stripped
    cleaned = BLANK_LINES_RE.sub("\n\n", cleaned)
    return cleaned.strip()


def clean_field_value(value):
    """Tidy a labeled field value: drop markdown bold markers, emoji and
    stray brackets glued onto the ends ("** 6-12 Years", "Bangalore💼",
    "[Muzaffarpur/Jaipur]", "Noida or New Delhi ?")."""
    value = ZERO_WIDTH_RE.sub("", value).replace("*", "")
    value = re.sub(r"^[^\w(\[]+|[^\w)\]+#.]+$", "", value.strip())
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return re.sub(r"\s+", " ", value).strip()


PHONE_RE = re.compile(r"(?<![\d])(?:\+?91[\s-]?)?([6-9]\d{4})[\s-]?(\d{5})(?!\d)")
CTC_LABEL_RE = re.compile(
    r"^(?:ctc|salary|compensation|package|budget|pay(?:\s*range)?|rate)(?:\s*range)?\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)
CTC_INLINE_RE = re.compile(
    r"(?:\u20b9|rs\.?|inr)\s?[\d.,]+\s?(?:-|\u2013|to)?\s?[\d.,]*\s?(?:lpa|lakhs?|k|per month|/month)"
    r"|\b\d{1,3}(?:\.\d)?\s?(?:-|\u2013|to)\s?\d{1,3}(?:\.\d)?\s?lpa\b",
    re.IGNORECASE,
)
APPLY_INSTRUCTION_RE = re.compile(
    r"(?:send|share|drop|forward|email|e-mail|mail)\b.*\b(?:resume|cv|profile)"
    r"|\b(?:dm|comment|whatsapp|connect with me)\b"
    r"|interested candidates?"
    r"|apply\s+(?:now|here|via|at|through|on|using)",
    re.IGNORECASE,
)
WORK_MODE_TERMS = [
    ("Remote", r"\bremote\b|\bwfh\b|work from home"),
    ("Hybrid", r"\bhybrid\b"),
    ("Onsite", r"\bon-?site\b|\bwfo\b|work from office"),
]
JOB_TYPE_TERMS = [
    ("Contract-to-hire", r"contract[\s-]*to[\s-]*hire|\bc2h\b"),
    ("Contract", r"\bcontract\b|\bc2c\b"),
    ("Full-time", r"\bfull[\s-]*time\b|\bpermanent\b|\bfte\b"),
    ("Freelance", r"\bfreelanc"),
    ("Part-time", r"\bpart[\s-]*time\b"),
]


def extract_phones(text):
    """Indian mobile numbers in the post (apply-by-call/WhatsApp), deduped."""
    found = []
    for m in PHONE_RE.finditer(text):
        number = m.group(1) + m.group(2)
        if number not in found:
            found.append(number)
    return found[:3]


def extract_apply_instruction(text):
    """The post's own sentence on how to apply (e.g. "Share your resume at
    ..." / "DM me your CV"), so the report can show it without reading the
    whole description."""
    for line in text.splitlines():
        line = LEADING_SYMBOLS_RE.sub("", ZERO_WIDTH_RE.sub("", line)).strip()
        if 12 <= len(line) <= 400 and APPLY_INSTRUCTION_RE.search(line) and not line.startswith("#"):
            return line[:220]
    return ""


def extract_details(text, fields):
    """Decision-making basics that live in the post body: pay, notice
    period, work mode and employment type."""
    ctc = ""
    for line in text.splitlines():
        m = CTC_LABEL_RE.match(LEADING_SYMBOLS_RE.sub("", line.strip()))
        if m:
            ctc = clean_field_value(m.group(1))[:120]
            break
    if not ctc:
        m = CTC_INLINE_RE.search(text)
        ctc = m.group(0).strip() if m else ""
    lower = text.lower()
    return {
        "ctc": ctc,
        "notice_period": fields.get("notice_period", ""),
        "work_mode": " / ".join(name for name, pat in WORK_MODE_TERMS if re.search(pat, lower)),
        "job_type": " / ".join(name for name, pat in JOB_TYPE_TERMS if re.search(pat, lower)),
    }


def normalize_company(name):
    if not name:
        return ""
    n = name.lower()
    n = COMPANY_SUFFIX_RE.sub("", n)
    n = re.sub(r"[^a-z0-9]+", "", n)
    return n.strip()


# Canonical city -> text patterns that indicate it, checked against the
# Indian states/UTs -> city/text patterns that indicate them, checked
# against the full post (location field often has multiple cities jammed
# into one freeform string like "Pune | Hyderabad | Bhubaneswar | Bangalore",
# so this returns a list, not a single value - a post can belong to several
# regions). Delhi NCR is kept as its own pseudo-region rather than split
# across Delhi/Haryana/UP, since that's how job posts actually phrase it;
# Haryana/UP keep their own entries for cities clearly outside the NCR belt.
STATE_PATTERNS = {
    "Karnataka": ["bangalore", "bengaluru", "banglore", "bengalore", "bangaluru", "blr", "mysore", "mysuru", "mangalore", "mangaluru", "hubli", "belgaum", "whitefield", "electronic city", "marathahalli", "koramangala"],
    "Telangana": ["hyderabad", "hyd", "secunderabad", "warangal", "gachibowli", "hitech city"],
    "Maharashtra": ["mumbai", "pune", "nagpur", "nashik", "thane", "navi mumbai", "aurangabad", "andheri", "bkc"],
    "Tamil Nadu": ["chennai", "coimbatore", "madurai", "trichy", "tiruchirapalli", "salem"],
    "Delhi NCR": ["delhi", "new delhi", "ncr", "gurgaon", "gurugram", "noida", "faridabad", "ghaziabad"],
    "West Bengal": ["kolkata", "howrah", "durgapur", "siliguri"],
    "Gujarat": ["ahmedabad", "surat", "vadodara", "gandhinagar", "rajkot"],
    "Rajasthan": ["jaipur", "jodhpur", "udaipur", "kota"],
    "Kerala": ["kochi", "cochin", "thiruvananthapuram", "trivandrum", "kozhikode", "calicut", "ernakulam"],
    "Madhya Pradesh": ["indore", "bhopal", "gwalior", "jabalpur"],
    "Punjab": ["ludhiana", "amritsar", "mohali", "jalandhar"],
    "Chandigarh": ["chandigarh"],
    "Odisha": ["bhubaneswar", "cuttack", "rourkela"],
    "Uttar Pradesh": ["lucknow", "kanpur", "varanasi", "agra", "prayagraj"],
    "Haryana": ["panchkula", "ambala", "hisar", "karnal"],
    "Bihar": ["patna", "gaya"],
    "Jharkhand": ["ranchi", "jamshedpur", "dhanbad"],
    "Chhattisgarh": ["raipur", "bhilai"],
    "Assam": ["guwahati", "dibrugarh"],
    "Uttarakhand": ["dehradun", "haridwar"],
    "Himachal Pradesh": ["shimla", "manali"],
    "Goa": ["goa", "panaji", "margao"],
    "Jammu and Kashmir": ["srinagar", "jammu"],
    "Andhra Pradesh": ["visakhapatnam", "vizag", "vijayawada", "guntur", "tirupati"],
    "Puducherry": ["puducherry", "pondicherry"],
    "Tripura": ["agartala"],
    "Manipur": ["imphal"],
    "Meghalaya": ["shillong"],
    "Nagaland": ["kohima"],
    "Mizoram": ["aizawl"],
    "Sikkim": ["gangtok"],
    "Arunachal Pradesh": ["itanagar"],
    "Ladakh": ["leh"],
    "Andaman and Nicobar Islands": ["port blair"],
}

# Countries outside India - a post mentioning one of these is dropped UNLESS
# it's explicitly WFH/remote-from-India (see is_foreign_post_wfh below).
FOREIGN_COUNTRY_SIGNALS = [
    "usa only", "us citizens", "united states", "canada", "canadian",
    "pakistan", "islamabad", "karachi", "lahore", "bangladesh", "dhaka",
    "nepal", "kathmandu", "sri lanka", "colombo", "singapore", "dubai",
    "uae", "saudi", "qatar", "kuwait", "philippines", "manila",
    "united kingdom", "london", "germany", "berlin", "australia", "sydney",
    "melbourne",
]

# Common fee/deposit scam phrasing in recruitment posts - a post asking the
# candidate to pay anything is dropped outright regardless of how good the
# role/skills match looks.
SCAM_KEYWORDS = [
    "charges applicable", "registration fee", "registration charges",
    "processing fee", "security deposit", "refundable deposit",
    "refundable fee", "pay to apply", "token amount", "advance payment",
    "small fee", "nominal fee", "one-time fee",
]

# Deliberately NOT including bare "remote" here - that word alone is what
# originally let Canada/Pakistan/Singapore posts slip through ("remote
# within Canada" also says "remote"). A foreign post only counts as WFH if
# it has an explicit WFH phrase, or says "remote" together with "india".
WFH_SIGNALS = ["wfh", "work from home", "work from anywhere"]


def is_foreign_post_wfh(text_lower):
    if any(s in text_lower for s in WFH_SIGNALS):
        return True
    return "remote" in text_lower and "india" in text_lower


# Foreign REMOTE jobs (config allow_foreign_remote): wanted, because they can
# be done from India. Foreign on-site / hybrid jobs are still dropped.
OVERSEAS_REMOTE = "Remote (International)"
REMOTE_RE = re.compile(r"\b(?:remote(?:ly)?|work\s+from\s+(?:home|anywhere)|wfh|telecommut\w*)\b", re.IGNORECASE)
NOT_REMOTE_RE = re.compile(
    r"\b(?:no|not|non)[\s-]+remote\b|\bon[\s-]?site\s+only\b|\bno\s+wfh\b"
    r"|\bremote\s+(?:work\s+)?(?:is\s+)?not\s+(?:available|possible|allowed)\b",
    re.IGNORECASE,
)
# "Hybrid (2 days remote)" is not a remote job unless it also says it is fully remote.
HYBRID_RE = re.compile(r"\b(?:hybrid|on[\s-]?site|in[\s-]office|office[\s-]based|work\s+from\s+office|wfo)\b", re.IGNORECASE)
FULLY_REMOTE_RE = re.compile(
    r"\b(?:fully|100%|completely|entirely)\s+remote\b|\bremote[\s-](?:first|only)\b|\bwork\s+from\s+anywhere\b",
    re.IGNORECASE,
)


def is_remote_post(text):
    if not REMOTE_RE.search(text) or NOT_REMOTE_RE.search(text):
        return False
    return bool(FULLY_REMOTE_RE.search(text)) or not HYBRID_RE.search(text)


# Wording that often means a foreign remote job is only open to people already
# based in / allowed to work in that country - flagged, not dropped, so you can
# decide. Time-zone overlap is flagged too (it can mean night shifts from India).
RESIDENCY_RE = re.compile(
    r"(?:must|should|need\s+to)\s+(?:be\s+)?(?:located|based|residing|resident|living)\s+(?:in|within)\s+[^.\n]{0,40}"
    r"|(?:work|working)\s+authori[sz]ation[^.\n]{0,30}"
    r"|right\s+to\s+work[^.\n]{0,30}"
    r"|(?:eligible|authori[sz]ed|legally\s+(?:entitled|allowed))\s+to\s+work\s+(?:in|within)\s+[^.\n]{0,30}"
    r"|\b(?:us|u\.s\.|uk|eu|canadian|european)\s+(?:citizens?|residents?|nationals?)\b[^.\n]{0,20}"
    r"|\bcitizens?\s+only\b"
    r"|\blocals?\b(?:\s+(?:only|preferred|candidates))?|\b(?:east|west)\s+coast\b"
    # foreign-employer hints: "EST hours", "PST", "US-based", "USD"
    r"|\b(?:pst|pdt|est|edt|cst|cdt|mst|cet|gmt)\b(?:\s+(?:hours|time\s*zone|shift))?"
    r"|\bu\.?s\.?[- ]based\b|\bbased\s+in\s+(?:the\s+)?(?:us|usa|uk|canada|europe)\b|\busd\b"
    # "Pakistan Only", "USA only", "only open to candidates from Canada"
    r"|\b(?:pakistan|bangladesh|sri\s+lanka|nepal|philippines|usa?|u\.s\.a?|uk|canada|europe|eu|emea|germany|australia|uae|dubai|singapore|latam)\s+only\b"
    r"|only\s+(?:open\s+to|for)\s+(?:candidates\s+|applicants\s+)?(?:from|in|based\s+in|residing\s+in|located\s+in)\s+[^.\n]{0,25}"
    r"|remote\s+(?:only\s+)?(?:within|in|across|from)\s+(?:the\s+)?"
    r"(?:europe|eu|emea|usa?|u\.s\.a?|uk|canada|north\s+america|latam|latin\s+america|apac|germany|australia)\b"
    r"|(?:no|without)\s+visa\s+sponsorship|visa\s+sponsorship\s+(?:is\s+)?not\s+(?:available|provided)"
    r"|(?:overlap|align)\w*\s+(?:with\s+)?[^.\n]{0,30}(?:time\s*zone|hours|\best\b|\bpst\b|\bcet\b|\bgmt\b)[^.\n]{0,15}",
    re.IGNORECASE,
)


def find_remote_restriction(text):
    """First residency / work-authorization / time-zone phrase in the post, or ''."""
    m = RESIDENCY_RE.search(text)
    return re.sub(r"\s+", " ", m.group(0)).strip(" ,;:-")[:80] if m else ""


def build_loose_terms_regex(terms):
    """Like build_terms_regex but for terms that start/end with symbols
    (".net", "c#") where \b cannot anchor - uses non-word lookarounds."""
    if not terms:
        return None
    pattern = r"(?<!\w)(?:" + "|".join(re.escape(t) for t in terms) + r")(?!\w)"
    return re.compile(pattern, re.IGNORECASE)


def build_terms_regex(terms):
    """Word-boundary regex for a list of phrases, instead of plain substring
    matching - needed for short/ambiguous entries like "uk", which as a bare
    substring would false-positive on common Indian names (Mukesh,
    Mukherjee, ...) that are routine in this tool's actual content.
    """
    if not terms:
        return None
    pattern = r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")\b"
    return re.compile(pattern, re.IGNORECASE)


# Fixed display order for the .md summary's per-region sections; anything
# not listed here falls back to alphabetical. Catch-alls always go last.
STATE_ORDER = [
    "Karnataka", "Maharashtra", "Telangana", "Tamil Nadu", "Delhi NCR",
    "Remote (International)", "Pan-India", "Remote", "Other",
]


# Word-boundary regex per state, built once - plain substring matching
# previously let short city patterns match inside unrelated words (e.g.
# Ladakh's "leh" inside "rippleHIRE.com", "goa" in "goal", "patna" in
# "visakhaPATNAm", "kota" inside "Kotak Mahindra Bank").
STATE_REGEXES = {state: build_terms_regex(patterns) for state, patterns in STATE_PATTERNS.items()}

# Hashtag fallback ("#bangalorejobs", "#punehiring"): used ONLY when no
# real location text matched, so a post with "Location: Pune" doesn't also
# pick up every city in its SEO hashtag cloud, while a hashtag-only post
# still gets located.
STATE_HASHTAG_REGEXES = {
    state: re.compile(r"#(?:" + "|".join(re.escape(p.replace(" ", "")) for p in patterns) + r")\w*", re.IGNORECASE)
    for state, patterns in STATE_PATTERNS.items()
}


def strip_diacritics(text):
    """"Hyderābād" -> "Hyderabad" so accented spellings still match."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def names_indian_place(value):
    plain = strip_diacritics(value.lower())
    return any(rx.search(plain) for rx in STATE_REGEXES.values())


def extract_locations(location, text_lower, is_wfh_overseas):
    if is_wfh_overseas:
        return [OVERSEAS_REMOTE]
    haystack = strip_diacritics(f"{location} {text_lower}")
    label = strip_diacritics(location.lower())
    no_tags = re.sub(r"#\w+", " ", haystack)
    found = [state for state, rx in STATE_REGEXES.items() if rx.search(label)]
    found += [state for state, rx in STATE_REGEXES.items() if state not in found and rx.search(no_tags)]
    if not found:
        found = [state for state, rx in STATE_HASHTAG_REGEXES.items() if rx.search(haystack)]
    if found:
        return found
    if "pan india" in haystack or "pan-india" in haystack:
        return ["Pan-India"]
    if "remote" in haystack or "india" in haystack:
        return ["Remote"]
    return ["Other"]


SENIORITY_WORDS = {"senior", "sr", "junior", "jr", "mid", "level", "experienced", "urgent", "hiring", "immediate"}


def title_core(role):
    """What a title names, without seniority and the place/years/tech add-ons:
    "Senior Java Backend Developer | 4+ Yrs | Pune" -> "java backend developer"."""
    first = re.split(r"\s*[|(\[\u00b7,]|\s[-\u2013\u2014]\s", (role or "").lower())[0]
    words = [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9+#]+", first)]
    return " ".join(w for w in words if w not in SENIORITY_WORDS)


def dedupe_signature(post):
    """A cross-run identity for 'the same job opening', as opposed to 'the
    same scraped post' (which is what the urn/content-hash tracks). Used to
    stop the same opening from resurfacing day after day just because a
    different person reposted it with slightly different wording - see
    scan.py's reported.json handling.
    """
    email = (post.get("email") or "").strip().lower()
    role = (post.get("role") or "").strip().lower()[:40]
    core = title_core(role)
    # A recruiter uses one email for many openings: the same email with a
    # different title is a different job (two fitting jobs were hidden on
    # 2026-12-12 because the same agency's other opening was shown a week before).
    if email:
        return f"email:{email}|{core}"
    company = normalize_company(post.get("company") or "")
    if company:
        return f"role:{company}:{core}"
    # Neither: the title alone is not an identity (every unnamed "Senior Java
    # Developer" would collapse into one), so only the same text is a repost.
    words = re.sub(r"[^a-z0-9]+", "", (post.get("description") or post.get("text") or "").lower())
    return f"text:{hashlib.sha1(words[:400].encode()).hexdigest()}" if words else f"role::{role}"


def score_post(text_lower, fields, config):
    score = 0
    for kw in config.get("include_keywords", []):
        if kw.lower() in text_lower:
            score += 1
    score += len(fields)
    if fields.get("email"):
        score += 1
    exp_cfg = config.get("experience", {})
    lo, _hi = parse_experience_years(fields.get("experience") or text_lower, bool(fields.get("experience")))
    min_y, max_y = exp_cfg.get("min_years"), exp_cfg.get("max_years")
    if lo is not None and min_y is not None and max_y is not None and min_y <= lo <= max_y:
        score += 2
    return score


# Location values that are fine without naming an Indian city.
LOCATION_OPEN_RE = re.compile(r"india|\bpan\b|remote|anywhere|wfh|work\s+from|multiple|hybrid", re.IGNORECASE)

# Phrases that keep a post foreign even when its "Location:" names an Indian city.
STRICT_FOREIGN_RE = re.compile(
    r"\b(?:usa only|us only|us citizens?|us[- ]based|green card|gc only|must be (?:located|based|resident) in)\b",
    re.IGNORECASE,
)

US_STATE_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND"
    "|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
# "Birmingham, AL" / "New York, NY" / "Raleigh, NC (Hybrid)": a capitalised city, a comma, a US state code.
US_CITY_STATE_RE = re.compile(r"\b[A-Z][a-z]+(?:\s[A-Z][a-z]+)?,\s*(?:" + US_STATE_CODES + r")\b(?![a-z])")

PERMALINK_RE = re.compile(
    r"lnkd\.in/p/|linkedin\.com/(?:posts/|feed/update/)|highlightedUpdateUrn=urn(?:%3A|:)li(?:%3A|:)activity",
    re.IGNORECASE,
)


def is_permalink(url):
    """True for a link to the post itself (as captured via 'Copy link to
    post'), as opposed to the poster's profile or the company page."""
    return bool(url and PERMALINK_RE.search(url))


def audit_row(reason, detail, post_url, text):
    """One line of dropped_<time>.csv. Line breaks are kept as " ¶ " so a
    replay sees the same structure."""
    return {
        "reason": reason,
        "detail": str(detail)[:80],
        "post_url": post_url or "",
        "text": re.sub(r"[ \t]+", " ", re.sub(r"\s*\n\s*", " ¶ ", text or ""))[:900],
    }


def merge_duplicates(posts, dropped=None):
    """Merge posts that are the same job reposted by different people.

    Prefers the contact email as the merge key when present - confirmed
    against real data to be a stronger same-job signal than company name:
    only the official company-page repost tends to tag a /company/ link,
    employee reposts of the same opening usually don't, and headline
    wording often varies slightly between reposts ("Senior-Level" vs
    "Senior Backend Java Developers" for the literal same AmbiDer opening).
    Falls back to (company, role) when no email was extracted.
    """
    groups = {}
    order = []
    for p in posts:
        key = dedupe_signature(p)
        if key not in groups:
            groups[key] = dict(p)
            groups[key]["_urls"] = [p.get("post_url")]
            order.append(key)
        else:
            groups[key]["_urls"].append(p.get("post_url"))
            if dropped is not None:
                dropped.append(audit_row("merged_duplicate", f"same as {groups[key].get('role', '')!r}", p.get("post_url"), p.get("description")))
            # A repost may be the one whose permalink was captured; don't
            # lose it just because another copy came first.
            if is_permalink(p.get("post_url")) and not is_permalink(groups[key].get("post_url")):
                groups[key]["post_url"] = p["post_url"]
            if not groups[key].get("company") and p.get("company"):
                groups[key]["company"] = p["company"]
            for loc in p.get("locations", []):
                if loc not in groups[key].get("locations", []):
                    groups[key].setdefault("locations", []).append(loc)

    merged = []
    for key in order:
        p = groups[key]
        urls = p.pop("_urls")
        if len(urls) > 1:
            p["duplicate_count"] = len(urls)
        merged.append(p)
    return merged


TITLE_GUESSED = "title was read from the post text - confirm the role"


def resolve_role(labeled_role, text, is_tech=titles.TECH_RE.search):
    """(job title, the headline it came from, reasons to double-check it).

    The title is read from the "Role:" line, else from the line after the first
    "hiring" (see titles.headline_title). A "Role:" value naming only the
    technology ("Role: Java Full Stack") is used as it is. Otherwise - or when
    the headline title says little ("Developers") - the best job-noun phrase
    anywhere in the post is used, and the post is flagged."""
    hiring = hiring_headline(text) or ""
    sources = ([labeled_role] if labeled_role else []) + [hiring]
    vague = ""
    for i, headline in enumerate(sources):
        title = titles.headline_title(headline, is_tech)
        if len(title.split()) > 1:
            return title, headline, []
        vague = vague or title
        if i == 0 and labeled_role and titles.is_labeled_title(labeled_role):
            return titles.headline_phrase(labeled_role, is_tech), labeled_role, []
    headline = sources[0]
    phrase = titles.headline_phrase(headline, is_tech)
    found = titles.find_title(text)
    if found and not (titles.is_weak_title(found) and (titles.is_tech_headline(phrase) or vague)):
        return found, headline, [TITLE_GUESSED]
    if titles.is_tech_headline(phrase):
        return phrase, headline, ["no job title stated"]
    if vague:
        return vague, headline, ["title says little - confirm the role"]
    return "", headline, []


# "Follow <name> for more job openings, internships and career updates": about
# the poster's feed, not about this job, so keyword exclusions must not see it.
PROMO_FOOTER_RE = re.compile(r"\b(?:follow|subscribe|join)\b[^\n]{0,80}?\bfor\s+(?:more|daily|latest|regular)\b[^\n]*", re.IGNORECASE)


def process_posts(raw_posts, config, quiet=False, dropped=None):
    """Filter, extract structured fields from, and score a list of raw
    scraped posts (each a dict with at least 'text', 'company', 'post_url',
    'urn', 'age'). Returns the surviving posts, deduped by company+role.
    quiet=True skips the summary log line (used for mid-scan probing).
    dropped, if a list, receives one dict per dropped post (reason, post_url,
    first 400 chars of text) so a day's drops can be audited afterwards.
    """
    exclude_keywords = config.get("exclude_keywords", [])
    role_words_re = build_loose_terms_regex(config.get("exclude_role_words", []))
    # Free-form patterns (job-seeker self-descriptions etc.) from exclude_regex.
    regex_list = config.get("exclude_regex", [])
    exclude_regex_re = re.compile("|".join(f"(?:{p})" for p in regex_list), re.IGNORECASE) if regex_list else None
    # Terms that must START a word but may continue: "#W2Contract", "C2C/W2"
    # match, "PVW2" (a job code) does not.
    start_words = config.get("exclude_word_start", [])
    exclude_start_re = (
        re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w.lower()) for w in start_words) + r")")
        if start_words else None
    )
    whole_words = config.get("exclude_whole_words", [])
    exclude_words_re = (
        re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w.lower()) for w in whole_words) + r")(?![a-z0-9])")
        if whole_words else None
    )
    exclude_role_prefixes = config.get("exclude_role_prefixes", [])
    exp_cfg = config.get("experience", {})
    foreign_signals = config.get("foreign_country_signals", FOREIGN_COUNTRY_SIGNALS)
    foreign_re = build_terms_regex(foreign_signals)
    allow_foreign_remote = config.get("allow_foreign_remote", False)
    weak_foreign_re = build_terms_regex(config.get("foreign_weak_signals", []))
    scam_signals = config.get("scam_keywords", SCAM_KEYWORDS)
    scam_re = build_terms_regex(scam_signals)
    role_excl_re = build_loose_terms_regex(config.get("exclude_role_keywords", []))
    role_keep_re = build_loose_terms_regex(config.get("role_keep_keywords", []))
    # Words after a job title that stay part of it: technologies and the
    # role words the filters below look for ("Java Developer (React)").
    title_words_re = build_loose_terms_regex(
        config.get("exclude_role_keywords", []) + config.get("role_keep_keywords", []) + config.get("exclude_role_words", [])
    )

    def is_title_word(piece):
        return bool(titles.TECH_RE.search(piece) or (title_words_re and title_words_re.search(piece)))

    drop_reasons = Counter()

    def _drop(reason, detail=""):
        """Count a dropped post and, if the caller wants an audit trail,
        keep what was dropped, why, and the exact trigger - the keyword,
        number or signal that fired (`post` is the loop variable below)."""
        drop_reasons[reason] += 1
        if dropped is not None:
            dropped.append(audit_row(reason, detail, post.get("post_url"), post.get("text")))
    results = []
    for post in raw_posts:
        # Posts routinely carry literal "&amp;" etc. (238 of 1,287 stored
        # rows did) - decode before any extraction so roles/descriptions read
        # correctly.
        text = normalize_entities(post.get("text", "") or "")
        text, posted_by = strip_feed_header(text)
        text_lower = text.lower().replace("’", "'")  # curly apostrophe -> "I'm" matches
        job_text = PROMO_FOOTER_RE.sub(" ", text_lower)

        excluded_term = next((kw for kw in exclude_keywords if kw.lower() in job_text), None)
        if not excluded_term and exclude_regex_re:
            hit = exclude_regex_re.search(job_text)
            excluded_term = hit.group(0) if hit else None
        if not excluded_term and exclude_words_re:
            hit = exclude_words_re.search(job_text)
            excluded_term = hit.group(0) if hit else None
        if not excluded_term and exclude_start_re:
            hit = exclude_start_re.search(job_text)
            excluded_term = hit.group(0) if hit else None
        if excluded_term:
            _drop("exclude_keyword", excluded_term)
            continue

        scam_hit = scam_re.search(text_lower) if scam_re else None
        if scam_hit:
            _drop("scam_pattern", scam_hit.group(0))
            continue

        fields = extract_labeled_fields(text)
        labeled_role = fields.get("role")
        role, headline, role_checks = resolve_role(labeled_role, text, is_title_word)
        if not role:
            _drop("no_role_found")
            continue
        missing = titles.missing_ad_signals(text)
        if len(missing) >= 2:
            # No title in a "Role:" line or a headline, and little that looks
            # like a job ad: an article or a networking post.
            if role_checks:
                _drop("not_a_job_ad", f"{role[:40]!r}, lacks {', '.join(missing)}")
                continue
            role_checks.append(f"few job-ad details (lacks {', '.join(missing)})")
        # The role filters read the title and the short labels of its headline
        # ("MCP DEVELOPER | REMOTE | FRESHERS WELCOME"), and only when the post
        # states its title: a title guessed from the body may be one of several
        # roles listed, and the post is shown under "Check first" instead.
        stated = TITLE_GUESSED not in role_checks
        role_text = f"{role} | {titles.headline_labels(headline)}" if stated else ""

        # Role-title stack filter: exclude_role_prefixes only sees the START
        # of the title, so "Sr. Backend .NET Developer" slipped through.
        # A role naming an off-stack tech is dropped unless it ALSO names
        # something on-stack ("Java + Angular" stays).
        if role_excl_re and role_excl_re.search(role_text) and not (role_keep_re and role_keep_re.search(role_text)):
            _drop("stack_mismatch", role_excl_re.search(role_text).group(0))
            continue

        role_word_hit = role_words_re.search(role_text) if role_words_re else None
        if role_word_hit:
            where = "" if role_word_hit.group(0) in role else "the headline of "
            _drop("excluded_role_word", f"{role_word_hit.group(0)} in {where}{role!r}")
            continue

        prefix_hit = next((p for p in exclude_role_prefixes if stated and role.lower().startswith(p.lower())), None)
        if prefix_hit:
            _drop("excluded_role_prefix", f"{prefix_hit!r} in {role!r}")
            continue

        # No "Experience:" line, but the headline states the years ("Tech Lead -
        # 15 Years exp in IT"): that is the role's requirement, not a smaller
        # figure found further down ("including 2-3 years building agents").
        if not fields.get("experience"):
            headline = next((l for l in text.splitlines() if l.strip()), "")
            hm = HEADLINE_YEARS_RE.search(headline)
            if hm:
                fields["experience"] = hm.group(0)
        exp_labeled = bool(fields.get("experience"))
        exp_lo, exp_hi = parse_experience_years(fields.get("experience") or text, exp_labeled)
        max_years = exp_cfg.get("max_years")
        min_years = exp_cfg.get("min_years")
        if exp_lo is not None and max_years is not None and exp_lo > max_years:
            _drop("experience_too_high", f"{exp_lo}+ from {'label' if exp_labeled else 'text'}: {(fields.get('experience') or '')[:30]}")
            continue
        # Floor check uses the band's upper end, not its lower end: a "2-5
        # yrs" post still overlaps an acceptable band and should survive,
        # but a "0-2 yrs" (fresher) post should not, even though its lower
        # bound (0) is below max_years and wouldn't trip the ceiling check.
        # Conservative: a post that lists several roles/bands ("Junior 0-2
        # yrs ... Senior 5-8 yrs") is only dropped if EVERY stated band is
        # below the floor, so a mixed junior+senior post survives.
        if min_years is not None:
            bands = experience_bands(fields.get("experience") or text, exp_labeled)
            if bands and all(hi is not None and hi < min_years for _lo, hi in bands):
                _drop("experience_too_low", f"bands {bands}")
                continue

        location = fields.get("location", "")
        loc_haystack = f"{location} {text_lower}"
        foreign_hit = foreign_re.search(loc_haystack) if foreign_re else None
        is_foreign = bool(foreign_hit)
        foreign_detail = foreign_hit.group(0) if foreign_hit else ""
        if is_foreign and foreign_re:
            # India is an option when the "Location:" line names an Indian city
            # (also "Chennai | New Jersey"), or - with no Location line - the
            # headline does and names nothing foreign ("hiring for Bangalore
            # ... for my USA connections, ..."). A foreign country mentioned
            # elsewhere then doesn't make it a foreign job. US-only wording wins.
            if location:
                india_option = names_indian_place(location) or bool(re.search(r"\bindia\b", location, re.IGNORECASE))
            else:
                head = " ".join([l for l in text.splitlines() if l.strip()][:3])[:220]
                india_option = names_indian_place(head) and not foreign_re.search(head)
            if india_option and not STRICT_FOREIGN_RE.search(loc_haystack):
                is_foreign = False
        if not is_foreign and weak_foreign_re and weak_foreign_re.search(loc_haystack):
            # US city/state names double as company names on real India
            # posts (Texas Instruments, Boston Consulting Group) - only
            # foreign if there's no Indian city/state to anchor the post.
            plain = strip_diacritics(loc_haystack)
            is_foreign = not any(rx.search(plain) for rx in STATE_REGEXES.values())
            foreign_detail = f"weak:{weak_foreign_re.search(loc_haystack).group(0)}"
        if not is_foreign and US_CITY_STATE_RE.search(f"{location} {text}"):
            # "Birmingham, AL", "Raleigh, NC": a US address. Same rule as the
            # weak signals: only foreign if no Indian city anchors the post
            # (so "Chennai, TN" - Tamil Nadu - is not read as Tennessee).
            plain = strip_diacritics(loc_haystack)
            is_foreign = not any(rx.search(plain) for rx in STATE_REGEXES.values())
            foreign_detail = f"us-address:{US_CITY_STATE_RE.search(f'{location} {text}').group(0)}"
        is_wfh_overseas = is_foreign and (
            is_foreign_post_wfh(loc_haystack)
            or (allow_foreign_remote and is_remote_post(loc_haystack))
        )
        if is_foreign and not is_wfh_overseas:
            _drop("foreign_not_wfh", foreign_detail)
            continue

        locations = extract_locations(location, text_lower, is_wfh_overseas)
        if locations == ["Other"]:
            _drop("no_location_signal")
            continue

        if location and not is_foreign and not names_indian_place(location) and not LOCATION_OPEN_RE.search(location):
            role_checks.append(f"location says '{location[:60]}' - not a recognised Indian place")

        enriched = dict(post)
        enriched["check"] = "; ".join(role_checks)
        enriched["role"] = role
        # Order: company page the post was tagged with, a "Company:" line,
        # the contact email's domain, then "<Company> is hiring ...".
        company = post.get("company") or clean_company(fields.get("company"))
        if not company:
            company = company_from_email(fields.get("email"))
            if company:
                enriched["company_inferred"] = True
        if not company:
            company = company_from_text(text)
        enriched["company"] = company
        if posted_by:
            enriched["posted_by"] = posted_by
        enriched["location"] = location
        enriched["locations"] = locations
        if is_foreign:
            enriched["overseas_remote"] = True
            enriched["remote_restriction"] = find_remote_restriction(text)
        elif locations == ["Remote"]:
            # "Remote" with no Indian city and no foreign country named can
            # still be a foreign employer ("EST hours", "US-based", USD pay).
            enriched["remote_restriction"] = find_remote_restriction(text)
        experience = fields.get("experience", "")
        if not experience:
            # Narrative posts ("4+ years of hands-on experience...", a
            # "(3+ Years)" in the title) have no "Exp:" line - take the
            # stated years from the text so the report isn't blank.
            exp_m = EXP_RANGE_RE.search(text) or EXP_MIN_RE.search(text)
            if exp_m:
                experience = clean_field_value(exp_m.group(0))
        enriched["experience"] = experience
        enriched["email"] = fields.get("email", "")
        enriched["phones"] = extract_phones(text)
        enriched["apply_instruction"] = extract_apply_instruction(text)
        enriched.update(extract_details(text, fields))
        enriched["description"] = clean_description(text)
        enriched["score"] = score_post(text_lower, fields, config)
        results.append(enriched)

    merged = merge_duplicates(results, dropped)
    if raw_posts and not quiet:
        logging.info(
            "classify: %d raw -> %d kept (%d merged into existing) -> %d after dedup. Dropped: %s",
            len(raw_posts), len(results), len(results) - len(merged), len(merged),
            dict(drop_reasons),
        )
    return merged
