import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import cold_outreach
from cold_outreach import (
    SYSTEM_PROMPT,
    email_prompt,
    exact_names,
    latest_hiring_thread,
    parse_offers,
    render,
    render_freelance,
    split_by_type,
    write_emails,
)

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH = json.loads((FIXTURES / "hn_whoishiring_search.json").read_text("utf-8"))
ITEMS = json.loads((FIXTURES / "hn_whoishiring_items.json").read_text("utf-8"))
EMAIL = "Hey jane_founder, saw you're hiring a Data Engineer.\ngithub.com/your-user"


def json_session(*payloads):
    responses = [MagicMock(ok=True, json=MagicMock(return_value=p)) for p in payloads]
    session = MagicMock()
    session.get.side_effect = responses
    session.post.side_effect = responses
    return session


def groq_reply(content: str = EMAIL) -> dict:
    return {"choices": [{"message": {"content": content}}]}


def test_latest_thread_skips_who_wants_to_be_hired():
    session = json_session(SEARCH)

    assert latest_hiring_thread(session) == "45800001"


def comment(text: str) -> dict:
    # every post must say it's junior to pass, so tests of other rules add it
    text = f"{text}<p>Junior role."
    return {"children": [{"id": 1, "author": "x", "text": text, "children": []}]}


def raw_comment(text: str) -> dict:
    return {"children": [{"id": 1, "author": "x", "text": text, "children": []}]}


@pytest.mark.parametrize(
    "seniority",
    [
        "Junior",
        "Entry level",
        "Entry-level",
        "New grad",
        "Trainee",
        "Associate",
        "Apprentice",
    ],
)
def test_parse_keeps_posts_that_say_junior(seniority):
    text = f"Co | {seniority} Data Engineer | Remote<p>Python."

    assert len(parse_offers(raw_comment(text))) == 1


def test_parse_drops_posts_that_dont_say_junior():
    assert parse_offers(raw_comment("Co | Data Engineer | Remote<p>Python.")) == []


@pytest.mark.parametrize(
    "text",
    [
        "Co | Founding Engineer | Remote<p>Python.",
        "Co | Data Engineer | Remote<p>Python, 3+ years.",
        "Co | Data Engineer | Remote<p>Python, 4+ years.",
        "Co | Staff Data Engineer | Remote<p>Python.",
        "Co | Tech Lead | Remote<p>Python.",
    ],
)
def test_parse_drops_senior_signals_even_if_junior(text):
    assert parse_offers(comment(text)) == []


def test_parse_keeps_only_matching_remote_non_senior_offers():
    offers = parse_offers(ITEMS)

    assert [o["empresa"] for o in offers] == ["Acme AI", "Ferrous", "Globo"]
    assert offers[2]["remoto"] == "Remote"  # Worldwide counts as remote
    acme = offers[0]
    assert acme["rol"] == "Data Engineer"
    assert acme["remoto"] == "Remote/LATAM"
    assert acme["autor"] == "jane_founder"
    assert acme["link"] == "https://news.ycombinator.com/item?id=101"
    assert offers[1]["remoto"] == "Remote"


@pytest.mark.parametrize(
    "text",
    [
        "Co | Data Engineer | Remote<p>Python. Position filled.",
        "Co | Data Engineer | Remote<p>Python. Role filled, thanks.",
        "Co | Data Engineer | Remote<p>Python. Applications closed.",
        "Co | Data Engineer | Remote<p>Python. We are no longer hiring.",
        "UPDATE (Nov 13): paused.Co | Data Engineer | Remote<p>Python.",
    ],
)
def test_parse_drops_closed_posts(text):
    assert parse_offers(comment(text)) == []


@pytest.mark.parametrize(
    "text",
    [
        "Brandly | Brand Designer | Remote<p>Figma, branding.",  # remote only
        "OnsiteAI | Python Developer | Paris<p>Python, AI.",  # tech only
    ],
)
def test_parse_needs_remote_and_a_tech_keyword(text):
    assert parse_offers(comment(text)) == []


@pytest.mark.parametrize(
    "text",
    [
        # PostHog
        "PostHog | AI Engineer | Remote or Hybrid UK<p>Python, PyTorch, maths.",
        # Lyra
        "Lyra | Applied AI Engineer | Remote (US)<p>Python. US Citizenship Required.",
        # Juro
        "Juro | AI Engineer | London, UK or Remote<p>Python, LLM agents.",
        "Kraus | Software Engineer | Remote<p>Python. Must meet U.S. defense eligibility.",
        "Co | Software Engineer | Remote<p>Python, Deep Learning.",
        "Co | AI Research Engineer | Remote<p>Python, LLM.",
        "Co | Director of Platform Engineering | Remote<p>Python.",
        "Co | Marketing Engineer | Remote<p>Python scripts.",
    ],
)
def test_parse_drops_dealbreakers_without_calling_groq(text):
    assert parse_offers(comment(text)) == []


