"""Jádro převodu feedů dodavatelů do formátu Shoptet - bez Streamlitu.

Používá ho webová aplikace (shoptet_validator_app_17.py) i spouštěč pro automatický běh (run_feed.py).
Řádky níže od 'SLOVNÍK SHOPTET TAGŮ' po 'shop_to_bytes' jsou převzaté beze změny z shoptet_validator_app_16.py.
"""
import io
import gzip
import json
import os
import re
import unicodedata
import zipfile
from copy import deepcopy
from urllib.parse import quote

import pandas as pd
from lxml import etree

# =============================================================================
# SLOVNÍK SHOPTET TAGŮ
# =============================================================================
SHOPTET_DICT = {
    "CODE": {"desc": "Unikátní kód / SKU produktu.", "mandatory": True},
    "NAME": {"desc": "Název produktu.", "mandatory": True},
    "SHORT_DESCRIPTION": {"desc": "Krátký popis.", "mandatory": False},
    "DESCRIPTION": {"desc": "Detailní popis produktu, podporuje HTML.", "mandatory": False},
    "MANUFACTURER": {"desc": "Značka / výrobce.", "mandatory": False},
    "EAN": {"desc": "EAN / čárový kód.", "mandatory": False},
    "PART_NUMBER": {"desc": "Katalogové číslo výrobce.", "mandatory": False},
    "CURRENCY": {"desc": "Měna ceny (CZK, EUR...).", "mandatory": True},
    "PRICE": {"desc": "Cena produktu.", "mandatory": True},
    "VAT": {"desc": "Sazba DPH v procentech (např. 21).", "mandatory": False},
    "STANDARD_PRICE": {"desc": "Původní/přeškrtnutá cena před naší slevou (zobrazí se v Shoptetu jako přeškrtnutá).", "mandatory": False},
    "PURCHASE_PRICE": {"desc": "Nákupní cena bez DPH (nepovinné; ověř v Shoptet specifikaci XML).", "mandatory": False},
    "CATEGORY": {"desc": "Cesta kategorie.", "mandatory": True},
    "IMAGE": {"desc": "Přímá veřejná URL adresa obrázku.", "mandatory": False},
    "WEIGHT": {"desc": "Hmotnost v kg.", "mandatory": False},
    "WIDTH": {"desc": "Šířka produktu v cm.", "mandatory": False},
    "HEIGHT": {"desc": "Výška produktu v cm.", "mandatory": False},
    "DEPTH": {"desc": "Hloubka/délka produktu v cm (element LENGTH Shoptet nepovoluje).", "mandatory": False},
    "VISIBILITY": {"desc": "'visible' nebo 'hidden'.", "mandatory": False},
    "AVAILABILITY_IN_STOCK": {"desc": "Text dostupnosti, když je produkt skladem (např. 'Skladem').", "mandatory": False},
    "AVAILABILITY_OUT_OF_STOCK": {"desc": "Text dostupnosti, když produkt není skladem - musí odpovídat jedné z předdefinovaných hodnot Shoptetu.", "mandatory": False},
    "PARAMETERS/PARAMETER": {"desc": "POUZE pro velikosti (oblečení/obuv).", "mandatory": False},
    "INFORMATION_PARAMETERS/INFORMATION_PARAMETER": {"desc": "Obecné/technické parametry produktu.", "mandatory": False},
}

BASE_FIELDS = ["CODE", "NAME", "DESCRIPTION", "MANUFACTURER", "EAN", "PART_NUMBER"]
# další jednoduchá textová pole, která si lze v kroku 3 napárovat na tag feedu (vlastní tagy jdou zadat ručně)
EXTRA_FIELD_OPTIONS = ["SHORT_DESCRIPTION", "SUPPLIER", "WARRANTY", "GUID"]

DEFAULT_PROFILE = {
    "profile_name": "Nová šablona",
    "item_tag": "",
    "fields": {t: {"source": ""} for t in ["CODE", "NAME", "DESCRIPTION", "MANUFACTURER", "EAN", "PART_NUMBER"]},
    "price": {"mode": "direct", "source": "", "price_type_attr": "", "price_type_value": ""},
    "currency": "CZK",
    "category": {"mode": "fixed", "fixed_value": "Nezařazeno", "source": "", "sep": " > "},
    "weight": {"mode": "none", "source": "", "feature_element": "", "fname_field": "", "fvalue_field": "",
               "funit_field": "", "names": "Hmotnost, Weight",
               "width_names": "", "height_names": "", "length_names": ""},
    "images": {"mode": "none", "source": "", "mime_element": "", "purpose_field": "", "purpose_value": "normal",
               "source_field": "", "max_images": 8},
    "params": {"repeat_element": "", "classifier_scope": "", "classifier_field": "", "fname_field": "", "fvalue_field": "",
               "funit_field": "", "value_map": {}, "marketing_target": "SHORT_DESCRIPTION", "marketing_roles": {},
               "default_bucket": "technical"},
    "visibility_default": "visible",
    "videos": {"mode": "none", "mime_element": "MIME", "type_field": "MIME_TYPE", "type_value": "url",
               "descr_field": "MIME_DESCR", "descr_match": "video", "source_field": "MIME_SOURCE",
               "wrapper_tag": "RELATED_VIDEOS", "add_text": False},
    "files": {"mode": "none", "mime_element": "MIME", "type_field": "MIME_TYPE", "type_value": "application/pdf",
              "descr_field": "MIME_DESCR", "descr_match": "", "source_field": "MIME_SOURCE", "source": "",
              "public_base_url": "", "max_files": 0, "wrapper_tag": "RELATED_FILES", "item_tag": "RELATED_FILE",
              "url_tag": "", "text_tag": ""},
    "references": {"enabled": False, "reference_element": "ARTICLE_REFERENCE", "type_mode": "attr", "type_attr": "type",
                   "type_field": "", "id_field": "ART_ID_TO", "included_types": [], "alt_types": [],
                   "only_existing": False, "wrapper_tag": "RELATED_PRODUCTS", "item_tag": "CODE"},
    "name_prefix": "",
    "name_suffix": "",
    "description_format": {"enabled": False, "paragraphs": True, "extract_packaging": True,
                            "headings": True, "bold_numbers": True, "dedupe": True, "dedupe_level": 50},
    "name_cleanup": {"enabled": False, "strip_after": True, "strip_after_delim": ";", "strip_own_code_parens": True,
                     "strip_parens_with_code": False, "dedupe_codes": False, "dedupe_words": False},
    "text_tools": {"enabled": False, "collapse_spaces": True, "name_case": "none", "short_desc_max": 0,
                   "replace_rules": []},
    "price_adjust": {"enabled": False, "source_mode": "net", "discount_percent": 0, "vat_percent": "21"},
    "price_precision": "2dp",
    "availability": {"enabled": False, "in_stock": "Skladem", "out_of_stock": "2-3 dny"},
}

STEPS = [
    "1. Nahrání feedu",
    "2. Výběr produktů",
    "3. Pole, název a ceny",
    "4. Kategorie a dostupnost",
    "5. Hmotnost, rozměry a parametry",
    "6. Obrázky, videa a soubory",
    "7. Kontrola a ruční opravy",
    "8. Export a šablona",
]


# =============================================================================
# POMOCNÉ FUNKCE
# =============================================================================
def gtext(el, tag):
    if not tag:
        return None
    r = el.xpath(f"./*[local-name()='{tag}']")
    return r[0].text.strip() if r and r[0].text else None


def gtext_deep(el, tag):
    """Text prvního elementu s daným názvem. Přímý potomek má přednost před vnořeným (např. <price> produktu
    před <shipping><price>); jen když přímý neexistuje, hledá se hlouběji."""
    if not tag:
        return None
    direct = el.xpath(f"./*[local-name()='{tag}']")
    r = direct if direct else el.xpath(f".//*[local-name()='{tag}']")
    return r[0].text.strip() if r and r[0].text else None


def gall_deep(el, tag):
    if not tag:
        return []
    return el.xpath(f".//*[local-name()='{tag}']")


def parse_xml_bytes(data):
    parser = etree.XMLParser(recover=True, huge_tree=True)
    return etree.fromstring(data, parser=parser)


def detect_feed_type(root):
    return "shoptet" if root.tag.split("}")[-1] == "SHOP" else "other"


def local_tag(el):
    return el.tag.split("}")[-1] if isinstance(el.tag, str) else str(el.tag)


def candidate_item_tags(root, min_count=2):
    counts, parent_refs, child_tag_sets = {}, {}, {}
    for el in root.iter():
        t = local_tag(el)
        counts[t] = counts.get(t, 0) + 1
        parent = el.getparent()
        if parent is not None:
            parent_refs.setdefault(t, set()).add(parent)
        s = child_tag_sets.setdefault(t, set())
        for child in el:
            s.add(local_tag(child))
    candidates = []
    for t, c in counts.items():
        if c < min_count or len(child_tag_sets.get(t, set())) < 2 or t == local_tag(root):
            continue
        n_parents = max(len(parent_refs.get(t, set())), 1)
        ratio = c / n_parents
        if ratio < 1.5:
            continue
        candidates.append((t, c, ratio, len(child_tag_sets.get(t, set()))))
    candidates.sort(key=lambda x: (-x[3], -x[2], -x[1]))
    return [(t, c) for t, c, _, _ in candidates]


def descendant_tags(item_el):
    tags = sorted(set(local_tag(e) for e in item_el.iter()))
    return [t for t in tags if t != local_tag(item_el)]


def aggregate_descendant_tags(items, sample_size=30):
    """Sjednotí podřazené tagy napříč VÍC produkty, ne jen prvním - různé produkty
    ve stejném feedu můžou mít různě neúplnou strukturu (chybějící cena, jiné MIME...)."""
    tags = set()
    for item in items[:sample_size]:
        tags.update(local_tag(e) for e in item.iter())
    tags.discard(local_tag(items[0])) if items else None
    return sorted(tags)


def repeat_children_candidates(item_el, min_count=2):
    """Najde opakující se podřazené elementy uvnitř JEDNOHO produktu (kandidáty na
    'jeden parametr/vlastnost'), např. FEATURE."""
    counts, child_tag_sets = {}, {}
    for el in item_el.iter():
        if el is item_el:
            continue
        t = local_tag(el)
        counts[t] = counts.get(t, 0) + 1
        s = child_tag_sets.setdefault(t, set())
        for child in el:
            s.add(local_tag(child))
    candidates = [(t, c) for t, c in counts.items() if c >= min_count and len(child_tag_sets.get(t, set())) >= 1]
    candidates.sort(key=lambda x: -x[1])
    return candidates


def repeat_children_candidates_multi(items, sample_size=30, min_count=2):
    """Jako repeat_children_candidates, ale přes víc produktů (první produkt může mít jen jeden parametr).
    Počet = největší počet výskytů v jednom produktu."""
    best = {}
    for it in items[:sample_size]:
        for t, c in repeat_children_candidates(it, min_count):
            if c > best.get(t, 0):
                best[t] = c
    return sorted(best.items(), key=lambda x: -x[1])


