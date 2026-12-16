"""Job titles by grammar, not by recruiter phrasing.

Recruiters can introduce a job in endless ways ("We're hiring", "Wanted",
"Join us as", ...), so rules about the sentence AROUND a title never end. The
title itself is far more regular: it contains a job noun (developer, engineer,
architect, ...) and its words do not include ordinary sentence words. Both word
sets below are small and stable. A new wrong title should be fixed here only if
it reveals a missing job noun or sentence word - not with a special case.
"""
import re

JOB_NOUNS = (
    r"developers?|engineers?|architects?|analysts?|consultants?|programmers?|scientists?|specialists?|leads?|managers?"
    r"|testers?|designers?|administrators?|associates?|professionals?|experts?|tutors?|trainers?|interns?|directors?"
    r"|mentors?|sde|swe|sme|sdet|fde|devs?|[as]?vp"
)
NOUN_RE = re.compile(rf"^(?:{JOB_NOUNS})(?:[\s-]?(?:i{{1,3}}|[123]))?$", re.IGNORECASE)
NOUN_ANYWHERE_RE = re.compile(rf"\b(?:{JOB_NOUNS}|devops|full[\s-]?stack|staff)\b", re.IGNORECASE)
# Pronouns, auxiliaries and question words. A real title never contains one.
SENTENCE_WORDS_RE = re.compile(
    r"(?<![\w'])(?:we|we're|our|you|your|i|i'm|i'd|my|he|she|it|they|their|is|are|am|be|been|will|would|can|could|has|have"
    r"|this|that|these|those|who|if|please|how|why|where|what|when|isn't|aren't|don't|doesn't)(?![\w'])",
    re.IGNORECASE,
)
# Words a title does not continue through, read leftwards from the job noun.
BOUNDARY_WORDS = set(
    """a an the we we're are is am our your you i they he she it its for to of in at on with as from by this that these those
    who whom which if any some all hiring hire hires hired looking seeking need needs needed wanted join apply now urgent
    urgently immediate immediately opening openings vacancy vacancies requirement requirements role roles position positions
    job jobs title designation new multiple experienced talented passionate skilled great exciting strong dear hello hi please
    share my their his her be can will have has been not or currently actively also just more than other each every one two
    three growing company client alert update opportunity opportunities walk drive interview hands-on
    remote hybrid onsite on-site wfh wfo @""".split()
)
SEGMENT_SPLIT_RE = re.compile(
    r"[|•·:;,()\[\]{}!?\"“”<>=~]+|\.(?:\s|$)|\s[-–—]+\s|(?<=\w)[-–—]+\s|https?://\S+|[^\x00-\x7f‐-—’é]+|\*+"
)
CONNECTORS = {"&", "/", "+", "and", "-", "–"}
# Lowercase words that may open a title; any other lowercase opening word is
# ordinary text ("then work alongside engineers" -> "engineers").
LOWERCASE_OPENERS = {"senior", "sr", "junior", "lead", "principal", "staff", "full", "stack", "software", "senior-level"}
INTENT_RE = re.compile(r"\b(?:hiring|looking\s+for|seeking|opening|vacancy|requirement|wanted|role|position|join)\b", re.IGNORECASE)
TECH_RE = re.compile(
    r"java|spring|python|(?<!\.)\bai\b|agentic|llm|gen\s*ai|genai|backend|back-end|full\s*-?stack|cloud|\bdata\b|\bml\b|devops"
    r"|\bmcp\b|\brag\b|software|microservice|\.net|node|react|angular|kafka|\bgcp\b|\baws\b|azure",
    re.IGNORECASE,
)


YEARS_WORD_RE = re.compile(r"[\d+.\-/]+|years?|yrs?|exp(?:erience)?", re.IGNORECASE)


def _left_edge(words, first):
    """Where a title starts, given its first job noun at `first`: up to six
    words back, stopping at a boundary word ("hiring", "for", "our", ...), then
    without leading connectors, years or lowercase filler ("then work
    alongside engineers" -> "engineers")."""
    start = first
    while start > 0 and first - start < 6 and not _is_boundary(words[start - 1]):
        start -= 1
    while start < first and (
        words[start] in CONNECTORS or words[start].startswith(("(", "[")) or YEARS_WORD_RE.fullmatch(_word(words[start]))
    ):
        start += 1
    while start < first and _word(words[start]).islower() and not (
        _word(words[start]) in LOWERCASE_OPENERS or TECH_RE.search(words[start]) or _is_noun(words[start])
    ):
        start += 1
    return start


