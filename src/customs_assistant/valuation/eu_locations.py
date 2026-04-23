"""
Centralized EU location reference data for customs valuation.

Used by the Incoterm preprocessor and transport-invoice extraction prompts
to determine whether a named place is within the EU customs territory.
"""

from typing import Set

EU_PORTS: Set[str] = {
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

EU_AIRPORTS: Set[str] = {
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


def is_eu_location(place: str) -> bool:
    """
    Check if a named place is within the EU customs territory (port or airport).

    Args:
        place: The named place to check (e.g., "Rotterdam", "Singapore",
            "Chicago O'Hare").

    Returns:
        True if the place is identified as an EU location, False otherwise.
    """
    place_lower = place.lower().strip()
    if place_lower in EU_PORTS or place_lower in EU_AIRPORTS:
        return True
    for port in EU_PORTS:
        if port in place_lower:
            return True
    for airport in EU_AIRPORTS:
        if airport in place_lower:
            return True
    return False
