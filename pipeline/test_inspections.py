"""Arlington inspections (QA 2026-11-22): one establishment per name + address, its latest scored inspection shown, and a closure's 0
never shown as a score. Run: cd pipeline && ../.venv/bin/python -m unittest test_inspections"""
import json, os, tempfile, unittest
import official


def rec(oid, name, addr, date, score, attempt, insp="Food Establishment Inspection", typ="Full Service Restaurant"):
    return {"OBJECTID": oid, "FacilityName": name, "PropertyAddress": addr, "EstablishmentType": typ,
            "Inspection": insp, "InspectionScore": score, "Attempt": attempt, "InspectionDateText": date}


FIXTURE = [
    # a stale F, then a newer A (the file isn't in date order)
    rec(2, "LAN SONG XANH", "2535 E ARKANSAS LN ", "4/18/2026", "93", "Pass without Followup"),
    rec(1, "LAN SONG XANH", "2535 E ARKANSAS LN", "10/18/2025", "53", "Fail"),
    # a pass, a closure scored 0 (the closure, not a score), then the city's reopening with no score
    rec(3, "SONG HUONG RESTAURANT", "703 E PIONEER PWY   ", "2/27/2026", "84", "Pass without Followup"),
    rec(4, "SONG HUONG RESTAURANT", "703 E PIONEER PWY", "9/15/2026", "0", "Closed by COA"),
    rec(5, "SONG HUONG RESTAURANT", "703 E PIONEER PWY", "9/23/2026", " ", "Reopened by COA", "Food Establishment Follow-Up"),
    # a closure with a real score stays a score
    rec(6, "CAFE B", "1 MAIN ST", "8/1/2026", "76", "Closed by COA"),
    # one market, two permits inspected on their own: the grocery's later inspection isn't the restaurant counter's
    rec(7, "ABRAM MEAT MARKET", "1610 E ABRAM ST", "7/21/2026", "89", "Pass without Followup", typ="Fast Food"),
    rec(8, "ABRAM MEAT MARKET", "1610 E ABRAM ST", "7/27/2026", "93", "Pass with Followup", typ="Grocery"),
    # a pub with both permits: the bar's later, better inspection isn't the kitchen's (Nick 2026-12-03: show the food service)
    rec(9, "MCCULLARS IRISH PUB", "2 PUB ST", "8/3/2026", "86", "Pass without Followup", typ="Moderate Food Service"),
    rec(10, "MCCULLARS IRISH PUB", "2 PUB ST", "8/5/2026", "95", "Pass without Followup", typ="Bar / Lounge"),
    # a store re-permitted: the old permit's last inspection is before the new one's first (Dunkin' 5801 Office Park Dr)
    rec(12, "DUNKIN DONUTS / BASKIN ROBINS", "5801 OFFICE PARK DR", "11/13/2025", "92", "Pass without Followup", typ="Light Food Service"),
    rec(13, "DUNKIN / BASKIN", "5801 OFFICE PARK DR", "6/23/2026", "81", "Pass with Followup", typ="Fast Food"),
    # a bar with only a bar permit keeps it
    rec(11, "MOON SALOON", "3 BAR ST", "11/18/2025", "90", "Pass without Followup", typ="Bar / Lounge"),
]


