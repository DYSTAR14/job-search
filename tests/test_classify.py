"""Behaviour tests for classify.py, using the real config.yaml.

Run:  python -m unittest discover tests

Every case here was a real wrong result found by auditing a scan. Add the case
here before fixing a new one, so a later fix cannot silently undo an earlier one.
"""
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import classify  # noqa: E402
import titles  # noqa: E402

CONFIG = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
SKILLS = "Skills: Java, Spring Boot\nhr@acme.com"


def run(text):
    """The kept post as a dict, or None if the filters dropped it."""
    out = classify.process_posts(
        [{"text": text, "company": "", "post_url": "x", "urn": "1", "age": None}], CONFIG, quiet=True
    )
    return out[0] if out else None


def post(location="Pune", experience="Experience: 5-7 years", extra="", head="Hiring Java Developer"):
    return f"{head}\nLocation: {location}\n{experience}\n{extra}\n{SKILLS}"


class KeepAndDrop(unittest.TestCase):
    def assertKept(self, *texts):
        for t in texts:
            with self.subTest(text=t[:70]):
                self.assertIsNotNone(run(t))

    def assertDropped(self, *texts):
        for t in texts:
            with self.subTest(text=t[:70]):
                self.assertIsNone(run(t))

    def test_experience_inside_limits(self):
        self.assertKept(*(post(experience=e) for e in (
            "Experience: 5 Years", "Experience: 2 Years - 5 Years", "Experience: Up to 8 Years",
            "Experience: 6+ to 10 years", "Experience: Freshers and Experienced (2-6 years)",
            "Total Experience: 8 Years\nRelevant Experience: 5 Years",
        )))

    def test_experience_outside_limits(self):
        self.assertDropped(*(post(experience=e) for e in (
            "Experience: 8 Years", "Experience: 6 Months", "Experience: 3-6 Months", "Experience: Freshers",
            "Experience: 10 Years (Minimum 2 Years in AI)",
        )))

    def test_years_in_headline_count_when_there_is_no_experience_line(self):
        self.assertDropped("Hiring | AI Architect - 15 Years exp in IT\nRemote within India\nIncluding 2-3 years building agents\n" + SKILLS)

    def test_keyword_matching_does_not_fire_inside_words(self):
        self.assertKept(
            post(extra="Join an international team"), post(extra="Internal Interview Date: 16th"),
            post(head="Hiring Java Developer (PVW2)"), post(extra="Are you looking for job change? Join us."),
            post(head="Hello Job Seekers!\nHiring Java Developer"), post(extra="#OpenToWork #Hiring"),
        )

    def test_excluded_posts(self):
        self.assertDropped(
            post(extra="Intern needed"), post(extra="#W2Contract"), post(extra="C2C/W2"), post(extra="H1B transfer"),
            "Open to Work | Java Developer\nI am actively looking for new opportunities.\nLocation: Pune",
            "I’m currently looking for opportunities as a Java developer. Location: Pune",
        )

    def test_non_engineering_and_junior_titles(self):
        self.assertDropped(
            post(head="WE'RE HIRING | AGENTIC AI TUTORS"), post(head="Job Title: Java Developer – Junior"),
            post(head="Hiring Java Developer (Fresher)"), post(head="Hiring Oracle HCM + MCP Consultant"),
            post(head="We're hiring a hands-on Lead AI Engineer in Pune"),
        )

    def test_text_that_is_not_a_job_title(self):
        self.assertDropped(
            "Git cheat sheet. Whether you are hiring for Java, Spring Boot or backend roles, please reach out.\nLocation: Remote",
            "If you are hiring or know someone who is, my inbox is open\nLocation: Bangalore\nExperience: 5 years",
            "#hiring #bangalore #datascientists #aiml\nWalk-in tomorrow\nLocation: Bangalore",
        )