def classifier_field_candidates(root, item_tag, repeat_tag, sample_size=30):
    """Najde kandidáty na 'rozlišovací pole' druhu parametru - buď uvnitř samotné
    opakující se vlastnosti (repeat_tag, např. FDESCR uvnitř FEATURE), NEBO na jejím
    přímém rodiči (např. REFERENCE_FEATURE_GROUP_NAME na obalu ARTICLE_FEATURES,
    jak to dělá třeba Metabo). Vrací (scope, field) dvojice, scope je 'self'/'parent'."""
    items = root.xpath(f"//*[local-name()='{item_tag}']")[:sample_size]
    self_values, parent_values = {}, {}
    for item in items:
        for feat in item.xpath(f".//*[local-name()='{repeat_tag}']"):
            for child in feat:
                fname = local_tag(child)
                if child.text and child.text.strip():
                    self_values.setdefault(fname, []).append(child.text.strip())
            parent = feat.getparent()
            if parent is not None:
                for child in parent:
                    if local_tag(child) == repeat_tag:
                        continue
                    fname = local_tag(child)
                    if child.text and child.text.strip():
                        parent_values.setdefault(fname, []).append(child.text.strip())

    def score_all(values_dict):
        scored = []
        for f, vals in values_dict.items():
            distinct = len(set(vals))
            if 1 < distinct <= max(20, len(vals) * 0.3):
                scored.append((f, distinct))
        scored.sort(key=lambda x: x[1])
        return [f for f, _ in scored]

    # rodičovské (skupinové) pole preferujeme jako první tipy, protože je to častější
    # a spolehlivější vzor (jedna skupina = jeden druh parametru) než pole uvnitř samotné vlastnosti
    result = [("parent", f) for f in score_all(parent_values)]
    result += [("self", f) for f in score_all(self_values)]
    return result


YOUTUBE_ID_RE = re.compile(r"(?:youtube\.com/(?:watch\?(?:[^#]*&)?v=|embed/|shorts/|v/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def media_values(src, cfg, kind="video"):
    """Hodnoty (url/název souboru + popis) ze zdrojového produktu pro videa nebo soubory.
    mode 'direct' = opakující se tag s hodnotou; mode 'mime' = bloky MIME (BMEcat): filtr podle MIME_TYPE
    a podle popisu (MIME_DESCR). Vrací seznam {"url", "descr"}."""
    out = []
    if cfg.get("mode") == "direct":
        for e in gall_deep(src, cfg.get("source", "")):
            if e.text and e.text.strip():
                out.append({"url": e.text.strip(), "descr": ""})
        return out
    for mime in src.xpath(f".//*[local-name()='{cfg.get('mime_element') or 'MIME'}']"):
        mtype = (gtext(mime, cfg["type_field"]) if cfg.get("type_field") else None) or ""
        descr = (gtext(mime, cfg["descr_field"]) or "") if cfg.get("descr_field") else ""
        val = gtext(mime, cfg.get("source_field") or "MIME_SOURCE")
        if not val:
            continue
        tv = (cfg.get("type_value") or "").strip().lower()
        dm = (cfg.get("descr_match") or "").strip().lower()
        if kind == "video":
            type_ok = (not tv) or mtype.strip().lower() == tv
            descr_ok = (not dm) or dm in descr.lower()
            looks = any(h in val.lower() for h in ("youtube.com", "youtu.be", "vimeo.com"))
            ok = type_ok and (descr_ok or looks)
        else:
            type_ok = (not tv) or tv in mtype.strip().lower() or val.lower().split("?")[0].endswith(".pdf")
            ok = type_ok and ((not dm) or dm in descr.lower())
        if ok:
            out.append({"url": val.strip(), "descr": descr.strip()})
    return out


def extract_youtube_id(url):
    """Shoptet chce u videa jen kód YouTube videa (YOUTUBE_VIDEO_CODE), ne celou URL."""
    m = YOUTUBE_ID_RE.search(url or "")
    return m.group(1) if m else None


def get_attribute_values(root, item_tag, element_local_name, attr_name, sample_size=100):
    """Zjistí, jaké hodnoty atributu (např. type=...) se u daného elementu v praxi vyskytují -
    pro auto-detekci typů ARTICLE_REFERENCE (accessories/cross_selling apod.)."""
    items = root.xpath(f"//*[local-name()='{item_tag}']")[:sample_size]
    counts = {}
    for it in items:
        for el in it.xpath(f".//*[local-name()='{element_local_name}']"):
            v = el.get(attr_name)
            if v:
                counts[v] = counts.get(v, 0) + 1
    return sorted(counts.items(), key=lambda x: -x[1])


def get_classifier_values(root, item_tag, repeat_tag, scope, classifier_field, sample_size=200):
    items = root.xpath(f"//*[local-name()='{item_tag}']")[:sample_size]
    counts = {}
    for item in items:
        for feat in item.xpath(f".//*[local-name()='{repeat_tag}']"):
            if scope == "parent":
                parent = feat.getparent()
                v = gtext(parent, classifier_field) if parent is not None else None
            else:
                v = gtext(feat, classifier_field)
            if v:
                counts[v] = counts.get(v, 0) + 1
    return sorted(counts.items(), key=lambda x: -x[1])


def guess_bucket(value):
    v = (value or "").lower()
    if "market" in v:
        return "marketing"
    if "scope" in v or "deliver" in v or "lieferumfang" in v or "obsah bal" in v:
        return "packaging"
    if "techni" in v or "technic" in v:
        return "technical"
    if "velikost" in v or "size" in v:
        return "size"
    return "ignore"


# =============================================================================
# FORMÁTOVÁNÍ DESCRIPTION - z jednoho souvislého bloku textu udělá strukturu
# =============================================================================
PACKAGING_RE = re.compile(
    r"(obsah\s+bal[eě]ní|v\s+balení|součást[íi]\s+(?:dodávky|balení)|rozsah\s+dodávky|balení\s+obsahuje|"
    r"dodávka\s+obsahuje|^\s*\d+\s*[×x]\s+\S)", re.IGNORECASE)
NUMBER_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d[\d\s\u00a0.,]*\d|\d)\s?(W|kg|g|mm|cm|km|V|Ah|mAh|°C|°F|l|ml|Nm|min|kWh)(?![A-Za-z0-9])"
)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ0-9])")


def _name_key(tok):
    return re.sub(r"[\W_]+", "", tok.casefold())


def dedupe_name_tokens(text, words=False, codes=False):
    """Vynechá opakující se slova a/nebo kódy v názvu (ponechá první výskyt).
    Kód = slovo s číslicí a písmenem nebo aspoň 5 číslicemi (porovnává se bez pomlček a velikosti písmen,
    tedy PHA30BB = PHA-30-BB). Slovo = jen písmena, aspoň 3 znaky. Samotná čísla a jednotky se nemění."""
    out, seen_w, seen_c = [], set(), set()
    for tok in text.split():
        key = _name_key(tok)
        if not key:
            out.append(tok)
            continue
        has_digit = any(ch.isdigit() for ch in key)
        has_alpha = any(ch.isalpha() for ch in key)
        if has_digit and (has_alpha or len(key) >= 5):
            if codes:
                if key in seen_c:
                    continue
                seen_c.add(key)
        elif not has_digit and len(key) >= 3:
            if words:
                if key in seen_w:
                    continue
                seen_w.add(key)
        out.append(tok)
    return " ".join(out)


def clean_name_text(text, code_value, opts):
    """Očistí NAME podle nastavení (opts = profile['name_cleanup']):
    - celá závorka, ve které je kód produktu (strip_parens_with_code), nebo závorka s přesně jen kódem (strip_own_code_parens)
    - vše za zvoleným oddělovačem (strip_after + strip_after_delim; starý profil: strip_after_semicolon = středník)
    - opakující se kódy / slova (dedupe_codes / dedupe_words)
    Např. 'Aku utahovák SSW 18 LTX 550 BL (602404850); Lepenková krabice' + CODE=602404850
    -> 'Aku utahovák SSW 18 LTX 550 BL'."""
    if not text or not opts or not opts.get("enabled"):
        return text
    t = text
    if code_value:
        cv = re.escape(code_value)
        if opts.get("strip_parens_with_code"):
            t = re.sub(r"\s*\([^()]*" + cv + r"[^()]*\)", "", t, flags=re.IGNORECASE)
        if opts.get("strip_own_code_parens"):
            t = re.sub(r"\s*\(\s*" + cv + r"\s*\)", "", t)
    if "strip_after" in opts:
        on, delim = opts.get("strip_after"), opts.get("strip_after_delim")
    else:  # profil ze starší verze
        on, delim = opts.get("strip_after_semicolon"), ";"
    if on and delim:
        t = t.split(delim, 1)[0]
    if opts.get("dedupe_codes") or opts.get("dedupe_words"):
        t = dedupe_name_tokens(t, words=bool(opts.get("dedupe_words")), codes=bool(opts.get("dedupe_codes")))
    t = t.strip()
    if t != text.strip():
        t = re.sub(r"[\s,;:/\u2013-]+$", "", t)  # po vyřezání zbylá čárka/pomlčka na konci
    return t


def apply_text_rules(text, field, cfg):
    """Obecné úpravy textu pole (NAME / SHORT_DESCRIPTION / DESCRIPTION) podle cfg['text_tools']."""
    if not text or not cfg or not cfg.get("enabled"):
        return text
    t = text
    for rule in cfg.get("replace_rules", []):
        f = (rule.get("field") or "").strip()
        find = rule.get("find") or ""
        if not find or f not in ("", "VŠECHNA", field):
            continue
        repl = rule.get("replace") or ""
        try:
            if rule.get("regex"):
                t = re.sub(find, repl, t)
            else:
                t = t.replace(find, repl)
        except re.error:
            pass
    if cfg.get("collapse_spaces"):
        t = re.sub(r"[ \t\u00a0]+", " ", t)
        t = re.sub(r" *\n *", "\n", t).strip()
    if field == "NAME":
        mode = cfg.get("name_case", "none")
        if mode == "first_upper" and t:
            t = t[0].upper() + t[1:]
        elif mode == "upper":
            t = t.upper()
        elif mode == "lower":
            t = t.lower()
        elif mode == "sentence" and t:
            t = t[0].upper() + t[1:].lower()
    if field == "SHORT_DESCRIPTION":
        mx = int(cfg.get("short_desc_max") or 0)
        if mx > 0:
            plain = re.sub(r"<[^>]+>", " ", t)
            plain = re.sub(r"\s+", " ", plain).strip()
            if len(plain) > mx:
                cut = plain[:mx].rsplit(" ", 1)[0].rstrip(",;:.- ")
                t = cut + "…"
            else:
                t = plain
    return t