class ArlingtonInspections(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fd, cls.path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(FIXTURE, f)
        cls.ins = official.arlington_inspections(cls.path)
        cls.by = {k: g for k, g in cls.ins.groupby("lic", sort=False)}

    @classmethod
    def tearDownClass(cls):
        os.remove(cls.path)

    def group(self, name, typ="Full Service Restaurant"):
        addr = {"LAN SONG XANH": "2535 E ARKANSAS LN", "SONG HUONG RESTAURANT": "703 E PIONEER PWY", "CAFE B": "1 MAIN ST",
                "ABRAM MEAT MARKET": "1610 E ABRAM ST", "MCCULLARS IRISH PUB": "2 PUB ST", "MOON SALOON": "3 BAR ST",
                "DUNKIN DONUTS / BASKIN ROBINS": "5801 OFFICE PARK DR", "DUNKIN / BASKIN": "5801 OFFICE PARK DR"}[name]
        return self.by[official.arl_key({"FacilityName": name, "PropertyAddress": addr, "EstablishmentType": typ})]

    def test_one_establishment_per_name_and_address(self):
        self.assertEqual(self.ins.lic.nunique(), 10)
        est = official.load_arlington(self.path)
        self.assertEqual(len(est), 10)
        abram = est[est.name.str.startswith("Abram")] if est.name.str.startswith("Abram").any() else est[est.name.str.upper().str.startswith("ABRAM")]
        self.assertEqual(sorted(abram.kind), ["restaurant", "retail"])

    def test_each_permit_keeps_its_own_inspections(self):
        self.assertEqual(official.latest_scored(self.group("ABRAM MEAT MARKET", "Fast Food")).score, 89)
        self.assertEqual(official.latest_scored(self.group("ABRAM MEAT MARKET", "Grocery")).score, 93)

    def test_latest_scored_inspection_wins(self):
        last = official.latest_scored(self.group("LAN SONG XANH"))
        self.assertEqual((last.d, last.score), ("2026-04-18", 93))

    def test_closure_zero_is_not_a_score_and_reopening_is_kept(self):
        g = self.group("SONG HUONG RESTAURANT")
        last = official.latest_scored(g)
        self.assertEqual((last.d, last.score), ("2026-02-27", 84))
        self.assertNotIn(0, list(g.score.dropna()))
        self.assertEqual(list(g.typ.iloc[1:]), ["Food Establishment Inspection: Closed by COA",
                                                "Food Establishment Follow-Up: Reopened by COA"])
        self.assertEqual(list(g.d), sorted(g.d))

    def test_scored_closure_keeps_its_score(self):
        last = official.latest_scored(self.group("CAFE B"))
        self.assertEqual((last.score, last.typ), (76, "Food Establishment Inspection: Closed by COA"))

    def test_place_takes_the_most_recently_inspected_establishment(self):
        old, new = self.group("SONG HUONG RESTAURANT"), self.group("LAN SONG XANH")
        # latest scored: 2026-04-18 beats 2026-02-27 (Song Huong's later closure and reopening have no score), in either order
        self.assertIs(official.best_inspections([old, None, new]), new)
        self.assertIs(official.best_inspections([new, old]), new)
        self.assertIsNone(official.best_inspections([None]))

    def lic(self, name, typ):
        return self.group(name, typ).lic.iat[0]

    def test_food_service_permit_wins_over_bar_permit(self):
        kinds = {r_.lic: r_.kind for r_ in official.load_arlington(self.path).itertuples()}
        bar, food = self.lic("MCCULLARS IRISH PUB", "Bar / Lounge"), self.lic("MCCULLARS IRISH PUB", "Moderate Food Service")
        self.assertEqual((kinds[bar], kinds[food]), ("bar", "restaurant"))
        for cands in ([bar, food], [food, bar]):
            last = official.latest_scored(official.pick_inspections(cands, kinds, self.by))
            self.assertEqual((last.d, last.score), ("2026-08-03", 86))
        # a bar-only place keeps its bar permit; a bar beside a store (no food service) keeps the latest
        moon = self.lic("MOON SALOON", "Bar / Lounge")
        self.assertEqual(official.latest_scored(official.pick_inspections([moon], kinds, self.by)).score, 90)
        self.assertEqual(official.latest_scored(official.pick_inspections([moon, None], kinds, self.by)).score, 90)

    def test_a_place_matched_to_its_bar_permit_also_sees_the_food_permit(self):
        kinds = {r_.lic: r_.kind for r_ in official.load_arlington(self.path).itertuples()}
        bar, food = self.lic("MCCULLARS IRISH PUB", "Bar / Lounge"), self.lic("MCCULLARS IRISH PUB", "Moderate Food Service")
        moon = self.lic("MOON SALOON", "Bar / Lounge")
        grocery = self.lic("ABRAM MEAT MARKET", "Grocery")
        cands = official.place_permits(bar, lambda: [bar, food, grocery], kinds)
        self.assertEqual(cands, [bar, food])
        self.assertEqual(official.latest_scored(official.pick_inspections(cands, kinds, self.by)).score, 86)
        # a food-service or other own permit stays alone; no own permit takes the whole business
        self.assertEqual(official.place_permits(food, lambda: [bar, food], kinds, self.by), [food])
        self.assertEqual(official.place_permits(grocery, lambda: [bar, food, grocery], kinds), [grocery])
        self.assertEqual(official.place_permits(moon, lambda: [moon], kinds), [moon])
        self.assertEqual(official.place_permits(None, lambda: [bar, food], kinds), [bar, food])

    def test_a_reissued_permit_shows_the_newer_one_but_side_by_side_permits_keep_their_own(self):
        kinds = {r_.lic: r_.kind for r_ in official.load_arlington(self.path).itertuples()}
        old = self.lic("DUNKIN DONUTS / BASKIN ROBINS", "Light Food Service")
        new = self.lic("DUNKIN / BASKIN", "Fast Food")
        cands = official.place_permits(old, lambda: [old, new], kinds, self.by)
        last = official.latest_scored(official.pick_inspections(cands, kinds, self.by))
        self.assertEqual((last.d, last.score), ("2026-06-23", 81))
        # Abram's counter (Fast Food, 21 Jul) and its grocery (27 Jul) are inspected side by side: the counter keeps its own
        fast, grocery = self.lic("ABRAM MEAT MARKET", "Fast Food"), self.lic("ABRAM MEAT MARKET", "Grocery")
        self.assertEqual(official.place_permits(fast, lambda: [fast, grocery], kinds, self.by), [fast])
        # the newer permit matched first never reaches back to the older one
        self.assertEqual(official.place_permits(new, lambda: [old, new], kinds, self.by), [new])
        # a side-by-side food permit (both inspected while the own one is live) stays apart
        lan, song = self.group("LAN SONG XANH").lic.iat[0], self.group("SONG HUONG RESTAURANT").lic.iat[0]
        self.assertEqual(official.place_permits(song, lambda: [song, lan], kinds, self.by), [song])

    def test_a_reissue_needs_the_same_store_name(self):
        same = official.same_permit_name
        self.assertTrue(same("Dunkin Donuts / Baskin Robins", "Dunkin / Baskin"))
        self.assertTrue(same("Hooters of Arlington North 2025 LLC d/b/a Hooters", "HOOTERS"))
        self.assertTrue(same("NOTHINGBUNDTCAKES", "NOTHING BUNDT CAKES- #128"))
        for a, b in [("U416 VAQUEROS CANTINA STAND", "U446 VAQUEROS CANTINA STAND"), ("ROH N FK", "ROH S FK"),
                     ("PLATFORM BAR NW", "PLATFORM BAR SE"), ("Austin Motel", "Austin Motel Pool Bar"),
                     ("AFC SUSHI AT TOM THUMB #3658", "TOM THUMB #658"), ("Tortilleria Rio Grande", "Casa Grande Supermercado"),
                     ("ALAMO DRAFTHOUSE CINEMA-EAST EL PASO", "FLIX BREWHOUSE EL PASO EAST")]:
            self.assertFalse(same(a, b), (a, b))
        kinds = {r_.lic: r_.kind for r_ in official.load_arlington(self.path).itertuples()}
        old = self.lic("DUNKIN DONUTS / BASKIN ROBINS", "Light Food Service")
        new = self.lic("DUNKIN / BASKIN", "Fast Food")
        about = {old: ("Dunkin Donuts / Baskin Robins", "Light Food Service", "5801 OFFICE PARK DR"),
                 new: ("Dunkin / Baskin", "Fast Food", "5801 OFFICE PARK DR")}
        self.assertEqual(official.place_permits(old, lambda: [old, new], kinds, self.by, about), [old, new])
        about[new] = ("U446 VAQUEROS CANTINA STAND", "Fast Food", "5801 OFFICE PARK DR")
        self.assertEqual(official.place_permits(old, lambda: [old, new], kinds, self.by, about), [old])

    def test_a_kiosk_or_another_unit_is_not_a_reissue(self):
        st = official.same_store
        self.assertTrue(st(("TEA TOP", None, "5380 MESA STE. 113 ST"), ("BOBA TEA TOP", None, "5380 N MESA ST STE. 113")))
        self.assertTrue(st(("Burger King #9100", None, "3906 W Braker Ln"), ("Burger King #9100", None, "3906 W Braker Ln")))
        # El Mercadito: the restaurant's B 86 isn't replaced by its kiosk's later A 92
        self.assertFalse(st(("EL MERCADITO SUPER MARKET INC", "Full Service Restaurant", "100 W PIONEER PWY"),
                            ("EL MERCADITO SUPER MARKET INC", "Kiosk", "100 W PIONEER PWY")))
        # Fresca Palapa: two mall kiosks
        self.assertFalse(st(("FRESCA PALAPA ARLINGTON II", "Kiosk", "3811 S COOPER ST"), ("FRESCA PALAPA LLC", "Kiosk", "3811 S COOPER ST K5552")))
        self.assertFalse(st(("VERDE SALAD CO", None, "6450 N DESERT BLVD STE G104"), ("VERDE SALAD CO", None, "6450 N DESERT BLVD STE G110")))
        self.assertTrue(st(("VERDE SALAD CO", None, "6450 N DESERT BLVD STE G104"), ("VERDE SALAD CO", None, "6450 N DESERT BLVD STE. G-104")))


class AustinOutOfBusiness(unittest.TestCase):
    def test_oob_permits_are_marked_by_their_latest_name(self):
        rows = [{"facility_id": 1, "restaurant_name": "Burger King", "inspection_date": "2025-01-02"},
                {"facility_id": 1, "restaurant_name": "OOB - Burger King", "inspection_date": "2025-09-16"},
                {"facility_id": 2, "restaurant_name": "OOB- Hondu-Mex Taqueria", "inspection_date": "2026-03-26"},
                {"facility_id": 3, "restaurant_name": "oob - PF - LaQuinta Inn", "inspection_date": "2025-04-08"},
                {"facility_id": 4, "restaurant_name": "Oobleck Cafe", "inspection_date": "2026-01-01"},
                {"facility_id": 5, "restaurant_name": "OOB - Old Name", "inspection_date": "2025-01-01"},
                {"facility_id": 5, "restaurant_name": "New Name", "inspection_date": "2026-01-01"},
                {"facility_id": 6, "restaurant_name": "Bertha Sadler Means YWLA - OOB", "inspection_date": "2025-12-08"},
                {"facility_id": 7, "restaurant_name": "Oob Snack - Bar", "inspection_date": "2025-12-08"}]
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(rows, f)
        try:
            self.assertEqual(official.austin_oob_lics(path), ["AUS-1", "AUS-2", "AUS-3", "AUS-6", "AUS-7"])
        finally:
            os.remove(path)


def _texas_fn(name):
    """One function from texas.py, which builds everything on import, so it is read out of the source instead."""
    import ast
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "texas.py")).read()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = {}
    exec(compile(ast.Module([fn], []), "texas.py", "exec"), ns)
    return ns[name]


class Bands(unittest.TestCase):
    """Each city's band as it publishes it. Arlington's ranges are A 91-100, B 81-90, C 71-80, F below 70 (city news page
    2025-11-10): exactly 70 is in none of them, so it gets no letter (QA 2026-12-22), never an F of ours."""

    def test_arlington_ranges(self):
        band = _texas_fn("band")
        for score, want in ((100, "A"), (91, "A"), (90, "B"), (81, "B"), (80, "C"), (71, "C"), (70, ""), (69, "F"), (0, "F")):
            self.assertEqual(band("arl", score), want, score)

    def test_austin_and_el_paso_unchanged(self):
        band = _texas_fn("band")
        self.assertEqual(band("aus", 70), "Yellow")
        self.assertEqual(band("aus", 70, "Red"), "Red")      # the city's own band wins over the score
        self.assertEqual(band("elp", 70), "Passing")
        self.assertEqual(band("elp", 69), "Below 70")