class Titles(unittest.TestCase):
    """The title comes from grammar (job noun, no sentence words), so new
    recruiter wording should not need a code change."""

    def test_phrasing_without_hiring(self):
        for head in ("Wanted: Java Backend Developer", "Join us as a Java Backend Developer",
                     "Our squad has space for one more Java Backend Developer"):
            o = run(post(head=head))
            self.assertIn("Java Backend Developer", o["role"], head)

    def test_replaced_title_is_flagged_for_checking(self):
        o = run(post(head="Hiring Java Backend Developer, Senior Java Developer, Spring Boot, Kafka"))
        self.assertEqual(o["role"], "Java Backend Developer")
        self.assertIn("confirm the role", o["check"])

    def test_clean_title_is_not_flagged(self):
        self.assertEqual(run(post())["check"], "")

    def test_label_value_that_is_not_a_title(self):
        for value in ("01", "Individual Contributor", "C2H"):
            o = run(post(head=f"Hiring Java Developer\nPosition: {value}"))
            self.assertEqual(o["role"], "Java Developer", value)

    def test_tech_only_headline_is_kept_and_flagged(self):
        o = run(post(head="Hiring: Java + Spring Boot + Kafka"))
        self.assertIn("no job title stated", o["check"])

    def test_unknown_place_is_flagged_not_silently_listed(self):
        o = run(post(location="Atlantis Park", extra="Our Pune team is growing"))
        self.assertIn("not a recognised Indian place", o["check"])


class Duplicates(unittest.TestCase):
    def merged(self, *texts):
        raw = [{"text": t, "company": "", "post_url": str(i), "urn": str(i), "age": None} for i, t in enumerate(texts)]
        return classify.process_posts(raw, CONFIG, quiet=True)

    def test_same_title_without_email_or_company_is_not_the_same_job(self):
        a = "Hiring Java Developer\nLocation: Pune\nExperience: 5-7 years\nSkills: Java, Kafka\nDM me"
        b = "Hiring Java Developer\nLocation: Chennai\nExperience: 3-5 years\nSkills: Java, AWS\nDM me"
        self.assertEqual(len(self.merged(a, b)), 2)
        self.assertEqual(len(self.merged(a, a)), 1)

    def test_same_email_is_one_job(self):
        self.assertEqual(len(self.merged(post(), post(location="Chennai"))), 1)


class SameJob(unittest.TestCase):
    def kept(self, *texts):
        raw = [{"text": t, "company": "", "post_url": str(i), "urn": str(i), "age": None} for i, t in enumerate(texts)]
        return classify.process_posts(raw, CONFIG, quiet=True)

    def test_one_recruiter_two_openings_are_two_jobs(self):
        self.assertEqual(len(self.kept(post(head="Hiring Java Backend Developer"), post(head="Hiring Java Full Stack Developer"))), 2)

    def test_same_opening_reworded_is_one_job(self):
        self.assertEqual(len(self.kept(post(head="Hiring Java Backend Developer | Pune"),
                                       post(head="Hiring Senior Java Backend Developers"))), 1)


class Regressions(unittest.TestCase):
    def test_decimal_years(self):
        self.assertIsNotNone(run(post(experience="Experience: 2.9+ Years")))

    def test_follow_footer_does_not_exclude_the_job(self):
        self.assertIsNotNone(run(post(extra="Follow Aman for more job openings, internships and career updates!")))
        self.assertIsNone(run(post(extra="This is a 6 month internship")))

    def test_verbs_are_not_part_of_a_title(self):
        o = run(post(head="HIRING | AGENT DELIVERY\nYou will then work alongside engineers"))
        self.assertNotIn("alongside", o["role"] if o else "")


class Location(unittest.TestCase):
    def test_foreign_onsite_is_dropped(self):
        for location in ("London, UK (Onsite)", "Raleigh, NC (Onsite)"):
            self.assertIsNone(run(post(location=location)), location)
        self.assertIsNone(run(post(extra="US citizens only")))

    def test_indian_job_that_mentions_another_country_is_kept(self):
        self.assertIsNotNone(run(post(extra="We serve UK and USA clients")))
        self.assertIsNotNone(run(post(location="Chennai, India (onsite) | New Jersey, USA (Hybrid)")))
        self.assertIsNotNone(run(
            "#hiring Java Developers for Bangalore location with 5 to 9 years of experience.\nSkills: Java\n"
            "We have openings across cities.\nFor my USA connections, let me know.\nhr@acme.com"
        ))

    def test_location_offering_india_is_kept(self):
        self.assertEqual(run(post(location="UK & PAN India"))["locations"], ["Pan-India"])

    def test_location_line_beats_hashtags(self):
        self.assertEqual(run(post(location="Indore", extra="#noida #hiring"))["locations"], ["Madhya Pradesh"])

    def test_foreign_remote_is_kept_and_labelled(self):
        self.assertEqual(run(post(location="Canada (Remote)"))["locations"], ["Remote (International)"])

    def test_indian_state_codes_are_not_us_states(self):
        self.assertEqual(run(post(location="Chennai, TN"))["locations"], ["Tamil Nadu"])


