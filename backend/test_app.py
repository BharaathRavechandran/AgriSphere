"""Run with:  python -m pytest -q   (or: python test_app.py)"""
import os
import re
import tempfile
from datetime import date, timedelta

import pytest

import weather
from guide import CROPS, TASK_TYPES, plan_tasks
from i18n import EN, TA

HERE = os.path.dirname(os.path.abspath(__file__))


def forecast(rain_prob=10, rain_mm=0, tmax=31, hum=60, wind=8):
    day = lambda i: {"date": (date.today() + timedelta(days=i)).isoformat(), "code": 3,
                     "tmax": tmax, "tmin": 24, "rain_mm": rain_mm, "rain_prob": rain_prob, "wind": wind}
    return {"current": {"temp": tmax - 2, "humidity": hum, "wind": wind},
            "daily": [day(i) for i in range(7)]}


# ------------------------------------------------------------------ translations
def test_translation_sets_match():
    assert set(EN) == set(TA), set(EN) ^ set(TA)


def test_all_template_and_engine_keys_exist():
    keys = set()
    for f in os.listdir(os.path.join(HERE, "templates")):
        src = open(os.path.join(HERE, "templates", f), encoding="utf-8").read()
        keys |= set(re.findall(r"""\bt\(\s*'([a-z_]+\.[a-z0-9_]+)'""", src))
    for f in ("guide.py", "app.py"):
        src = open(os.path.join(HERE, f), encoding="utf-8").read()
        keys |= set(re.findall(r'"([gr]\.[a-z_]+)"', src))
        keys |= set(re.findall(r'"(err\.[a-z_]+|ok\.[a-z_]+)"', src))
    # dynamic prefixes
    from app import EQUIPMENT_KINDS, EXPENSE_CATS, RATE_UNITS, UNITS, WATER_LEVELS
    keys |= {f"crop.{c}" for c in CROPS} | {f"tt.{t}" for t in TASK_TYPES}
    keys |= {f"cat.{c}" for c in EXPENSE_CATS} | {f"eq.{k}" for k in EQUIPMENT_KINDS}
    keys |= {f"ru.{u}" for u in RATE_UNITS} | {f"un.{u}" for u in UNITS}
    keys |= {f"water.{w}" for w in WATER_LEVELS}
    keys |= {f"stage.{s}" for s in "notplanted germination vegetative flowering fruiting maturity harvest".split()}
    keys |= {f"role.{r}" for r in ("farmer", "buyer", "admin")} | {f"rt.{r}" for r in ("post", "listing", "equipment")}
    keys |= {"err.400", "err.403", "err.404"}
    missing = sorted(k for k in keys if k not in EN or k not in TA)
    assert not missing, missing


# ------------------------------------------------------------------ guide engine
def crop(ptype="rice", days_ago=30, cid=1):
    d, w = CROPS[ptype]
    return {"id": cid, "name": ptype, "crop_type": ptype, "water_need": w,
            "planting_date": (date.today() - timedelta(days=days_ago)).isoformat(), "duration_days": d}


def keys_of(items):
    return {i["key"] for i in items}


def test_skip_irrigation_when_rain_expected():
    items = plan_tasks([crop("rice", 30)], forecast(rain_prob=80, rain_mm=12), {}, date.today())
    assert "g.skip_irrigation" in keys_of(items)
    it = next(i for i in items if i["key"] == "g.skip_irrigation")
    assert it["reason"] == "r.rain_expected" and it["rparams"]["mm"] == 24


def test_irrigate_when_dry_and_due():
    items = plan_tasks([crop("rice", 30)], forecast(), {}, date.today())
    assert "g.irrigate" in keys_of(items)


def test_no_irrigation_just_after_irrigating():
    last = {(1, "irrigation"): date.today().isoformat()}
    items = plan_tasks([crop("rice", 30)], forecast(), last, date.today())
    assert "g.no_irrigation" in keys_of(items) and "g.irrigate" not in keys_of(items)