def _is_short(role):
    """Not a sentence and not a list of search terms."""
    plain = role.replace("’", "'")
    return not SENTENCE_WORDS_RE.search(plain) and len(plain.split()) <= 14 and plain.split("|")[0].count(",") < 3


def is_labeled_title(role):
    """A "Role:" value is trusted without a job noun ("Role: Java Full Stack"),
    but must name a technology: "01", "C2H" or "Individual Contributor" do not."""
    return bool(role and TECH_RE.search(role) and _is_short(role))


def is_weak_title(phrase):
    """"Lead" or "AI professionals" - says little about the job."""
    words = phrase.split()
    return len(words) < 2 or words[-1].lower() in {"professional", "professionals", "expert", "experts"}


def is_well_formed(role):
    """True when an extracted string already reads as a job title."""
    if not role:
        return False
    plain = role.replace("_", " ")
    return bool(NOUN_ANYWHERE_RE.search(plain) and _is_short(plain))


def is_tech_headline(role):
    """"Java + Spring Boot", "Agentic AI Role": names the work but no job noun."""
    if not role:
        return False
    return bool(TECH_RE.search(role) and _is_short(role) and 2 <= len(role.split()) <= 12 and role[0].isupper())


def _is_hashtag_line(line):
    tokens = line.split()
    return len(tokens) >= 3 and sum(t.startswith("#") for t in tokens) >= len(tokens) * 0.6


def _phrases(line):
    """Every "<modifiers> <job noun>" phrase on a line."""
    line = line.replace("#", " ").replace("_", " ").replace(" ", " ")
    for segment in SEGMENT_SPLIT_RE.split(line):
        tokens = segment.split()
        i = 0
        while i < len(tokens):
            if not NOUN_RE.match(tokens[i]):
                i += 1
                continue
            end = i
            while end + 1 < len(tokens) and (
                NOUN_RE.match(tokens[end + 1])
                or (tokens[end + 1] in CONNECTORS and end + 2 < len(tokens) and NOUN_RE.match(tokens[end + 2]))
            ):
                end += 1
            words = tokens[_left_edge(tokens, i) : end + 1]
            if words:
                yield " ".join(words)
            i = end + 1


def find_title(text):
    """The most title-like phrase near the top of a post, or ''. Earlier lines,
    hiring wording nearby and a technology in the phrase count for it; a bare
    noun ("developers") and hashtag clouds count against it."""
    best, best_score = "", 0.0
    lines = [l.strip() for l in text.splitlines() if l.strip()][:40]
    for n, line in enumerate(lines):
        near_intent = any(INTENT_RE.search(l) for l in lines[max(0, n - 2) : n + 1])
        for phrase in _phrases(line):
            score = 10.0 - min(n, 12) * 0.5
            score += 3 if near_intent else 0
            score += 3 if TECH_RE.search(phrase) else 0
            score -= 5 if len(phrase.split()) == 1 else 0
            score -= 2 if len(line.split()) > 30 else 0
            score -= 4 if _is_hashtag_line(line) else 0
            if score > best_score:
                best, best_score = phrase, score
    return best[:80]


