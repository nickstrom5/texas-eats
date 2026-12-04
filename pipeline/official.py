"""Official records for Texas -> one table of licensed / inspected food and drink businesses.

Sources (see playbook/12-sources.md):
- "liq": Texas Alcoholic Beverage Commission, "TABC License Information" (data.texas.gov 7hf9-qc9f, daily): every primary license,
         statewide, with its type, status, trade name, owner, address and subordinate flags (FB = Food and Beverage Certificate,
         BP = brewpub, LH = late hours). Only businesses with an alcohol license, and no coordinates.
- "aus": Austin Public Health, "Food Establishment Inspection Scores" (data.austintexas.gov ecmv-9xxi, bi-weekly, last 3 years).
- "elp": City of El Paso Department of Public Health, Food Establishment Scores (foodscores.elpasotexas.gov CSV export, last 3 years;
         the city and the county towns it inspects).
- "arl": City of Arlington, "Food Establishments" (opendata.arlingtontx.gov, ArcGIS; latest inspection per establishment).

load() returns: jur, lic (our id), name, keys (name keys), addr, city, zip, num, street, lat, lon, kind, active.
kind: restaurant | bar | brewery | retail | venue | food | other.
"""
import os, re, json, hashlib
import numpy as np, pandas as pd
from common import norm_name, RAW, name_sim, _stems, GENERIC, canon_city

OFF = os.path.join(RAW, "official")
DIRS = {"N": "N", "S": "S", "E": "E", "W": "W", "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W"}
TYPES = set("ST STREET AVE AV AVENUE BLVD BOULEVARD RD ROAD DR DRIVE LN LANE CT COURT PL PLACE PKWY PARKWAY TER TRL TRAIL WAY HWY CIR "
            "CIRCLE PLZ SQ MALL BND PASS XING RUN ROW WALK RDG LOOP FWY FREEWAY EXPY EXPRESSWAY".split())


def road(a):
    """One spelling for numbered roads: 'US HIGHWAY 290' = 'US-290' = 'US 290'; 'STATE HIGHWAY 71' = 'TX-71' = 'SH 71';
    'N INTERSTATE 35' = 'IH 35' = 'I-35'; 'FARM TO MARKET 1960' = 'FM 1960'; 'RANCH ROAD 620' = 'RR 620' = 'RM 620'; 'COUNTY ROAD 5' = 'CR 5'."""
    a = re.sub(r"(\d)\s*&\s*(\d)", r"\1-\2", a.upper())
    a = re.sub(r"\b(US|TX|SH|CR|I|IH|FM|RM|RR)-(\w)", r"\1 \2", a)
    a = re.sub(r"\b(?:INTERSTATE(?: HIGHWAY| HWY)?|IH|I H)\s*(?=\d)", "I ", a)
    a = re.sub(r"\b(?:US|U S)\s+(?:HIGHWAY|HWY)\b", "US", a)
    a = re.sub(r"\b(?:FARM[- ]TO[- ]MARKET(?: ROAD| RD)?|FARM (?:ROAD|RD)|F M)\b", "FM", a)
    a = re.sub(r"\b(?:RANCH[- ]TO[- ]MARKET(?: ROAD| RD)?|RANCH (?:ROAD|RD)|RR|RM)\b(?=\s*\d)", "RM", a)
    a = re.sub(r"\b(?:STATE (?:HIGHWAY|HWY|ROAD|RD)|SH|TEXAS (?:HIGHWAY|HWY|STATE HIGHWAY)|TX (?:HIGHWAY|HWY)|TX)\b(?=\s*\d)", "SH", a)
    a = re.sub(r"\b(?:COUNTY (?:HIGHWAY|HWY|ROAD|RD)|CO RD|CTY (?:HWY|RD)|CR)\b", "CR", a)
    a = re.sub(r"\bHIGHWAY\b", "HWY", a)
    return re.sub(r"\b(US|SH|CR|HWY|FM|RM|I) (\w+)\s*-\s*\w+", r"\1 \2", a)