def test_hot_day_irrigate_early():
    items = plan_tasks([crop("rice", 30)], forecast(tmax=38), {}, date.today())
    assert "g.irrigate_early" in keys_of(items)


def test_fertilizer_delayed_by_rain_and_applied_when_dry():
    c = crop("rice", 24)  # 0.2 * 120 = day 24 window
    assert "g.fertilizer" in keys_of(plan_tasks([c], forecast(), {}, date.today()))
    assert "g.delay_fertilizer" in keys_of(plan_tasks([c], forecast(rain_mm=8, rain_prob=70), {}, date.today()))


def test_harvest_rush_when_rain_coming():
    items = plan_tasks([crop("rice", 125)], forecast(rain_prob=70, rain_mm=6), {}, date.today())
    assert keys_of(items) == {"g.harvest_rush"}


def test_maturity_stops_irrigation():
    items = plan_tasks([crop("rice", 105)], forecast(), {}, date.today())
    assert "g.stop_irrigation" in keys_of(items) and "g.prep_harvest" in keys_of(items)


def test_disease_scout_humid_and_windy_no_spray():
    items = plan_tasks([crop("tomato", 50, 2)], forecast(hum=90, tmax=29, wind=25), {}, date.today())
    sc = next(i for i in items if i["key"] == "g.scout")
    assert sc["reason"] == "r.scout_wind"


def test_works_without_weather():
    items = plan_tasks([crop("rice", 30)], None, {}, date.today())
    assert "g.irrigate" in keys_of(items)
    assert plan_tasks([crop("rice", 125)], None, {}, date.today())[0]["reason"] == "r.harvest_ready"


def test_not_planted_yet():
    items = plan_tasks([crop("rice", -5)], forecast(), {}, date.today())
    assert keys_of(items) == {"g.notplanted"}


