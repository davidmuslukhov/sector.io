"""Canonical Chicago street names on the 2× address grid.

Maps every 100-address line (1/8 mile = BLOCK_100) to a stable YAML slug and
HUD label. Tables follow Chicago's State/Madison origin and the common
citywide "canonical" name for each alignment (arterials may already occupy
mile / half-mile spines; minors fill the rest).
"""

from __future__ import annotations

BLOCK_100 = 5.275


def _ordinal(n: int) -> str:
    if 10 <= (n % 100) <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def _slug(name: str) -> str:
    s = name.lower().replace(".", "").replace("'", "")
    s = s.replace(" ", "_").replace("-", "_")
    while "__" in s:
        s = s.replace("__", "_")
    return s.strip("_")


def addr_from_x(x: float) -> int:
    """East-positive address hundreds from State St (0)."""
    return int(round(float(x) / BLOCK_100)) * 100


def addr_from_y(y: float) -> int:
    """North-positive address hundreds from Madison St (0)."""
    return int(round(float(y) / BLOCK_100)) * 100


def base_highway_key(key: str) -> str:
    """Strip void-clip suffixes (``morgan_1`` → ``morgan``)."""
    if key and key[-1:].isdigit():
        return key.rsplit("_", 1)[0]
    return key


# Signed address → (slug, label). Positive = E / N, negative = W / S.
# Mile / half-mile arterials included so lookups stay complete; minors skip
# reserved spines at generate time.

_NS_RAW: dict[int, str] = {
    # East of State (limited plate)
    300: "Columbus Dr",
    200: "Indiana Ave",
    100: "Michigan Ave",
    0: "State St",
    # West of State
    -100: "Federal St",
    -200: "Wentworth Ave",
    -300: "Princeton Ave",
    -400: "Stewart Ave",
    -500: "Normal Ave",
    -600: "Wallace St",
    -700: "Union Ave",
    -800: "Halsted St",
    -900: "Peoria St",
    -1000: "Morgan St",
    -1100: "Aberdeen St",
    -1200: "Racine Ave",
    -1300: "Throop St",
    -1400: "Loomis St",
    -1500: "Laflin St",
    -1600: "Ashland Ave",
    -1700: "Paulina St",
    -1800: "Wood St",
    -1900: "Wolcott Ave",
    -2000: "Damen Ave",
    -2100: "Hoyne Ave",
    -2200: "Leavitt St",
    -2300: "Oakley Ave",
    -2400: "Western Ave",
    -2500: "Campbell Ave",
    -2600: "Rockwell St",
    -2700: "Washtenaw Ave",
    -2800: "California Ave",
    -2900: "Francisco Ave",
    -3000: "Sacramento Ave",
    -3100: "Albany Ave",
    -3200: "Kedzie Ave",
    -3300: "Spaulding Ave",
    -3400: "Kimball Ave",
    -3500: "St Louis Ave",
    -3600: "Central Park Ave",
    -3700: "Lawndale Ave",
    -3800: "Hamlin Ave",
    -3900: "Springfield Ave",
    -4000: "Pulaski Rd",
    -4100: "Karlov Ave",
    -4200: "Keeler Ave",
    -4300: "Kildare Ave",
    -4400: "Kostner Ave",
    -4500: "Kilbourn Ave",
    -4600: "Kenton Ave",
    -4700: "Kilpatrick Ave",
    -4800: "Cicero Ave",
    -4900: "Lamon Ave",
    -5000: "Lavergne Ave",
    -5100: "Leclaire Ave",
    -5200: "Laramie Ave",
    -5300: "Lockwood Ave",
    -5400: "Long Ave",
    -5500: "Linder Ave",
    -5600: "Central Ave",
    -5700: "Major Ave",
    -5800: "Menard Ave",
    -5900: "Mayfield Ave",
    -6000: "Austin Ave",
    -6100: "Meade Ave",
    -6200: "Melvina Ave",
    -6300: "Mobile Ave",
    -6400: "Narragansett Ave",
    -6500: "Natchez Ave",
    -6600: "Nashville Ave",
    -6700: "Normandy Ave",
    -6800: "Oak Park Ave",
    -6900: "New England Ave",
    -7000: "Sayre Ave",
    -7100: "Nottingham Ave",
    -7200: "Harlem Ave",
    -7300: "Octavia Ave",
    -7400: "Oketo Ave",
    -7500: "Olcott Ave",
    -7600: "Oriole Ave",
    -7700: "Overhill Ave",
    -7800: "Ozanam Ave",
    -7900: "Orange Ave",
    -8000: "Pacific Ave",
    -8100: "Panama Ave",
    -8200: "Pioneer Ave",
    -8300: "Plainfield Ave",
    -8400: "Cumberland Ave",
    -8500: "Chester Ave",
    -8600: "Delphia Ave",
    -8700: "Oakview Ave",
    -8800: "East River Rd",
    -9200: "Dee Rd",
    -9600: "Rose St",
    -10000: "Scott St",
    -10400: "Mannheim Rd",
}