def apply_text_tools(shop, profile):
    cfg = profile.get("text_tools")
    if not cfg or not cfg.get("enabled"):
        return
    for item in shop.iterchildren("SHOPITEM"):
        for field in ("NAME", "SHORT_DESCRIPTION", "DESCRIPTION"):
            el = item.find(field)
            if el is not None and el.text:
                el.text = apply_text_rules(el.text, field, cfg)


def _norm_words(t):
    t = re.sub(r"<[^>]+>", " ", t or "").lower().replace("\u00a0", " ")
    return re.findall(r"[0-9a-záčďéěíňóřšťúůýž]+", t)


def _stems(t):
    return {w[:5] for w in _norm_words(t) if len(w) > 2 or w.isdigit()}


def is_duplicate_text(candidate, references, threshold=0.6):
    """True, pokud je candidate (odrážka) už v podstatě obsažen v některé z vět v references.
    Porovnává kmeny slov (prvních 5 znaků), takže zvládne české skloňování i drobné přeformulování.
    U odrážek tvaru 'Nadpis: věta' se porovnává i samotná věta za dvojtečkou."""
    variants = [candidate]
    if ":" in candidate:
        variants.append(candidate.split(":", 1)[1])
    for var in variants:
        cw = " ".join(_norm_words(var))
        if not cw:
            continue
        cs = _stems(var)
        for ref in references:
            rw = " ".join(_norm_words(ref))
            if cw in rw:
                return True
            if len(cs) >= 3:
                rs = _stems(ref)
                if rs and len(cs & rs) / len(cs) >= threshold:
                    return True
    return False


def dedupe_against(items, references, threshold):
    """Vrátí items bez těch, které jsou duplicitní vůči references nebo vůči už ponechaným."""
    out = []
    for it in items:
        if is_duplicate_text(it, references, threshold) or is_duplicate_text(it, out, 0.9):
            continue
        out.append(it)
    return out


def split_packaging_sentence(sentence):
    s = re.sub(r"^\s*obsah\s+balení\s*:?\s*", "", sentence.strip(), flags=re.IGNORECASE)
    return [p.strip(" .") for p in re.split(r";|\n", s) if p.strip(" .")]


def format_description_html(text, opts, bullets=None, packaging_items=None, extra_paragraphs=None):
    """Složí DESCRIPTION v pevném pořadí:
       popis (+ případné doplňkové odstavce) → odrážky → Obsah balení (VŽDY úplně na konci).
    Obsah balení se sbírá z jednoho místa: z vět v textu (když je zapnuto 'vytáhnout balení')
    a z položek přiřazených v kroku 5; vypíše se jednou, bez duplicit.
    Kontrola duplicit vynechá odrážky, které už v textu jsou."""
    opts = opts or {}
    fmt = bool(opts.get("enabled"))
    bullets = [b for b in (bullets or []) if b and b.strip()]
    packaging_items = [b for b in (packaging_items or []) if b and b.strip()]
    extra = [b for b in (extra_paragraphs or []) if b and b.strip()]
    text = (text or "").strip()
    if not (text or bullets or packaging_items or extra):
        return text
    if not fmt and not (bullets or packaging_items or extra):
        return text

    thr = float(opts.get("dedupe_level", 50)) / 100.0
    sentences = [x.strip() for x in SENTENCE_SPLIT_RE.split(text) if x.strip()] if text else []
    if fmt and opts.get("extract_packaging"):
        keep = []
        for c in sentences:
            if PACKAGING_RE.search(c):
                packaging_items = split_packaging_sentence(c) + packaging_items
            else:
                keep.append(c)
        sentences = keep
    for e in extra:
        sentences.extend(x.strip() for x in SENTENCE_SPLIT_RE.split(e) if x.strip())

    if opts.get("dedupe", True):
        sentences = dedupe_against(sentences, [], thr)
        bullets = dedupe_against(bullets, sentences, thr)
    packaging_items = dedupe_against(packaging_items, [], 0.9)

    body = " ".join(sentences)
    if fmt and opts.get("bold_numbers") and body:
        body = NUMBER_UNIT_RE.sub(r"<strong>\1 \2</strong>", body)
    if fmt and opts.get("paragraphs") and body:
        sents = [x for x in SENTENCE_SPLIT_RE.split(body) if x.strip()]
        body_html = "".join(f"<p>{' '.join(sents[i:i + 2])}</p>" for i in range(0, len(sents), 2))
    elif fmt and body:
        body_html = f"<p>{body}</p>"
    else:
        body_html = body

    heads = fmt and opts.get("headings")
    html = ("<h3>Popis</h3>" if heads and body else "") + body_html
    if bullets:
        html += ("<h3>Vlastnosti</h3>" if heads else "") + "<ul>" + "".join(f"<li>{b}</li>" for b in bullets) + "</ul>"
    if packaging_items:   # vždy úplně na konci
        html += "<h3>Obsah balení</h3><ul>" + "".join(f"<li>{b}</li>" for b in packaging_items) + "</ul>"
    return html


MARKETING_ROLES = {
    "ignore": "Ignorovat",
    "bullets": "Odrážka (Vlastnosti)",
    "packaging": "Obsah balení (úplný konec popisu)",
    "text": "Odstavec textu v popisu",
}


def guess_marketing_role(fname):
    n = (fname or "").lower()
    if any(k in n for k in ("rozsah dodávky", "obsah balení", "lieferumfang", "scope of delivery", "included")):
        return "packaging"
    if any(k in n for k in ("výhody", "vyhody", "benefit", "advantage", "key feature", "highlights")):
        return "bullets"
    return "ignore"


# =============================================================================
# KATEGORIE - stromový resolver (pro BMEcat styl, volitelný)
# =============================================================================
def build_tree_category_map(root, cfg):
    cats = {}
    for cs in root.xpath(f"//*[local-name()='{cfg['struct_element']}']"):
        gid = gtext(cs, cfg["group_id"])
        cats[gid] = {"name": gtext(cs, cfg["group_name"]), "parent": gtext(cs, cfg["parent_id"]), "type": cs.get("type")}
    return cats


def build_tree_links(root, cfg):
    m = {}
    for link in root.xpath(f"//*[local-name()='{cfg['link_element']}']"):
        art_id = gtext(link, cfg["id_field"])
        gid = gtext(link, cfg["group_id_field"])
        if art_id:
            m.setdefault(art_id, []).append(gid)
    return m


def tree_category_path(gid, cats, sep, root_type_value):
    chain, seen, cur = [], set(), gid
    while cur and cur in cats and cur not in seen:
        seen.add(cur)
        node = cats[cur]
        if node["type"] != root_type_value:
            chain.append(node["name"])
        cur = node["parent"]
    chain.reverse()
    return sep.join([c for c in chain if c])


# =============================================================================
# APLIKACE PROFILU -> SHOP/SHOPITEM (čistá funkce, žádný vedlejší stav)
# =============================================================================
def parse_price(text):
    """Cena z textu feedu -> float, nebo None. Zvládne '1599.00 CZK', '1 599,00 Kč', '1.599,00', '1,599.00'
    (měna, mezery i nezlomitelná mezera se zahodí; poslední oddělovač je desetinný, předchozí jsou tisíce)."""
    if text is None:
        return None
    s = "".join(ch for ch in str(text) if ch.isdigit() or ch in ",.-")
    if not any(ch.isdigit() for ch in s):
        return None
    neg = s.startswith("-")
    s = s.replace("-", "")
    last = max(s.rfind(","), s.rfind("."))
    if last >= 0:
        intpart = s[:last].replace(",", "").replace(".", "")
        s = intpart + "." + s[last + 1:]
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


_NUM_UNIT_RE = re.compile(r"^\s*(-?\d[\d\s\u00a0.,]*?)\s*([^\d\s][^\d]*)?\s*$")


def parse_number_unit(text):
    """'5,8 kg' -> (5.8, 'kg'); '10' -> (10.0, ''). Rozsahy a víc čísel ('0-950', '42/32/13') vrátí None."""
    if text is None:
        return None
    m = _NUM_UNIT_RE.match(str(text))
    if not m:
        return None
    num = parse_price(m.group(1))
    if num is None:
        return None
    return num, (m.group(2) or "").strip().lower().rstrip(".")


MEASURE_KEYS = ["WEIGHT", "WIDTH", "HEIGHT", "DEPTH"]
MEASURE_LABELS = {"WEIGHT": "Hmotnost", "WIDTH": "Šířka", "HEIGHT": "Výška", "DEPTH": "Hloubka"}
MEASURE_UNIT = {"WEIGHT": "kg", "WIDTH": "cm", "HEIGHT": "cm", "DEPTH": "cm"}   # jednotky, které chce Shoptet v LOGISTIC
_WEIGHT_UNITS = {"kg": 1.0, "g": 0.001, "t": 1000.0, "dkg": 0.01}
_DIM_UNITS = {"cm": 1.0, "mm": 0.1, "m": 100.0, "dm": 10.0}


def default_measures(as_param=True):
    return {k: {"mode": "none", "source": "", "names": [], "unit": "auto", "as_param": as_param,
                "label": MEASURE_LABELS[k]} for k in MEASURE_KEYS}


def fmt_measure(key, value):
    dec = 3 if key == "WEIGHT" else 2
    s = f"{round(value, dec):.{dec}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def measures_from_legacy(profile):
    """Starší šablony: profile['weight'] (přímé pole / FEATURE podle názvu) a špatně umístěná pole WEIGHT/WIDTH/
    HEIGHT/DEPTH v profile['fields'] (ta patří do LOGISTIC, ne přímo do SHOPITEM). Vrací (measures|None, zdroj|None)."""
    w = profile.get("weight") or {}
    mode = w.get("mode", "none")
    m = default_measures(as_param=False)
    src, used = None, False

    def names_list(s):
        return [n.strip() for n in str(s or "").split(",") if n.strip()]

    if mode == "direct" and w.get("source"):
        m["WEIGHT"].update(mode="tag", source=w["source"])
        used = True
    elif mode == "feature":
        for key, nk in (("WEIGHT", "names"), ("DEPTH", "length_names"), ("WIDTH", "width_names"), ("HEIGHT", "height_names")):
            nl = names_list(w.get(nk))
            if nl:
                m[key].update(mode="param", names=nl)
                used = True
        src = {"element": w.get("feature_element"), "fname": w.get("fname_field"),
               "fvalue": w.get("fvalue_field"), "funit": w.get("funit_field")}
    for key in MEASURE_KEYS:
        fsrc = ((profile.get("fields") or {}).get(key) or {}).get("source")
        if fsrc and m[key]["mode"] == "none":
            m[key].update(mode="tag", source=fsrc, as_param=True)
            used = True
    return (m if used else None), src


def resolve_measures(profile):
    """(nastavení hmotnosti/rozměrů | None, definice elementu parametrů, ze kterého se čte podle názvu)."""
    m = profile.get("measures")
    ms = profile.get("measures_source")
    if m is None:
        m, legacy_src = measures_from_legacy(profile)
        ms = ms or legacy_src
    if m is None:
        return None, None
    pc = profile.get("params") or {}
    if ms and ms.get("element") and ms.get("fname") and ms.get("fvalue"):
        src = {"element": ms["element"], "fname": ms["fname"], "fvalue": ms["fvalue"], "funit": ms.get("funit") or ""}
    else:
        src = {"element": pc.get("repeat_element"), "fname": pc.get("fname_field"),
               "fvalue": pc.get("fvalue_field"), "funit": pc.get("funit_field") or ""}
    return m, src


