"""Classification: US location, role groups, job type and tags (SCRAPER_SPEC.md section 7).

Every keyword lives in config/filters.yaml; this module only knows how to
apply them. Matching is case-insensitive with word boundaries (a term must not
touch a letter or digit on either side), so `intern` does not match
"International", `epi` not "epic" and `gan` not "organization", while terms
such as "2.5d", "r&d", "co-op" and "3d ic" still match. A space or hyphen in a
term matches any run of spaces/hyphens ("thin film" ~ "Thin-Film").

Public API:
    load_rules(path=None) -> Rules           # parse filters.yaml (default: config/filters.yaml)
    default_rules() -> Rules                 # cached load of the default file
    check_location(job, rules=None) -> Location
    job_type(title, employment_type=None, rules=None) -> str   # "Intern" | "Other" | "Full-time"
    classify_title(title, employment_type=None, rules=None) -> TitleResult | None
    classify(job, rules=None) -> Classification | None         # None = dropped or not US
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import yaml

from scraper.models import Job

DEFAULT_FILTERS = Path(__file__).resolve().parent.parent / "config" / "filters.yaml"

FULL_TIME, INTERN, OTHER = "Full-time", "Intern", "Other"
JOB_TYPES = (FULL_TIME, INTERN, OTHER)
TAG_GENERAL = "General engineering"
TAG_NEW_GRAD = "New grad"
MAX_DISPLAY_LOCATIONS = 3

_BOUND = "A-Za-z0-9"
_SEP = r"[\s\-]+"
# Unicode dashes and no-break spaces -> ASCII, so "Engineer – Intern" matches.
_NORMALIZE = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
                            "\u2014": "-", "\u2212": "-", "\u00a0": " ", "\u2009": " "})
# A two-letter uppercase code after a separator: "Boise, ID", "US-CA-San Jose",
# "CA - Santa Clara", "Santa Clara, CA 95054". Not part of a longer word.
_CODE_RE = re.compile(r"(?:^|[,\-(/|;])\s*([A-Z]{2})(?![A-Za-z])")
# "Washington, D.C." -> "Washington, DC"
_DC_RE = re.compile(r"(?<![A-Za-z])D\.\s?C\.?(?![A-Za-z])")
# "Washington DC" (no comma) -> "Washington, DC"
_WASHINGTON_DC_RE = re.compile(r"(?<![A-Za-z])([Ww]ashington)\s+DC(?![A-Za-z])")
# Several places in one string: "Sunnyvale, CA or Toronto, Canada",
# "San Jose, CA / Hsinchu, Taiwan", "Santa Clara, CA | Bangalore, India".
_SPLIT_RE = re.compile(r"\s*;\s*|\s*\|\s*|\s+/\s+|\s+or\s+")


def _norm(text: Any) -> str:
    return str(text or "").translate(_NORMALIZE)


def _term_pattern(term: str) -> str:
    parts = [p for p in re.split(r"[\s\-]+", term.strip()) if p]
    return _SEP.join(re.escape(p) for p in parts)


class Matcher:
    """Word-boundary matcher for a list of plain-text terms."""

    def __init__(self, terms: Iterable[str], case_sensitive: bool = False):
        uniq: dict[str, str] = {}
        for t in terms:
            t = t.strip()
            if t:
                uniq.setdefault(t if case_sensitive else t.lower(), t)
        # Longest first, so "united states of america" wins over "united states".
        self.terms = sorted(uniq.values(), key=len, reverse=True)
        if self.terms:
            alt = "|".join(_term_pattern(t) for t in self.terms)
            flags = 0 if case_sensitive else re.IGNORECASE
            self.regex: re.Pattern | None = re.compile(
                rf"(?<![{_BOUND}])(?:{alt})(?![{_BOUND}])", flags)
        else:
            self.regex = None

    def search(self, text: str) -> bool:
        return bool(self.regex and self.regex.search(text))

    def spans(self, text: str) -> list[tuple[int, int, str]]:
        if not self.regex:
            return []
        return [(m.start(), m.end(), m.group(0)) for m in self.regex.finditer(text)]


@dataclass
class Rules:
    """Compiled filters.yaml."""

    groups: dict[str, Matcher]          # tag ("A", "B") -> include terms
    group_labels: dict[str, str]
    exclude: Matcher
    software_like: Matcher
    strong_ab: Matcher                  # A/B terms minus software_like_weak_terms
    intern: Matcher
    new_grad: Matcher
    other_types: Matcher
    general_keep: Matcher
    general_drop: Matcher
    us_country_values: set[str]
    us_markers: Matcher
    us_tokens: Matcher                  # case-sensitive
    state_codes: dict[str, str]         # "ID" -> "Idaho"
    state_names: Matcher
    state_by_name: dict[str, str]       # "idaho" -> "ID"
    non_us_names: Matcher               # countries + regions (position-resolved)
    non_us_tokens: Matcher              # case-sensitive "CAN", "IND" ... (position-resolved)
    non_us_cities: Matcher
    non_us_codes: set[str]              # province codes after a separator ("Toronto, ON")
    ambiguous_codes: set[str]           # state codes that are also country codes (CA, IN, IL...)
    city_country: dict[str, str]        # "toronto" -> "CA" (non_us_city_countries)
    us_cities: Matcher                  # every city in location.us_cities
    us_city_state: dict[str, str]       # "san jose" -> "CA"
    us_cities_ambiguous: set[str]       # lower-case names that may not decide "US" on their own
    source: str = ""

    def is_us_country(self, value: str) -> bool:
        return _country_key(value) in self.us_country_values


def _key(name: str) -> str:
    return re.sub(r"[\s\-]+", " ", name.strip().lower())


def _country_key(value: Any) -> str:
    return re.sub(r"[^a-z]", "", str(value or "").lower())


def _terms(data: dict, key: str, where: str, required: bool = True) -> list[str]:
    if key not in data or data[key] is None:
        if required:
            raise ValueError(f"filters.yaml: missing '{where}{key}'")
        return []
    value = data[key]
    if not isinstance(value, list):
        raise ValueError(f"filters.yaml: '{where}{key}' must be a list")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"filters.yaml: '{where}{key}' has {item!r}, which is not text; "
                             f"put it in quotes")
        out.append(item)
    return out


def load_rules(path: str | Path | None = None) -> Rules:
    """Read and compile filters.yaml."""
    path = Path(path) if path else DEFAULT_FILTERS
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")

    raw_groups = data.get("role_groups")
    if not isinstance(raw_groups, dict) or not raw_groups:
        raise ValueError("filters.yaml: 'role_groups' must map a tag to {label, include}")
    groups: dict[str, Matcher] = {}
    labels: dict[str, str] = {}
    all_ab: list[str] = []
    for tag, spec in raw_groups.items():
        if not isinstance(spec, dict):
            raise ValueError(f"filters.yaml: role_groups.{tag} must be a mapping")
        include = _terms(spec, "include", f"role_groups.{tag}.")
        groups[str(tag)] = Matcher(include)
        labels[str(tag)] = str(spec.get("label") or tag)
        all_ab.extend(include)
    weak = {t.lower() for t in _terms(data, "software_like_weak_terms", "", required=False)}
    general = data.get("general_engineering") or {}
    if not isinstance(general, dict):
        raise ValueError("filters.yaml: 'general_engineering' must be a mapping")

    loc = data.get("location") or {}
    if not isinstance(loc, dict):
        raise ValueError("filters.yaml: 'location' must be a mapping")
    states_raw = loc.get("us_states") or {}
    if not isinstance(states_raw, dict) or not states_raw:
        raise ValueError("filters.yaml: 'location.us_states' must map codes to names")
    state_codes: dict[str, str] = {}
    for code, name in states_raw.items():
        if not isinstance(code, str) or not isinstance(name, str):
            raise ValueError(f"filters.yaml: location.us_states entry {code!r}: {name!r} "
                             f"must be text; put the code in quotes")
        state_codes[code.strip().upper()] = name.strip()
    cc_raw = loc.get("non_us_city_countries") or {}
    if not isinstance(cc_raw, dict):
        raise ValueError("filters.yaml: 'location.non_us_city_countries' must map a quoted "
                         "country code to a list of cities")
    city_country: dict[str, str] = {}
    for code, cities in cc_raw.items():
        if not isinstance(code, str):
            raise ValueError(f"filters.yaml: location.non_us_city_countries key {code!r} "
                             f"must be text; put it in quotes")
        for city in _terms(cc_raw, code, "location.non_us_city_countries."):
            city_country[_key(city)] = code.strip().upper()
    cities_raw = loc.get("us_cities") or {}
    if not isinstance(cities_raw, dict):
        raise ValueError("filters.yaml: 'location.us_cities' must map city names to state codes")
    us_cities: dict[str, str] = {}
    for city, code in cities_raw.items():
        if not isinstance(city, str) or not isinstance(code, str) \
                or code.strip().upper() not in state_codes:
            raise ValueError(f"filters.yaml: location.us_cities entry {city!r}: {code!r} must be "
                             f"a city name and a quoted state code from us_states")
        us_cities[city.strip()] = code.strip().upper()

    return Rules(
        groups=groups,
        group_labels=labels,
        exclude=Matcher(_terms(data, "exclude", "")),
        software_like=Matcher(_terms(data, "software_like", "")),
        strong_ab=Matcher(t for t in all_ab if t.strip().lower() not in weak),
        intern=Matcher(_terms(data, "intern_patterns", "")),
        new_grad=Matcher(_terms(data, "new_grad_patterns", "")),
        other_types=Matcher(_terms(data, "other_type_patterns", "", required=False)),
        general_keep=Matcher(_terms(general, "keep_if_title_has", "general_engineering.")),
        general_drop=Matcher(_terms(general, "drop_if_title_has", "general_engineering.")),
        us_country_values={_country_key(v) for v in
                           _terms(loc, "us_country_values", "location.")} - {""},
        us_markers=Matcher(_terms(loc, "us_markers", "location.")),
        us_tokens=Matcher(_terms(loc, "us_code_tokens", "location.", required=False),
                          case_sensitive=True),
        state_codes=state_codes,
        state_names=Matcher(state_codes.values()),
        state_by_name={n.lower(): c for c, n in state_codes.items()},
        non_us_names=Matcher(_terms(loc, "non_us_countries", "location.")
                             + _terms(loc, "non_us_regions", "location.", required=False)),
        non_us_tokens=Matcher(_terms(loc, "non_us_code_tokens", "location.", required=False),
                              case_sensitive=True),
        non_us_cities=Matcher(_terms(loc, "non_us_cities", "location.", required=False)),
        non_us_codes={c.strip().upper() for c in
                      _terms(loc, "non_us_region_codes", "location.", required=False)},
        ambiguous_codes={c.strip().upper() for c in
                         _terms(loc, "ambiguous_state_codes", "location.", required=False)},
        city_country=city_country,
        us_cities=Matcher(us_cities),
        us_city_state={_key(c): st for c, st in us_cities.items()},
        us_cities_ambiguous={_key(c) for c in
                             _terms(loc, "us_cities_ambiguous", "location.", required=False)},
        source=str(path),
    )


@lru_cache(maxsize=1)
def default_rules() -> Rules:
    return load_rules(DEFAULT_FILTERS)


# ---------------------------------------------------------------- location

@dataclass
class Location:
    us: bool | None        # True = US, False = not US, None = unknown (kept, flagged)
    state: str | None      # two-letter US state code, if found
    display: str           # location text for the site

    @property
    def uncertain(self) -> bool:
        return self.us is None


def _state_of_name(rules: Rules, name: str) -> str | None:
    return rules.state_by_name.get(_key(name))


def us_city_state(text: str, rules: Rules | None = None,
                  allow_ambiguous: bool = True) -> str | None:
    """State of the first known US city in `text` (location.us_cities)."""
    r = rules or default_rules()
    for _, _, name in r.us_cities.spans(_norm(text)):
        key = _key(name)
        if allow_ambiguous or key not in r.us_cities_ambiguous:
            return r.us_city_state.get(key)
    return None


def _part_verdict(t: str, r: Rules) -> tuple[bool | None, str | None]:
    """(US?, state) for one location (no separators left)."""
    t = _WASHINGTON_DC_RE.sub(r"\1, DC", _DC_RE.sub("DC", t))
    codes = [(m.start(1), m.group(1)) for m in _CODE_RE.finditer(t)]
    state_codes = [(pos, c) for pos, c in codes if c in r.state_codes]
    name_spans = r.state_names.spans(t)
    state: str | None = None
    if state_codes:
        state = state_codes[-1][1]
    elif name_spans:
        state = _state_of_name(r, name_spans[-1][2])

    if r.us_markers.search(t) or r.us_tokens.search(t):
        return True, state or us_city_state(t, r)
    non_us = [(s, e) for s, e, _ in r.non_us_names.spans(t) + r.non_us_tokens.spans(t)
              if not any(ns <= s and e <= ne for ns, ne, _ in name_spans)]
    province = any(c in r.non_us_codes for _, c in codes)
    cities = r.non_us_cities.spans(t)
    if cities:
        # After a non-US city: another country name or a province -> not US; a
        # state that is not also a country code ("Vancouver, WA", "Waterloo,
        # Iowa") -> US; an ambiguous code -> not US if it is the city's own
        # country ("Toronto, CA", "Haifa, IL"), else unknown ("Ottawa, IL").
        if non_us or province:
            return False, None
        first = min(s for s, _, _ in cities)
        us_after = [c for pos, c in state_codes if pos > first and c not in r.ambiguous_codes]
        us_after += [n for s, _, n in name_spans if s > first]
        if us_after:
            return True, state
        ambiguous_after = [c for pos, c in state_codes if pos > first]
        if ambiguous_after:
            own = {r.city_country.get(_key(n)) for _, _, n in cities}
            if any(c in own for c in ambiguous_after):
                return False, None
            return None, None
        return False, None
    if province:
        return False, None
    us_positions = [pos for pos, _ in state_codes] + [s for s, _, _ in name_spans]
    if non_us and us_positions:
        if max(us_positions) > max(s for s, _ in non_us):
            return True, state
        return False, None
    if non_us:
        return False, None
    if state:
        return True, state
    city_state = us_city_state(t, r, allow_ambiguous=False)
    if city_state:
        return True, city_state
    return None, None


def _combine(verdicts: list[tuple[bool | None, str | None]]) -> tuple[bool | None, str | None]:
    """US if any part is US; not US only if every part is not US; else unknown."""
    if any(v is True for v, _ in verdicts):
        return True, next((st for v, st in verdicts if v is True and st), None)
    if verdicts and all(v is False for v, _ in verdicts):
        return False, None
    return None, None


def location_verdict(text: str, rules: Rules | None = None) -> tuple[bool | None, str | None]:
    """(US?, state) for one location string. See the comment in filters.yaml.

    The string is split on ";", "|", " / " and " or " ("Sunnyvale, CA or
    Toronto, Canada") and each part is judged on its own."""
    r = rules or default_rules()
    t = _norm(text).strip()
    if not t:
        return None, None
    parts = [p.strip() for p in _SPLIT_RE.split(t) if p and p.strip()]
    return _combine([_part_verdict(p, r) for p in parts])


def _display(locations: list[str]) -> str:
    shown = locations[:MAX_DISPLAY_LOCATIONS]
    text = "; ".join(shown)
    if len(locations) > len(shown):
        text += f" (+{len(locations) - len(shown)} more)"
    return text


def check_location(job: Job, rules: Rules | None = None) -> Location:
    """US decision for a job (spec 7.1).

    1. Job.us_structured True/False decides (the adapter read a structured
       field such as a Workday country facet or an ISO country code).
    2. Otherwise the location strings are parsed: US if any one is US; not US
       if every one is not US.
    3. A mix of not-US and unknown locations: Job.country decides when given,
       else unknown (kept, location_uncertain). Only unknown locations: a
       US Job.country makes it US, another country makes it not US.
    The state comes from the first US location; when a job is US but no
    location has a state, a known US city (location.us_cities) fills it.
    """
    r = rules or default_rules()
    locs = [_norm(s).strip() for s in (job.locations or []) if s and str(s).strip()]
    verdicts = [(s, *location_verdict(s, r)) for s in locs]
    us_locs = [s for s, v, _ in verdicts if v is True]
    state = next((st for _, v, st in verdicts if v is True and st), None)
    structured = job.us_structured
    country = (job.country or "").strip()

    def fill(state: str | None) -> str | None:
        if state:
            return state
        for s, v, _ in verdicts:
            if v is not False:
                found = us_city_state(s, r)
                if found:
                    return found
        return None

    if structured is False:
        return Location(False, None, _display(locs))
    if structured is True:
        shown = us_locs or [s for s, v, _ in verdicts if v is not False] or locs
        return Location(True, fill(state), _display(shown) or "United States")
    if us_locs:
        return Location(True, fill(state), _display(us_locs))
    has_false = any(v is False for _, v, _ in verdicts)
    has_unknown = any(v is None for _, v, _ in verdicts)
    if has_false and not has_unknown:
        return Location(False, None, _display(locs))
    if country:
        if r.is_us_country(country):
            return Location(True, fill(None), _display(locs) or "United States")
        return Location(False, None, _display(locs) or country)
    return Location(None, None, _display(locs))


# ---------------------------------------------------------------- title

@dataclass
class TitleResult:
    type: str
    tags: list[str] = field(default_factory=list)


def _employment_text(value: Any) -> str:
    text = _norm(value)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)  # "PartTime" -> "Part Time"
    return text.replace("_", " ")


