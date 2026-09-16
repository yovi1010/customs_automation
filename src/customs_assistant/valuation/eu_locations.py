"""
Centralized EU location reference data for customs valuation.

Used by the Incoterm preprocessor and transport-invoice extraction prompts
to determine whether a named place is within the EU customs territory.
"""

import re

EU_PORTS: set[str] = {
    # Netherlands
    "rotterdam",
    "amsterdam",
    "vlissingen",
    # Germany
    "hamburg",
    "bremerhaven",
    "wilhelmshaven",
    "lubeck",
    "rostock",
    # Belgium
    "antwerp",
    "zeebrugge",
    "ghent",
    "liege",  # inland port
    # France
    "le havre",
    "marseille",
    "dunkirk",
    "nantes",
    "bordeaux",
    "rouen",
    "strasbourg",  # inland port
    # Spain
    "valencia",
    "algeciras",
    "barcelona",
    "bilbao",
    "malaga",
    "cadiz",
    "cartagena",
    "tarragona",
    "castellon",
    "gijon",
    "santander",
    "huelva",
    "pasajes",
    # Portugal
    "lisbon",
    "sines",
    "leixoes",
    "funchal",
    # Italy
    "genoa",
    "la spezia",
    "gioia tauro",
    "livorno",
    "naples",
    "venice",
    "taranto",
    "trieste",
    "ancona",
    "bari",
    "cagliari",
    "palermo",
    "civitavecchia",
    # Greece
    "piraeus",
    "thessaloniki",
    "patras",
    "heraklion",
    # Croatia
    "rijeka",
    "split",
    "pula",
    "zadar",
    # Slovenia
    "koper",
    # Poland
    "gdansk",
    "gdynia",
    "szczecin",
    "swinoujscie",
    # Lithuania
    "klaipeda",
    # Latvia
    "riga",
    # Estonia
    "tallinn",
    # Finland
    "helsinki",
    "kotka",
    "hamina",
    # Sweden
    "gothenburg",
    "stockholm",
    "malmö",
    "helsingborg",
    "norrköping",
    "gävle",
    # Denmark
    "fredericia",
    "aarhus",
    "copenhagen",
    # Ireland
    "dublin",
    "cork",
    "limerick",
    "waterford",
    # Romania
    "constanta",
    "mangalia",
    # Bulgaria
    "varna",
    "burgas",
    # Cyprus
    "limassol",
    "larnaca",
    # Malta
    "valletta",
    "marsaxlokk",
    # Czech Republic (inland)
    "melnik",
    "decin",
    # Austria (inland)
    "vienna port",
    "linz",
    # Slovakia (inland)
    "bratislava",
    # Hungary (inland)
    "budapest",
    # Luxembourg (inland)
    "mertert",
}

