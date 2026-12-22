"""Classification: the title and location tables of SCRAPER_SPEC.md section 7."""
from pathlib import Path

import pytest

from scraper import classify
from scraper.classify import (FULL_TIME, INTERN, OTHER, TAG_GENERAL, TAG_NEW_GRAD, Matcher,
                              check_location, classify_title, job_type, load_rules,
                              location_verdict)
from scraper.models import Job

RULES = load_rules()


def job(title="Process Engineer", locations=("Boise, ID",), **kw):
    return Job(company="Acme", category="chipmakers", source_id="1", title=title,
               url="https://example.com/1", locations=list(locations), **kw)


# ---------------------------------------------------------------- 7.4 titles

# (title, expected tags or None for dropped, expected type or None = don't care)
TITLE_TABLE = [
    ("Senior CMP Equipment Engineer", ["A"], FULL_TIME),
    ("Semiconductor Process Engineer - Photo", ["A"], None),
    ("Dry Etch - MTS, PD, Advance NAND", ["A"], None),
    ("GaN Process Integration Engineer", ["A"], None),
    ("Entry Level Engineer, Quality & Reliability", ["A", TAG_NEW_GRAD], None),
    ("Process Engineering Intern", ["A"], INTERN),
    ("[Summer 2025] Module Process Engineer Intern", ["A"], INTERN),
    ("Engineer, Advanced Packaging Development - Design Enablement & Layout", ["B"], None),
    ("Senior Engineer, Semi Packaging Engineering", ["B"], None),
    ("Sr Staff or Principal Thermal Engineer, Server Packaging (San Diego)", ["B"], None),
    ("Advanced Packaging Technologist", ["B"], None),
    ("2027 Summer Internship", [TAG_GENERAL], INTERN),
    ("2027 New Grad: Samsung Emerging Engineer Development Program", [TAG_GENERAL, TAG_NEW_GRAD],
     None),
    ("Customer Support Engineer", None, None),
    ("Semiconductor Field Service Engineer", None, None),
    ("Site Reliability Engineer - Night Shift", None, None),
    ("Full Stack Software Engineer", None, None),
    ("Facilities Electrical Technician", None, None),
    ("International Trade Compliance Manager", None, None),
    ("Software Engineering Intern", None, None),
    ("Data Science Intern", None, None),
]


@pytest.mark.parametrize("title,tags,jtype", TITLE_TABLE, ids=[t[0] for t in TITLE_TABLE])
def test_title_table(title, tags, jtype):
    res = classify_title(title, rules=RULES)
    if tags is None:
        assert res is None
        return
    assert res is not None
    assert res.tags == tags
    if jtype is not None:
        assert res.type == jtype


def test_international_is_not_an_intern():
    assert job_type("International Trade Compliance Manager", rules=RULES) == FULL_TIME


def test_new_grad_program_is_full_time():
    res = classify_title("2027 New Grad: Samsung Emerging Engineer Development Program",
                         rules=RULES)
    assert res.type == FULL_TIME


# ---------------------------------------------------------------- 7.1 locations

# (location text, expected us verdict, expected state)
LOCATION_TABLE = [
    ("Boise, ID - Main Site", True, "ID"),
    ("Manassas, VA - Fab 6", True, "VA"),
    ("USA-Arizona", True, "AZ"),
    ("US, CA, Santa Clara", True, "CA"),
    ("Austin, Texas", True, "TX"),
    ("Remote - US", True, None),
    ("Hiroshima - Fab 15, Japan", False, None),
    ("Taichung - MTB, Taiwan", False, None),
    ("MSB, Singapore", False, None),
    ("Penang, Malaysia - Juru", False, None),
    ("Toronto, ON, Canada", False, None),
    ("Remote", None, None),
]


@pytest.mark.parametrize("text,us,state", LOCATION_TABLE, ids=[t[0] for t in LOCATION_TABLE])
def test_location_table(text, us, state):
    loc = check_location(job(locations=[text]), RULES)
    assert loc.us is us
    assert loc.state == state
    res = classify.classify(job(locations=[text]), RULES)
    if us is False:
        assert res is None
    else:
        assert res is not None
        assert res.state == state
        assert res.location == text
        assert res.location_uncertain is (us is None)