class Extraction(unittest.TestCase):
    def test_unicode_bold_post(self):
        o = run("\U0001d5db\U0001d5dc\U0001d5e5\U0001d5dc\U0001d5e1\U0001d5da | \U0001d5dd\U0001d5d4\U0001d5e9\U0001d5d4 "
                "\U0001d5d7\U0001d5d8\U0001d5e9\U0001d5d8\U0001d5df\U0001d5e2\U0001d5e3\U0001d5d8\U0001d5e5\n"
                "Location: Bangalore\nExperience: 5-7 Years\nhr@acme.com")
        self.assertIsNotNone(o)
        self.assertEqual(o["locations"], ["Karnataka"])

    def test_title_on_a_later_line(self):
        o = run("#HIRING \U0001f4e2\n\nAcme is hiring for Backend Engineer (FDE).\nLocation: Bangalore\n" + SKILLS)
        self.assertIn("Backend Engineer", o["role"])

    def test_title_followed_by_hashtags(self):
        o = run("Acme is #Hiring for Java Fullstack Developer #Java #FullStack\nLocation: Mumbai\nExperience: 5-7 Years\n" + SKILLS)
        self.assertEqual(o["role"], "Java Fullstack Developer")

    def test_city_is_not_a_title(self):
        o = run("We are hiring- Banglore/hyderabad\nJava full stack developer with 6+ years of experience\n" + SKILLS)
        self.assertIn("developer", o["role"].lower())

    def test_experience_bracket_is_not_part_of_title(self):
        o = run(post(head="Role : Java Backend Developer ( 3-6 years of experience in payments)", experience=""))
        self.assertEqual(o["role"], "Java Backend Developer")

    def test_title_ends_at_the_job_noun(self):
        for head, want in (("We are Hiring for: Java Backend Developer", "Java Backend Developer"),
                           ("We're hiring: Senior Backend Developer at Showcase", "Senior Backend Developer"),
                           ("Hiring Senior Java Developer \u00b7 Edmonton, Canada \u00b7 Remote", "Senior Java Developer")):
            self.assertEqual(run(post(head=head))["role"], want, head)

    def test_person_is_not_the_company(self):
        o = run("Sanket Paralkar is hiring Java developer for our client.\nSanket Paralkar\n\n \u2022 3rd+\nHiring Java Developers\n"
                "Location : Pune\nExperience : 4-6 years\nApply: https://lnkd.in/x")
        self.assertEqual(o["company"], "")

    def test_company_label_and_placeholder(self):
        self.assertEqual(run(post(extra="Company: #Infosys"))["company"], "Infosys")
        self.assertEqual(run(post(extra="Company: Leading MNC").replace("hr@acme.com", "hr@gmail.com"))["company"], "")
        self.assertEqual(run(post(extra="Company: Deloitte Consulting LLP"))["company"], "Deloitte Consulting LLP")