ORD = {"FIRST": "1ST", "SECOND": "2ND", "THIRD": "3RD", "FOURTH": "4TH", "FIFTH": "5TH", "SIXTH": "6TH", "SEVENTH": "7TH",
       "EIGHTH": "8TH", "NINTH": "9TH", "TENTH": "10TH", "ELEVENTH": "11TH", "TWELFTH": "12TH"}


def street_key(a):
    """'2505 Monroe St' -> ('2505', 'MONROE'); '1000 OSAGE STREET' -> ('1000', 'OSAGE'); 'E Colfax Ave' keeps 'COLFAX'."""
    if not isinstance(a, str):
        return None, None
    a = re.sub(r"[.,#]", " ", road(a))
    m = re.match(r"^\s*(\d+)[A-Z]?(?:\s*-\s*\d+[A-Z]?)?\s+(.*)$", a)
    if not m:
        return None, None
    words = [w for w in m.group(2).split() if w]
    if len(words) > 1 and words[0] in DIRS:
        words = words[1:]
    core = []
    for w in words:
        if w in TYPES and core:
            break
        core.append(w)
    core = [ORD.get(w, w) for w in core]
    return m.group(1), " ".join(core[:3]) or None


def street_compat(a, b):
    """Same street, or one is a whole-word prefix of the other: Boulder's 2025 set sometimes truncates ("1206 CENTAUR" = Centaur Village Dr)."""
    if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
        return False
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def street_nums(a):
    """'157-159 W Main St' -> {'157', '159'}; '2505 Monroe St' -> {'2505'}."""
    if not isinstance(a, str):
        return set()
    a = road(a)
    m = re.match(r"^\s*(\d+)[A-Z]?(?:\s*-\s*(\d+)[A-Z]?)?\s", a.upper() + " ")
    if not m:
        return set()
    lo = int(m.group(1)); hi = int(m.group(2)) if m.group(2) else lo
    if hi < lo:   # "1500-02"
        hi = int(str(lo)[: len(str(lo)) - len(m.group(2))] + m.group(2)) if m.group(2) else lo
    return {str(x) for x in range(lo, hi + 1, 2 if (hi - lo) % 2 == 0 else 1)} if 0 <= hi - lo <= 12 else {str(lo)}


def _names(*vals):
    out = []
    for v in vals:
        if not isinstance(v, str):
            continue
        v = re.sub(r"\s*\((?:MOBILE|MOBILE UNIT|COMMISSARY|CATERING|SPECIAL EVENT|SPEC EVENT|TEMP(?:ORARY)? EVENT|CP|INSIDE [^)]*)\)\s*$", "", v, flags=re.I)
        for part in re.split(r"\s*/\s*|\s+\bdba\b\s+|\s+&\s+(?=[A-Z][a-z])", v, flags=re.I):
            k = norm_name(re.sub(r"\b(?:LLC|INC|CORP|CORPORATION|LTD|CO)\b\.?", "", part, flags=re.I))
            if k and k not in out:
                out.append(k)
    return out



# TABC license types (after the September 2021 consolidation). On-premises types are bars and restaurants serving alcohol; a Food and
# Beverage Certificate (FB) on one says food service is a real part of the business. The rest are stores, makers, distributors,
# carriers, nonprofit events (NT, temporary) and veterans' and private clubs.
TABC_NAME = {"MB": "Mixed Beverage Permit", "BG": "Wine and Beer Retailer's Permit", "BE": "Beer Retailer's On-Premise License",
             "N": "Private Club Registration Permit", "NB": "Private Club Registration Permit", "NE": "Private Club (veterans)",
             "BQ": "Wine and Beer Retailer's Off-Premise Permit", "BF": "Beer Retailer's Off-Premise License", "Q": "Package Store Permit",
             "P": "Package Store Permit", "BW": "Brewer's License", "BN": "Brewer's License (nonresident)", "G": "Winery Permit",
             "D": "Distiller's and Rectifier's Permit"}
TABC_KIND = {"MB": "bar", "BG": "bar", "BE": "bar", "N": "bar", "NB": "bar", "NE": "venue", "BQ": "retail", "BF": "retail", "Q": "retail",
             "P": "retail", "BW": "brewery", "G": "brewery", "D": "brewery"}