@pytest.mark.parametrize(
    "text",
    [
        # a candidate posting in the hiring thread by mistake
        (
            "Jane Doe | Backend Engineer | India (REMOTE)<p>Python. I'm currently "
            "looking for Software Engineer or Backend Engineer opportunities."
        ),
        "Jo | Python Developer | Remote<p>Resume: https://example.com/cv",
        "Jo | Python Developer | Remote<p>Open to work, feel free to reach out.",
    ],
)
def test_parse_drops_job_seekers_posting_in_the_hiring_thread(text):
    assert parse_offers(comment(text)) == []


@pytest.mark.parametrize(
    "text",
    [
        # Voluntas: Rust-only stack with a Rust challenge
        "Voluntas | Remote | Software Engineer<p>A trading firm written 100% in Rust.",
        "Co | Software Engineer | Remote<p>Data. We prefer this to AI generated code.",
    ],
)
def test_parse_drops_non_python_stacks_and_anti_ai_teams(text):
    assert parse_offers(comment(text)) == []


def test_parse_keeps_rust_posts_that_also_use_python():
    text = "Co | Backend Engineer | Remote<p>Python services, some Rust."

    assert len(parse_offers(comment(text))) == 1


def test_parse_keeps_full_stack_python_remote_latam():
    text = "Co | Full-Stack Python Engineer | Remote LATAM<p>We use FastAPI."

    assert [o["remoto"] for o in parse_offers(comment(text))] == ["Remote/LATAM"]


def test_location_dealbreaker_is_lifted_by_worldwide():
    text = "Co | Backend Engineer | Remote Worldwide, office in London<p>Python."

    assert len(parse_offers(comment(text))) == 1


def test_parse_needs_a_target_role_keyword():
    text = "Co | Frontend Developer | Remote<p>React, data viz, AI features."

    assert parse_offers(comment(text)) == []


@pytest.mark.parametrize("where", ["Remote", "Worldwide", "LATAM"])
def test_parse_accepts_any_remote_wording(where):
    assert len(parse_offers(comment(f"Co | Software Engineer | {where}"))) == 1


def test_parse_ignores_replies_to_job_posts():
    offers = parse_offers(ITEMS)

    assert all("curious" != o["autor"] for o in offers)


PROFILE = {
    "name": "Sam",
    "headline": "QA Engineer",
    "location": "Uruguay",
    "github": "github.com/sam-qa",
    "email_facts": "built a Playwright suite for a public RAG demo (github.com/sam-qa/demo).",
    "target_roles": "QA automation or technical support roles",
}


def test_prompt_forbids_ai_tone_and_names_the_github():
    prompt = email_prompt(PROFILE)

    assert "I am writing to express" in prompt
    assert "github.com/sam-qa" in prompt
    assert "5" in prompt


def test_prompt_is_built_from_the_profile_only():
    prompt = email_prompt(PROFILE)

    assert "from Sam, a QA Engineer in Uruguay" in prompt
    assert "built a Playwright suite for a public RAG demo" in prompt
    assert "Only these facts about Sam" in prompt
    for personal in ("Ian", "Argentina", "DanAgro", "inmo-monitor"):
        assert personal not in prompt


def test_write_emails_calls_groq_once_per_offer_and_never_sends():
    offers = parse_offers(ITEMS)[:2]
    session = json_session(groq_reply(), groq_reply("Hey bob"))

    drafts = write_emails(offers, session)

    assert session.post.call_count == 2
    assert drafts[0]["email"] == EMAIL
    sent = session.post.call_args_list[0].kwargs["json"]["messages"][1]["content"]
    assert "Acme AI" in sent and "Data Engineer" in sent


def test_prompt_asks_for_skip_company_line_and_role_inference():
    assert "SKIP" in SYSTEM_PROMPT
    assert "what the company does" in SYSTEM_PROMPT
    assert "Full-Time" in SYSTEM_PROMPT