def ensure_measures(profile):
    """Zajistí, že profil má sekci 'measures' (hmotnost a rozměry). Starší šablony se převedou: profile['weight'] a špatně
    umístěná pole WEIGHT/WIDTH/HEIGHT/DEPTH v 'fields' (ta se odeberou - jsou už v 'measures')."""
    if profile.get("measures") is None:
        m, src = measures_from_legacy(profile)
        profile["measures"] = m or default_measures()
        pc = profile.get("params") or {}
        if src and src.get("element") and (src.get("element"), src.get("fname"), src.get("fvalue")) != (
                pc.get("repeat_element"), pc.get("fname_field"), pc.get("fvalue_field")):
            profile["measures_source"] = src
        for k in MEASURE_KEYS:
            (profile.get("fields") or {}).pop(k, None)
    return profile


def read_measures(src_el, resolved):
    """Hmotnost a rozměry jednoho produktu: {klíč: {'value': číslo v kg/cm, 'name': název zdrojového parametru|None}}.
    Jednotka: zvolená v nastavení > jednotka parametru > jednotka za číslem > výchozí (kg, cm)."""
    measures, psrc = resolved
    out = {}
    if not measures:
        return out
    rows = None
    for key in MEASURE_KEYS:
        cfg = measures.get(key) or {}
        mode, name, text, unit_hint = cfg.get("mode"), None, None, ""
        if mode == "tag" and cfg.get("source"):
            text = gtext_deep(src_el, cfg["source"])
        elif mode == "param" and cfg.get("names") and psrc and psrc.get("element") and psrc.get("fname") and psrc.get("fvalue"):
            if rows is None:
                rows = []
                for feat in src_el.xpath(f".//*[local-name()='{psrc['element']}']"):
                    rows.append((gtext(feat, psrc["fname"]), gtext(feat, psrc["fvalue"]),
                                 gtext(feat, psrc["funit"]) if psrc.get("funit") else None))
            names = cfg["names"]
            if isinstance(names, str):
                names = [n for n in names.split(",")]
            wanted = {n.strip().casefold() for n in names if n and n.strip()}
            for rname, rval, runit in rows:
                if rname and rname.strip().casefold() in wanted:
                    name, text, unit_hint = rname, rval, (runit or "")
                    break
        if not text:
            continue
        parsed = parse_number_unit(text)
        if not parsed:
            continue
        num, trailing = parsed
        unit = cfg.get("unit") or "auto"
        u = (unit if unit != "auto" else (unit_hint or trailing or "")).strip().lower().rstrip(".")
        factor = (_WEIGHT_UNITS if key == "WEIGHT" else _DIM_UNITS).get(u, 1.0)
        value = num * factor
        if value > 0:
            out[key] = {"value": value, "name": name}
    return out


def param_stats(root, item_tag, repeat_el, fname_field=""):
    """Přehled parametrů přes CELÝ feed: produktů, řádků parametrů, různých názvů, max a průměr na produkt."""
    items = root.xpath(f"//*[local-name()='{item_tag}']") if item_tag else []
    names, rows, max_per, with_params = {}, 0, 0, 0
    if repeat_el:
        for it in items:
            feats = it.xpath(f".//*[local-name()='{repeat_el}']")
            if feats:
                with_params += 1
            rows += len(feats)
            max_per = max(max_per, len(feats))
            if fname_field:
                for f in feats:
                    n = gtext(f, fname_field)
                    if n:
                        names[n.strip()] = names.get(n.strip(), 0) + 1
    return {"items": len(items), "rows": rows, "names": names, "max_per_item": max_per, "with_params": with_params}