_EW_NAMED: dict[int, str] = {
    # North of Madison
    10400: "Old Orchard Rd",
    10000: "Old Orchard Rd",
    9600: "Golf Rd",
    9200: "Church St",
    8800: "Dempster St",
    8400: "Main St",
    8000: "Oakton St",
    7600: "Howard St",
    7500: "Birchwood Ave",
    7400: "Jarvis Ave",
    7300: "Chase Ave",
    7200: "Touhy Ave",
    7100: "Estes Ave",
    7000: "Lunt Ave",
    6900: "Morse Ave",
    6800: "Pratt Blvd",
    6700: "North Shore Ave",
    6600: "Albion Ave",
    6500: "Arthur Ave",
    6400: "Devon Ave",
    6300: "Rosemont Ave",
    6200: "Granville Ave",
    6100: "Glenlake Ave",
    6000: "Peterson Ave",
    5900: "Thorndale Ave",
    5800: "Ardmore Ave",
    5700: "Hollywood Ave",
    5600: "Bryn Mawr Ave",
    5500: "Catalpa Ave",
    5400: "Balmoral Ave",
    5300: "Berwyn Ave",
    5200: "Foster Ave",
    5100: "Carmen Ave",
    5000: "Argyle St",
    4900: "Ainslie St",
    4800: "Lawrence Ave",
    4700: "Leland Ave",
    4600: "Wilson Ave",
    4500: "Sunnyside Ave",
    4400: "Montrose Ave",
    4300: "Cullom Ave",
    4200: "Berteau Ave",
    4100: "Belle Plaine Ave",
    4000: "Irving Park Rd",
    3900: "Byron St",
    3800: "Grace St",
    3700: "Waveland Ave",
    3600: "Addison St",
    3500: "Cornelia Ave",
    3400: "Roscoe St",
    3300: "School St",
    3200: "Belmont Ave",
    3100: "Barry Ave",
    3000: "Wellington Ave",
    2900: "George St",
    2800: "Diversey Pkwy",
    2700: "Schubert Ave",
    2600: "Wrightwood Ave",
    2500: "Altgeld St",
    2400: "Fullerton Ave",
    2300: "Belden Ave",
    2200: "Palmer Ave",
    2100: "Dickens Ave",
    2000: "Armitage Ave",
    1900: "Cortland St",
    1800: "Bloomingdale Ave",
    1700: "Wabansia Ave",
    1600: "North Ave",
    1500: "Le Moyne St",
    1400: "Hirsch St",
    1300: "Potomac Ave",
    1200: "Division St",
    1100: "Thomas St",
    1000: "Augusta Blvd",
    900: "Iowa St",
    800: "Chicago Ave",
    700: "Huron St",
    600: "Ohio St",
    500: "Ferdinand St",
    400: "Kinzie St",
    300: "Fulton St",
    200: "Lake St",
    100: "Washington St",
    0: "Madison St",
    # South of Madison — named exceptions + near-Loop
    -100: "Monroe St",
    -200: "Adams St",
    -300: "Jackson Blvd",
    -400: "Van Buren St",
    -500: "Ida B Wells Dr",
    -600: "Harrison St",
    -700: "Lexington St",
    -800: "Polk St",
    -900: "Arthington St",
    -1000: "Taylor St",
    -1100: "Fillmore St",
    -1200: "Roosevelt Rd",
    -2000: "Cullerton St",
    -2200: "Cermak Rd",
    -2600: "26th St",
    -3100: "31st St",
    -3900: "Pershing Rd",
    -5500: "Garfield Blvd",
}


def _ns_entry(addr: int) -> tuple[str, str]:
    label = _NS_RAW.get(addr)
    if label is None:
        if addr > 0:
            label = f"{addr} E Ave"
        elif addr < 0:
            label = f"{-addr} W Ave"
        else:
            label = "State St"
    # Prefer existing arterial/collector slugs where they already match.
    overrides = {
        -1200: "racine",
        -1600: "ashland",
        -2000: "damen",
        -2400: "western",
        -2800: "california",
        -3200: "kedzie",
        -3600: "central_park",
        -4000: "pulaski",
        -4400: "kostner",
        -4800: "cicero",
        -5200: "laramie",
        -5600: "central",
        -6000: "austin",
        -6400: "narragansett",
        -6800: "oak_park_ave",
        -7200: "harlem",
        -8400: "cumberland",
        -10400: "mannheim",
        -800: "halsted",
        100: "michigan",
        0: "state",
    }
    slug = overrides.get(addr, _slug(label.rsplit(" ", 1)[0] if " " in label else label))
    # Numbered fallbacks keep address in the key for uniqueness.
    if addr not in _NS_RAW and addr != 0:
        slug = f"e_{addr}" if addr > 0 else f"w_{-addr}"
    return slug, label