# --- the title inside a headline or a "Role:" value -------------------------
# A headline is a run of short labels: "Hiring | Java Full Stack Developer
# (React) | Pune | 5+ Yrs". Its title is the job-noun phrase. Technology joined
# to the phrase by a bracket, dash or comma belongs to it; a bar or colon
# separates fields. Places, years, terms, company tags and hiring words are
# separate facts that the report shows in their own columns.
# A sentence ends at "." (not after an abbreviation: "Sr. Java Developer"), "!" or "?".
_SENTENCE_END = r"(?<!\b[A-Za-z])(?<!\b[A-Za-z]{2})(?<!\b[A-Za-z]{3})\.(?:\s|$)|[!?]+"
_DASH = r"\s[-\u2013\u2014]+\s|(?<=\w)[-\u2013\u2014]+\s"
HEADLINE_SPLIT_RE = re.compile(
    r"[|\u2022\u00b7:;,\"\u201c\u201d<>=~*]+|" + _SENTENCE_END + "|" + _DASH
    + r"|https?://\S+|[^\x00-\x7f\u2010-\u2014\u2019\u00e9]+"
)
JOIN_RE = re.compile(r"^\s*(?:" + _DASH + r"|,)\s*$")
LEVEL_RE = re.compile(r"i{1,3}|iv|[1-5]|l[1-5]", re.IGNORECASE)  # "Engineer II", "SDE I", not a count "(5)"
# A job noun glued to the next word where a line break was lost: "DeveloperWe are ..."
# (long nouns only: "DevOps" or "LeadSquared" are not glued words)
GLUED_NOUN_RE = re.compile(
    r"(?i:\b(" + "|".join(n for n in JOB_NOUNS.split("|") if len(n) >= 8) + r"))(?=[A-Z][a-z]|I(?![A-Za-z]))"
)
LABEL_MAX_WORDS = 6
LINK_WORDS = {"with", "using"}  # "Java Developer with Node.js"


def _normalize(line):
    """Spaces where words are glued to brackets, dashes or each other:
    "Developer(Angular)", "Developer\u2014Ahmedabad", "DeveloperWe" (a range
    "4\u20137" stays)."""
    line = line.replace("\u00a0", " ").replace("_", " ")
    line = re.sub(r"(?<=\w)\(", " (", line)
    line = re.sub(r"(?<!\d)\s*([\u2013\u2014])\s*(?!\d)", r" \1 ", line)
    # a hyphen spaced on one side only is a dash: "Developer- Python",
    # "Developer -Python" (not "pre- and post-sales")
    line = re.sub(r"(?<=[^\W\d)])- (?!(?:and|or|&)\b)|(?<=[^\W\d)]) -(?=[^\W\d(])", " - ", line)
    return GLUED_NOUN_RE.sub(r"\1 ", line)


def _word(token):
    return token.strip("#()[]{}\"'").replace("\u2019", "'")


def _is_noun(token):
    """A job noun, also inside a compound: "Developer/Programmer", "Tech-Lead", "SDE-2"."""
    word = _word(token)
    return bool(NOUN_RE.match(word) or any(NOUN_RE.match(p) for p in re.split(r"[-/]", word)))


def _is_boundary(token):
    return _word(token).lower() in BOUNDARY_WORDS


def _is_sentence_word(token):
    return bool(SENTENCE_WORDS_RE.fullmatch(_word(token)))


def _title_span(words):
    """(start, end) of the title among a piece's words, or None. It ends at
    the last job noun (or level: "Engineer II") before a boundary word ("Java
    Developer for our client"), and starts at most six words before its first
    job noun, after any boundary word."""
    first = next((i for i, w in enumerate(words) if _is_noun(w)), None)
    if first is None:
        return None
    end = j = first
    while j + 1 < len(words):
        w = words[j + 1]
        if _is_noun(w) or (j == end and LEVEL_RE.fullmatch(_word(w)) and not w.startswith(("(", "["))):
            end = j + 1
        elif _is_boundary(w) or _is_sentence_word(w):
            break
        j += 1
    return _left_edge(words, first), end + 1


def _pieces(line):
    """(start, end, separator after it) for the text between separators."""
    pos = 0
    for sep in HEADLINE_SPLIT_RE.finditer(line):
        if re.search(r"\w", line[pos : sep.start()]):
            yield pos, sep.start(), sep.group(0)
        pos = sep.end()
    if re.search(r"\w", line[pos:]):
        yield pos, len(line), ""


def _is_label(text):
    """A short piece of a headline, not a sentence: "Pune", "5+ Yrs", "(React)"."""
    words = text.split()
    return bool(words) and len(words) <= LABEL_MAX_WORDS and not SENTENCE_WORDS_RE.search(text.replace("\u2019", "'"))


def _is_qualifier(text, is_tech):
    """A piece that belongs to the title next to it: a technology or role word
    ("(React)", "Agentic AI", "with Node.js", "(Freshers)"). Not a hashtag, not
    a phrase ("with strong DevOps experience to build"), and not a company,
    client or place ("at Dharte AI", "for AI Projects")."""
    words = [w for w in text.split() if re.search(r"\w", w)]
    return bool(
        _is_label(text) and words and not any(w.startswith("#") for w in words)
        and not any(_is_boundary(w) for w in words[1:])
        and (not _is_boundary(words[0]) or _word(words[0]).lower() in LINK_WORDS)
        and is_tech(text)
    )