class Headline(unittest.TestCase):
    """titles.headline_title: one rule per row, not one rule per post."""

    CASES = (
        # fields around the title are dropped: hiring words, company tag, place, years, terms
        ("Concentrix Hiring 2026 | Java Full Stack Developer | Hyderabad", "Java Full Stack Developer"),
        ("Java Developer | Chennai | 5-8+ Years", "Java Developer"),
        ("for: Java Backend Developer", "Java Backend Developer"),
        ("JAVA BACKEND DEVELOPER PROFILE Candidates from Delhi/NCR ONLY", "JAVA BACKEND DEVELOPER"),
        ("Senior Java Developer · Edmonton, Alberta, Canada · Remote", "Senior Java Developer"),
        ("Senior Backend Developer at ZoTok.ai", "Senior Backend Developer"),
        ("Remote Java Developer Software Engineer Trading Finance Dublin", "Java Developer Software Engineer"),
        # technology joined by a bracket, dash, comma or "with" stays
        ("Java Full Stack Developer (React) | Pune, India", "Java Full Stack Developer (React)"),
        ("Lead AI Engineer (Agentic AI, LLMs, Python)", "Lead AI Engineer (Agentic AI, LLMs, Python)"),
        ("Engineer - Agentic AI, posted less than an hour ago", "Engineer - Agentic AI"),
        ("Software Engineer with Node.js", "Software Engineer with Node.js"),
        ("Java FSD – React Developer", "Java FSD – React Developer"),
        ("Hiring for Java, Python, Golang Developer to join an IT company", "Java, Python, Golang Developer"),
        ("AEM Backend (Node.js) Developer | Remote", "AEM Backend (Node.js) Developer"),
        ("Technical Specialist - Spring Boot, React.js & Java (7+ Years)", "Technical Specialist - Spring Boot, React.js & Java"),
        ("Senior Backend Developer- Python+ Django", "Senior Backend Developer - Python+ Django"),
        ("Full-Stack Developer -React | Pune", "Full-Stack Developer - React"),
        # but not a phrase, a company or a non-technology bracket
        ("Senior Full Stack Developer with strong DevOps experience to build", "Senior Full Stack Developer"),
        ("Java Full Stack Developer | Java | Spring Boot | Microservices", "Java Full Stack Developer"),
        ("Senior Java Developer (5) Pune", "Senior Java Developer"),
        # levels, abbreviations, compounds, glued words
        ("SDE I – Backend Developer", "SDE I – Backend Developer"),
        ("Backend Developer (SDE II) (Gurugram)", "Backend Developer (SDE II)"),
        ("Sr. Java Developer | Pune", "Sr. Java Developer"),
        (": Senior Java Developer/Programmer", "Senior Java Developer/Programmer"),
        ("– Java Spring Boot DeveloperWe are looking for a skilled engineer", "Java Spring Boot Developer"),
        ("Java Team Lead", "Java Team Lead"),
        # titles written with hashtags
        ("Alert | #Java #Developer | #Chennai | 5-8+ Years", "Java Developer"),
        # not a headline: prose, a list
        ("isn't just about skills, our developers love what they do", ""),
        ("Java Backend Developer 2026, Java Full Stack developer, Pune , Service-based organisation]", ""),
        # the headline ends at a sentence end
        ("Java Developer (AWS) in Chennai. Hybrid role requiring Java, Python, AWS, Spring Boot, microservices", "Java Developer"),
        ("#HIRING \U0001f4e2 Physarum is hiring for Backend Engineer (FDE) for the agentic era.", "Backend Engineer (FDE)"),
    )

    def test_title_from_headline(self):
        for line, want in self.CASES:
            with self.subTest(line=line):
                self.assertEqual(titles.headline_title(line), want)

    def test_role_filters_read_the_headline(self):
        self.assertIsNone(run(post(head="HIRING: MCP DEVELOPER | REMOTE – INDIA | FRESHERS WELCOME")))
        self.assertIsNone(run(post(head="We're Hiring – Senior .NET / Backend Developer")))
        self.assertIsNotNone(run(post(head="Hiring: Java Full Stack Developer (React)")))

    def test_role_filters_skip_a_guessed_title(self):
        # no title in the headline; the first role listed is only one of several
        o = run("We're Hiring! | Backend Development & DevOps Opportunities\nOpen Positions\n"
                "Junior Backend Developer: 1 Opening\nSenior Software Engineer: 2 Openings\n"
                "Location: Bangalore\nExperience: 3-12 years\nhr@acme.com")
        self.assertIsNotNone(o)
        self.assertIn(classify.TITLE_GUESSED, o["check"])

    def test_hashtag_cloud_is_not_the_headline(self):
        self.assertIsNone(run("#Hiring #Backend #Developer\nWe're hiring: Backend Engineer (Node.js), Mumbai\n"
                              "Experience: 5-7 years\nhr@acme.com"))

    def test_label_without_a_title_is_skipped(self):
        o = run(post(head="Hiring now\nPosition: Full-Time\nRole: Java Backend Developer"))
        self.assertEqual(o["role"], "Java Backend Developer")

    def test_prose_is_not_a_job_ad(self):
        self.assertIsNone(run("I'm a senior systems engineer building agentic AI infrastructure. If you're hiring "
                              "for agentic AI, AI platform or developer tooling roles, these are the systems I can "
                              "walk you through live: architecture and design decisions."))


if __name__ == "__main__":
    unittest.main()