@pytest.mark.parametrize("text,us,state", [
    ("Albuquerque, New Mexico", True, "NM"),     # "Mexico" inside a state name
    ("Mexico City, Mexico", False, None),
    ("Kansas City, MO", True, "MO"),
    ("Kansas City, Missouri", True, "MO"),       # last state name wins
    ("Washington, DC", True, "DC"),
    ("Indianapolis, Indiana", True, "IN"),       # "India" does not match "Indiana"
    ("Bangalore, India", False, None),
    ("Bangalore, IN", False, None),              # city list beats the IN code
    ("Haifa, IL", False, None),
    ("Chicago, IL", True, "IL"),
    ("Peru, IN", True, "IN"),                    # US town named like a country
    ("Panama City, FL", True, "FL"),
    ("Paris, France", False, None),
    ("Vancouver, BC, CA", False, None),          # BC is a Canadian province code
    ("Santa Clara, CA 95054", True, "CA"),
    ("US-CA-San Jose", True, "CA"),
    ("Hillsboro, Oregon, United States of America", True, "OR"),
    ("Remote - Texas", True, "TX"),
    ("Multiple Locations", None, None),
    ("2 Locations", None, None),
    ("Hsinchu", False, None),
    ("Taoyuan", False, None),
    ("Toronto, CAN", False, None),               # ISO-3 code (Ashby)
    ("IN02 NVIDIA GraphicsPLtd,Pune", False, None),
    ("United States and Canada", True, None),
    ("Dresden, Germany", False, None),
    ("", None, None),
    # several places in one string (review, live data)
    ("Sunnyvale, CA or Toronto, Canada", True, "CA"),
    ("San Jose, CA / Hsinchu, Taiwan", True, "CA"),
    ("Santa Clara, CA | Bangalore, India", True, "CA"),
    ("Hsinchu, Taiwan; Penang, Malaysia", False, None),
    ("Hsinchu, Taiwan / Fab 12", None, None),    # non-US part + unknown part: kept, flagged
    ("Hillsboro, OR or Folsom, CA", True, "OR"),
    # non-US cities next to a code that is also a US state
    ("Toronto, CA", False, None),
    ("Mumbai, IN", False, None),
    ("IN-Mumbai", False, None),
    ("Jakarta, ID", False, None),
    ("DE-Berlin", False, None),
    ("Ra'anana, IL", False, None),
    ("Daresbury, England", False, None),
    ("Ottawa March Road", False, None),
    ("Remote - New England", True, None),
    # US namesakes of those cities
    ("Vancouver, WA", True, "WA"),
    ("Waterloo, Iowa", True, "IA"),
    ("Berlin, NH", True, "NH"),
    ("Washington, D.C.", True, "DC"),
    ("Washington DC", True, "DC"),
    ("Washington D.C.", True, "DC"),
    # US towns named like foreign cities, with a code that is also a country
    # code but not that city's country: unknown (kept, flagged)
    ("Limerick, PA", None, None),
    ("Ottawa, IL", None, None),
    ("Markham, IL", None, None),
    ("Edinburgh, IN", None, None),
    ("Berlin, MD", None, None),
    # ... while the city's own country code means not US
    ("Haifa, IL", False, None),
    ("Bangalore, IN", False, None),
    ("Limerick, Ireland", False, None),
    # us_cities: unambiguous ones decide, ambiguous ones do not
    ("Austin (Oakhill, Office)", True, "TX"),
    ("Essex Junction", True, "VT"),
    ("Chandler", True, "AZ"),
    ("San Jose", None, None),
    ("Malta", None, None),
])
def test_location_boundaries(text, us, state):
    assert location_verdict(text, RULES) == (us, state)


def test_several_locations_keep_if_any_us():
    loc = check_location(job(locations=["Hsinchu, Taiwan", "Boise, ID"]), RULES)
    assert loc.us is True and loc.state == "ID"
    assert loc.display == "Boise, ID"  # only the US ones are shown


def test_several_locations_none_us():
    loc = check_location(job(locations=["Hsinchu, Taiwan", "Penang, Malaysia"]), RULES)
    assert loc.us is False


def test_non_us_plus_unknown_is_uncertain():
    loc = check_location(job(locations=["Remote", "Penang, Malaysia"]), RULES)
    assert loc.us is None and loc.uncertain


def test_non_us_plus_unknown_with_non_us_country_is_dropped():
    loc = check_location(job(locations=["Remote", "Penang, Malaysia"], country="MY"), RULES)
    assert loc.us is False