def test_write_emails_drops_offers_groq_marks_as_skip():
    offers = parse_offers(ITEMS)
    session = json_session(groq_reply("SKIP"), groq_reply(), groq_reply(" SKIP\n"))

    drafts = write_emails(offers, session)

    assert [d["empresa"] for d in drafts] == ["Ferrous"]


def test_write_emails_restores_the_exact_spelling_of_profile_names(monkeypatch):
    monkeypatch.setattr(cold_outreach, "EXACT_NAMES", exact_names(["AcmeCorp Labs"]))
    offers = parse_offers(ITEMS)[:1]
    session = json_session(groq_reply("did rust work at acmecorp labs."))

    drafts = write_emails(offers, session)

    assert drafts[0]["email"] == "did rust work at AcmeCorp Labs."


def test_write_emails_skips_an_offer_when_groq_fails(caplog):
    offers = parse_offers(ITEMS)[:2]
    failed = MagicMock(ok=False, status_code=500, text="boom")
    session = MagicMock()
    session.post.side_effect = [failed, MagicMock(ok=True, json=lambda: groq_reply())]

    drafts = write_emails(offers, session)

    assert [d["empresa"] for d in drafts] == ["Ferrous"]
    assert "Acme AI" in caplog.text


def test_render_flags_emails_that_sound_like_ai():
    drafts = [
        {**parse_offers(ITEMS)[0], "email": EMAIL},
        {**parse_offers(ITEMS)[1], "email": "I am writing to express my interest."},
    ]

    text = render(drafts)

    assert "## Acme AI — Data Engineer" in text
    assert "https://news.ycombinator.com/item?id=101" in text
    assert EMAIL in text
    assert text.count("REVISAR") == 1


@pytest.mark.parametrize(
    "kind", ["Contract", "Contractor", "Freelance", "Part-time", "part time"]
)
def test_parse_marks_contract_posts_as_freelance(kind):
    text = f"Co | Data Engineer | Remote | {kind}<p>Python."

    assert parse_offers(comment(text))[0]["tipo"] == "freelance"


def test_parse_keeps_mixed_full_time_and_contract_as_full_time():
    text = "Co | Data Engineer | Remote | Full-time, Contract<p>Python."

    assert parse_offers(comment(text))[0]["tipo"] == "full-time"


def test_parse_reads_budget_and_hours_when_the_post_says_them():
    text = "Co | Python Dev | Remote | Contract<p>$60-80/hr, 20 hours/week."

    assert parse_offers(comment(text))[0]["presupuesto"] == "$60-80/hr, 20 hours/week"


def test_contract_offers_never_reach_groq():
    full = parse_offers(comment("Co | Data Engineer | Remote<p>Python."))
    gig = parse_offers(comment("Gig | Data Engineer | Remote | Freelance<p>Python."))
    session = json_session(groq_reply())

    emails, leads = split_by_type(full + gig)
    drafts = write_emails(emails, session)

    assert session.post.call_count == 1
    assert [d["empresa"] for d in drafts] == ["Co"]
    assert [lead["empresa"] for lead in leads] == ["Gig"]


def test_render_freelance_puts_remote_or_worldwide_first_in_a_table():
    latam = parse_offers(comment("Latam | Data Engineer | LATAM | Contract<p>Py."))
    world = parse_offers(comment("World | Data Engineer | Worldwide | Contract<p>Py."))

    text = render_freelance(latam + world)

    assert "| Empresa | Rol | Link | Presupuesto/Horas |" in text
    assert text.index("World") < text.index("Latam")
    assert "| ? |" in text  # no budget in the post


def gmail_draft(link: str, texto: str = "Email jobs@acme.io") -> dict:
    return {
        "empresa": "Acme",
        "rol": "Data Engineer",
        "link": link,
        "texto": texto,
        "email": "Hey jane, saw the Data Engineer role.",
    }


def test_subject_names_the_role_and_company():
    from cold_outreach import subject_for

    assert subject_for(gmail_draft("x")) == "Data Engineer @ Acme (HN Who is hiring)"
    assert subject_for({**gmail_draft("x"), "rol": "?"}) == "Acme (HN Who is hiring)"


def test_push_gmail_drafts_creates_one_draft_per_new_email_and_never_sends():
    from cold_outreach import push_gmail_drafts

    session = MagicMock()
    session.post.return_value = MagicMock(ok=True, json=lambda: {"id": "d1"})
    drafts = [gmail_draft("hn/1"), gmail_draft("hn/2", texto="no address here")]

    created = push_gmail_drafts(drafts, session, done={"hn/0"})

    assert created == ["hn/1", "hn/2"]
    urls = [c.args[0] for c in session.post.call_args_list]
    assert all(url.endswith("/drafts") for url in urls)
    assert not any("send" in url for url in urls)