ONPREM = ("restaurant", "bar", "brewery")
LIST_DATE = "2026-10-19"   # TABC rows fetched (data.texas.gov rows updated 2026-10-16)


def liq_kind(t):
    """Kind of a license from its shown type name (texas.py passes ltype strings)."""
    for code, name in TABC_NAME.items():
        if t == name or (t or "").startswith(name):
            return TABC_KIND[code] if TABC_KIND[code] != "bar" else "bar"
    return None


def _zip(z):
    z = re.sub(r"\D", "", str(z or ""))
    return z[:5] if len(z) >= 5 else ""


def load_liquor():
    d = pd.read_csv(f"{OFF}/tabc_licenses.csv", dtype=str)
    d = d[d.primary_status.isin(["Active"]) & d.license_type.isin(TABC_KIND)].fillna("")
    # an "Active" row whose expiration is more than a year before the list date is stale (renewals pending stay)
    d = d[~((d.expiration_date != "") & (d.expiration_date < "2025-10-19"))]
    rows = []
    for _, r in d.iterrows():
        num, st = street_key(r.address)
        kind = TABC_KIND[r.license_type]
        fb, bp = r.fb == "1", r.bp == "1"
        if kind == "bar" and fb:
            kind = "restaurant"
        if bp:
            kind = "brewery"
        lid = str(r.license_id).split(".")[0]
        ltype = TABC_NAME[r.license_type] + (" + Food and Beverage Certificate" if fb else "") + (" + Brewpub" if bp else "")
        rows.append({"jur": "liq", "lic": "TABC-" + lid, "name": r.trade_name or r.owner, "dba": r.trade_name or None, "holder": r.owner or None,
                     "keys": _names(r.trade_name, r.owner), "addr": r.address, "city": canon_city(r.city), "zip": _zip(r.zip), "num": num,
                     "street": st, "lat": np.nan, "lon": np.nan, "kind": kind, "active": True, "ltype": ltype, "code": r.license_type,
                     "fb": fb, "bp": bp, "expires": str(r.expiration_date or "")[:10] or None,
                     "since": str(r.original_issue_date or "")[:10] or None, "county": (r.county or "").title() or None,
                     # the Comptroller's mixed beverage reports carry the permit as "MB" + the license id, or the pre-2021 number
                     "permits": [r.license_type + lid] + ([re.sub(r"\s+", "", r.legacy_clp)] if r.legacy_clp else [])})
    return pd.DataFrame(rows)


OTHER = re.compile(r"\((?:MOBILE|MOBILE UNIT|COMMISSARY|CATERING|SPECIAL EVENT|TEMP(?:ORARY)? EVENT)\)|\b(?:SCHOOL|ELEMENTARY|MIDDLE|HIGH SCHOOL|"
                   r"ACADEMY|PRESCHOOL|CHILDCARE|CHILD CARE|DAYCARE|DAY CARE|HOSPITAL|JAIL|DETENTION|FOOD BANK|SENIOR|NURSING|ISD|"
                   r"MOBILE|FOOD TRUCK|CATERING|CATERER|COMMISSARY|CONCESSION)\b", re.I)


def _split_addr(a):
    """'6711 N Interstate 35 Austin, TX 78752-4307' -> ('6711 N Interstate 35', 'Austin'); '2900 MESA, SUITE# F, EL PASO, TX 79902' -> ('2900 MESA', 'El Paso')."""
    a = (a or "").strip()
    m = re.match(r"^(.*?)(?:,\s*([A-Za-z .']+?))?,?\s+TX\s*\d{5}(?:-\d{4})?\s*$", a, re.I)
    if m:
        street, city = m.group(1), m.group(2)
        if not city:   # Austin: "6711 N Interstate 35 Austin, TX" -> city is the last word(s) before the comma
            m2 = re.match(r"^(.*\S)\s+(Austin|Del Valle|Manor|Pflugerville|Sunset Valley|West Lake Hills|Rollingwood|Lakeway|Bee Cave|Cedar Park|Round Rock|Leander|Buda|Kyle|Dripping Springs|Lago Vista|Jonestown|Spicewood|Manchaca|Creedmoor)$", street, re.I)
            if m2:
                street, city = m2.group(1), m2.group(2)
        street = re.split(r",\s*(?:STE|SUITE|UNIT|#|BLDG|SPACE|APT)", street, flags=re.I)[0]
        return street.strip(" ,"), canon_city(city) if city else None
    return a.split(",")[0].strip(), None