def apply_profile(root, profile, external_prices=None, excluded_codes=None):
    log = []
    external_prices = external_prices or {}
    excluded_codes = excluded_codes or set()
    item_tag = profile["item_tag"]
    items_src = root.xpath(f"//*[local-name()='{item_tag}']") if item_tag else []
    shop = etree.Element("SHOP")
    if not item_tag:
        return shop, ["⚠️ Ještě není vybraný element produktu (krok 2 nebo 3)."]

    log.append(f"Nalezeno {len(items_src)} produktů podle elementu <{item_tag}>.")

    n_price_missing = n_img = n_marketing = n_technical = n_size = n_video = n_video_skipped = 0
    n_files = n_files_rel = 0
    n_measure_params = 0
    n_av_rule = 0
    measures_resolved = resolve_measures(profile)
    measure_found = {k: 0 for k in MEASURE_KEYS}

    code_src_field = profile["fields"].get("CODE", {}).get("source")
    for src in items_src:
        if excluded_codes and code_src_field and (gtext_deep(src, code_src_field) or "") in excluded_codes:
            continue  # produkt vyřazený ve výběru - vůbec se nezpracovává
        item = etree.SubElement(shop, "SHOPITEM")

        for target, fcfg in profile["fields"].items():
            if target in MEASURE_KEYS:
                continue  # hmotnost a rozměry patří do LOGISTIC, ne přímo do produktu (řeší blok níže)
            if fcfg.get("source"):
                val = gtext_deep(src, fcfg["source"])
                if val:
                    etree.SubElement(item, target).text = val

        code_val = gtext(item, "CODE")

        name_el = item.xpath("./*[local-name()='NAME']")
        if name_el and profile.get("name_cleanup", {}).get("enabled"):
            name_el[0].text = clean_name_text(name_el[0].text, code_val, profile["name_cleanup"])

        # cena
        pcfg = profile["price"]
        price_val = None
        if pcfg["mode"] == "direct" and pcfg["source"]:
            price_val = gtext_deep(src, pcfg["source"])
        elif pcfg["mode"] == "price_type" and pcfg["source"]:
            cands = src.xpath(
                f".//*[local-name()='ARTICLE_PRICE'][@{pcfg['price_type_attr']}='{pcfg['price_type_value']}']"
            ) if pcfg.get("price_type_attr") else src.xpath(".//*[local-name()='ARTICLE_PRICE']")
            if not cands:
                cands = src.xpath(".//*[local-name()='ARTICLE_PRICE']")
            if cands:
                price_val = gtext_deep(cands[0], pcfg["source"])
        elif pcfg["mode"] == "external":
            match_key = pcfg.get("match_key", "CODE")
            ident = code_val if match_key == "CODE" else gtext(item, "EAN")
            if ident:
                price_val = external_prices.get(normalize_id(ident))
        price_num = parse_price(price_val) if price_val else None
        vat_eff = parse_price((pcfg.get("vat_percent") or (profile.get("price_adjust") or {}).get("vat_percent") or "21"))
        vat_eff = 21.0 if vat_eff is None else vat_eff
        adjust_on = bool((profile.get("price_adjust") or {}).get("enabled"))
        vat_added = False
        if price_num is not None:
            if pcfg.get("vat_mode") == "gross" and not adjust_on:
                price_num = best_net_for_gross(price_num, vat_eff)  # Shoptet bere PRICE jako cenu BEZ DPH
                vat_added = True
            etree.SubElement(item, "CURRENCY").text = profile["currency"]
            etree.SubElement(item, "PRICE").text = f"{price_num:.2f}"
        else:
            n_price_missing += 1
        # další ceny z feedu: původní (přeškrtnutá) a nákupní; vždy se zapíšou BEZ DPH
        for xtag, xkey in (("STANDARD_PRICE", "standard"), ("PURCHASE_PRICE", "purchase")):
            if not pcfg.get(xkey + "_source"):
                continue
            xv = parse_price(gtext_deep(src, pcfg[xkey + "_source"]))
            if xv is None:
                continue
            if pcfg.get(xkey + "_vat_mode") == "gross":
                xv = best_net_for_gross(xv, vat_eff)
                vat_added = True
            etree.SubElement(item, xtag).text = f"{xv:.2f}"
        if vat_added and not item.xpath("./*[local-name()='VAT']"):
            etree.SubElement(item, "VAT").text = f"{vat_eff:g}"

        # kategorie
        ccfg = profile["category"]
        cats_el = etree.SubElement(item, "CATEGORIES")
        if ccfg["mode"] == "fixed":
            etree.SubElement(cats_el, "CATEGORY").text = ccfg["fixed_value"]
        elif ccfg["mode"] == "direct" and ccfg["source"]:
            for e in gall_deep(src, ccfg["source"]):
                if e.text and e.text.strip():
                    etree.SubElement(cats_el, "CATEGORY").text = e.text.strip()
        if len(cats_el) == 0:
            item.remove(cats_el)

        # hmotnost a rozměry -> LOGISTIC (volitelně i INFORMATION_PARAMETERS níže)
        measure_vals = read_measures(src, measures_resolved)
        if measure_vals:
            logistic = etree.SubElement(item, "LOGISTIC")
            for target in ("DEPTH", "WIDTH", "HEIGHT", "WEIGHT"):  # Shoptet: LENGTH není povolen, rozměry v cm, váha v kg
                if target in measure_vals:
                    etree.SubElement(logistic, target).text = fmt_measure(target, measure_vals[target]["value"])
                    measure_found[target] += 1

        # dostupnost a nákup do mínusu podle stavu u dodavatele (např. availability 1/0)
        av_rules = (profile.get("availability") or {}).get("rules") or {}
        if av_rules.get("source"):
            rule = availability_rule_for(gtext_deep(src, av_rules["source"]), av_rules)
            if rule:
                n_av_rule += 1
                if rule.get("negative") in ("0", "1"):
                    etree.SubElement(item, "NEGATIVE_AMOUNT").text = rule["negative"]
                if (rule.get("out_of_stock") or "").strip():
                    etree.SubElement(item, "AVAILABILITY_OUT_OF_STOCK").text = rule["out_of_stock"].strip()

        # obrázky
        icfg = profile["images"]
        images = []
        if icfg["mode"] == "direct" and icfg["source"]:
            images = [e.text.strip() for e in gall_deep(src, icfg["source"]) if e.text and e.text.strip()]
        elif icfg["mode"] == "mime":
            seen = set()
            for mime in src.xpath(f".//*[local-name()='{icfg['mime_element']}']"):
                purpose = gtext(mime, icfg["purpose_field"]) if icfg["purpose_field"] else None
                if icfg["purpose_field"] and icfg["purpose_value"] and purpose != icfg["purpose_value"]:
                    continue
                fsrc = gtext(mime, icfg["source_field"])
                if fsrc and fsrc not in seen:
                    seen.add(fsrc)
                    images.append(fsrc)
        if icfg.get("max_images"):
            images = images[: icfg["max_images"]]
        base = icfg.get("public_base_url")
        if base:
            base = base if base.endswith("/") else base + "/"
            images = [img if img.lower().startswith(("http://", "https://")) else base + quote(img) for img in images]
        if images:
            n_img += len(images)
            images_el = etree.SubElement(item, "IMAGES")
            item_name = gtext(item, "NAME") or ""
            for i, f in enumerate(images, start=1):
                img_el = etree.SubElement(images_el, "IMAGE")
                img_el.text = f
                if icfg.get("add_description", True) and item_name:
                    desc = item_name if len(images) == 1 or i == 1 else f"{item_name} {i}"
                    img_el.set("description", desc)

        # videa (přímé pole nebo MIME blok) a soubory ke stažení (PDF apod.)
        vcfg = profile.get("videos", {})
        if vcfg.get("mode") in ("mime", "direct"):
            vids, seen_v = [], set()
            for val in media_values(src, vcfg, kind="video"):
                if vcfg.get("value_mode", "code") == "url":
                    url_v = val["url"] if val["url"].lower().startswith(("http://", "https://")) else None
                    key = url_v
                    out_v = url_v
                else:
                    out_v = extract_youtube_id(val["url"])
                    key = out_v
                if not out_v:
                    n_video_skipped += 1
                    continue
                if key not in seen_v:
                    seen_v.add(key)
                    vids.append(out_v)
            if vids:
                wrapper = vcfg.get("wrapper_tag") or "RELATED_VIDEOS"
                if wrapper == "VIDEOS":  # starý výchozí název z dřívějších šablon
                    wrapper = "RELATED_VIDEOS"
                wrap = etree.SubElement(item, wrapper)
                vtext = gtext(item, "NAME") or ""
                for v_out in vids:
                    rv = etree.SubElement(wrap, vcfg.get("item_tag") or "RELATED_VIDEO")
                    if vcfg.get("add_text") and vtext:
                        etree.SubElement(rv, "TEXT").text = vtext
                    if vcfg.get("value_mode", "code") == "url":
                        etree.SubElement(rv, vcfg.get("url_tag") or "URL").text = v_out
                    else:
                        etree.SubElement(rv, "YOUTUBE_VIDEO_CODE").text = v_out
                n_video += len(vids)

        fcfg_media = profile.get("files", {})
        if fcfg_media.get("mode") in ("mime", "direct"):
            files_out, seen_f = [], set()
            base_f = fcfg_media.get("public_base_url") or ""
            if base_f and not base_f.endswith("/"):
                base_f += "/"
            for val in media_values(src, fcfg_media, kind="file"):
                u = val["url"]
                if not u.lower().startswith(("http://", "https://")):
                    if not base_f:
                        n_files_rel += 1  # název souboru bez veřejné adresy - Shoptet si ho nestáhne
                        continue
                    u = base_f + quote(u)
                if u not in seen_f:
                    seen_f.add(u)
                    files_out.append((u, val["descr"]))
            if fcfg_media.get("max_files"):
                files_out = files_out[: int(fcfg_media["max_files"])]
            if files_out:
                wrap = etree.SubElement(item, fcfg_media.get("wrapper_tag") or "RELATED_FILES")
                for u, d in files_out:
                    fe = etree.SubElement(wrap, fcfg_media.get("item_tag") or "RELATED_FILE")
                    ut = (fcfg_media.get("url_tag") or "").strip()
                    if ut:
                        etree.SubElement(fe, ut).text = u
                    else:
                        fe.text = u
                    tt = (fcfg_media.get("text_tag") or "").strip()
                    if tt and d:
                        etree.SubElement(fe, tt).text = d
                n_files += len(files_out)

        # související / podobné produkty - element, pole s kódem a pole s typem jsou volitelné (krok 6)
        rcfg = profile.get("references", {})
        if rcfg.get("enabled") and rcfg.get("reference_element") and rcfg.get("id_field"):
            tmode = rcfg.get("type_mode", "attr")
            rel_codes, alt_codes, seen_r = [], [], set()
            for ref in src.xpath(f".//*[local-name()='{rcfg['reference_element']}']"):
                if tmode == "attr":
                    rtype = ref.get(rcfg.get("type_attr", "type"))
                elif tmode == "field":
                    rtype = gtext_deep(ref, rcfg.get("type_field", ""))
                else:
                    rtype = None
                if tmode != "none" and (rtype is None or rtype not in rcfg.get("included_types", [])):
                    continue
                idval = gtext_deep(ref, rcfg["id_field"])
                if idval and idval not in seen_r:
                    seen_r.add(idval)
                    (alt_codes if rtype in rcfg.get("alt_types", []) else rel_codes).append(idval)
            for codes_out, wtag in ((rel_codes, rcfg.get("wrapper_tag") or "RELATED_PRODUCTS"),
                                    (alt_codes, "ALTERNATIVE_PRODUCTS")):
                if codes_out:
                    wrap = etree.SubElement(item, wtag)
                    for c in codes_out:
                        etree.SubElement(wrap, rcfg.get("item_tag") or "CODE").text = c

        # parametry - klasifikace podle hodnoty vybraného pole
        pcfg2 = profile["params"]
        marketing_bullets, technical_pairs, size_pairs, packaging_bullets, text_paragraphs = [], [], [], [], []
        if pcfg2["repeat_element"] and pcfg2["fname_field"] and pcfg2["fvalue_field"]:
            for feat in src.xpath(f".//*[local-name()='{pcfg2['repeat_element']}']"):
                cls_val = None
                if pcfg2.get("classifier_field"):
                    if pcfg2.get("classifier_scope") == "parent":
                        parent = feat.getparent()
                        cls_val = gtext(parent, pcfg2["classifier_field"]) if parent is not None else None
                    else:
                        cls_val = gtext(feat, pcfg2["classifier_field"])
                if pcfg2.get("classifier_field"):
                    bucket = pcfg2["value_map"].get(cls_val, "ignore")
                else:  # feed nemá rozlišovací pole (např. Procraft): všechny parametry jsou stejného druhu
                    bucket = pcfg2.get("default_bucket", "ignore")
                fname = gtext(feat, pcfg2["fname_field"])
                fvals = [e.text.strip() for e in feat.xpath(f"./*[local-name()='{pcfg2['fvalue_field']}']") if e.text and e.text.strip()]
                funit = gtext(feat, pcfg2["funit_field"]) if pcfg2["funit_field"] else None
                if bucket == "marketing" and fvals:
                    role = pcfg2.get("marketing_roles", {}).get(fname, guess_marketing_role(fname))
                    if role == "bullets":
                        marketing_bullets.extend(fvals)
                    elif role == "packaging":
                        packaging_bullets.extend(fvals)
                    elif role == "text":
                        text_paragraphs.extend(fvals)
                elif bucket == "packaging" and (fvals or fname):
                    packaging_bullets.extend(fvals if fvals else [fname])
                elif bucket == "technical" and fname and fvals:
                    technical_pairs.append((fname, "; ".join(fvals), funit))
                elif bucket == "size" and fname and fvals:
                    size_pairs.append((fname, "; ".join(fvals), funit))

        desc_bullets = []
        if marketing_bullets:
            n_marketing += len(marketing_bullets)
            text = " • ".join(marketing_bullets)
            if pcfg2["marketing_target"] == "SHORT_DESCRIPTION":
                existing = item.xpath("./*[local-name()='SHORT_DESCRIPTION']")
                if existing:
                    existing[0].text = (existing[0].text or "") + " • " + text
                else:
                    etree.SubElement(item, "SHORT_DESCRIPTION").text = text
            else:
                desc_bullets = list(marketing_bullets)

        if technical_pairs:
            n_technical += len(technical_pairs)
            params_el = etree.SubElement(item, "INFORMATION_PARAMETERS")
            for fname, fval, funit in technical_pairs:
                p = etree.SubElement(params_el, "INFORMATION_PARAMETER")
                etree.SubElement(p, "NAME").text = fname
                etree.SubElement(p, "VALUE").text = f"{fval} {funit}".strip() if funit else fval

        if size_pairs:
            n_size += len(size_pairs)
            params_el = etree.SubElement(item, "PARAMETERS")
            for fname, fval, funit in size_pairs:
                p = etree.SubElement(params_el, "PARAMETER")
                etree.SubElement(p, "NAME").text = fname
                etree.SubElement(p, "VALUE").text = f"{fval} {funit}".strip() if funit else fval

        # hmotnost/rozměry zapsat i jako informační parametry (bez duplicit s parametry z feedu)
        if measure_vals and measures_resolved[0]:
            mcfg = measures_resolved[0]
            to_add = [k for k in MEASURE_KEYS if k in measure_vals and (mcfg.get(k) or {}).get("as_param")]
            if to_add:
                info_el = item.find("INFORMATION_PARAMETERS")
                created = info_el is None
                if created:
                    info_el = etree.SubElement(item, "INFORMATION_PARAMETERS")
                have = {(p.findtext("NAME") or "").strip().casefold() for p in info_el.findall("INFORMATION_PARAMETER")}
                n_added = 0
                for k in to_add:
                    label = (mcfg[k].get("label") or MEASURE_LABELS[k]).strip()
                    srcname = measure_vals[k].get("name")
                    if label.casefold() in have or (srcname and srcname.strip().casefold() in have):
                        continue
                    p = etree.SubElement(info_el, "INFORMATION_PARAMETER")
                    etree.SubElement(p, "NAME").text = label
                    etree.SubElement(p, "VALUE").text = f"{fmt_measure(k, measure_vals[k]['value']).replace('.', ',')} {MEASURE_UNIT[k]}"
                    have.add(label.casefold())
                    n_added += 1
                if created and n_added == 0:
                    item.remove(info_el)
                n_measure_params += n_added

        # DESCRIPTION: popis + odrážky + (úplně na konci) obsah balení, s kontrolou duplicit
        dcfg = profile.get("description_format", {})
        desc_el = item.xpath("./*[local-name()='DESCRIPTION']")
        raw_desc = desc_el[0].text if desc_el else ""
        if dcfg.get("enabled") or desc_bullets or packaging_bullets or text_paragraphs:
            new_desc = format_description_html(raw_desc, dcfg, desc_bullets, packaging_bullets, text_paragraphs)
            if new_desc:
                if desc_el:
                    desc_el[0].text = new_desc
                else:
                    etree.SubElement(item, "DESCRIPTION").text = new_desc

        etree.SubElement(item, "VISIBILITY").text = profile["visibility_default"]

    rcfg_post = profile.get("references", {})
    if rcfg_post.get("enabled"):
        out_codes = {gtext(i, "CODE") for i in shop.iterchildren("SHOPITEM")}
        n_rel = n_dropped = 0
        for item in shop.iterchildren("SHOPITEM"):
            for wtag in {rcfg_post.get("wrapper_tag") or "RELATED_PRODUCTS", "ALTERNATIVE_PRODUCTS"}:
                for wrap in item.findall(wtag):
                    for c in list(wrap):
                        if rcfg_post.get("only_existing") and (c.text or "") not in out_codes:
                            wrap.remove(c)
                            n_dropped += 1
                        else:
                            n_rel += 1
                    if len(wrap) == 0:
                        item.remove(wrap)
        log.append(f"Související/alternativní produkty: {n_rel} odkazů zapsáno"
                   + (f", {n_dropped} vynecháno (kód není v tomto feedu)." if n_dropped else "."))
    if n_price_missing:
        log.append(f"⚠️ {n_price_missing} produktů nemá dohledatelnou cenu.")
    if n_img:
        log.append(f"Nalezeno {n_img} obrázkových položek.")
    if n_video:
        log.append(f"🎥 {n_video} videí zapsáno do <{(profile.get('videos') or {}).get('wrapper_tag') or 'RELATED_VIDEOS'}>.")
    if n_video_skipped:
        log.append(f"⚠️ {n_video_skipped} video odkazů přeskočeno - nejsou z YouTube (v režimu 'kód YouTube') nebo nemají celou URL.")
    if n_files:
        log.append(f"📎 {n_files} souborů ke stažení zapsáno do <{(profile.get('files') or {}).get('wrapper_tag') or 'RELATED_FILES'}>.")
    if n_files_rel:
        log.append(f"⚠️ {n_files_rel} souborů bez veřejné adresy přeskočeno - doplň v kroku 6 URL složky, kde soubory leží.")
    if n_marketing:
        log.append(f"{n_marketing} marketingových textů zapsáno do popisu.")
    if n_technical:
        log.append(f"{n_technical} technických parametrů do <INFORMATION_PARAMETERS>.")
    if n_size:
        log.append(f"{n_size} velikostních parametrů do <PARAMETERS>.")
    if measures_resolved[0]:
        cfgd = [k for k in MEASURE_KEYS if (measures_resolved[0].get(k) or {}).get("mode") in ("tag", "param")]
        if cfgd:
            total = len(shop.findall("SHOPITEM"))
            log.append("📏 Hmotnost a rozměry nalezeny u: " + ", ".join(f"{MEASURE_LABELS[k]} {measure_found[k]}/{total}" for k in cfgd)
                       + (f"; {n_measure_params} hodnot doplněno i do INFORMATION_PARAMETERS." if n_measure_params else "."))
    if n_av_rule:
        log.append(f"📦 Pravidla dostupnosti podle dodavatele použita u {n_av_rule} produktů.")
    apply_text_tools(shop, profile)
    return shop, log