def test_push_gmail_drafts_skips_done_links_and_logs_failures(caplog):
    from cold_outreach import push_gmail_drafts

    session = MagicMock()
    session.post.side_effect = [
        MagicMock(ok=False, status_code=403, text="denied"),
        MagicMock(ok=True, json=lambda: {"id": "d2"}),
    ]
    drafts = [gmail_draft("hn/0"), gmail_draft("hn/1"), gmail_draft("hn/2")]

    assert push_gmail_drafts(drafts, session, done={"hn/0"}) == ["hn/2"]
    assert "403" in caplog.text


@pytest.mark.parametrize(
    "location",
    ["REMOTE (US)", "Remote (USA)", "remote (U.S. only)", "Remote (US-only)"],
)
def test_parse_drops_remote_us_posts(location):
    post = f"Acme | Python Engineer | {location} | Contract<p>Python backend."

    assert parse_offers(raw_comment(post), junior_only=False) == []


def test_parse_keeps_remote_us_plus_other_regions():
    post = "Acme | Python Engineer | Remote (US, LATAM) | Contract<p>Python backend."

    assert len(parse_offers(raw_comment(post), junior_only=False)) == 1


def test_prompt_asks_for_a_skip_reason_and_keeps_ai_agent_roles():
    assert "SKIP: <reason" in SYSTEM_PROMPT
    for role in ("AI agents", "multi-agent", "RAG", "GenAI"):
        assert role in SYSTEM_PROMPT
    assert "Deep Agents" in SYSTEM_PROMPT  # a framework name, not Deep Learning


def test_write_emails_logs_why_groq_skipped_an_offer(caplog):
    offers = parse_offers(ITEMS)
    session = json_session(
        groq_reply("SKIP: requires EEA residency"),
        groq_reply(),
        groq_reply("SKIP - asks for a PhD"),
    )

    drafts = write_emails(offers, session)

    assert [d["empresa"] for d in drafts] == ["Ferrous"]
    assert "requires EEA residency" in caplog.text
    assert "asks for a PhD" in caplog.text


def test_write_emails_keeps_an_email_that_only_mentions_skip_later():
    offers = parse_offers(ITEMS)[:1]
    session = json_session(groq_reply("Hey bob, happy to skip the small talk."))

    assert len(write_emails(offers, session)) == 1


@pytest.mark.parametrize(
    "location",
    [
        "REMOTE (Canada)",
        "REMOTE (EEA)",
        "Remote (EU)",
        "Remote (UK only)",
        "Remote (Germany)",
        "Remote (US, Brazil or EU)",
    ],
)
def test_parse_drops_remote_tied_to_a_region_without_argentina(location):
    post = f"Acme | Python Engineer | {location} | Contract<p>Python backend."

    assert parse_offers(raw_comment(post), junior_only=False) == []


@pytest.mark.parametrize(
    "location",
    [
        "Remote (Worldwide)",
        "REMOTE (Global)",
        "Remote (LATAM)",
        "Remote (Latin America)",
        "Remote (Americas)",
        "Remote (Argentina)",
        "Remote (anywhere)",
        "Remote (UTC-3 to UTC+2)",
        "Remote (US time zones)",
        "Remote",
    ],
)
def test_parse_keeps_remote_open_to_argentina_or_only_a_timezone(location):
    post = f"Acme | Python Engineer | {location} | Contract<p>Python backend."

    assert len(parse_offers(raw_comment(post), junior_only=False)) == 1


def test_region_rule_also_drops_contract_leads_and_radar_alerts():
    post = "Acme Ops | Software Engineer | REMOTE (Canada) | Contract<p>Python."

    offers = parse_offers(raw_comment(post), junior_only=False)
    _, contract = split_by_type(offers)

    assert contract == []


# real November 2026 posts (company names replaced) the old whole-text
# "senior/lead/staff" rule dropped although they fit
@pytest.mark.parametrize(
    "post",
    [
        # entry-level role named next to a senior one in the header
        (
            "Examplecorp | REMOTE, ALMOST ANYWHERE | New grads who've shipped AI "
            "features + Principal engineers | Full-time<p>Python, LLM agents."
        ),
        "Samplesoft | Junior to Senior Fullstack Engineer | Remote<p>Python backend.",
        # "staff" and "lead" that are not a seniority level
        (
            "Sampleai | Software Engineers | 100% Remote (Global)<p>Python data "
            "pipelines.<p>I'm Jane, Chief of Staff at Sampleai."
        ),
        (
            "Acme Ops | Product Engineers | Remote<p>Python backend. You'll lead "
            "technical discovery with customers."
        ),
    ],
)
def test_parse_keeps_posts_where_seniority_words_are_not_the_role(post):
    assert len(parse_offers(raw_comment(post), junior_only=False)) == 1