def _qualifier_end(line, ps, pe, is_tech):
    """Where a qualifier piece ends, or None if it is not one. A bracket that
    names no technology ends it: "React.js & Java (7+ Years)" -> "React.js & Java"."""
    text = line[ps:pe]
    for m in re.finditer(r"\(([^()]*)\)?", text):
        if not is_tech(m.group(1)):
            text = text[: m.start()].rstrip()
            break
    return ps + len(text) if _is_qualifier(text, is_tech) else None


def is_tag_cloud(text):
    """Mostly hashtags: "#hiring #java #developer #bangalore", "#Backend #Developer"."""
    words = [w for w in text.split() if re.search(r"[A-Za-z]", w)]
    return len(words) >= 2 and sum(w.startswith("#") for w in words) > len(words) * 0.6


def _headline(line):
    """The headline part of a line: its leading run of short labels up to a
    sentence end, plus the piece after them (a title can open a sentence: "a
    new AI Engineer in Chennai, ..."). The rest is the post body."""
    line = _normalize(line)
    region = []
    for s, e, sep in _pieces(line):
        region.append((s, e, sep))
        if not _is_label(line[s:e]) or sep.lstrip()[:1] in (".", "!", "?"):
            break
    return line, region


def _in_list(line, pieces, k):
    """Piece k is one item of a comma list of four or more ("Java Backend
    Developer 2026, Java Full Stack developer, Pune, ..."). Commas inside
    brackets do not count: "Lead AI Engineer (Agentic AI, LLMs, Python)"."""
    def comma_after(i):
        if i < 0 or i + 1 >= len(pieces):
            return False
        sep_start = pieces[i][1]
        depth = line[:sep_start].count("(") - line[:sep_start].count(")")
        return line[sep_start : pieces[i + 1][0]].strip() == "," and depth <= 0

    first = last = k
    while comma_after(first - 1):
        first -= 1
    while comma_after(last):
        last += 1
    return last - first + 1 >= 4


def _title_end(line, s, e, tokens, end, is_tech):
    """(where the title ends in piece (s, e), whether that is the piece end):
    after its last job noun, or after a technology qualifier in the rest."""
    if end == len(tokens):
        return s + tokens[end - 1].end(), True
    q = _qualifier_end(line, s + tokens[end].start(), e, is_tech)
    return (q, q == e) if q else (s + tokens[end - 1].end(), False)


def headline_title(line, is_tech=TECH_RE.search):
    """The job title in a headline or "Role:" value, or '' if it holds none:
    "Concentrix Hiring 2026 | Java Full Stack Developer (React) | Pune" ->
    "Java Full Stack Developer (React)"; "Java FSD - React Developer" and
    "Java, Python, Golang Developer" stay whole. '' for prose (sentence words
    before the title: "isn't about skills, our developers ...") and lists.
    `is_tech` says whether a piece names a technology or role word."""
    line, region = _headline(line)
    pieces = list(_pieces(line))
    for k, (s, e, _sep) in enumerate(region):
        tokens = list(re.finditer(r"\S+", line[s:e]))
        span = _title_span([t.group(0) for t in tokens])
        if not span:
            continue
        if _is_label(line[s:e]) and _in_list(line, pieces, k):
            return ""
        start, end = span
        title_start, title_end = s + tokens[start].start(), s + tokens[end - 1].end()
        # prose before the title, counted from the last "hiring" before it
        # ("#HIRING Physarum is hiring for Backend Engineer" is a headline)
        before = re.split(r"(?i)\bhiring\b", line[:title_start])[-1]
        if SENTENCE_WORDS_RE.search(before.replace("\u2019", "'")):
            return ""
        # technology joined before it: "Java FSD - React Developer", "Hiring for Java, Python, Golang Developer"
        if start == 0:
            for ps, pe, _ in reversed(pieces[:k]):
                words = list(re.finditer(r"\S+", line[ps:pe]))
                cut = max((n + 1 for n, w in enumerate(words) if _is_boundary(w.group(0))), default=0)
                if cut >= len(words) or not JOIN_RE.match(line[pe:title_start]):
                    break
                if not _is_qualifier(line[ps + words[cut].start() : pe], is_tech):
                    break
                title_start = ps + words[cut].start()
                if cut:
                    break
        # after it: technology in the rest of its piece, then pieces joined by a
        # dash or comma that name technology or are titles ("SDE I - Backend Developer")
        title_end, whole = _title_end(line, s, e, tokens, end, is_tech)
        for ps, pe, _ in pieces[k + 1 :]:
            if not (whole and JOIN_RE.match(line[title_end:ps])):
                break
            q = _qualifier_end(line, ps, pe, is_tech)
            if q:
                title_end, whole = q, q == pe
                continue
            more = list(re.finditer(r"\S+", line[ps:pe]))
            span2 = _title_span([m.group(0) for m in more])
            if not (span2 and span2[0] == 0):
                break
            title_end, whole = _title_end(line, ps, pe, more, span2[1], is_tech)
        title = line[title_start:title_end]
        closing = re.match(r"[\s)\]]*", line[title_end:]).group(0).rstrip()
        title += closing
        if title.count("(") > title.count(")"):
            title += ")"
        title = re.sub(r"(?<![\w#])#(?=\w)", "", title).replace("*", " ")
        return re.sub(r"\s+\)", ")", re.sub(r"\s+", " ", title)).strip(" -\u2013\u2014/&+,")
    return ""