def _row(jur, lic, name, addr, city, z, la, lo, kind, active=True, ltype=None):
    num, st = street_key(addr)
    if OTHER.search(name or ""):
        kind = "other"
    return {"jur": jur, "lic": lic, "name": name, "dba": name, "holder": None, "keys": _names(name), "addr": addr, "city": city,
            "zip": _zip(z), "num": num, "street": st, "lat": la, "lon": lo, "kind": kind, "active": active, "ltype": ltype}


def load_austin():
    d = pd.DataFrame(json.load(open(f"{OFF}/austin_inspections.json")))
    rows = []
    for fid, g in d.sort_values("inspection_date").groupby("facility_id"):
        r = g.iloc[-1]
        street, city = _split_addr(r.address)
        la = float(r.lat) if isinstance(r.get("lat"), str) else np.nan
        lo = float(r.lng) if isinstance(r.get("lng"), str) else np.nan
        rows.append(_row("aus", "AUS-" + str(fid), r.restaurant_name, street, city or "Austin", r.zip_code, la, lo, "food",
                         active=g.inspection_date.max() >= "2025-04-01"))
    return pd.DataFrame(rows)


OOB_NAME = re.compile(r"^\s*oob\b|\s-\s*oob\s*$", re.I)   # "OOB - Name", "OOB- Name", "Name - OOB"


def austin_oob_lics(path=None):
    """Austin facilities whose latest record's name carries the city's out-of-business mark ("OOB - ", "OOB- ", "oob - ",
    "OOB - PF - ", ...): not current permits (Nick 2026-12-04). Keyed like load_austin and austin_inspections ("AUS-<facility_id>")."""
    latest = {}
    for r in json.load(open(path or f"{OFF}/austin_inspections.json")):
        k = str(r.get("facility_id"))
        if k not in latest or (r.get("inspection_date") or "") >= (latest[k].get("inspection_date") or ""):
            latest[k] = r
    return sorted("AUS-" + k for k, r in latest.items() if OOB_NAME.search(r.get("restaurant_name") or ""))


def load_elpaso():
    d = pd.read_csv(f"{OFF}/elpaso_scores.csv", dtype=str)
    d["d"] = pd.to_datetime(d.Date, format="%m/%d/%Y").dt.strftime("%Y-%m-%d")
    rows = []
    for pid, g in d.sort_values("d").groupby("Permit ID"):
        r = g.iloc[-1]
        street, _ = _split_addr(r.Address)
        city = canon_city(r.City) if r.City and r.City.upper() != "EL PASO COUNTY" else None
        rows.append(_row("elp", "ELP-" + pid, r["Business Name"], street, city, r["Zip Code"], np.nan, np.nan, "food",
                         active=g.d.max() >= "2025-04-01"))
    return pd.DataFrame(rows)


ARL_KIND = {"Full Service Restaurant": "restaurant", "Fast Food": "restaurant", "Moderate Food Service": "restaurant",
            "Light Food Service": "food", "Bar / Lounge": "bar", "Retail Bakery": "food", "Delicatessen": "food",
            "Coffee Shop": "food", "Kiosk": "food", "Convenience Store": "retail", "Grocery": "retail", "Meat Market": "retail"}


def arl_key(r):
    """Arlington publishes one row per inspection, with no establishment id: an establishment is its name and permit type at its
    address.
    Keying each row by its OBJECTID made every inspection its own place, and a place kept whichever one it matched (QA 2026-11-22:
    321 of 1,125 Arlington places showed an older inspection than the city's latest)."""
    name = " ".join((r.get("FacilityName") or "").upper().split())
    addr = " ".join((r.get("PropertyAddress") or "").upper().split())
    # each permit at an address is inspected on its own: Abram Meat Market's Meat Market, Grocery, Retail Bakery and Fast Food
    typ = " ".join((r.get("EstablishmentType") or "").upper().split())
    return "ARL-" + hashlib.md5(f"{name}|{addr}|{typ}".encode()).hexdigest()[:12]