EU_AIRPORTS: set[str] = {
    # Netherlands
    "amsterdam schiphol",
    "schiphol",
    "rotterdam the hague",
    "eindhoven",
    # Germany
    "frankfurt",
    "frankfurt airport",
    "munich",
    "munich airport",
    "berlin brandenburg",
    "brandenburg",
    "hamburg airport",
    "dusseldorf",
    "dusseldorf airport",
    "cologne bonn",
    "stuttgart",
    "stuttgart airport",
    "hannover",
    "hannover airport",
    "leipzig halle",
    "nuremberg",
    "dresden",
    "bremen",
    # Belgium
    "brussels",
    "brussels airport",
    "charleroi",
    "liege airport",
    # France
    "paris charles de gaulle",
    "charles de gaulle",
    "paris orly",
    "orly",
    "lyon",
    "lyon saint exupery",
    "nice",
    "nice cote d'azur",
    "marseille provence",
    "toulouse blagnac",
    "bordeaux merignac",
    "nantes",
    "strasbourg",
    "lille",
    "montpellier",
    # Spain
    "madrid barajas",
    "barajas",
    "barcelona el prat",
    "el prat",
    "malaga",
    "malaga costa del sol",
    "alicante",
    "valencia",
    "sevilla",
    "bilbao",
    "gran canaria",
    "tenerife sur",
    "palma de mallorca",
    # Portugal
    "lisbon airport",
    "porto",
    "porto airport",
    "faro",
    "madeira",
    # Italy
    "rome fiumicino",
    "fiumicino",
    "milan malpensa",
    "malpensa",
    "milan linate",
    "linate",
    "venice marco polo",
    "marco polo",
    "naples",
    "naples capodichino",
    "catania",
    "catania fontanarossa",
    "bologna",
    "turin",
    "florence",
    "pisa",
    "palermo",
    "cagliari",
    "olbia",
    # Greece
    "athens",
    "athens airport",
    "thessaloniki",
    "thessaloniki macedonia",
    "heraklion",
    "rhodes",
    "corfu",
    # Croatia
    "zagreb",
    "split",
    "dubrovnik",
    # Slovenia
    "ljubljana",
    "ljubljana joze pucnik",
    # Poland
    "warsaw chopin",
    "chopin",
    "warsaw modlin",
    "krakow",
    "krakow john paul ii",
    "gdansk lech walesa",
    "wroclaw",
    "katowice",
    "poznan",
    "rzeszow",
    # Lithuania
    "vilnius",
    "vilnius airport",
    "kaunas",
    "palanga",
    # Latvia
    "riga",
    "riga airport",
    # Estonia
    "tallinn",
    "tallinn airport",
    "tartu",
    # Finland
    "helsinki vantaa",
    "vantaa",
    "tampere",
    "turku",
    "oulu",
    "rovaniemi",
    # Sweden
    "stockholm arlanda",
    "arlanda",
    "gothenburg landvetter",
    "landvetter",
    "gothenburg city",
    "malmo",
    # Denmark
    "copenhagen",
    "copenhagen airport",
    "billund",
    "aalborg",
    # Ireland
    "dublin",
    "dublin airport",
    "cork",
    "cork airport",
    "shannon",
    "kerry",
    # Romania
    "bucharest otopeni",
    "otopeni",
    "bucharest baneasa",
    "cluj",
    "timisoara",
    "iasi",
    "sibiu",
    # Bulgaria
    "sofia",
    "sofia airport",
    "varna",
    "burgas",
    "plovdiv",
    # Cyprus
    "larnaca",
    "larnaca airport",
    "paphos",
    "paphos airport",
    # Czech Republic
    "prague vaclav havel",
    "vaclav havel",
    "brno",
    "ostrava",
    # Austria
    "vienna",
    "vienna airport",
    "salzburg",
    "innsbruck",
    "linz",
    "graz",
    "klagenfurt",
    # Slovakia
    "bratislava",
    "kosice",
    "poprad",
    # Hungary
    "budapest",
    "budapest airport",
    "debrecen",
    # Malta
    "malta",
    "malta airport",
    # Luxembourg
    "luxembourg",
    "luxembourg airport",
}


# Road/rail border crossings on the EU side of the external frontier.
# Only EU-side locations are listed — locations on the non-EU side
# (e.g. Halkali, Kapikule on the Turkish side) are deliberately excluded
# so they are not treated as valid EU entry points on transport invoices.
EU_BORDER_CROSSINGS: set[str] = {
    # Bulgaria (BG/TR, BG/RS, BG/MK borders)
    "kapitan andreevo",
    "kulata",
    "svilengrad",
    # France (FR/UK Channel crossings, EU side)
    "calais",
    "dunkirk",
    # Poland (PL/BY, PL/UA borders)
    "terespol",
    "medyka",
    # Romania (RO/UA, RO/MD borders)
    "siret",
    "albita",
    # Finland (FI/RU border)
    "vaalimaa",
    "nuijamaa",
    # Hungary (HU/UA, HU/RS borders)
    "zahony",
    "roszke",
    # Lithuania (LT/BY border)
    "medininkai",
    # Slovakia (SK/UA border)
    "vysne nemecke",
    # Estonia (EE/RU border)
    "narva",
}


# Union of all recognised EU entry points: ports, airports, and land crossings.
# Used by transport-invoice reconciliation to validate the declared EU entry point.
EU_ENTRY_POINTS: set[str] = EU_PORTS | EU_AIRPORTS | EU_BORDER_CROSSINGS