def job_type(title: str, employment_type: str | None = None, rules: Rules | None = None) -> str:
    """Intern if the title or the platform says so; Other for part-time /
    contract / temporary; Full-time otherwise (spec 7.3)."""
    r = rules or default_rules()
    if r.intern.search(_norm(title)):
        return INTERN
    et = _employment_text(employment_type)
    if et.strip():
        if r.intern.search(et):
            return INTERN
        if r.other_types.search(et):
            return OTHER
    return FULL_TIME


def classify_title(title: str, employment_type: str | None = None,
                   rules: Rules | None = None) -> TitleResult | None:
    """Type and tags for a title, or None when the posting is dropped."""
    r = rules or default_rules()
    t = _norm(title)
    if not t.strip() or r.exclude.search(t):
        return None
    if r.software_like.search(t) and not r.strong_ab.search(t):
        return None
    tags = [tag for tag, m in r.groups.items() if m.search(t)]
    jtype = job_type(t, employment_type, r)
    new_grad = r.new_grad.search(t)
    if not tags:
        if (jtype == INTERN or new_grad) and r.general_keep.search(t) \
                and not r.general_drop.search(t):
            tags.append(TAG_GENERAL)
        else:
            return None
    if new_grad:
        tags.append(TAG_NEW_GRAD)
    return TitleResult(jtype, tags)


# ---------------------------------------------------------------- job

@dataclass
class Classification:
    type: str                   # "Full-time" | "Intern" | "Other"
    tags: list[str]             # in order: "A", "B", "General engineering", "New grad"
    state: str | None           # two-letter US state, if known
    location: str               # display string
    location_uncertain: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify(job: Job, rules: Rules | None = None) -> Classification | None:
    """None when the job is not in the US or its title is dropped."""
    r = rules or default_rules()
    loc = check_location(job, r)
    if loc.us is False:
        return None
    title = classify_title(job.title, job.employment_type, r)
    if title is None:
        return None
    return Classification(type=title.type, tags=title.tags, state=loc.state,
                          location=loc.display, location_uncertain=loc.uncertain)