def _ew_entry(addr: int) -> tuple[str, str]:
    if addr in _EW_NAMED:
        label = _EW_NAMED[addr]
    elif addr < -1200:
        # South Side numbered streets (and Places are omitted — 100-grid only).
        n = -addr // 100
        label = f"{_ordinal(n)} St"
    elif addr > 0:
        label = f"{addr} N Ave"
    elif addr < 0:
        n = -addr // 100
        label = f"{_ordinal(n)} St"
    else:
        label = "Madison St"

    overrides = {
        7600: "howard",
        7200: "touhy",
        6400: "devon",
        5600: "bryn_mawr",
        5200: "foster",
        4800: "lawrence",
        4400: "montrose",
        4000: "irving_park",
        3600: "addison",
        3200: "belmont",
        2800: "diversey",
        2400: "fullerton",
        2000: "armitage",
        1600: "north",
        1200: "division",
        800: "chicago_ave",
        400: "kinzie",
        200: "lake_st",
        100: "washington",
        0: "madison",
        -100: "monroe",
        -200: "adams",
        -300: "jackson",
        -500: "ida_b_wells",
        -600: "harrison",
        -1200: "roosevelt",
        -1800: "st_18th",
        -2200: "cermak",
        -2600: "st_26th",
        -3100: "st_31st",
        -3500: "st_35th",
        -3900: "pershing",
        -4300: "st_43rd",
        -4700: "st_47th",
        -5100: "st_51st",
        -5500: "garfield",
        -5900: "st_59th",
        -6300: "st_63rd",
        -6700: "st_67th",
        -7100: "st_71st",
        -7500: "st_75th",
        -7900: "st_79th",
        -8300: "st_83rd",
        -8700: "st_87th",
        -9100: "st_91st",
        -9500: "st_95th",
        -9900: "st_99th",
        -10300: "st_103rd",
        -10700: "st_107th",
        -11100: "st_111th",
        -11500: "st_115th",
        -11900: "st_119th",
        -12700: "st_127th",
        9600: "golf",
        8800: "dempster",
        8000: "oakton",
    }
    if addr in overrides:
        slug = overrides[addr]
    elif addr < -1200 or (addr < 0 and addr not in _EW_NAMED):
        n = -addr // 100
        slug = f"st_{_ordinal(n).lower()}"
    else:
        slug = _slug(label.rsplit(" ", 1)[0] if " " in label else label)
    return slug, label


# Precompute full lookup tables used by calibrate + HUD.
NS_STREETS: dict[int, tuple[str, str]] = {
    addr: _ns_entry(addr) for addr in range(-10400, 400, 100)
}
EW_STREETS: dict[int, tuple[str, str]] = {
    addr: _ew_entry(addr) for addr in range(-13800, 10500, 100)
}

# slug → label for every tabulated street (minors + majors).
STREET_LABELS: dict[str, str] = {}
for _slug_label in NS_STREETS.values():
    STREET_LABELS[_slug_label[0]] = _slug_label[1]
for _slug_label in EW_STREETS.values():
    STREET_LABELS[_slug_label[0]] = _slug_label[1]


def ns_street_at(x: float) -> tuple[str, str]:
    """Return ``(yaml_slug, hud_label)`` for a north–south spine at world X."""
    addr = addr_from_x(x)
    hit = NS_STREETS.get(addr)
    if hit is not None:
        return hit
    return _ns_entry(addr)


def ew_street_at(y: float) -> tuple[str, str]:
    """Return ``(yaml_slug, hud_label)`` for an east–west spine at world Y."""
    addr = addr_from_y(y)
    hit = EW_STREETS.get(addr)
    if hit is not None:
        return hit
    return _ew_entry(addr)


def highway_label(key: str, labels: dict[str, str] | None = None) -> str:
    """Resolve a highway YAML key (with optional ``_N`` clip suffix) to a title."""
    if not key:
        return ""
    table = labels
    if table is None:
        # Late import keeps calibrate free of districts; app passes HIGHWAY_LABELS.
        from city.districts import HIGHWAY_LABELS as table  # type: ignore
    if key in table:
        return table[key]
    base = base_highway_key(key)
    if base in table:
        return table[base]
    if key in STREET_LABELS:
        return STREET_LABELS[key]
    if base in STREET_LABELS:
        return STREET_LABELS[base]
    return ""