def _arl_date(r):
    dt = pd.to_datetime(r.get("InspectionDateText"), format="%m/%d/%Y", errors="coerce")
    return dt.strftime("%Y-%m-%d") if dt == dt else ""


def load_arlington(path=None):
    """One row per establishment (name + address), from its latest record."""
    latest = {}
    for r in json.load(open(path or f"{OFF}/arlington_food.json")):
        k = arl_key(r)
        if k not in latest or (_arl_date(r), r["OBJECTID"]) > (_arl_date(latest[k]), latest[k]["OBJECTID"]):
            latest[k] = r
    rows = []
    for k, r in latest.items():
        street = re.split(r",|\s+(?:STE|SUITE|#)\b", r["PropertyAddress"] or "", flags=re.I)[0].strip()
        kind = ARL_KIND.get(r["EstablishmentType"], "other")
        rows.append(_row("arl", k, r["FacilityName"], street, "Arlington", "", r.get("lat") or np.nan,
                         r.get("lon") or np.nan, kind, ltype=r["EstablishmentType"]))
    return pd.DataFrame(rows)


def load():
    df = pd.concat([load_liquor(), load_austin(), load_elpaso(), load_arlington()], ignore_index=True)
    # one business can hold several records (a TABC license and a city inspection): same address and a name in common
    df["biz"] = np.arange(len(df))
    town = df.city.fillna("").str.upper().str.strip()
    for num, g in df[df.num.notna() & df.street.notna()].groupby("num"):
        idx = list(g.index)
        if len(idx) < 2 or len(idx) > 400:
            continue
        for x in range(len(idx)):
            for y in range(x + 1, len(idx)):
                a, b = idx[x], idx[y]
                if not street_compat(df.at[a, "street"], df.at[b, "street"]):
                    continue
                if not ((df.at[a, "zip"] and df.at[a, "zip"] == df.at[b, "zip"]) or (town[a] and town[a] == town[b])):
                    continue
                ka, kb = df.at[a, "keys"], df.at[b, "keys"]
                if not ka or not kb:
                    continue
                # two Arlington permits are two businesses unless their names agree: a shared word alone merged 219 stadium stands
                # at 900 E Randol Mill ("M226 Papa Johns Stand", "M228 Tailgate Grill Stand") into 8
                loose = not (df.at[a, "jur"] == "arl" and df.at[b, "jur"] == "arl")
                if any(name_sim(p, q) >= 85 or (loose and (_stems(p) - GENERIC) & (_stems(q) - GENERIC)) for p in ka for q in kb):
                    old, new = df.at[b, "biz"], df.at[a, "biz"]
                    df.loc[df.biz == old, "biz"] = new
    return df


# ---------------------------------------------------------------- inspections: each city's own score, never recomputed
def austin_inspections():
    """One row per inspection: facility, date, score (0-100 under the Texas Food Establishment Rules), the dataset's own score
    category (90+ Green / 70-89 Yellow / Under 70 Red) and type (Routine / Follow-Up). Oldest first."""
    d = pd.DataFrame(json.load(open(f"{OFF}/austin_inspections.json")))
    out = pd.DataFrame({"lic": "AUS-" + d.facility_id.astype(str), "d": d.inspection_date.str[:10],
                        "score": pd.to_numeric(d.score, errors="coerce"),
                        "band": d.inspectionscorecategory.fillna("").str.strip().str.extract(r"\((\w+)\)")[0],
                        "typ": d.process_description.fillna(""), "iid": pd.to_numeric(d.inspectionid, errors="coerce")})
    out["re"] = out.typ.str.contains("Follow", case=False)
    return out.sort_values(["lic", "d", "re", "iid"]).reset_index(drop=True)