def apply_name_affixes(shop_root, prefix, suffix):
    if not prefix and not suffix:
        return shop_root
    for item in shop_root.xpath("./*[local-name()='SHOPITEM']"):
        name_el = item.xpath("./*[local-name()='NAME']")
        if name_el and name_el[0].text:
            parts = [p for p in [(prefix or "").strip(), name_el[0].text.strip(), (suffix or "").strip()] if p]
            name_el[0].text = " ".join(parts)
    return shop_root


OUT_OF_STOCK_OPTIONS = [
    "2-3 dny",
    "Obvykle do 7 dní",
    "Produkt již není v prodeji",
    "Předprodej",
    "Na dotaz",
    "Momentálně nedostupné",
    "Objednáno",
    "na objednávku",
]  # předdefinované a vlastní dostupnosti na e-shopu naradibartos.cz (seznam z Shoptet API)


def norm_av_value(v):
    v = (v or "").strip().lower()
    try:
        f = float(v.replace(",", "."))
        return f"{f:g}"
    except ValueError:
        return v


def availability_rule_for(raw_value, rules):
    """Pravidlo dostupnosti pro hodnotu ze zdrojového pole dodavatele (např. availability = 1/0).
    rules = {"source": tag, "map": [{"value": "1", "negative": "1"|"0"|"", "out_of_stock": text}], "default": {...}}"""
    if not rules or not rules.get("source"):
        return None
    key = norm_av_value(raw_value)
    for r in rules.get("map") or []:
        if norm_av_value(r.get("value")) == key:
            return r
    d = rules.get("default")
    return d if d and (d.get("negative") or d.get("out_of_stock")) else None


def feed_value_counts(root, profile, source, limit=40):
    """Různé hodnoty zdrojového pole a jejich počty (pro nastavení pravidel dostupnosti)."""
    counts = {}
    for it in product_items(root, profile):
        v = (gtext_deep(it, source) or "").strip()
        counts[v] = counts.get(v, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: -x[1])[:limit])


def apply_availability(shop_root, cfg):
    """Hromadně nastaví text dostupnosti skladem/nedostupné pro všechny produkty."""
    if not cfg or not (cfg.get("enabled") or cfg.get("negative_amount")):
        return shop_root
    keep_rules = bool((cfg.get("rules") or {}).get("source"))  # hodnoty podle pravidel dodavatele se nepřepisují
    in_stock = (cfg.get("in_stock") or "").strip() if cfg.get("enabled") else ""
    out_of_stock = (cfg.get("out_of_stock") or "").strip() if cfg.get("enabled") else ""
    for item in shop_root.xpath("./*[local-name()='SHOPITEM']"):
        if cfg.get("negative_amount"):
            # Shoptet (export z e-shopu): NEGATIVE_AMOUNT je přímo pod SHOPITEM, 1 = nákup do mínusu povolen
            el = item.xpath("./*[local-name()='NEGATIVE_AMOUNT']")
            if not (el and keep_rules):
                (el[0] if el else etree.SubElement(item, "NEGATIVE_AMOUNT")).text = "1"
        if in_stock:
            el = item.xpath("./*[local-name()='AVAILABILITY_IN_STOCK']")
            (el[0] if el else etree.SubElement(item, "AVAILABILITY_IN_STOCK")).text = in_stock
        if out_of_stock:
            el = item.xpath("./*[local-name()='AVAILABILITY_OUT_OF_STOCK']")
            if not (el and keep_rules):
                (el[0] if el else etree.SubElement(item, "AVAILABILITY_OUT_OF_STOCK")).text = out_of_stock
    return shop_root


def best_net_for_gross(gross, vat_percent):
    """Cena BEZ DPH na max. 2 desetinná místa, jejíž cena s DPH (po Shoptetově přičtení) je
    nejblíž cílové částce 'gross'. Zkouší i sousední haléře, protože prosté zaokrouhlení
    G/(1+DPH) na 2 místa občas vyjde o 0,01 vedle."""
    f = 1 + vat_percent / 100.0
    base = round(gross / f, 2)
    cands = [round(base + d / 100.0, 2) for d in (-1, 0, 1)]
    return min(cands, key=lambda n: (abs(round(n * f, 2) - gross), abs(n * f - gross)))


def apply_price_precision(shop_root, mode):
    """Finální průchod při exportu: PRICE a STANDARD_PRICE mají nejvýš 2 desetinná místa
    ('2dp'), nebo se zaokrouhlí na celá čísla ('int')."""
    for item in shop_root.xpath("./*[local-name()='SHOPITEM']"):
        for tag in ("PRICE", "STANDARD_PRICE"):
            el = item.xpath(f"./*[local-name()='{tag}']")
            if el and el[0].text:
                v = parse_price(el[0].text)
                if v is None:
                    continue
                el[0].text = str(int(v + 0.5)) if mode == "int" else f"{v:.2f}"
    return shop_root


def apply_price_adjustment(shop_root, cfg):
    """Hromadná úprava ceny.
    Cílem je vždy CELÉ číslo jako výsledná zobrazená cena v Shoptetu. Shoptet si k <PRICE>
    DPH podle <VAT> vždy dopočítává sám (bere <PRICE> jako cenu bez DPH), takže nejde do
    <PRICE> poslat rovnou kulatou cenu s DPH - to by Shoptet vzal jako základ a k tomu
    ještě připočetl DPH podruhé. Proto se to počítá "pozpátku": nejdřív se spočte cílová
    KULATÁ cena s DPH (podle toho, jestli zdrojová cena z feedu už DPH obsahovala, nebo ne),
    a do <PRICE> (resp. <STANDARD_PRICE>) se zapíše taková cena BEZ DPH, aby po Shoptetově
    vlastním přičtení DPH vyšla přesně ta kulatá částka.
    Čistá funkce na hotovém stromu, takže funguje nezávisle na tom, odkud cena původně přišla."""
    if not cfg or not cfg.get("enabled"):
        return shop_root
    discount = cfg.get("discount_percent") or 0
    source_mode = cfg.get("source_mode", "net")  # "net" = zdrojová cena bez DPH, "gross" = zdrojová cena s DPH (např. z ceníku)
    try:
        vat = float(str(cfg.get("vat_percent", "21")).replace(",", "."))
    except (TypeError, ValueError):
        vat = 0
    for item in shop_root.xpath("./*[local-name()='SHOPITEM']"):
        price_el = item.xpath("./*[local-name()='PRICE']")
        if not price_el or not price_el[0].text:
            continue
        p = parse_price(price_el[0].text)
        if p is None:
            continue

        # cílová (kulatá) zobrazená cena s DPH
        target_list = round(p) if source_mode == "gross" else round(p * (1 + vat / 100.0))
        target_final = round(target_list * (1 - discount / 100.0)) if discount else target_list

        # zapisujeme cenu BEZ DPH (max. 2 desetinná místa - víc validátor Shoptetu nepustí), vybranou
        # tak, aby po Shoptetově přičtení DPH vyšla cena co nejblíž cílové kulaté částce
        fed_list = best_net_for_gross(target_list, vat)
        fed_final = best_net_for_gross(target_final, vat)

        def fmt(v):
            return f"{v:.2f}"

        price_el[0].text = fmt(fed_final)
        if discount:
            std_el = item.xpath("./*[local-name()='STANDARD_PRICE']")
            if std_el:
                std_el[0].text = fmt(fed_list)
            else:
                etree.SubElement(item, "STANDARD_PRICE").text = fmt(fed_list)
        vat_el = item.xpath("./*[local-name()='VAT']")
        if vat_el:
            vat_el[0].text = str(cfg.get("vat_percent", "21"))
        else:
            etree.SubElement(item, "VAT").text = str(cfg.get("vat_percent", "21"))
    return shop_root


def apply_overrides(shop_root, overrides):
    """Ruční opravy z kroku 7 - aplikují se navrch čerstvě vygenerovaného stromu,
    takže přežijí návrat na dřívější krok a přepočítání."""
    if not overrides:
        return shop_root
    for item in shop_root.xpath("./*[local-name()='SHOPITEM']"):
        code = gtext(item, "CODE") or ""
        for tag, value in overrides.get(code, {}).items():
            if tag == "CATEGORY":
                cats_el = item.xpath("./*[local-name()='CATEGORIES']")
                if not cats_el:
                    cats_el = [etree.SubElement(item, "CATEGORIES")]
                etree.SubElement(cats_el[0], "CATEGORY").text = value
                continue
            existing = item.xpath(f"./*[local-name()='{tag}']")
            if existing:
                existing[0].text = value
            else:
                etree.SubElement(item, tag).text = value
    return shop_root


def assign_doc_order(root):
    return {el: i for i, el in enumerate(root.iter())}