# ------------------------------------------------------------------ web app
@pytest.fixture()
def app(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setenv("ADMIN_PASSWORD", "adminpass1")
    monkeypatch.setenv("ADMIN_PHONE", "9000000000")
    from app import create_app
    a = create_app({"DATABASE": os.path.join(d, "t.db"), "TESTING": True})
    return a


class Client:
    def __init__(self, app):
        self.c = app.test_client()
        with self.c.session_transaction() as s:
            s["csrf"] = "tok"

    def seed(self):
        with self.c.session_transaction() as s:
            s["csrf"] = "tok"

    def post(self, url, **data):
        self.seed()
        data["csrf"] = "tok"
        return self.c.post(url, data=data, follow_redirects=True)

    def get(self, url):
        return self.c.get(url, follow_redirects=True)


def register(app, name, phone, role="farmer"):
    c = Client(app)
    r = c.post("/register", name=name, phone=phone, password="secret12", role=role, village="Thanjavur")
    assert r.status_code == 200
    return c


def txt(r):
    return r.get_data(as_text=True)


def test_csrf_required(app):
    r = app.test_client().post("/login", data={"phone": "1", "password": "x"})
    assert r.status_code == 400


def test_full_farmer_flow_in_both_languages(app, monkeypatch):
    monkeypatch.setattr(weather, "fetch", lambda lat, lon: forecast(rain_prob=85, rain_mm=15))
    weather._cache.clear()
    f = register(app, "Murugan", "9876543210")
    f.post("/settings", action="profile", name="Murugan", language="en", village="X", district="Thanjavur")
    f.post("/crops/new", crop_type="rice", name="", field_name="North", area="2.5",
           planting_date=(date.today() - timedelta(days=30)).isoformat(), duration="", notes="")
    home = txt(f.get("/"))
    assert "Skip irrigation today" in home and "Rain is expected" in home
    f.get("/lang/ta")
    home = txt(f.get("/"))
    assert "இன்று நீர் பாய்ச்ச வேண்டாம்" in home and "மழை எதிர்பார்க்கப்படுகிறது" in home
    assert "நெல்" in home  # auto crop name follows the UI language, not the creation language
    f.get("/lang/en")
    assert "Rice (paddy)" in txt(f.get("/"))


def test_crop_money_planner(app, monkeypatch):
    monkeypatch.setattr(weather, "fetch", lambda lat, lon: forecast())
    f = register(app, "A", "9876500001")
    f.post("/crops/new", crop_type="tomato", name="Tomato N", area="1", field_name="",
           planting_date=date.today().isoformat(), duration="", notes="")
    assert "Tomato N" in txt(f.get("/crops"))
    f.post("/money", crop_id="1", kind="expense", category="seed", amount="2000",
           entry_date=date.today().isoformat(), note="")
    f.post("/money", crop_id="1", kind="income", category="x", amount="5500",
           entry_date=date.today().isoformat(), note="")
    m = txt(f.get("/money"))
    assert "₹3,500" in m and "Profit" in m
    f.post("/planner", type="irrigation", crop_id="1", title="", due_date=date.today().isoformat())
    assert "Irrigation" in txt(f.get("/planner"))
    f.post("/planner/1/toggle")
    assert "Completed" in txt(f.get("/planner"))
    # bad input is rejected, not crashed
    assert "check the details" in txt(f.post("/money", crop_id="1", kind="expense", category="seed",
                                              amount="-5", entry_date="nope", note=""))


def test_isolation_and_roles(app):
    a = register(app, "A", "9876500002")
    b = register(app, "B", "9876500003")
    buyer = register(app, "Buyer", "9876500004", "buyer")
    a.post("/crops/new", crop_type="rice", name="Secret", area="1", field_name="",
           planting_date=date.today().isoformat(), duration="", notes="")
    assert b.c.get("/crops/1").status_code == 404
    b.seed()
    assert b.c.post("/crops/1/delete", data={"csrf": "tok"}).status_code == 404
    assert buyer.c.get("/crops").status_code == 403
    assert buyer.c.get("/admin").status_code == 403
    assert buyer.c.get("/market/new").status_code == 403
    assert b.c.get("/admin").status_code == 403
    anon = Client(app)
    assert anon.c.get("/crops").status_code == 302


def test_market_community_moderation(app):
    f = register(app, "Farmer", "9876500005")
    buyer = register(app, "Buyer", "9876500006", "buyer")
    f.post("/market/new", produce="Tomato", quantity="200", unit="kg", price="22.5",
           location="Madurai", details="Fresh")
    page = txt(buyer.get("/market"))
    assert "Tomato" in page and "tel:9876500005" in page
    assert "tel:" not in txt(Client(app).get("/market"))  # contact hidden from anonymous (redirect to login)

    f.post("/community/new", title="Leaf curl?", body="My chilli leaves curl")
    buyer.post("/community/1", body="Try neem oil")
    assert "Try neem oil" in txt(f.get("/community/1"))

    buyer.post("/report/post/1", reason="spam")
    buyer.post("/report/listing/1", reason="fake price")

    admin = Client(app)
    admin.post("/login", phone="9000000000", password="adminpass1")
    ad = txt(admin.get("/admin"))
    assert "spam" in ad and "fake price" in ad
    admin.post("/admin/report/1/hide")
    assert "Leaf curl?" not in txt(buyer.get("/community"))
    assert buyer.c.get("/community/1").status_code == 404
    admin.post("/admin/hide/listing/1")
    assert "Tomato" not in txt(buyer.get("/market"))
    # ban
    admin.post("/admin/user/3/ban")  # buyer id=3? (admin=1, farmer=2, buyer=3)
    assert "Log in" in txt(buyer.get("/")) or buyer.c.get("/").status_code in (302, 200)
    login = Client(app).post("/login", phone="9876500006", password="secret12")
    assert "Wrong mobile number" in txt(login)


def test_admin_cannot_be_registered(app):
    c = Client(app)
    r = c.post("/register", name="X", phone="9876500009", password="secret12", role="admin")
    assert "check the details" in txt(r)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