def test_several_unknown_locations_are_uncertain():
    res = classify.classify(job(locations=["Remote", "Multiple Locations"]), RULES)
    assert res is not None and res.location_uncertain is True and res.state is None


def test_no_location_is_uncertain():
    res = classify.classify(job(locations=[]), RULES)
    assert res is not None and res.location_uncertain is True


def test_display_is_capped():
    locs = ["Boise, ID", "Austin, TX", "Manassas, VA", "Lehi, UT", "Folsom, CA"]
    assert check_location(job(locations=locs), RULES).display == \
        "Boise, ID; Austin, TX; Manassas, VA (+2 more)"


# ---------------------------------------------------------------- structured country

def test_structured_us_wins_over_text():
    loc = check_location(job(locations=["2 Locations"], us_structured=True,
                             country="United States"), RULES)
    assert loc.us is True and loc.uncertain is False
    assert loc.display == "2 Locations"


@pytest.mark.parametrize("text,state", [
    ("San Jose", "CA"), ("Malta", "NY"), ("Durham", "NC"), ("Austin (Oakhill, Office)", "TX"),
    ("Essex Junction", "VT"), ("2 Locations", None),
])
def test_structured_us_fills_state_from_city(text, state):
    loc = check_location(job(locations=[text], us_structured=True), RULES)
    assert loc.us is True and loc.state == state


def test_us_country_fills_state_from_city():
    loc = check_location(job(locations=["San Jose"], country="US"), RULES)
    assert loc.us is True and loc.state == "CA"


def test_structured_us_without_locations():
    loc = check_location(job(locations=[], us_structured=True), RULES)
    assert loc.us is True and loc.display == "United States"


def test_structured_not_us_wins_over_text():
    # e.g. Perth, WA (Australia): the platform's country decides.
    assert classify.classify(job(locations=["Perth, WA"], us_structured=False,
                                 country="AU"), RULES) is None


def test_us_country_code_without_flag():
    loc = check_location(job(locations=["Remote"], country="US"), RULES)
    assert loc.us is True and loc.uncertain is False


def test_non_us_country_with_unknown_text_is_dropped():
    assert check_location(job(locations=["Remote"], country="Canada"), RULES).us is False


def test_non_us_country_but_us_text_is_kept():
    # Lever: country describes the primary location only.
    loc = check_location(job(locations=["Toronto, ON", "San Francisco, CA"], country="CA"),
                         RULES)
    assert loc.us is True and loc.state == "CA"


# ---------------------------------------------------------------- word boundaries

@pytest.mark.parametrize("term,text,hit", [
    ("intern", "International Sales", False),
    ("intern", "Intern - Process", True),
    ("intern", "Process Engineer (Intern)", True),
    ("epi", "Epic Systems Engineer", False),
    ("epi", "EPI Process Engineer", True),
    ("gan", "Organization Development", False),
    ("gan", "GaN Device Engineer", True),
    ("sic", "Basic Research", False),
    ("ald", "Gerald", False),
    ("2.5d", "2.5D Packaging Engineer", True),
    ("2.5d", "12.5D", False),
    ("r&d", "R&D Engineer", True),
    ("co-op", "Co-op, Thermal", True),
    ("co-op", "Co Op Student", True),
    ("co-op", "Cooperative", False),
    ("3d ic", "3D IC Integration", True),
    ("3d ic", "3D-IC Integration", True),
    ("thin film", "Thin-Film Engineer", True),
    ("package", "Packaging Engineer", False),
    ("cmp", "CMP/Wet Clean", True),
])
def test_word_boundaries(term, text, hit):
    assert Matcher([term]).search(text) is hit


def test_unicode_dash_in_title():
    assert classify_title("Process Engineer \u2013 Intern", rules=RULES).type == INTERN


# ---------------------------------------------------------------- rules 7.2 / 7.3

@pytest.mark.parametrize("title", [
    "Business Management - Implant",
    "Business Development Manager, Advanced Packaging",
    "Business Operations Analyst - Yield",
])
def test_business_titles_excluded(title):
    assert classify_title(title, rules=RULES) is None


def test_exclude_beats_group_terms():
    assert classify_title("Thermal Technician", rules=RULES) is None
    assert classify_title("Etch Equipment Operator", rules=RULES) is None