def elpaso_inspections():
    """One row per inspection: permit, date, score (0-100; the city calls 70 or above passing) and type
    (1310 Routine Inspection / 1320 Re-inspection / 1300 Site Assessment). Oldest first."""
    d = pd.read_csv(f"{OFF}/elpaso_scores.csv", dtype=str)
    out = pd.DataFrame({"lic": "ELP-" + d["Permit ID"], "d": pd.to_datetime(d.Date, format="%m/%d/%Y").dt.strftime("%Y-%m-%d"),
                        "score": pd.to_numeric(d.Score, errors="coerce"),
                        "typ": d["Sanitary Code"].fillna("").str.replace(r"^\d+\s+", "", regex=True)})
    out["re"] = out.typ.str.contains("Re-inspection", case=False)
    out["band"] = None
    return out.sort_values(["lic", "d", "re"]).reset_index(drop=True)


ARL_CLOSED, ARL_REOPENED = "Closed by COA", "Reopened by COA"   # the city's own words (COA: the City of Arlington)


def arlington_inspections(path=None):
    """One row per inspection, keyed by establishment (arl_key): score, the city's letter grade (A 91-100, B 81-90, C 71-80, F below
    70 per the city), inspection type and the city's result ("Attempt": Pass without Followup / Pass with Followup / Closed by COA /
    Reopened by COA ...). A closure's 0 is the closure, not a score: it has no score here, and the closure and a reopening are kept
    with no score, in the city's words ("Food Establishment Inspection: Closed by COA"). Oldest first."""
    rows = []
    for r in json.load(open(path or f"{OFF}/arlington_food.json")):
        att = (r.get("Attempt") or "").strip()
        sc = pd.to_numeric((r["InspectionScore"] or "").strip(), errors="coerce")
        if att == ARL_CLOSED and sc == 0:
            sc = np.nan
        typ = (r["Inspection"] or "").strip()
        if att in (ARL_CLOSED, ARL_REOPENED):
            typ = f"{typ}: {att}"
        rows.append({"lic": arl_key(r), "d": _arl_date(r) or None, "score": sc, "typ": typ, "result": att,
                     "re": "Follow" in (r["Inspection"] or ""), "band": None, "oid": r["OBJECTID"]})
    out = pd.DataFrame(rows)
    return out.sort_values(["lic", "d", "re", "oid"]).reset_index(drop=True)


def best_inspections(groups):
    """Several establishments' inspection rows behind one place (a renamed or re-permitted business): the one with the latest
    scored inspection, then the one with more. None when none has a score."""
    best = None
    for g in groups:
        if g is None or g.score.notna().sum() == 0:
            continue
        if best is None or (g.d[g.score.notna()].max(), len(g)) > (best.d[best.score.notna()].max(), len(best)):
            best = g
    return best


FOOD_SERVICE = {"restaurant", "food"}


_DIRS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW", "NORTH", "SOUTH", "EAST", "WEST"}
_COUNTER = {"POOL", "BAR", "LOUNGE", "KITCHEN", "SUSHI", "BAKERY", "DELI", "STAND", "KIOSK", "CART", "CONCESSION", "SNACK", "AT"}


def same_permit_name(a, b):
    """Two permits' names are one store's (a permit re-issued): they agree, carry no different stand number or compass point
    (U416 vs U446, ROH N vs ROH S), and the longer adds no word naming a separate counter ("AUSTIN MOTEL" vs "... POOL BAR",
    "TOM THUMB" vs "AFC SUSHI AT TOM THUMB"). Uses the d/b/a name when there is one."""
    a, b = (re.split(r"\bD ?B ?A\b", norm_name(x or ""))[-1].strip() for x in (a, b))
    if not a or not b:
        return False
    ta, tb = set(a.split()), set(b.split())
    for marks in ({t for t in ta | tb if re.search(r"\d", t)}, (ta | tb) & _DIRS):
        if (ta & marks) != (tb & marks) and ta & marks and tb & marks:
            return False
    if (ta ^ tb) & _COUNTER:
        return False
    return name_sim(a, b) >= 85


COUNTER_TYPES = {"Kiosk", "Concessions", "Seasonal Fast Food"}