def validate_shop(shop_root):
    order = assign_doc_order(shop_root)
    issues = []
    for item in shop_root.xpath("./*[local-name()='SHOPITEM']"):
        code = gtext(item, "CODE") or "(bez kódu)"
        name = gtext(item, "NAME") or "(bez názvu)"
        pos = order.get(item, 0)

        def missing(tag, mandatory, message):
            issues.append({"tag": tag, "mandatory": mandatory, "code": code, "name": name, "item": item,
                            "doc_pos": pos, "message": message})

        if not gtext(item, "CODE"):
            missing("CODE", True, "Chybí povinný CODE.")
        if not gtext(item, "NAME"):
            missing("NAME", True, "Chybí povinný NAME.")
        if not gtext(item, "PRICE"):
            missing("PRICE", True, "Chybí povinná cena PRICE.")
        else:
            try:
                float(gtext(item, "PRICE"))
            except ValueError:
                missing("PRICE", True, f"Cena PRICE '{gtext(item, 'PRICE')}' není číslo.")
        if not gtext(item, "CURRENCY"):
            missing("CURRENCY", True, "Chybí povinná měna CURRENCY.")
        if not item.xpath("./*[local-name()='CATEGORIES']/*[local-name()='CATEGORY']"):
            missing("CATEGORY", True, "Produkt nemá žádnou kategorii.")
        if not gtext(item, "MANUFACTURER"):
            missing("MANUFACTURER", False, "Doporučeno vyplnit výrobce.")
        if not gtext(item, "EAN"):
            missing("EAN", False, "Doporučeno vyplnit EAN.")
        if not item.xpath("./*[local-name()='IMAGES']/*[local-name()='IMAGE']"):
            missing("IMAGES", False, "Produkt nemá žádný obrázek.")
        else:
            for img in item.xpath("./*[local-name()='IMAGES']/*[local-name()='IMAGE']"):
                txt = (img.text or "").strip()
                if txt and not txt.lower().startswith(("http://", "https://")):
                    issues.append({"tag": "IMAGE_URL", "mandatory": True, "code": code, "name": name, "item": item,
                                   "doc_pos": order.get(img, pos), "message": f"IMAGE '{txt}' není platná URL."})
        if not gtext(item, "VISIBILITY"):
            missing("VISIBILITY", False, "Chybí VISIBILITY.")
    issues.sort(key=lambda x: (not x["mandatory"], -x["doc_pos"]))
    return issues


def read_table_file(uploaded_file):
    """Přečte Excel/CSV do (header, rows) - header je list názvů sloupců (nebo indexy jako
    text, pokud soubor hlavičku nemá), rows je list řádků (list hodnot jako string)."""
    name = uploaded_file.name.lower()
    data = uploaded_file.read()
    rows = []
    if name.endswith(".csv"):
        import csv as csv_mod
        import io as io_mod
        text = data.decode("utf-8", errors="ignore")
        for row in csv_mod.reader(io_mod.StringIO(text)):
            rows.append([c.strip() for c in row])
    elif name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        import io as io_mod
        wb = openpyxl.load_workbook(io_mod.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        for row in ws.iter_rows(values_only=True):
            rows.append(["" if c is None else str(c).strip() for c in row])
    if not rows:
        return [], []
    header = rows[0]
    return header, rows[1:]


def normalize_id(v):
    v = str(v).strip()
    if v.endswith(".0") and v[:-2].replace("-", "").isdigit():
        v = v[:-2]
    return v


def read_all_columns(uploaded_file):
    """Přečte nahraný soubor do slovníku {název_listu: list sloupců}, každý sloupec = list hodnot (str).
    Excel se čte bez read_only (ten umí useknout řádky podle chybné dimenze listu)."""
    import io as io_mod
    name = uploaded_file.name.lower()
    data = uploaded_file.getvalue() if hasattr(uploaded_file, "getvalue") else uploaded_file.read()

    def cell_str(c):
        if c is None:
            return ""
        if isinstance(c, float) and c.is_integer():
            return str(int(c))
        return str(c)

    sheets = {}
    if name.endswith(".txt"):
        text = data.decode("utf-8-sig", errors="ignore")
        vals = [p for p in re.split(r"[\r\n,;\t]+", text)]
        sheets["TXT"] = [vals]
    elif name.endswith(".csv"):
        import csv as csv_mod
        text = data.decode("utf-8-sig", errors="ignore")
        try:
            dialect = csv_mod.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except Exception:
            dialect = csv_mod.excel
        rows = list(csv_mod.reader(io_mod.StringIO(text), dialect))
        w = max((len(r) for r in rows), default=0)
        sheets["CSV"] = [[(r[i] if i < len(r) else "") for r in rows] for i in range(w)]
    elif name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io_mod.BytesIO(data), data_only=True)
        for ws in wb.worksheets:
            rows = [[cell_str(c) for c in row] for row in ws.iter_rows(values_only=True)]
            w = max((len(r) for r in rows), default=0)
            if w:
                sheets[ws.title] = [[(r[i] if i < len(r) else "") for r in rows] for i in range(w)]
    elif name.endswith(".xls"):
        df = pd.read_excel(io_mod.BytesIO(data), header=None, dtype=str)
        sheets["List1"] = [df[c].fillna("").tolist() for c in df.columns]
    return sheets


def norm_code(v, loose=False):
    """Normalizace kódu pro porovnání. Přísná: ořez mezer (vč. nbsp), '.0' u čísel, velká písmena.
    Volná: navíc bez oddělovačů (mezera . - _ /) a bez úvodních nul (Excel je u čísel ztrácí)."""
    s = str(v if v is not None else "")
    s = s.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "").strip()
    s = re.sub(r"^(\d+)\.0+$", r"\1", s)
    s = s.upper()
    if loose:
        s = re.sub(r"[\s.\-_/]+", "", s).lstrip("0")
    return s


def match_codes(upload_values, feed_pairs):
    """upload_values: list hodnot z Excelu. feed_pairs: list (hodnota_pole_ve_feedu, CODE).
    Vrací (set CODE, počet přesných, počet volných, list nespárovaných hodnot)."""
    strict = {}
    loose = {}
    for val, code in feed_pairs:
        if not val:
            continue
        strict.setdefault(norm_code(val), set()).add(code)
        loose.setdefault(norm_code(val, True), set()).add(code)
    matched, n_strict, n_loose, unmatched = set(), 0, 0, []
    seen = set()
    for v in upload_values:
        k = norm_code(v)
        if not k or k in seen:
            continue
        seen.add(k)
        if k in strict:
            matched |= strict[k]
            n_strict += 1
            continue
        lk = norm_code(v, True)
        if lk and lk in loose:
            matched |= loose[lk]
            n_loose += 1
        else:
            unmatched.append(str(v).strip())
    return matched, n_strict, n_loose, unmatched


def shop_to_bytes(shop_root):
    return etree.tostring(shop_root, xml_declaration=True, encoding="utf-8", pretty_print=True)


# =============================================================================
# NOVÉ: SESTAVENÍ FEEDU, STAHOVÁNÍ Z URL, ÚLOHY PRO AUTOMATICKÝ BĚH
# (nic z toho nepotřebuje Streamlit - používá to aplikace i run_feed.py)
# =============================================================================
JOB_VERSION = 1


def slugify(text):
    """'Bosch – ceník 2026' -> 'bosch_cenik_2026' (bez diakritiky, vhodné do názvu souboru)."""
    s = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()


def codes_in_feed(root, profile):
    """Množina kódů produktů ve zdrojovém feedu (podle mapování CODE v profilu)."""
    if root is None:
        return set()
    if detect_feed_type(root) == "shoptet":
        return {(gtext(it, "CODE") or "") for it in root.xpath("./*[local-name()='SHOPITEM']")}
    item_tag = profile.get("item_tag")
    code_src = profile.get("fields", {}).get("CODE", {}).get("source")
    if not item_tag or not code_src:
        return set()
    return {(gtext_deep(s, code_src) or "") for s in root.xpath(f"//*[local-name()='{item_tag}']")}


# ---- filtr podle stromu kategorií dodavatele -------------------------------------
CATEGORY_SEPARATORS = [" > ", ">", " / ", "/", " | ", "|", " - ", ";", ","]


def product_items(root, profile):
    if root is None:
        return []
    if detect_feed_type(root) == "shoptet":
        return root.xpath("./*[local-name()='SHOPITEM']")
    item_tag = profile.get("item_tag")
    return root.xpath(f"//*[local-name()='{item_tag}']") if item_tag else []


def item_code_of(it, root, profile):
    if detect_feed_type(root) == "shoptet":
        return gtext(it, "CODE") or ""
    return gtext_deep(it, profile.get("fields", {}).get("CODE", {}).get("source")) or ""


def split_category_path(text, sep):
    """'Nářadí > Vrtačky > Aku' -> ('Nářadí','Vrtačky','Aku'). Bez oddělovače je to jeden uzel."""
    text = (text or "").strip()
    if not text:
        return ()
    parts = text.split(sep) if sep else [text]
    return tuple(p.strip() for p in parts if p.strip())


def item_category_paths(it, source, sep):
    """Všechny cesty kategorií jednoho produktu (produkt jich může mít víc)."""
    out = []
    for e in gall_deep(it, source):
        if e.text and e.text.strip():
            p = split_category_path(e.text, sep)
            if p and p not in out:
                out.append(p)
    return out