def headline_labels(line):
    """The short labels of a headline ("MCP DEVELOPER | REMOTE - INDIA |
    FRESHERS WELCOME"): what the role filters read besides the title."""
    line, region = _headline(line)
    return " | ".join(line[s:e].strip() for s, e, _ in region if _is_label(line[s:e]))


def headline_phrase(line, is_tech=TECH_RE.search):
    """A headline's opening words when it has no job noun, up to a boundary
    word, plus technology joined by a dash or comma: "a UiPath Agentic AI with
    5-10 years ..." -> "UiPath Agentic AI"; "Product Owner - Agentic AI"."""
    line, region = _headline(line)
    pieces = list(_pieces(line))
    for k, (s, e, _) in enumerate(region):
        if _is_label(line[s:e]) and _in_list(line, pieces, k):
            return ""
        words = [w for w in re.finditer(r"\S+", line[s:e]) if re.search(r"\w", w.group(0))]
        while words and _is_boundary(words[0].group(0)):
            words = words[1:]
        n = 0
        while n < len(words) and not (_is_boundary(words[n].group(0)) or _is_sentence_word(words[n].group(0))):
            n += 1
        if not n:
            continue
        start, end = s + words[0].start(), s + words[n - 1].end()
        if n == len(words):
            for ps, pe, _ in pieces[k + 1 :]:
                if not (JOIN_RE.match(line[end:ps]) and _is_qualifier(line[ps:pe], is_tech)):
                    break
                end = pe
        return re.sub(r"\s+", " ", re.sub(r"(?<![\w#])#(?=\w)", "", line[start:end])).strip(" -\u2013\u2014/&+,")
    return ""


# --- is it a job ad at all? -------------------------------------------------
# A job ad says how to apply, what is required and/or the terms. Tips articles
# and networking posts usually carry at most one of these.
AD_SIGNALS = {
    "a way to apply": re.compile(
        r"[\w.+-]+@[\w-]+\.\w+|(?<!\d)[6-9]\d{4}[\s-]?\d{5}(?!\d)|https?://|lnkd\.in"
        r"|\b(?:dm|apply|resume|cv|whatsapp|inbox)\b|\bshare\s+your\b",
        re.IGNORECASE,
    ),
    "requirements": re.compile(
        r"\d\s*\+?\s*(?:yrs?|years?)\b|\b(?:skills?|requirements?|responsibilities|qualifications?|experience|exp|must[\s-]have)\b",
        re.IGNORECASE,
    ),
    "job terms": re.compile(
        r"\b(?:location|ctc|lpa|salary|notice|joiners?|hybrid|remote|on-?site|wfo|wfh|full[\s-]?time|contract|permanent)\b",
        re.IGNORECASE,
    ),
}


def missing_ad_signals(text):
    """Names of the job-ad signals the post lacks."""
    return [name for name, rx in AD_SIGNALS.items() if not rx.search(text)]