def _unit(addr):
    m = re.search(r"(?:#|\bSTE\b\.?|\bSUITE\b|\bUNIT\b)\s*([A-Z0-9-]+)", (addr or "").upper())
    return re.sub(r"[^A-Z0-9]", "", m.group(1)) or None if m else None   # "G-104" is "G104"


def same_store(a, b):
    """Two permits (name, permit type, address) are one store under a re-issued permit: same store name (same_permit_name), neither
    a kiosk or concession (a counter: El Mercadito's kiosk isn't its restaurant re-issued, QA 2026-12-03), and no different unit."""
    (na, ta, aa), (nb, tb, ab) = a, b
    if ta in COUNTER_TYPES or tb in COUNTER_TYPES:
        return False
    ua, ub = _unit(aa), _unit(ab)
    if ua and ub and ua != ub:
        return False
    return same_permit_name(na, nb)


def place_permits(own, business, kinds, by=None, about=None):
    """The permits whose inspections a place may show: its own matched permit; when that is a bar permit, also the business's
    food-service permits (Nick 2026-12-03); with no own permit, all of the business's. `business` is a callable (the lookup is slow).
    A food-service permit re-issued (a business permit first inspected after the own permit's last inspection: the same store under a
    new permit, e.g. Dunkin' 5801 Office Park Dr) is added too, so the newer one shows; permits inspected side by side (stadium
    stands, store departments) stay apart and the place keeps its own (Nick 2026-12-03 "Keep its own"; the re-issue rule is the
    Washington fix's, pending his yes)."""
    if own is None:
        return list(business())
    if kinds.get(own) == "bar":
        return [own] + [x for x in business() if x != own and kinds.get(x) in FOOD_SERVICE]
    if by is not None and kinds.get(own) in FOOD_SERVICE and by.get(own) is not None:
        until = by[own].d.max()
        return [own] + [x for x in business() if x != own and kinds.get(x) in FOOD_SERVICE and by.get(x) is not None
                        and by[x].d.min() > until and (about is None or same_store(about.get(own, (None,) * 3), about.get(x, (None,) * 3)))]
    return [own]


def pick_inspections(cands, kinds, by):
    """The inspections a place shows, from its candidate permits (`kinds`: permit -> kind, `by`: permit -> rows). A food-service
    permit wins over a bar permit of the same business (Nick, 2026-12-03: a place holding both shows the food-service result);
    a bar-only place keeps its bar permit."""
    food = best_inspections(by.get(x) for x in cands if kinds.get(x) in FOOD_SERVICE)
    return food if food is not None else best_inspections(by.get(x) for x in cands)


def latest_scored(g):
    """The latest inspection with a score (rows oldest first): a later closure or reopening has none."""
    return g[g.score.notna()].iloc[-1]


def mixbev_receipts(months=12):
    """Texas Comptroller, Mixed Beverage Gross Receipts (data.texas.gov naix-2893, Tax Code ch. 183): the gross receipts each mixed
    beverage permit location reports every month (liquor, wine, beer, cover charges). Returns {permit: {...}} over the last `months`
    complete months: total, liquor, wine, beer, months reported, first and last month. Reported figures, not estimates."""
    d = pd.read_csv(f"{OFF}/mixbev_receipts.csv", dtype=str)
    d["m"] = d.obligation_end_date_yyyymmdd.str[:7]
    per = d.groupby("m").size()
    full = per[per >= 0.8 * per.max()].index.sort_values()   # a month still coming in (Sept 2026 had 9,280 of ~22,400) isn't complete
    keep = list(full[-months:])
    d = d[d.m.isin(keep)]
    for c in ("liquor_receipts", "wine_receipts", "beer_receipts", "cover_charge_receipts", "total_receipts"):
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0)
    g = d.groupby("tabc_permit_number").agg(total=("total_receipts", "sum"), liquor=("liquor_receipts", "sum"), wine=("wine_receipts", "sum"),
                                             beer=("beer_receipts", "sum"), n=("m", "nunique"), first=("m", "min"), last=("m", "max"),
                                             name=("location_name", "last"))
    return {k: v for k, v in g.to_dict("index").items()}, keep[0], keep[-1]