def detect_category_sep(root, profile, source, sample=300):
    """Odhadne oddělovač úrovní: ten, který se vyskytuje v největším počtu hodnot (jinak '' = ploché kategorie)."""
    vals = []
    for it in product_items(root, profile)[:sample]:
        vals += [e.text.strip() for e in gall_deep(it, source) if e.text and e.text.strip()]
    best, best_n = "", 0
    for sp in CATEGORY_SEPARATORS:
        if sp in ("/", "|", " - ", ";", ","):
            continue  # tyhle se běžně vyskytují i v názvu ploché kategorie ('Pily, řezačky') - jen ruční volba
        n = sum(1 for v in vals if sp in v)
        if n > best_n and n >= max(1, len(vals) // 5):
            best, best_n = sp, n
    return best


def build_category_tree(root, profile, source, sep):
    """Strom kategorií z feedu: {cesta(tuple): počet produktů v ní včetně podkategorií}. Produkt se v každém uzlu
    počítá jednou. Vrací i počet produktů bez kategorie."""
    counts, nocat = {}, 0
    for it in product_items(root, profile):
        paths = item_category_paths(it, source, sep)
        if not paths:
            nocat += 1
            continue
        nodes = set()
        for p in paths:
            for i in range(1, len(p) + 1):
                nodes.add(p[:i])
        for n in nodes:
            counts[n] = counts.get(n, 0) + 1
    return counts, nocat


def category_excluded_codes(root, profile, cfg):
    """Kódy produktů, které se kvůli vyřazeným kategoriím nemají exportovat. Vyřazení uzlu platí i pro všechny jeho
    podkategorie. Produkt ve více kategoriích se vyřadí jen tehdy, když jsou vyřazené všechny jeho kategorie.
    Produkty bez kategorie se nevyřazují. Platí i pro NOVÉ produkty, které dodavatel přidá později."""
    if not cfg or not cfg.get("source") or not cfg.get("excluded"):
        return set()
    sep = cfg.get("sep", "")
    excl = [tuple(x) for x in cfg["excluded"]]
    out = set()
    for it in product_items(root, profile):
        paths = item_category_paths(it, cfg["source"], sep)
        if paths and all(any(p[:len(e)] == e for e in excl) for p in paths):
            out.add(item_code_of(it, root, profile))
    out.discard("")
    return out


def effective_price_adjust(profile):
    """Nastavení přepočtu ceny; zdrojová cena (s/bez DPH) a sazba DPH se berou ze sekce Cena (krok 3),
    pokud je tam nastavená, jinak z přepočtu samotného (profily ze starších verzí)."""
    pa = dict(profile.get("price_adjust") or {})
    pc = profile.get("price") or {}
    if pc.get("vat_mode") in ("net", "gross"):
        pa["source_mode"] = pc["vat_mode"]
    if pc.get("vat_percent"):
        pa["vat_percent"] = pc["vat_percent"]
    return pa


def build_shop(root, profile, external_prices=None, excluded_codes=None, overrides=None, included_codes=None,
               category_filter=None):
    """Celá převodní pipeline: zdrojový strom + profil -> (strom <SHOP>, log).
    Pořadí kroků je stejné jako dřív v compute_shop(). included_codes (pokud není None) = zpracovat
    jen tyto kódy, ostatní se vyřadí (nové produkty ve feedu se tak nezakládají)."""
    external_prices = external_prices or {}
    excluded = set(excluded_codes or ())
    excluded |= category_excluded_codes(root, profile, category_filter)
    if included_codes is not None:
        excluded |= codes_in_feed(root, profile) - set(included_codes)
    if detect_feed_type(root) == "shoptet":
        shop = deepcopy(root)
        for it in shop.xpath("./*[local-name()='SHOPITEM']"):
            if (gtext(it, "CODE") or "") in excluded:
                shop.remove(it)
        log = ["Feed byl už ve formátu Shoptet, načten beze změny."]
    else:
        shop, log = apply_profile(root, profile, external_prices, excluded)
    shop = apply_name_affixes(shop, profile.get("name_prefix", ""), profile.get("name_suffix", ""))
    shop = apply_price_adjustment(shop, effective_price_adjust(profile))
    shop = apply_availability(shop, profile.get("availability", {}))
    shop = apply_overrides(shop, overrides or {})
    shop = apply_price_precision(shop, profile.get("price_precision", "2dp"))
    return shop, log


def selection_to_args(selection):
    """Výběr produktů z úlohy -> (excluded_codes, included_codes pro build_shop)."""
    sel = selection or {"mode": "all"}
    codes = set(sel.get("codes") or [])
    if sel.get("mode") == "exclude":
        return codes, None
    if sel.get("mode") == "include_only":
        return set(), codes
    return set(), None


def drop_invalid_items(shop_root):
    """Vyřadí produkty s povinnou chybou (do Shoptetu nemají jít rozbité záznamy).
    Vrací (počet vyřazených, seznam (kód, důvod) pro report)."""
    dropped = []
    seen = set()
    for issue in validate_shop(shop_root):
        if not issue["mandatory"]:
            continue
        item = issue["item"]
        if item in seen:
            continue
        seen.add(item)
        parent = item.getparent()
        if parent is not None:
            parent.remove(item)
        dropped.append((issue["code"], issue["message"]))
    return len(dropped), dropped


# ---- tabulky (ceník) z bajtů ------------------------------------------------
class MemFile:
    """Minimální náhrada nahraného souboru (name + read/getvalue) pro funkce, co čekají Streamlit upload."""

    def __init__(self, name, data):
        self.name = name
        self._data = data

    def read(self):
        return self._data

    def getvalue(self):
        return self._data


def read_table_bytes(name, data):
    """(header, rows) z CSV/Excelu v paměti. CSV se čte s rozpoznáním oddělovače (středník z českého Excelu)."""
    sheets = read_all_columns(MemFile(name, data))
    if not sheets:
        return [], []
    cols = next(iter(sheets.values()))
    if not cols or not cols[0]:
        return [], []
    header = [(c[0] if c else "").strip() for c in cols]
    n = len(cols[0])
    rows = [[(col[i] if i < len(col) else "").strip() for col in cols] for i in range(1, n)]
    return header, rows


def price_map_from_table(header, rows, id_col, price_col):
    """Stejná logika jako tlačítko 'Načíst ceník' v aplikaci: {normalizované ID: cena jako text}."""
    price_map = {}
    for row in rows:
        if id_col < len(row) and price_col < len(row) and row[id_col]:
            price_map[normalize_id(row[id_col])] = row[price_col].replace(" ", "").replace(" ", "").replace(",", ".")
    return price_map


def find_column(header, wanted):
    """Index sloupce podle názvu v hlavičce (bez ohledu na velikost písmen a okrajové mezery)."""
    w = str(wanted).strip().lower()
    for i, h in enumerate(header):
        if str(h).strip().lower() == w:
            return i
    raise RuntimeError(f"V ceníku není sloupec '{wanted}'. Dostupné sloupce: {', '.join(h for h in header if h)}")


# ---- tajné údaje a stahování -----------------------------------------------
def get_secret(name, env=None):
    """Hodnota z proměnné prostředí, nebo z JSON v ALL_SECRETS (GitHub Actions: toJSON(secrets))."""
    env = os.environ if env is None else env
    val = env.get(name)
    if val not in (None, ""):
        return val
    blob = env.get("ALL_SECRETS")
    if blob:
        try:
            val = json.loads(blob).get(name)
        except (ValueError, AttributeError):
            val = None
        if val not in (None, ""):
            return val
    return None


def secret_names(job):
    """Názvy secretů, které úloha potřebuje (aby je šlo vypsat uživateli i zkontrolovat před během)."""
    names = set()

    def scan(spec):
        for k, v in (spec or {}).items():
            if k.endswith("_env") and v:
                names.add(v)

    src = job.get("source") or {}
    scan({"url_env": src.get("url_env")})
    scan(src.get("auth"))
    ps = job.get("price_source") or {}
    scan({"url_env": ps.get("url_env")})
    scan(ps.get("auth"))
    return sorted(names)


def resolve_auth(spec, env=None):
    """Popis přihlášení s názvy secretů -> konkrétní hodnoty. Přímo zadané hodnoty (user, password, value)
    mají přednost - používá je aplikace při interaktivním stahování."""
    spec = dict(spec or {"type": "none"})
    for key in ("user", "password", "value"):
        ref = spec.get(key + "_env")
        if ref and not spec.get(key):
            val = get_secret(ref, env)
            if val is None:
                raise RuntimeError(f"Chybí secret '{ref}' (přihlašovací údaj pro stažení feedu).")
            spec[key] = val
    return spec


class FeedFetchError(RuntimeError):
    pass


def looks_like_html(data):
    head = data[:400].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


def unpack_payload(data):
    """Rozbalí gzip a ZIP s jedním souborem. Excel (.xlsx je také ZIP) nechá být."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    elif data[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            if "[Content_Types].xml" not in names:
                if len(names) != 1:
                    raise FeedFetchError(f"Archiv ZIP obsahuje {len(names)} souborů, čekal jsem jeden.")
                data = zf.read(names[0])
    return data


def fetch_url(url, auth=None, timeout=(15, 180), max_bytes=500 * 1024 * 1024):
    """Stáhne feed z URL a vrátí bajty. auth: {"type": none|basic|header|form, ...} s konkrétními hodnotami.
    Chybové hlášky záměrně neobsahují URL ani údaje (v logu by mohl být token)."""
    import requests
    auth = auth or {"type": "none"}
    atype = auth.get("type", "none")
    if not url or not str(url).lower().startswith(("http://", "https://")):
        raise FeedFetchError("URL feedu musí začínat http:// nebo https://.")
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (compatible; feed-converter/1.0)"
    kwargs = {}
    try:
        if atype == "basic":
            kwargs["auth"] = (auth.get("user", ""), auth.get("password", ""))
        elif atype == "header":
            s.headers[auth.get("header_name") or "Authorization"] = auth.get("value", "")
        elif atype == "form":
            if not auth.get("login_url"):
                raise FeedFetchError("Chybí URL přihlašovacího formuláře.")
            data = dict(auth.get("extra_fields") or {})
            data[auth.get("user_field") or "username"] = auth.get("user", "")
            data[auth.get("password_field") or "password"] = auth.get("password", "")
            lr = s.post(auth["login_url"], data=data, timeout=timeout, allow_redirects=True)
            lr.raise_for_status()
        r = s.get(url, timeout=timeout, stream=True, **kwargs)
        r.raise_for_status()
        chunks, size = [], 0
        for chunk in r.iter_content(1024 * 256):
            size += len(chunk)
            if size > max_bytes:
                raise FeedFetchError("Feed je větší než povolených 500 MB.")
            chunks.append(chunk)
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        hint = " - zkontroluj přihlášení." if code in (401, 403) else "."
        raise FeedFetchError(f"Server odpověděl chybou {code}{hint}") from None
    except requests.RequestException as e:
        raise FeedFetchError(f"Stažení se nepovedlo ({type(e).__name__}).") from None
    data = unpack_payload(b"".join(chunks))
    if not data.strip():
        raise FeedFetchError("Server vrátil prázdnou odpověď.")
    if looks_like_html(data):
        raise FeedFetchError("Server vrátil webovou stránku (HTML) místo feedu - nejspíš přihlášení nebo špatná URL.")
    return data


def fetch_source(spec, env=None):
    """Zdroj z úlohy ({"type": "url"|"file", ...}) -> bajty."""
    stype = (spec or {}).get("type", "url")
    if stype == "file":
        with open(spec["path"], "rb") as f:
            return unpack_payload(f.read())
    url = spec.get("url") or ""
    if spec.get("url_env"):
        url = get_secret(spec["url_env"], env)
        if not url:
            raise RuntimeError(f"Chybí secret '{spec['url_env']}' (URL feedu).")
    return fetch_url(url, resolve_auth(spec.get("auth"), env))


def load_price_map(spec, env=None):
    """Ceník z úlohy -> {ID: cena}. spec: zdroj (viz fetch_source) + format (csv|xlsx|xlsm|xls),
    id_column a price_column (názvy sloupců v hlavičce)."""
    data = fetch_source(spec, env)
    fmt = (spec.get("format") or "csv").lower().lstrip(".")
    header, rows = read_table_bytes(f"cenik.{fmt}", data)
    if not header:
        raise RuntimeError("Ceník je prázdný nebo ho nejde přečíst.")
    return price_map_from_table(header, rows, find_column(header, spec["id_column"]),
                                find_column(header, spec["price_column"]))
