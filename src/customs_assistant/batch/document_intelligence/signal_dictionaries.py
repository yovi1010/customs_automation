# ruff: noqa: RUF001
"""Shared multilingual customs-document signal dictionaries.

The dictionaries in this module are intentionally deterministic and small.
They provide launch-critical document labels and trade-document aliases for
triage, reconciliation, and OCR fallback extraction without asking every
language pack to scan every document.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence  # noqa: TC003
from typing import Literal

from pydantic import BaseModel, ConfigDict

SupportedLanguageCode = Literal[
    "bg",
    "en",
    "de",
    "fr",
    "it",
    "es",
    "pt",
    "ru",
    "ro",
    "pl",
    "hr",
    "cs",
    "hu",
    "el",
    "tr",
]
PartyRoleName = Literal[
    "seller",
    "buyer",
    "exporter",
    "importer",
    "consignee",
    "shipper",
    "carrier",
]
LineItemHeaderName = Literal[
    "description",
    "quantity",
    "unit_price",
    "total_price",
    "net_weight",
    "gross_weight",
]
TopLevelSignalGroup = Literal[
    "invoice_heading",
    "invoice_number_label",
    "invoice_date_label",
    "total_labels",
    "goods_value_labels",
    "weight_labels",
    "freight_signals",
    "route_signals",
    "vehicle_signals",
    "cmr_signals",
    "awb_signals",
    "bill_of_lading_signals",
    "packing_list_signals",
    "proof_of_origin_signals",
    "supplier_declaration_signals",
    "bom_signals",
]

REQUIRED_LANGUAGE_CODES: tuple[SupportedLanguageCode, ...] = (
    "bg",
    "en",
    "de",
    "fr",
    "it",
    "es",
    "pt",
    "ru",
    "ro",
    "pl",
    "hr",
    "cs",
    "hu",
    "el",
    "tr",
)
REQUIRED_PARTY_ROLES: tuple[PartyRoleName, ...] = (
    "seller",
    "buyer",
    "exporter",
    "importer",
    "consignee",
    "shipper",
    "carrier",
)
REQUIRED_LINE_ITEM_HEADERS: tuple[LineItemHeaderName, ...] = (
    "description",
    "quantity",
    "unit_price",
    "total_price",
    "net_weight",
    "gross_weight",
)
REQUIRED_TOP_LEVEL_GROUPS: tuple[TopLevelSignalGroup, ...] = (
    "invoice_heading",
    "invoice_number_label",
    "invoice_date_label",
    "total_labels",
    "goods_value_labels",
    "weight_labels",
    "freight_signals",
    "route_signals",
    "vehicle_signals",
    "cmr_signals",
    "awb_signals",
    "bill_of_lading_signals",
    "packing_list_signals",
    "proof_of_origin_signals",
    "supplier_declaration_signals",
    "bom_signals",
)
SHORT_TRADE_TOKENS = frozenset({"awb", "bl", "bom", "cmr"})
ATR_FORM_IDENTITY_ALIASES: tuple[str, ...] = (
    "a.tr movement certificate",
    "a.tr. movement certificate",
    "a.t.r. movement certificate",
    "atr movement certificate",
    "dolaşım belgesi",
    "dolasim belgesi",
    "warenverkehrsbescheinigung",
)
ATR_SIGNAL_ALIASES: tuple[str, ...] = (
    *ATR_FORM_IDENTITY_ALIASES,
    "a.tr",
    "a.tr.",
    "a.t.r.",
    "atr",
)
_ATR_REFERENCE_CONTEXT_RE = re.compile(
    r"(?<![\w-])"
    r"(?:attached\s+documents?|previous\s+documents?|box\s*44|"
    r"documents?\s+produced|support(?:ing)?\s+documents?|"
    r"document\s+references?|references?|attachment|annex)"
    r"(?![\w-])",
    re.IGNORECASE,
)
_ATR_STANDALONE_HEADER_RE = re.compile(
    r"^\s*a\s*\.\s*t\s*\.?\s*r\.?\s*$",
    re.IGNORECASE,
)


class PartySignalLabels(BaseModel):
    """Party-label aliases grouped by declaration role."""

    model_config = ConfigDict(frozen=True)

    seller: tuple[str, ...]
    buyer: tuple[str, ...]
    exporter: tuple[str, ...]
    importer: tuple[str, ...]
    consignee: tuple[str, ...]
    shipper: tuple[str, ...]
    carrier: tuple[str, ...]


class LineItemHeaderSignals(BaseModel):
    """Line-item header aliases grouped by logical field."""

    model_config = ConfigDict(frozen=True)

    description: tuple[str, ...]
    quantity: tuple[str, ...]
    unit_price: tuple[str, ...]
    total_price: tuple[str, ...]
    net_weight: tuple[str, ...]
    gross_weight: tuple[str, ...]


class SignalLanguagePack(BaseModel):
    """A complete language pack of document-intelligence signals."""

    model_config = ConfigDict(frozen=True)

    language: SupportedLanguageCode
    invoice_heading: tuple[str, ...]
    invoice_number_label: tuple[str, ...]
    invoice_date_label: tuple[str, ...]
    party_labels: PartySignalLabels
    total_labels: tuple[str, ...]
    goods_value_labels: tuple[str, ...]
    line_item_headers: LineItemHeaderSignals
    weight_labels: tuple[str, ...]
    freight_signals: tuple[str, ...]
    route_signals: tuple[str, ...]
    vehicle_signals: tuple[str, ...]
    cmr_signals: tuple[str, ...]
    awb_signals: tuple[str, ...]
    bill_of_lading_signals: tuple[str, ...]
    packing_list_signals: tuple[str, ...]
    proof_of_origin_signals: tuple[str, ...]
    supplier_declaration_signals: tuple[str, ...]
    bom_signals: tuple[str, ...]


class TradeTokenMatch(BaseModel):
    """A deterministic alias match with telemetry-friendly span data."""

    alias: str
    start: int
    end: int


def _party(
    *,
    seller: Sequence[str],
    buyer: Sequence[str],
    exporter: Sequence[str],
    importer: Sequence[str],
    consignee: Sequence[str],
    shipper: Sequence[str],
    carrier: Sequence[str],
) -> PartySignalLabels:
    """Build immutable party-label groups."""

    return PartySignalLabels(
        seller=tuple(seller),
        buyer=tuple(buyer),
        exporter=tuple(exporter),
        importer=tuple(importer),
        consignee=tuple(consignee),
        shipper=tuple(shipper),
        carrier=tuple(carrier),
    )


def _line_headers(
    *,
    description: Sequence[str],
    quantity: Sequence[str],
    unit_price: Sequence[str],
    total_price: Sequence[str],
    net_weight: Sequence[str],
    gross_weight: Sequence[str],
) -> LineItemHeaderSignals:
    """Build immutable line-item header groups."""

    return LineItemHeaderSignals(
        description=tuple(description),
        quantity=tuple(quantity),
        unit_price=tuple(unit_price),
        total_price=tuple(total_price),
        net_weight=tuple(net_weight),
        gross_weight=tuple(gross_weight),
    )


def _pack(
    language: SupportedLanguageCode,
    *,
    invoice_heading: Sequence[str],
    invoice_number_label: Sequence[str],
    invoice_date_label: Sequence[str],
    party_labels: PartySignalLabels,
    total_labels: Sequence[str],
    goods_value_labels: Sequence[str],
    line_item_headers: LineItemHeaderSignals,
    weight_labels: Sequence[str],
    freight_signals: Sequence[str],
    route_signals: Sequence[str],
    vehicle_signals: Sequence[str],
    cmr_signals: Sequence[str],
    awb_signals: Sequence[str],
    bill_of_lading_signals: Sequence[str],
    packing_list_signals: Sequence[str],
    proof_of_origin_signals: Sequence[str],
    supplier_declaration_signals: Sequence[str],
    bom_signals: Sequence[str],
) -> SignalLanguagePack:
    """Build one complete language pack."""

    return SignalLanguagePack(
        language=language,
        invoice_heading=tuple(invoice_heading),
        invoice_number_label=tuple(invoice_number_label),
        invoice_date_label=tuple(invoice_date_label),
        party_labels=party_labels,
        total_labels=tuple(total_labels),
        goods_value_labels=tuple(goods_value_labels),
        line_item_headers=line_item_headers,
        weight_labels=tuple(weight_labels),
        freight_signals=tuple(freight_signals),
        route_signals=tuple(route_signals),
        vehicle_signals=tuple(vehicle_signals),
        cmr_signals=tuple(cmr_signals),
        awb_signals=tuple(awb_signals),
        bill_of_lading_signals=tuple(bill_of_lading_signals),
        packing_list_signals=tuple(packing_list_signals),
        proof_of_origin_signals=tuple(proof_of_origin_signals),
        supplier_declaration_signals=tuple(supplier_declaration_signals),
        bom_signals=tuple(bom_signals),
    )


SIGNAL_DICTIONARIES: dict[SupportedLanguageCode, SignalLanguagePack] = {
    "bg": _pack(
        "bg",
        invoice_heading=("фактура", "търговска фактура", "данъчна фактура", "проформа фактура", "инвойс"),
        invoice_number_label=(
            "номер на фактура",
            "фактура №",
            "фактура No",
            "фактура номер",
            "инвойс №",
            "№",
        ),
        invoice_date_label=("дата на фактура", "дата"),
        party_labels=_party(
            seller=("продавач", "доставчик", "издател"),
            buyer=("купувач", "получател", "клиент"),
            exporter=("износител",),
            importer=("вносител",),
            consignee=("получател", "консигнатор"),
            shipper=("изпращач", "товародател"),
            carrier=("превозвач", "спедитор"),
        ),
        total_labels=("обща сума", "общо", "сума за плащане", "крайна сума", "дължима сума"),
        goods_value_labels=(
            "стойност на сделката",
            "данъчна основа",
            "стойност на стоките",
            "стойност",
            "единична цена",
        ),
        line_item_headers=_line_headers(
            description=("описание", "описание на стоката", "наименование", "стока", "продукт"),
            quantity=("количество", "кол-во", "кол во", "брой"),
            unit_price=("единична цена", "цена за единица", "цена"),
            total_price=("обща цена", "обща стойност", "сума", "стойност"),
            net_weight=("нето тегло", "нетно тегло"),
            gross_weight=("бруто тегло", "общо тегло"),
        ),
        weight_labels=("тегло", "нето тегло", "нетно тегло", "бруто тегло"),
        freight_signals=(
            "навло",
            "фрахт",
            "транспорт",
            "превоз",
            "транспортна фактура",
            "фактура за транспорт",
            "транспортни разходи",
        ),
        route_signals=(
            "от",
            "до",
            "пристанище",
            "място на товарене",
            "място на разтоварване",
            "товарене",
            "разтоварване",
        ),
        vehicle_signals=(
            "камион",
            "превозно средство",
            "ремарке",
            "полуремарке",
            "влекач",
            "лкв",
            "автомобил",
            "рег номер",
            "рег. номер",
            "вин",
            "vin",
            "рама",
            "шаси",
        ),
        cmr_signals=("cmr", "c.m.r.", "цмр", "товарителница", "международна товарителница"),
        awb_signals=("awb", "a.w.b.", "въздушна товарителница", "air waybill"),
        bill_of_lading_signals=("bill of lading", "коносамент", "b/l", "bl", "bill of landing"),
        packing_list_signals=("опаковъчен лист", "пакетажен лист", "packing list"),
        proof_of_origin_signals=(
            "сертификат за произход",
            "декларация за произход",
            "eur.1",
            "a.tr",
            "a.tr.",
            "atr",
            "rex",
        ),
        supplier_declaration_signals=("декларация на доставчика", "дългосрочна декларация на доставчика"),
        bom_signals=("bom", "b.o.m.", "спецификация на материалите", "компонент", "входящ материал"),
    ),
    "en": _pack(
        "en",
        invoice_heading=(
            "commercial invoice",
            "invoice",
            "tax invoice",
            "original invoice",
            "fatura",
            "e-fatura",
        ),
        invoice_number_label=(
            "invoice no",
            "invoice number",
            "invoice #",
            "invoice ref",
            "fatura no",
            "fatura numarası",
        ),
        invoice_date_label=("invoice date", "date of invoice", "fatura tarihi"),
        party_labels=_party(
            seller=("seller", "sold by", "supplier", "vendor", "shipper-exporter"),
            buyer=("buyer", "sold to", "bill to party", "bill to", "customer", "invoice to", "messrs", "for account of"),
            exporter=("exporter", "shipper-exporter"),
            importer=("importer",),
            consignee=("consignee",),
            shipper=("shipper", "shipper-exporter"),
            carrier=("carrier", "forwarder", "transporteur"),
        ),
        total_labels=(
            "invoice total",
            "grand total",
            "amount due",
            "net-price",
            "net price",
            "total",
            "ödenecek tutar",
            "toplam",
            "toplam tutar",
        ),
        goods_value_labels=(
            "goods value",
            "invoice value",
            "line value",
            "unit price",
            "amount",
            "mal hizmet toplam tutarı",
            "mal hizmet tutarı",
            "birim fiyat",
        ),
        line_item_headers=_line_headers(
            description=("description", "goods description", "product", "item", "commodity", "mal hizmet"),
            quantity=("quantity", "qty", "miktar"),
            unit_price=("unit price", "price", "birim fiyat"),
            total_price=("total price", "amount", "line total", "mal hizmet tutarı"),
            net_weight=("net weight", "net-weight", "net kg", "net"),
            gross_weight=("gross weight", "gross-weight", "brüt kg", "brut kg", "gross"),
        ),
        weight_labels=(
            "weight",
            "net weight",
            "net-weight",
            "gross weight",
            "gross-weight",
            "brüt",
            "brut",
            "net",
        ),
        freight_signals=(
            "freight",
            "shipping",
            "transport invoice",
            "freight invoice",
            "navlun",
            "navlun bedeli",
            "nakliye",
            "nakliye bedeli",
        ),
        route_signals=(
            "from",
            "to",
            "port",
            "port of loading",
            "port of discharge",
            "place of loading",
            "place of discharge",
        ),
        vehicle_signals=(
            "truck",
            "vehicle",
            "lkw",
            "trailer",
            "vessel",
            "plaka",
            "plaka no",
            "arac",
            "araç",
            "vin",
            "vehicle identification number",
            "chassis",
        ),
        cmr_signals=(
            "cmr",
            "c.m.r.",
            "international consignment note",
            "road consignment note",
            "frachtbrief",
            "internationaler frachtbrief",
            "internationaller frachtbrief",
            "hamule senedi",
            "hamili senedi",
            "beynelmilel hamule senedi",
        ),
        awb_signals=("awb", "a.w.b.", "air waybill", "airwaybill", "iata"),
        bill_of_lading_signals=("bill of lading", "ocean bill of lading", "b/l", "bl", "bill of landing"),
        packing_list_signals=("packing list", "packing slip"),
        proof_of_origin_signals=(
            "proof of origin",
            "certificate of origin",
            "statement on origin",
            "movement certificate",
            "eur.1",
            "eur-med",
            "a.tr",
            "a.tr.",
            "atr",
            "dolaşım belgesi",
            "dolasim belgesi",
            "rex",
        ),
        supplier_declaration_signals=(
            "supplier declaration",
            "supplier's declaration",
            "long-term supplier declaration",
            "ltsd",
        ),
        bom_signals=("bill of materials", "bom", "b.o.m.", "component", "input material"),
    ),
    "tr": _pack(
        "tr",
        invoice_heading=(
            "e-fatura",
            "efatura",
            "e fatura",
            "fatura",
            "ihracat faturası",
            "ihracat faturasi",
            "ticari fatura",
        ),
        invoice_number_label=(
            "fatura no",
            "fatura numarası",
            "fatura numarasi",
            "fatura nr",
            "fatura #",
        ),
        invoice_date_label=(
            "fatura tarihi",
            "fatura tarih",
            "düzenleme tarihi",
            "duzenleme tarihi",
        ),
        party_labels=_party(
            seller=("satıcı", "satici", "gönderici", "gonderici", "ihracatçı", "ihracatci"),
            buyer=("alıcı", "alici", "sayın", "sayin", "müşteri", "musteri"),
            exporter=("ihracatçı", "ihracatci", "gönderici", "gonderici"),
            importer=("ithalatçı", "ithalatci"),
            consignee=("alıcı", "alici", "mal alıcısı", "mal alicisi", "consignee"),
            shipper=("gönderici", "gonderici", "yükleyici", "yukleyici"),
            carrier=("taşıyıcı", "tasiyici", "nakliyeci", "taşıma firması", "tasima firmasi"),
        ),
        total_labels=(
            "ödenecek tutarı",
            "odenecek tutari",
            "ödenecek tutar",
            "odenecek tutar",
            "vergiler dahil toplam tutarı",
            "vergiler dahil toplam tutari",
            "toplam tutar",
            "toplam tutarı",
            "toplam tutari",
        ),
        goods_value_labels=(
            "mal / hizmet toplam tutarı",
            "mal / hizmet toplam tutari",
            "mal hizmet toplam tutarı",
            "mal hizmet toplam tutari",
            "malzeme / hizmet tutarı",
            "malzeme / hizmet tutari",
            "mal / hizmet tutarı",
            "mal / hizmet tutari",
            "malzeme hizmet tutarı",
            "malzeme hizmet tutari",
            "birim fiyat",
            "tutarı",
            "tutari",
        ),
        line_item_headers=_line_headers(
            description=(
                "malzeme / hizmet açıklaması",
                "malzeme / hizmet aciklamasi",
                "mal / hizmet açıklaması",
                "mal / hizmet aciklamasi",
                "malzeme hizmet açıklaması",
                "malzeme hizmet aciklamasi",
                "açıklama",
                "aciklama",
            ),
            quantity=("miktar",),
            unit_price=("birim fiyat",),
            total_price=(
                "malzeme / hizmet tutarı",
                "malzeme / hizmet tutari",
                "mal / hizmet tutarı",
                "mal / hizmet tutari",
                "malzeme hizmet tutarı",
                "malzeme hizmet tutari",
                "tutarı",
                "tutari",
            ),
            net_weight=("net ağırlık", "net agirlik", "net kg"),
            gross_weight=("brüt ağırlık", "brut agirlik", "brüt kg", "brut kg"),
        ),
        weight_labels=("ağırlık", "agirlik", "net ağırlık", "net agirlik", "brüt ağırlık", "brut agirlik"),
        freight_signals=(
            "navlun",
            "navlun bedeli",
            "nakliye",
            "nakliye bedeli",
            "taşıma bedeli",
            "tasima bedeli",
        ),
        route_signals=(
            "teslim şartı",
            "teslim sarti",
            "teslim / bedel ödeme yeri",
            "teslim / bedel odeme yeri",
            "gönderim şekli",
            "gonderim sekli",
            "karayolu",
            "yükleme yeri",
            "yukleme yeri",
            "varış yeri",
            "varis yeri",
        ),
        vehicle_signals=("araç", "arac", "plaka", "plaka no", "kamyon", "tır", "tir", "vin", "şasi", "sasi"),
        cmr_signals=("cmr", "c.m.r.", "hamule senedi", "hamili senedi", "beynelmilel hamule senedi"),
        awb_signals=("awb", "a.w.b.", "hava yolu konşimentosu", "hava yolu konsimentosu", "air waybill"),
        bill_of_lading_signals=("konşimento", "konsimento", "bill of lading", "b/l", "bl"),
        packing_list_signals=("çeki listesi", "ceki listesi", "paket listesi", "ambalaj listesi", "packing list"),
        proof_of_origin_signals=(
            "menşe şahadetnamesi",
            "mense sahadetnamesi",
            "menşe belgesi",
            "mense belgesi",
            "dolaşım belgesi",
            "dolasim belgesi",
            "eur.1",
            "a.tr",
            "a.tr.",
            "atr",
            "rex",
        ),
        supplier_declaration_signals=("tedarikçi beyanı", "tedarikci beyani", "tedarikçi deklarasyonu"),
        bom_signals=("bom", "b.o.m.", "reçete", "recete", "malzeme listesi", "bileşen", "bilesen"),
    ),
    "de": _pack(
        "de",
        invoice_heading=("rechnung", "handelsrechnung", "commercial invoice", "proformarechnung"),
        invoice_number_label=(
            "rechnungsnummer",
            "rechnungs-nr",
            "rechnung nr",
            "rechnung no",
            "belegnummer",
            "beleg-nr",
        ),
        invoice_date_label=("rechnungsdatum", "rechnung datum", "belegdatum", "datum"),
        party_labels=_party(
            seller=("verkäufer", "lieferant"),
            buyer=("käufer", "kunde", "rechnungsempfänger"),
            exporter=("exporteur", "ausführer"),
            importer=("importeur", "einführer"),
            consignee=("empfänger", "warenempfänger"),
            shipper=("versender", "absender"),
            carrier=("frachtführer", "spediteur", "transporteur"),
        ),
        total_labels=("gesamtbetrag", "rechnungssumme", "summe", "netto", "zahlbetrag"),
        goods_value_labels=("warenwert", "einzelpreis", "betrag", "wert", "positionswert"),
        line_item_headers=_line_headers(
            description=("beschreibung", "warenbeschreibung", "produkt", "artikel"),
            quantity=("menge", "anzahl"),
            unit_price=("einzelpreis", "stückpreis"),
            total_price=("gesamtpreis", "betrag", "wert"),
            net_weight=("nettogewicht", "netto gewicht"),
            gross_weight=("bruttogewicht", "brutto gewicht"),
        ),
        weight_labels=("gewicht", "nettogewicht", "bruttogewicht", "netto gewicht", "brutto gewicht"),
        freight_signals=(
            "fracht",
            "frachtkosten",
            "transport",
            "transportkosten",
            "versand",
            "versandkosten",
            "lieferkosten",
            "porto",
            "beförderung",
            "transportrechnung",
            "frachtrechnung",
            "speditionsrechnung",
        ),
        route_signals=("von", "nach", "hafen", "ladeort", "entladeort", "beladeort", "entladestelle"),
        vehicle_signals=("lkw", "fahrzeug", "auflieger", "anhänger", "kennzeichen", "amtliches kennzeichen"),
        cmr_signals=("cmr", "c.m.r.", "internationaler frachtbrief", "cmr-frachtbrief", "frachtbrief"),
        awb_signals=("awb", "a.w.b.", "luftfrachtbrief", "air waybill"),
        bill_of_lading_signals=("bill of lading", "konnossement", "b/l", "bl"),
        packing_list_signals=("packliste", "packzettel", "kolliliste", "packing list"),
        proof_of_origin_signals=(
            "ursprungszeugnis",
            "ursprungserklärung",
            "warenverkehrsbescheinigung",
            "eur.1",
            "a.tr",
            "a.tr.",
            "atr",
            "rex",
        ),
        supplier_declaration_signals=("lieferantenerklärung", "langzeit-lieferantenerklärung"),
        bom_signals=("stückliste", "bom", "b.o.m.", "komponente", "einsatzmaterial"),
    ),
    "fr": _pack(
        "fr",
        invoice_heading=("facture commerciale", "facture", "facture proforma"),
        invoice_number_label=("numéro de facture", "n° facture", "facture no", "no facture", "réf facture"),
        invoice_date_label=("date de facture", "date facture", "date de la facture"),
        party_labels=_party(
            seller=("vendeur", "fournisseur"),
            buyer=("acheteur", "client"),
            exporter=("exportateur",),
            importer=("importateur",),
            consignee=("destinataire", "consignataire"),
            shipper=("expéditeur",),
            carrier=("transporteur", "transitaire"),
        ),
        total_labels=("total facture", "montant total", "total", "net à payer"),
        goods_value_labels=("valeur des marchandises", "prix unitaire", "montant", "valeur marchandise"),
        line_item_headers=_line_headers(
            description=("description", "désignation", "marchandise", "produit"),
            quantity=("quantité", "qté"),
            unit_price=("prix unitaire",),
            total_price=("prix total", "montant"),
            net_weight=("poids net",),
            gross_weight=("poids brut",),
        ),
        weight_labels=("poids", "poids net", "poids brut", "masse nette", "masse brute"),
        freight_signals=(
            "fret",
            "transport",
            "frais de transport",
            "frais de fret",
            "facture de transport",
            "facture de fret",
        ),
        route_signals=("de", "à", "port", "lieu de chargement", "lieu de déchargement", "chargement", "déchargement"),
        vehicle_signals=("camion", "véhicule", "remorque", "tracteur", "immatriculation"),
        cmr_signals=("cmr", "c.m.r.", "lettre de voiture", "lettre de voiture cmr"),
        awb_signals=("awb", "a.w.b.", "lettre de transport aérien", "air waybill"),
        bill_of_lading_signals=("connaissement", "bill of lading", "b/l", "bl"),
        packing_list_signals=("liste de colisage", "liste d'emballage", "packing list"),
        proof_of_origin_signals=("certificat d'origine", "déclaration d'origine", "eur.1", "rex"),
        supplier_declaration_signals=("déclaration du fournisseur", "déclaration à long terme du fournisseur"),
        bom_signals=("nomenclature", "bom", "b.o.m.", "composant", "matière"),
    ),
    "it": _pack(
        "it",
        invoice_heading=("fattura commerciale", "fattura", "fattura proforma"),
        invoice_number_label=("numero fattura", "n. fattura", "fattura no", "nr fattura"),
        invoice_date_label=("data fattura", "data della fattura"),
        party_labels=_party(
            seller=("venditore", "fornitore"),
            buyer=("acquirente", "cliente"),
            exporter=("esportatore",),
            importer=("importatore",),
            consignee=("destinatario", "consegnatario"),
            shipper=("mittente", "speditore"),
            carrier=("vettore", "trasportatore", "spedizioniere"),
        ),
        total_labels=("totale fattura", "importo totale", "totale", "totale da pagare"),
        goods_value_labels=("valore merci", "valore della merce", "prezzo unitario", "importo"),
        line_item_headers=_line_headers(
            description=("descrizione", "merce", "prodotto", "articolo"),
            quantity=("quantità", "qta"),
            unit_price=("prezzo unitario",),
            total_price=("prezzo totale", "importo"),
            net_weight=("peso netto",),
            gross_weight=("peso lordo",),
        ),
        weight_labels=("peso", "peso netto", "peso lordo"),
        freight_signals=(
            "nolo",
            "trasporto",
            "spese di trasporto",
            "costi di trasporto",
            "fattura trasporto",
            "fattura di trasporto",
        ),
        route_signals=("da", "a", "porto", "luogo di carico", "luogo di scarico", "carico", "scarico"),
        vehicle_signals=("camion", "veicolo", "rimorchio", "targa", "trattore"),
        cmr_signals=("cmr", "c.m.r.", "lettera di vettura", "lettera di vettura cmr"),
        awb_signals=("awb", "a.w.b.", "lettera di vettura aerea", "air waybill"),
        bill_of_lading_signals=("polizza di carico", "bill of lading", "b/l", "bl"),
        packing_list_signals=("lista imballaggio", "lista di imballaggio", "packing list"),
        proof_of_origin_signals=("certificato di origine", "dichiarazione di origine", "eur.1", "rex"),
        supplier_declaration_signals=("dichiarazione del fornitore", "dichiarazione a lungo termine del fornitore"),
        bom_signals=("distinta base", "bom", "b.o.m.", "componente", "materiale"),
    ),
    "es": _pack(
        "es",
        invoice_heading=("factura comercial", "factura", "factura proforma"),
        invoice_number_label=("número de factura", "no factura", "factura no", "nº factura", "num factura"),
        invoice_date_label=("fecha de factura", "fecha factura", "fecha de la factura"),
        party_labels=_party(
            seller=("vendedor", "proveedor"),
            buyer=("comprador", "cliente"),
            exporter=("exportador",),
            importer=("importador",),
            consignee=("consignatario", "destinatario"),
            shipper=("expedidor", "remitente"),
            carrier=("transportista", "transitario"),
        ),
        total_labels=("total factura", "importe total", "total", "total a pagar"),
        goods_value_labels=("valor mercancías", "valor de mercancías", "precio unitario", "importe"),
        line_item_headers=_line_headers(
            description=("descripción", "mercancía", "producto", "artículo"),
            quantity=("cantidad", "cant"),
            unit_price=("precio unitario",),
            total_price=("precio total", "importe"),
            net_weight=("peso neto",),
            gross_weight=("peso bruto",),
        ),
        weight_labels=("peso", "peso neto", "peso bruto"),
        freight_signals=(
            "flete",
            "transporte",
            "gastos de transporte",
            "coste de transporte",
            "factura de transporte",
            "factura transporte",
        ),
        route_signals=("desde", "a", "puerto", "lugar de carga", "lugar de descarga", "carga", "descarga"),
        vehicle_signals=("camión", "vehículo", "remolque", "matrícula", "tractor"),
        cmr_signals=("cmr", "c.m.r.", "carta de porte", "carta de porte cmr"),
        awb_signals=("awb", "a.w.b.", "guía aérea", "air waybill"),
        bill_of_lading_signals=("conocimiento de embarque", "bill of lading", "b/l", "bl"),
        packing_list_signals=("lista de empaque", "lista de embalaje", "packing list"),
        proof_of_origin_signals=("certificado de origen", "declaración de origen", "eur.1", "rex"),
        supplier_declaration_signals=("declaración del proveedor", "declaración a largo plazo del proveedor"),
        bom_signals=("lista de materiales", "bom", "b.o.m.", "componente", "material"),
    ),
    "pt": _pack(
        "pt",
        invoice_heading=("fatura comercial", "factura comercial", "fatura", "factura", "nota fiscal"),
        invoice_number_label=("número da fatura", "nº fatura", "fatura no", "fatura nº", "numero factura"),
        invoice_date_label=("data da fatura", "data fatura", "data da factura"),
        party_labels=_party(
            seller=("vendedor", "fornecedor"),
            buyer=("comprador", "cliente"),
            exporter=("exportador",),
            importer=("importador",),
            consignee=("consignatário", "destinatário"),
            shipper=("expedidor", "remetente"),
            carrier=("transportador", "transitário"),
        ),
        total_labels=("total fatura", "valor total", "total", "total a pagar"),
        goods_value_labels=("valor das mercadorias", "valor da mercadoria", "preço unitário", "valor"),
        line_item_headers=_line_headers(
            description=("descrição", "mercadoria", "produto", "artigo"),
            quantity=("quantidade", "qtd"),
            unit_price=("preço unitário",),
            total_price=("preço total", "valor"),
            net_weight=("peso líquido", "peso liquido"),
            gross_weight=("peso bruto",),
        ),
        weight_labels=("peso", "peso líquido", "peso liquido", "peso bruto"),
        freight_signals=(
            "frete",
            "transporte",
            "despesas de transporte",
            "custos de transporte",
            "custos de frete",
            "fatura de transporte",
            "factura de transporte",
        ),
        route_signals=("de", "para", "porto", "local de carga", "local de descarga", "carga", "descarga"),
        vehicle_signals=("camião", "caminhão", "veículo", "reboque", "matrícula", "trator"),
        cmr_signals=("cmr", "c.m.r.", "carta de porte", "carta de porte cmr"),
        awb_signals=("awb", "a.w.b.", "carta de porte aéreo", "conhecimento aéreo", "air waybill"),
        bill_of_lading_signals=("conhecimento de embarque", "bill of lading", "b/l", "bl"),
        packing_list_signals=("lista de embalagem", "lista de packing", "packing list"),
        proof_of_origin_signals=("certificado de origem", "declaração de origem", "eur.1", "rex"),
        supplier_declaration_signals=("declaração do fornecedor", "declaração de longo prazo do fornecedor"),
        bom_signals=("lista de materiais", "bom", "b.o.m.", "componente", "material"),
    ),
    "ru": _pack(
        "ru",
        invoice_heading=(
            "коммерческий инвойс",
            "коммерческий счет",
            "коммерческий счёт",
            "счет-фактура",
            "счёт-фактура",
            "инвойс",
            "фактура",
        ),
        invoice_number_label=(
            "номер счета",
            "номер счёта",
            "счет №",
            "счёт №",
            "инвойс №",
            "номер инвойса",
        ),
        invoice_date_label=("дата счета", "дата счёта", "дата инвойса", "дата фактуры"),
        party_labels=_party(
            seller=("продавец", "поставщик"),
            buyer=("покупатель", "клиент"),
            exporter=("экспортер", "экспортёр"),
            importer=("импортер", "импортёр"),
            consignee=("грузополучатель", "получатель"),
            shipper=("грузоотправитель", "отправитель"),
            carrier=("перевозчик", "экспедитор"),
        ),
        total_labels=("итого", "общая сумма", "сумма к оплате", "всего"),
        goods_value_labels=("стоимость товара", "стоимость товаров", "цена за единицу", "сумма", "стоимость"),
        line_item_headers=_line_headers(
            description=("описание", "наименование товара", "товар", "продукт", "артикул"),
            quantity=("количество", "кол-во"),
            unit_price=("цена за единицу", "единичная цена"),
            total_price=("общая цена", "сумма", "стоимость"),
            net_weight=("вес нетто", "нетто"),
            gross_weight=("вес брутто", "брутто"),
        ),
        weight_labels=("вес", "вес нетто", "вес брутто", "нетто", "брутто"),
        freight_signals=(
            "фрахт",
            "перевозка",
            "транспорт",
            "транспортные расходы",
            "счет за перевозку",
            "счёт за перевозку",
            "транспортный инвойс",
        ),
        route_signals=("от", "до", "порт", "место погрузки", "место разгрузки", "погрузка", "разгрузка"),
        vehicle_signals=(
            "грузовик",
            "автомобиль",
            "транспортное средство",
            "прицеп",
            "тягач",
            "гос номер",
            "номер автомобиля",
        ),
        cmr_signals=(
            "cmr",
            "c.m.r.",
            "цмр",
            "международная товарно-транспортная накладная",
            "товарно-транспортная накладная",
            "транспортная накладная",
        ),
        awb_signals=("awb", "a.w.b.", "авианакладная", "авиационная накладная", "air waybill"),
        bill_of_lading_signals=("коносамент", "bill of lading", "b/l", "bl"),
        packing_list_signals=("упаковочный лист", "packing list"),
        proof_of_origin_signals=("сертификат происхождения", "декларация происхождения", "eur.1", "rex"),
        supplier_declaration_signals=("декларация поставщика", "долгосрочная декларация поставщика"),
        bom_signals=("спецификация материалов", "bom", "b.o.m.", "компонент", "материал"),
    ),
    "ro": _pack(
        "ro",
        invoice_heading=("factură comercială", "factura", "factură"),
        invoice_number_label=("număr factură", "nr factură", "factura nr"),
        invoice_date_label=("data facturii", "data factură"),
        party_labels=_party(
            seller=("vânzător", "furnizor"),
            buyer=("cumpărător", "client"),
            exporter=("exportator",),
            importer=("importator",),
            consignee=("destinatar", "consignatar"),
            shipper=("expeditor",),
            carrier=("transportator", "cărăuș"),
        ),
        total_labels=("total factură", "sumă totală", "total"),
        goods_value_labels=("valoare mărfuri", "preț unitar", "valoare"),
        line_item_headers=_line_headers(
            description=("descriere", "marfă", "produs", "articol"),
            quantity=("cantitate", "cant"),
            unit_price=("preț unitar",),
            total_price=("preț total", "valoare"),
            net_weight=("greutate netă",),
            gross_weight=("greutate brută",),
        ),
        weight_labels=("greutate", "greutate netă", "greutate brută"),
        freight_signals=("transport", "navlu", "factură transport"),
        route_signals=("de la", "către", "port", "loc încărcare", "loc descărcare"),
        vehicle_signals=("camion", "vehicul", "remorcă"),
        cmr_signals=("cmr", "c.m.r.", "scrisoare de trăsură"),
        awb_signals=("awb", "a.w.b.", "scrisoare de transport aerian", "air waybill"),
        bill_of_lading_signals=("conosament", "bill of lading", "b/l", "bl"),
        packing_list_signals=("listă de ambalare", "packing list"),
        proof_of_origin_signals=("certificat de origine", "declarație de origine", "eur.1", "rex"),
        supplier_declaration_signals=("declarația furnizorului", "declarație pe termen lung a furnizorului"),
        bom_signals=("listă materiale", "bom", "b.o.m.", "componentă", "material"),
    ),
    "pl": _pack(
        "pl",
        invoice_heading=("faktura handlowa", "faktura"),
        invoice_number_label=("numer faktury", "nr faktury", "faktura nr"),
        invoice_date_label=("data faktury",),
        party_labels=_party(
            seller=("sprzedawca", "dostawca"),
            buyer=("kupujący", "nabywca", "klient"),
            exporter=("eksporter",),
            importer=("importer",),
            consignee=("odbiorca", "konsygnatariusz"),
            shipper=("nadawca", "wysyłający"),
            carrier=("przewoźnik", "spedytor"),
        ),
        total_labels=("suma faktury", "kwota całkowita", "razem"),
        goods_value_labels=("wartość towarów", "cena jednostkowa", "kwota"),
        line_item_headers=_line_headers(
            description=("opis", "towar", "produkt", "artykuł"),
            quantity=("ilość", "liczba"),
            unit_price=("cena jednostkowa",),
            total_price=("cena całkowita", "kwota"),
            net_weight=("waga netto",),
            gross_weight=("waga brutto",),
        ),
        weight_labels=("waga", "waga netto", "waga brutto"),
        freight_signals=("fracht", "transport", "faktura transportowa"),
        route_signals=("od", "do", "port", "miejsce załadunku", "miejsce rozładunku"),
        vehicle_signals=("ciężarówka", "pojazd", "naczepa"),
        cmr_signals=("cmr", "c.m.r.", "list przewozowy"),
        awb_signals=("awb", "a.w.b.", "lotniczy list przewozowy", "air waybill"),
        bill_of_lading_signals=("konosament", "bill of lading", "b/l", "bl"),
        packing_list_signals=("lista pakunkowa", "packing list"),
        proof_of_origin_signals=("świadectwo pochodzenia", "deklaracja pochodzenia", "eur.1", "rex"),
        supplier_declaration_signals=("deklaracja dostawcy", "długoterminowa deklaracja dostawcy"),
        bom_signals=("zestawienie materiałów", "bom", "b.o.m.", "komponent", "materiał"),
    ),
    "hr": _pack(
        "hr",
        invoice_heading=("komercijalna faktura", "račun", "faktura"),
        invoice_number_label=("broj računa", "br fakture", "faktura br"),
        invoice_date_label=("datum računa", "datum fakture"),
        party_labels=_party(
            seller=("prodavatelj", "dobavljač"),
            buyer=("kupac", "klijent"),
            exporter=("izvoznik",),
            importer=("uvoznik",),
            consignee=("primatelj",),
            shipper=("pošiljatelj",),
            carrier=("prijevoznik", "špediter"),
        ),
        total_labels=("ukupno", "ukupan iznos", "ukupno račun"),
        goods_value_labels=("vrijednost robe", "jedinična cijena", "iznos"),
        line_item_headers=_line_headers(
            description=("opis", "roba", "proizvod", "artikl"),
            quantity=("količina",),
            unit_price=("jedinična cijena",),
            total_price=("ukupna cijena", "iznos"),
            net_weight=("neto težina",),
            gross_weight=("bruto težina",),
        ),
        weight_labels=("težina", "neto težina", "bruto težina"),
        freight_signals=("vozarina", "transport", "račun za prijevoz"),
        route_signals=("od", "do", "luka", "mjesto utovara", "mjesto istovara"),
        vehicle_signals=("kamion", "vozilo", "prikolica"),
        cmr_signals=("cmr", "c.m.r.", "teretni list"),
        awb_signals=("awb", "a.w.b.", "zračni tovarni list", "air waybill"),
        bill_of_lading_signals=("teretnica", "bill of lading", "b/l", "bl"),
        packing_list_signals=("pakirna lista", "packing list"),
        proof_of_origin_signals=("potvrda o podrijetlu", "izjava o podrijetlu", "eur.1", "rex"),
        supplier_declaration_signals=("izjava dobavljača", "dugoročna izjava dobavljača"),
        bom_signals=("sastavnica", "bom", "b.o.m.", "komponenta", "materijal"),
    ),
    "cs": _pack(
        "cs",
        invoice_heading=("obchodní faktura", "faktura"),
        invoice_number_label=("číslo faktury", "faktura č", "faktura nr"),
        invoice_date_label=("datum faktury",),
        party_labels=_party(
            seller=("prodávající", "dodavatel"),
            buyer=("kupující", "odběratel", "zákazník"),
            exporter=("vývozce",),
            importer=("dovozce",),
            consignee=("příjemce",),
            shipper=("odesílatel",),
            carrier=("dopravce", "speditér"),
        ),
        total_labels=("celkem", "celková částka", "součet faktury"),
        goods_value_labels=("hodnota zboží", "jednotková cena", "částka"),
        line_item_headers=_line_headers(
            description=("popis", "zboží", "produkt", "položka"),
            quantity=("množství", "počet"),
            unit_price=("jednotková cena",),
            total_price=("celková cena", "částka"),
            net_weight=("čistá hmotnost", "netto hmotnost"),
            gross_weight=("hrubá hmotnost", "brutto hmotnost"),
        ),
        weight_labels=("hmotnost", "čistá hmotnost", "hrubá hmotnost"),
        freight_signals=("přeprava", "dopravné", "faktura za přepravu"),
        route_signals=("od", "do", "přístav", "místo nakládky", "místo vykládky"),
        vehicle_signals=("kamion", "vozidlo", "návěs"),
        cmr_signals=("cmr", "c.m.r.", "nákladní list"),
        awb_signals=("awb", "a.w.b.", "letecký nákladní list", "air waybill"),
        bill_of_lading_signals=("konosament", "bill of lading", "b/l", "bl"),
        packing_list_signals=("balicí list", "packing list"),
        proof_of_origin_signals=("osvědčení o původu", "prohlášení o původu", "eur.1", "rex"),
        supplier_declaration_signals=("prohlášení dodavatele", "dlouhodobé prohlášení dodavatele"),
        bom_signals=("kusovník", "bom", "b.o.m.", "komponenta", "materiál"),
    ),
    "hu": _pack(
        "hu",
        invoice_heading=("kereskedelmi számla", "számla"),
        invoice_number_label=("számlaszám", "számla szám", "számla no"),
        invoice_date_label=("számla dátuma",),
        party_labels=_party(
            seller=("eladó", "szállító"),
            buyer=("vevő", "ügyfél"),
            exporter=("exportőr",),
            importer=("importőr",),
            consignee=("címzett",),
            shipper=("feladó",),
            carrier=("fuvarozó", "szállítmányozó"),
        ),
        total_labels=("összesen", "teljes összeg", "számla összege"),
        goods_value_labels=("áruérték", "egységár", "összeg"),
        line_item_headers=_line_headers(
            description=("leírás", "áru", "termék", "tétel"),
            quantity=("mennyiség", "db"),
            unit_price=("egységár",),
            total_price=("teljes ár", "összeg"),
            net_weight=("nettó tömeg", "nettó súly"),
            gross_weight=("bruttó tömeg", "bruttó súly"),
        ),
        weight_labels=("tömeg", "súly", "nettó tömeg", "bruttó tömeg"),
        freight_signals=("fuvardíj", "szállítás", "fuvarszámla"),
        route_signals=("tól", "ig", "kikötő", "rakodási hely", "kirakodási hely"),
        vehicle_signals=("teherautó", "jármű", "pótkocsi"),
        cmr_signals=("cmr", "c.m.r.", "fuvarlevél"),
        awb_signals=("awb", "a.w.b.", "légi fuvarlevél", "air waybill"),
        bill_of_lading_signals=("hajóraklevél", "bill of lading", "b/l", "bl"),
        packing_list_signals=("csomagolási lista", "packing list"),
        proof_of_origin_signals=("származási bizonyítvány", "származási nyilatkozat", "eur.1", "rex"),
        supplier_declaration_signals=("beszállítói nyilatkozat", "hosszú távú beszállítói nyilatkozat"),
        bom_signals=("anyagjegyzék", "bom", "b.o.m.", "komponens", "anyag"),
    ),
    "el": _pack(
        "el",
        invoice_heading=("εμπορικό τιμολόγιο", "τιμολόγιο", "προτιμολόγιο"),
        invoice_number_label=("αριθμός τιμολογίου", "αρ τιμολογίου", "τιμολόγιο no", "τιμολόγιο αρ"),
        invoice_date_label=("ημερομηνία τιμολογίου", "ημερ τιμολογίου"),
        party_labels=_party(
            seller=("πωλητής", "προμηθευτής"),
            buyer=("αγοραστής", "πελάτης"),
            exporter=("εξαγωγέας",),
            importer=("εισαγωγέας",),
            consignee=("παραλήπτης",),
            shipper=("αποστολέας",),
            carrier=("μεταφορέας", "διαμεταφορέας"),
        ),
        total_labels=("σύνολο", "συνολικό ποσό", "σύνολο τιμολογίου", "πληρωτέο ποσό"),
        goods_value_labels=("αξία εμπορευμάτων", "αξία αγαθών", "τιμή μονάδας", "ποσό"),
        line_item_headers=_line_headers(
            description=("περιγραφή", "εμπόρευμα", "προϊόν", "είδος"),
            quantity=("ποσότητα",),
            unit_price=("τιμή μονάδας",),
            total_price=("συνολική τιμή", "ποσό"),
            net_weight=("καθαρό βάρος",),
            gross_weight=("μικτό βάρος",),
        ),
        weight_labels=("βάρος", "καθαρό βάρος", "μικτό βάρος"),
        freight_signals=(
            "ναύλος",
            "ναύλα",
            "μεταφορά",
            "έξοδα μεταφοράς",
            "κόστος μεταφοράς",
            "τιμολόγιο μεταφοράς",
        ),
        route_signals=("από", "προς", "λιμάνι", "τόπος φόρτωσης", "τόπος εκφόρτωσης", "φόρτωση", "εκφόρτωση"),
        vehicle_signals=("φορτηγό", "όχημα", "ρυμουλκούμενο", "πινακίδα", "ελκυστήρας"),
        cmr_signals=("cmr", "c.m.r.", "φορτωτική", "διεθνής φορτωτική", "δελτίο αποστολής cmr"),
        awb_signals=("awb", "a.w.b.", "αεροπορική φορτωτική", "air waybill"),
        bill_of_lading_signals=("θαλάσσια φορτωτική", "φορτωτική πλοίου", "bill of lading", "b/l", "bl"),
        packing_list_signals=("λίστα συσκευασίας", "κατάσταση συσκευασίας", "packing list"),
        proof_of_origin_signals=("πιστοποιητικό καταγωγής", "δήλωση καταγωγής", "eur.1", "rex"),
        supplier_declaration_signals=("δήλωση προμηθευτή", "μακροπρόθεσμη δήλωση προμηθευτή"),
        bom_signals=("κατάλογος υλικών", "bom", "b.o.m.", "εξάρτημα", "υλικό"),
    ),
}


def get_language_pack(language_code: str) -> SignalLanguagePack:
    """Return a supported language pack.

    Args:
        language_code: ISO 639-1 language code.

    Returns:
        Signal pack for the requested language, defaulting to English.
    """

    return SIGNAL_DICTIONARIES.get(language_code.casefold(), SIGNAL_DICTIONARIES["en"])


def normalize_language_codes(language_codes: Iterable[str]) -> list[SupportedLanguageCode]:
    """Return supported language codes preserving order and adding English.

    Args:
        language_codes: Detected or configured language codes.

    Returns:
        Deduplicated supported language codes with English fallback included.
    """

    normalized: list[SupportedLanguageCode] = []
    for code in language_codes:
        key = code.casefold()
        if key not in SIGNAL_DICTIONARIES:
            continue
        typed = key  # type: ignore[assignment]
        if typed not in normalized:
            normalized.append(typed)
    if "en" not in normalized:
        normalized.append("en")
    return normalized or ["en"]


def group_aliases(
    language_codes: Iterable[str],
    group_name: TopLevelSignalGroup,
) -> list[str]:
    """Return aliases for a top-level logical signal group.

    Args:
        language_codes: Language packs to apply.
        group_name: Logical signal group name.

    Returns:
        Deduplicated aliases across requested packs.
    """

    aliases: list[str] = []
    for code in normalize_language_codes(language_codes):
        values = getattr(SIGNAL_DICTIONARIES[code], group_name)
        aliases.extend(values)
    return _dedupe_aliases(aliases)


def party_aliases(language_codes: Iterable[str], role: PartyRoleName) -> list[str]:
    """Return aliases for one party role across language packs.

    Args:
        language_codes: Language packs to apply.
        role: Logical party role.

    Returns:
        Deduplicated party aliases.
    """

    aliases: list[str] = []
    for code in normalize_language_codes(language_codes):
        aliases.extend(getattr(SIGNAL_DICTIONARIES[code].party_labels, role))
    return _dedupe_aliases(aliases)


def line_item_aliases(
    language_codes: Iterable[str],
    header_name: LineItemHeaderName,
) -> list[str]:
    """Return aliases for one line-item header field.

    Args:
        language_codes: Language packs to apply.
        header_name: Logical line-item header.

    Returns:
        Deduplicated header aliases.
    """

    aliases: list[str] = []
    for code in normalize_language_codes(language_codes):
        aliases.extend(getattr(SIGNAL_DICTIONARIES[code].line_item_headers, header_name))
    return _dedupe_aliases(aliases)


def combined_aliases(
    language_codes: Iterable[str],
    *group_names: TopLevelSignalGroup,
) -> list[str]:
    """Return aliases across multiple top-level groups.

    Args:
        language_codes: Language packs to apply.
        group_names: Logical signal groups to merge.

    Returns:
        Deduplicated aliases.
    """

    aliases: list[str] = []
    for group_name in group_names:
        aliases.extend(group_aliases(language_codes, group_name))
    return _dedupe_aliases(aliases)


def compile_alias_pattern(aliases: Iterable[str]) -> re.Pattern[str]:
    """Compile aliases into a safe case-insensitive regex.

    Args:
        aliases: Aliases to match using punctuation-aware boundaries.

    Returns:
        Compiled regular expression.
    """

    patterns = [_alias_pattern(alias) for alias in _sort_aliases(aliases)]
    if not patterns:
        return re.compile(r"(?!x)x")
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns), re.IGNORECASE)


def match_any_signal(text: str, aliases: Iterable[str]) -> TradeTokenMatch | None:
    """Return the first safe alias match in text.

    Args:
        text: Text to scan.
        aliases: Aliases to match.

    Returns:
        Matched alias and span, or None.
    """

    return match_trade_token(text, aliases)


def match_atr_form_identity(
    text: str,
    *,
    max_heading_lines: int = 8,
) -> TradeTokenMatch | None:
    """Return a deterministic A.TR form-title/header match.

    Args:
        text: OCR text to scan.
        max_heading_lines: Number of non-empty leading lines treated as title
            or form-header area.

    Returns:
        Match metadata for an A.TR form identity anchor, or None when A.TR only
        appears as a reference to an attached or previous document.
    """

    for line, line_start, line_number in _iter_nonempty_lines_with_offsets(text):
        if line_number > max_heading_lines:
            break
        if is_atr_reference_noise_line(line):
            continue
        form_match = match_trade_token(line, ATR_FORM_IDENTITY_ALIASES)
        if form_match is not None:
            return TradeTokenMatch(
                alias=form_match.alias,
                start=line_start + form_match.start,
                end=line_start + form_match.end,
            )
        standalone_match = _ATR_STANDALONE_HEADER_RE.search(line)
        if standalone_match is not None:
            return TradeTokenMatch(
                alias=standalone_match.group(0).strip(),
                start=line_start + standalone_match.start(),
                end=line_start + standalone_match.end(),
            )
    return None


def is_atr_reference_noise_line(line: str) -> bool:
    """Return whether a line mentions A.TR only as a document reference.

    Args:
        line: One OCR line.

    Returns:
        True when the line has A.TR signals inside attachment/reference context.
    """

    if match_trade_token(line, ATR_SIGNAL_ALIASES) is None:
        return False
    return _ATR_REFERENCE_CONTEXT_RE.search(line) is not None


def is_atr_signal_alias(alias: str) -> bool:
    """Return whether a matched alias belongs to A.TR evidence.

    Args:
        alias: Alias text reported by signal matching.

    Returns:
        True for A.TR-specific aliases that should not be treated as generic
        proof-of-origin evidence.
    """

    return _normalized_alias_key(alias) in {
        "atr",
        "atrmovementcertificate",
        "dolasimbelgesi",
        "dolaşımbelgesi",
        "warenverkehrsbescheinigung",
        "movementcertificate",
    }


def match_trade_token(text: str, aliases: Iterable[str]) -> TradeTokenMatch | None:
    """Match a trade-document alias using longest-alias and boundary rules.

    Args:
        text: Text to scan.
        aliases: Candidate aliases.

    Returns:
        Match metadata, or None when no alias matches safely.
    """

    for alias in _sort_aliases(aliases):
        pattern = re.compile(_alias_pattern(alias), re.IGNORECASE)
        match = pattern.search(text)
        if match:
            return TradeTokenMatch(alias=alias, start=match.start(), end=match.end())
    return None


def contains_signal(text: str, language_codes: Iterable[str], group_name: TopLevelSignalGroup) -> bool:
    """Return whether text contains any signal from a logical group.

    Args:
        text: Text to scan.
        language_codes: Language packs to apply.
        group_name: Logical signal group.

    Returns:
        True when a safe alias matches.
    """

    return match_any_signal(text, group_aliases(language_codes, group_name)) is not None


def _sort_aliases(aliases: Iterable[str]) -> list[str]:
    """Sort aliases by normalized length and phrase richness."""

    return sorted(
        _dedupe_aliases(aliases),
        key=lambda alias: (
            len(_normalized_alias_key(alias)),
            1 if _is_phrase_alias(alias) else 0,
            len(alias),
        ),
        reverse=True,
    )


def _dedupe_aliases(aliases: Iterable[str]) -> list[str]:
    """Deduplicate aliases preserving first occurrence."""

    seen: set[str] = set()
    result: list[str] = []
    for alias in aliases:
        cleaned = re.sub(r"\s+", " ", alias).strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _iter_nonempty_lines_with_offsets(text: str) -> Iterable[tuple[str, int, int]]:
    """Yield non-empty lines with their absolute offset and ordinal.

    Args:
        text: OCR text to scan.

    Yields:
        Tuple of line text without newline, absolute start offset, and one-based
        non-empty line number.
    """

    offset = 0
    line_number = 0
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if line.strip():
            line_number += 1
            yield line, offset, line_number
        offset += len(raw_line)


def _is_phrase_alias(alias: str) -> bool:
    """Return whether an alias has more than one meaningful token."""

    tokens = [token for token in re.split(r"[\W_]+", alias, flags=re.UNICODE) if token]
    return len(tokens) > 1


def _normalized_alias_key(alias: str) -> str:
    """Return lowercase alias text without punctuation for ranking."""

    return re.sub(r"[\W_]+", "", alias.casefold(), flags=re.UNICODE)


def _alias_pattern(alias: str) -> str:
    """Return a safe regex fragment for a single alias."""

    stripped = alias.strip()
    token_key = _normalized_alias_key(stripped)
    if token_key in SHORT_TRADE_TOKENS:
        return _short_trade_token_pattern(token_key)

    escaped = re.escape(stripped)
    escaped = re.sub(r"(?:\\\s|\\ )+", r"\\s+", escaped)
    escaped = escaped.replace(r"\-", r"[-\\s]?")
    escaped = escaped.replace(r"\.", r"\\.?")
    if stripped[0].isalnum():
        escaped = rf"(?<![\w-]){escaped}"
    if stripped[-1].isalnum():
        escaped = rf"{escaped}(?![\w-])"
    return escaped


def _short_trade_token_pattern(token_key: str) -> str:
    """Return strict punctuation-aware matching for short trade tokens."""

    if token_key == "cmr":
        return r"(?<![\w-])c\s*\.?\s*m\s*\.?\s*r\.?(?![\w-])"
    if token_key == "awb":
        return r"(?<![\w-])a\s*\.?\s*w\s*\.?\s*b\.?(?![\w-])"
    if token_key == "bom":
        return r"(?<![\w-])b\s*\.?\s*o\s*\.?\s*m\.?(?![\w-])"
    if token_key == "bl":
        return (
            r"(?<![\w-])(?:b\s*(?:/|\.)\s*l\.?|"
            r"bl\.?(?=\s*(?:no\.?|number|nr\.?|#|:|\d)))(?![\w-])"
        )
    return rf"(?<![\w-]){re.escape(token_key)}(?![\w-])"