# Tokens whose presence in a place string reliably indicates a non-EU location.
# These disambiguate EU-named cities that also exist outside the EU
# (e.g. "Porto Alegre, Brazil", "Dublin, Ohio", "Naples, Florida",
# "Barcelona, Venezuela", "Felixstowe, UK").
#
# Matched as whole words (case-insensitive) against the full input string,
# *before* any EU port/airport lookup is attempted.
_NON_EU_MARKERS: frozenset[str] = frozenset({
    # -- Non-EU countries / territories --
    # North & South America
    "usa", "u.s.a", "us", "united states", "america",
    "canada", "mexico",
    "brazil", "brasil", "argentina", "chile", "peru", "colombia",
    "venezuela", "ecuador", "bolivia", "uruguay", "paraguay",
    # Asia & Oceania
    "china", "prc", "hong kong", "macau", "taiwan",
    "japan", "korea", "south korea", "north korea",
    "singapore", "malaysia", "indonesia", "philippines", "thailand",
    "vietnam", "cambodia", "laos", "myanmar",
    "india", "pakistan", "bangladesh", "sri lanka", "nepal",
    "australia", "new zealand",
    # Middle East
    "uae", "emirates", "saudi arabia", "qatar", "kuwait", "bahrain",
    "oman", "yemen", "israel", "iran", "iraq", "syria", "lebanon", "jordan",
    # Africa
    "south africa", "egypt", "morocco", "tunisia", "algeria", "libya",
    "nigeria", "kenya", "ethiopia", "ghana", "senegal",
    # Europe but not EU
    "uk", "u.k", "united kingdom", "great britain", "britain",
    "england", "scotland", "wales", "northern ireland",
    "switzerland", "swiss", "norway", "iceland", "liechtenstein",
    "turkey", "turkiye",
    "russia", "russian federation", "belarus", "ukraine", "moldova",
    "serbia", "bosnia", "montenegro", "albania", "kosovo",
    "north macedonia", "macedonia", "georgia", "armenia", "azerbaijan",
    # -- US states & territories (often appear as "City, State") --
    "alabama", "alaska", "arizona", "arkansas", "california",
    "colorado", "connecticut", "delaware", "florida",
    "hawaii", "idaho", "illinois", "indiana", "iowa",
    "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york",
    "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota",
    "tennessee", "texas", "utah", "vermont", "virginia",
    "washington", "west virginia", "wisconsin", "wyoming",
    "puerto rico", "guam",
    # -- Canadian provinces --
    "ontario", "quebec", "alberta", "manitoba", "saskatchewan",
    "nova scotia", "new brunswick", "british columbia",
    "newfoundland", "prince edward island", "yukon", "nunavut",
    # -- Australian states --
    "new south wales", "victoria", "queensland",
    "tasmania", "northern territory",
})

# Precompiled word-boundary regex for fast checking.
# Sorted longest-first so multi-word markers match before their substrings.
_NON_EU_PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(m) for m in sorted(_NON_EU_MARKERS, key=len, reverse=True)) + r")\b",
    flags=re.IGNORECASE,
)


def _contains_non_eu_marker(place: str) -> bool:
    """Return True if the place string contains any non-EU country / state marker."""
    return bool(_NON_EU_PATTERN.search(place))


def is_eu_location(place: str) -> bool:
    """
    Check if a named place is within the EU customs territory (port or airport).

    Strategy:
      1. If the string contains a non-EU country or US/Canadian/Australian state
         marker (e.g. "Brazil", "UK", "Ohio"), return False immediately.
         This prevents false positives like "Porto Alegre, Brazil" or
         "Dublin, Ohio" from matching EU cities via substring.
      2. Otherwise, check for exact or first-token match against EU_PORTS,
         EU_AIRPORTS, or EU_BORDER_CROSSINGS.
      3. Fall back to substring match (needed for "Port of Rotterdam",
         "Amsterdam Schiphol Airport", etc.).

    Args:
        place: The named place to check (e.g., "Rotterdam", "Singapore",
            "Porto Alegre, Brazil", "Felixstowe, UK").

    Returns:
        True if the place is identified as an EU location, False otherwise.
    """
    if not place:
        return False

    # Step 1: blacklist check on the full original string
    if _contains_non_eu_marker(place):
        return False

    place_lower = place.lower().strip()

    # Step 2: exact match on full string or first comma-separated token
    first_token = place_lower.split(",", 1)[0].strip()
    for candidate in (place_lower, first_token):
        if candidate in EU_PORTS or candidate in EU_AIRPORTS or candidate in EU_BORDER_CROSSINGS:
            return True

    # Step 3: substring match against the first token only
    # (limiting to first_token prevents trailing context like city names in
    # other countries from producing hits).
    for ref in EU_PORTS:
        if re.search(r"(?<!\w)" + re.escape(ref) + r"(?!\w)", first_token):
            return True
    for ref in EU_AIRPORTS:
        if re.search(r"(?<!\w)" + re.escape(ref) + r"(?!\w)", first_token):
            return True
    for ref in EU_BORDER_CROSSINGS:
        if re.search(r"(?<!\w)" + re.escape(ref) + r"(?!\w)", first_token):
            return True

    return False