@pytest.mark.parametrize(
    "post",
    [
        "Co | Software Engineer | Remote<p>Python. Hiring a Senior Backend Engineer.",
        "Co | Multiple roles | Remote<p>Python. Looking for a Staff Engineer.",
        "Co | Backend | Remote<p>Python. We need a Lead Python Developer.",
        "Co | Backend | Remote<p>Python. Join as our Founding Engineer.",
    ],
)
def test_parse_drops_senior_roles_in_the_body_when_no_entry_level_role(post):
    assert parse_offers(raw_comment(post), junior_only=False) == []


def test_parse_keeps_a_body_senior_role_next_to_a_junior_one():
    post = "Co | Engineering | Remote<p>Python. Senior Backend Engineer and Junior Data Engineer."

    assert len(parse_offers(raw_comment(post), junior_only=False)) == 1


@pytest.mark.parametrize(
    "post",
    [
        # a range counts by its lower bound; "years of curiosity" is not experience
        (
            "Sampleai | Software Engineers | Remote (Global)<p>Python. Junior "
            "engineers with 0–3 years of professional experience and 5+ years of "
            "curiosity."
        ),
        # company age, not a requirement; the header names an entry-level role
        (
            "Examplecorp | REMOTE, ANYWHERE | New grads + Principal engineers<p>Python, "
            "LLM. Profitable 4+ years, 3.6-year average tenure."
        ),
        # "filled" that does not close the post
        (
            "Co | Data Engineer | Remote<p>Python. These aren't singular roles that "
            "close once filled."
        ),
        # no <p> after the header: the description is not part of the title
        (
            "Co | Software Engineers | Remote (Global) | Full-Time Co processes data "
            "for customers in finance, recruiting, sales and marketing.<p>Python."
        ),
    ],
)
def test_parse_keeps_posts_with_non_requirement_years_closed_or_title_words(post):
    assert len(parse_offers(raw_comment(post), junior_only=False)) == 1


@pytest.mark.parametrize(
    "post",
    [
        "Co | Data Engineer | Remote<p>Python. 3+ years of experience.",
        "Co | Data Engineer | Remote<p>Python. 3-5 years experience required.",
        "Co | Data Engineer | Remote<p>Python with 4 years in production systems.",
        "Co | Data Engineer | Remote<p>Python, 5+ YoE.",
    ],
)
def test_parse_drops_experience_requirements_of_three_years_or_more(post):
    assert parse_offers(raw_comment(post), junior_only=False) == []


def test_parse_drops_business_development_and_commission_only_roles():
    post = (
        "Co | Business Development Manager (Freelance, Commission-only) | "
        "REMOTE (Worldwide) | Contract<p>We build Python and RAG apps."
    )

    assert parse_offers(raw_comment(post), junior_only=False) == []


@pytest.mark.parametrize(
    "post",
    [
        "Co | QA Automation Engineer | Remote (Worldwide)<p>Playwright.",
        "Co | QA Tester | Remote<p>Manual and API testing.",
        "Co | Technical Support Engineer | Remote (LATAM)<p>Linux, SQL.",
        "Co | Customer Support | Remote<p>Help our developer users.",
        "Co | Junior Developer | Remote<p>TypeScript, Go.",
    ],
)
def test_parse_keeps_bridge_roles_qa_support_and_junior_dev(post):
    assert len(parse_offers(raw_comment(post), junior_only=False)) == 1


def test_parse_does_not_take_testing_as_a_qa_role():
    post = "Co | Frontend Developer | Remote<p>React, strong testing culture."

    assert parse_offers(raw_comment(post), junior_only=False) == []


def test_prompt_skips_by_the_profile_target_roles():
    assert "none of these target roles: QA automation or technical support roles" in (
        email_prompt(PROFILE)
    )


def test_parse_drops_penetration_testers():
    post = "Co | Penetration Tester | Remote<p>Python tooling, red team."

    assert parse_offers(raw_comment(post), junior_only=False) == []