def test_software_like_kept_with_strong_term():
    res = classify_title("Firmware Engineer, Thermal Management", rules=RULES)
    assert res is not None and res.tags == ["B"]


@pytest.mark.parametrize("title", [
    "Principal Software Engineer, At-Scale Reliability and Fleet Intelligence",
    "Software Engineer (Metrology Systems)",
    "Data Scientist, Yield Analytics",
    "Firmware Engineer, Defect Inspection",
])
def test_software_like_needs_a_strong_term(title):
    assert classify_title(title, rules=RULES) is None


def test_software_like_with_strong_term_and_weak_term():
    res = classify_title("Software Engineer, Etch Yield", rules=RULES)
    assert res is not None and res.tags == ["A"]


def test_software_like_dropped_with_only_weak_terms():
    assert classify_title("Software Engineer, Packaging Tools", rules=RULES) is None
    assert classify_title("Firmware Engineer - Assembly", rules=RULES) is None
    assert classify_title("Package Verification Engineer", rules=RULES) is None


def test_both_groups():
    assert classify_title("Thermal Process Engineer", rules=RULES).tags == ["A", "B"]


def test_general_engineering_needs_intern_or_new_grad():
    assert classify_title("Mechanical Engineer", rules=RULES) is None
    assert classify_title("Mechanical Engineering Intern", rules=RULES).tags == [TAG_GENERAL]
    assert classify_title("New College Grad - Hardware Engineer", rules=RULES).tags == \
        [TAG_GENERAL, TAG_NEW_GRAD]


def test_general_engineering_drop_list():
    assert classify_title("ASIC Design Intern", rules=RULES) is None
    assert classify_title("Business Analyst Intern", rules=RULES) is None
    assert classify_title("Summer Intern", rules=RULES) is None  # no keep word


@pytest.mark.parametrize("title,etype,expected", [
    ("Process Engineer", None, FULL_TIME),
    ("Process Engineer", "Full time", FULL_TIME),
    ("Process Engineer", "FullTime", FULL_TIME),
    ("Process Engineer", "Intern", INTERN),
    ("Process Engineer", "Internship", INTERN),
    ("Process Engineer", "Part time", OTHER),
    ("Process Engineer", "PartTime", OTHER),
    ("Process Engineer", "Part-Time", OTHER),
    ("Process Engineer", "Contract", OTHER),
    ("Process Engineer", "Temporary", OTHER),
    ("Process Engineer Co-op", "Temporary", INTERN),    # title intern wins
    ("Process Engineer Intern", "Part time", INTERN),
])
def test_job_type(title, etype, expected):
    assert job_type(title, etype, RULES) == expected


def test_platform_intern_gets_general_engineering():
    res = classify_title("Hardware Engineer", "Intern", RULES)
    assert res is not None and res.type == INTERN and res.tags == [TAG_GENERAL]


def test_other_type_kept_with_tags():
    res = classify.classify(job(title="Etch Engineer", employment_type="Contract"), RULES)
    assert res.type == OTHER and res.tags == ["A"]


def test_classification_as_dict():
    res = classify.classify(job(title="Process Engineering Intern"), RULES)
    assert res.as_dict() == {"type": INTERN, "tags": ["A"], "state": "ID",
                             "location": "Boise, ID", "location_uncertain": False}


# ---------------------------------------------------------------- filters.yaml loading

def test_default_rules_cached():
    assert classify.default_rules() is classify.default_rules()


def test_unquoted_yaml_boolean_is_reported(tmp_path: Path):
    text = Path(classify.DEFAULT_FILTERS).read_text(encoding="utf-8")
    bad = text.replace('non_us_region_codes: ["ON",', "non_us_region_codes: [ON,")
    assert bad != text
    p = tmp_path / "filters.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError, match="quotes"):
        load_rules(p)


def test_edited_filters_take_effect(tmp_path: Path):
    text = Path(classify.DEFAULT_FILTERS).read_text(encoding="utf-8")
    p = tmp_path / "filters.yaml"
    p.write_text(text.replace("exclude: [technician,", "exclude: [technician, thermal,"),
                 encoding="utf-8")
    rules = load_rules(p)
    assert classify_title("Thermal Engineer", rules=rules) is None
    assert classify_title("Thermal Engineer", rules=RULES).tags == ["B"]
