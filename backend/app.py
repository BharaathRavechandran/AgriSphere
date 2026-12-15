"""AgriSphere - Flask backend (mobile-first, opened inside an Android WebView)."""
import os
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import weather
from guide import CROPS, TASK_TYPES, plan_tasks, stage_info
from i18n import DISTRICTS, LANGS, translate

BASE = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN('farmer','buyer','admin')),
  language TEXT NOT NULL DEFAULT 'en', village TEXT DEFAULT '',
  lat REAL, lon REAL, banned INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS crops(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, crop_type TEXT NOT NULL, water_need TEXT NOT NULL,
  field_name TEXT DEFAULT '', area REAL DEFAULT 0, planting_date TEXT NOT NULL,
  duration_days INTEGER NOT NULL, notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  crop_id INTEGER REFERENCES crops(id) ON DELETE CASCADE,
  title TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'other',
  due_date TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, done_on TEXT);
CREATE TABLE IF NOT EXISTS entries(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  crop_id INTEGER NOT NULL REFERENCES crops(id) ON DELETE CASCADE,
  kind TEXT NOT NULL CHECK(kind IN('expense','income')),
  category TEXT NOT NULL, amount REAL NOT NULL, entry_date TEXT NOT NULL,
  note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  hidden INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS comments(
  id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  body TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS equipment(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, title TEXT NOT NULL, rate REAL NOT NULL, rate_unit TEXT NOT NULL,
  location TEXT NOT NULL, details TEXT DEFAULT '', available INTEGER NOT NULL DEFAULT 1,
  hidden INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS listings(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  produce TEXT NOT NULL, quantity REAL NOT NULL, unit TEXT NOT NULL, price REAL NOT NULL,
  location TEXT NOT NULL, details TEXT DEFAULT '', sold INTEGER NOT NULL DEFAULT 0,
  hidden INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY, reporter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  target_type TEXT NOT NULL CHECK(target_type IN('post','listing','equipment')),
  target_id INTEGER NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(user_id, due_date);
CREATE INDEX IF NOT EXISTS idx_entries_crop ON entries(crop_id);
"""

EQUIPMENT_KINDS = ["tractor", "harvester", "pump", "sprayer", "tiller", "other"]
EXPENSE_CATS = ["seed", "fertilizer", "labour", "pesticide", "water", "other"]
UNITS = ["kg", "quintal", "ton", "bag", "piece"]
RATE_UNITS = ["hour", "day", "acre"]
WATER_LEVELS = ["low", "med", "high"]


def today():
    return datetime.now(IST).date()


def create_app(config=None):
    app = Flask(__name__)
    inst = os.path.join(BASE, "instance")
    os.makedirs(inst, exist_ok=True)
    app.config.update(
        DATABASE=os.environ.get("AGRI_DB", os.path.join(inst, "agrisphere.db")),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("AGRI_HTTPS") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=60),
        MAX_CONTENT_LENGTH=256 * 1024,
    )
    if config:
        app.config.update(config)
    key = os.environ.get("SECRET_KEY")
    if not key:
        kf = os.path.join(inst, "secret.key")
        if not os.path.exists(kf):
            with open(kf, "w") as f:
                f.write(secrets.token_hex(32))
            os.chmod(kf, 0o600)
        key = open(kf).read().strip()
    app.secret_key = key

    # ------------------------------------------------------------ database
    def get_db():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys=ON")
        return g.db

    @app.teardown_appcontext
    def close_db(_):
        db = g.pop("db", None)
        if db:
            db.close()

    def q(sql, args=(), one=False):
        cur = get_db().execute(sql, args)
        rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows

    def run(sql, args=()):
        db = get_db()
        cur = db.execute(sql, args)
        db.commit()
        return cur.lastrowid

    def init_db():
        db = sqlite3.connect(app.config["DATABASE"])
        db.executescript(SCHEMA)
        phone = os.environ.get("ADMIN_PHONE", "9999999999")
        if not db.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            pw = os.environ.get("ADMIN_PASSWORD") or secrets.token_urlsafe(9)
            db.execute("INSERT INTO users(name,phone,password_hash,role) VALUES(?,?,?,'admin')",
                       ("Admin", phone, generate_password_hash(pw)))
            db.commit()
            if not os.environ.get("ADMIN_PASSWORD"):
                print(f"\n*** Admin account created. Phone: {phone}  Password: {pw}"
                      "\n*** Set ADMIN_PHONE / ADMIN_PASSWORD env vars to choose your own.\n")
        db.commit()
        db.close()

    init_db()

    # ------------------------------------------------------------ helpers
    @app.before_request
    def load_user():
        g.user = None
        uid = session.get("uid")
        if uid:
            u = q("SELECT * FROM users WHERE id=?", (uid,), one=True)
            if u and not u["banned"]:
                g.user = u
            else:
                session.pop("uid", None)
        g.lang = (g.user["language"] if g.user else session.get("lang", "en"))
        if g.lang not in LANGS:
            g.lang = "en"
        if request.method == "POST":
            tok = session.get("csrf")
            if not tok or not secrets.compare_digest(tok, request.form.get("csrf", "")):
                abort(400)

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        return resp

    @app.context_processor
    def inject():
        def csrf():
            if "csrf" not in session:
                session["csrf"] = secrets.token_hex(16)
            return session["csrf"]
        return {
            "t": lambda k, **kw: translate(g.lang, k, **kw),
            "csrf": csrf, "me": g.user, "lang": g.lang, "LANGS": LANGS,
            "today": today().isoformat(),
            "money": lambda v: "₹{:,.0f}".format(v or 0),
            "weather_desc": weather.describe,
            "cname": lambda n, ty: n or translate(g.lang, "crop." + ty),
            "fmt_date": lambda s: date.fromisoformat(s[:10]).strftime("%d %b %Y"),
            "stage_info": lambda c: stage_info(c, today()),
        }

    def login_required(f):
        @wraps(f)
        def w(*a, **k):
            if not g.user:
                return redirect(url_for("login", next=request.path))
            return f(*a, **k)
        return w

    def roles(*allowed):
        def deco(f):
            @wraps(f)
            def w(*a, **k):
                if not g.user:
                    return redirect(url_for("login", next=request.path))
                if g.user["role"] not in allowed:
                    abort(403)
                return f(*a, **k)
            return w
        return deco

    def clean(name, maxlen=200, required=True):
        v = (request.form.get(name) or "").strip()
        if required and not v:
            raise ValueError(name)
        return v[:maxlen]

    def num(name, minv=0.0, maxv=1e9, required=True):
        raw = (request.form.get(name) or "").strip()
        if not raw and not required:
            return 0.0
        try:
            v = float(raw)
        except ValueError:
            raise ValueError(name)
        if not (minv <= v <= maxv):
            raise ValueError(name)
        return v

    def iso_date(name):
        try:
            return date.fromisoformat(request.form.get(name, "")).isoformat()
        except ValueError:
            raise ValueError(name)

    def choice(name, options):
        v = request.form.get(name, "")
        if v not in options:
            raise ValueError(name)
        return v

    def norm_phone(raw):
        d = re.sub(r"[\s\-]", "", raw or "")
        d = re.sub(r"^(\+91|91|0)(?=\d{10}$)", "", d)
        return d if re.fullmatch(r"[6-9]\d{9}", d) else None

    def own_or_404(table, rid):
        row = q(f"SELECT * FROM {table} WHERE id=?", (rid,), one=True)
        if not row or (row["user_id"] != g.user["id"] and g.user["role"] != "admin"):
            abort(404)
        return row

    def bad(msg="err.invalid"):
        flash(msg, "error")

    # ------------------------------------------------------------ auth
    attempts = {}

    @app.route("/lang/<code>")
    def set_lang(code):
        if code in LANGS:
            session["lang"] = code
            if g.user:
                run("UPDATE users SET language=? WHERE id=?", (code, g.user["id"]))
        return redirect(request.referrer or url_for("home"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            try:
                name = clean("name", 60)
                phone = norm_phone(request.form.get("phone"))
                pw = request.form.get("password", "")
                role = choice("role", ["farmer", "buyer"])
                if not phone or len(pw) < 6:
                    raise ValueError
                if q("SELECT 1 FROM users WHERE phone=?", (phone,), one=True):
                    bad("err.phone_taken")
                else:
                    uid = run("INSERT INTO users(name,phone,password_hash,role,language,village)"
                              " VALUES(?,?,?,?,?,?)",
                              (name, phone, generate_password_hash(pw), role, g.lang,
                               clean("village", 80, False)))
                    session.clear()
                    session["uid"] = uid
                    session.permanent = True
                    return redirect(url_for("settings") if role == "farmer" else url_for("home"))
            except ValueError:
                bad()
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            phone = norm_phone(request.form.get("phone")) or ""
            key = (request.remote_addr, phone)
            n, ts = attempts.get(key, (0, 0))
            if n >= 8 and time.time() - ts < 300:
                bad("err.too_many")
            else:
                u = q("SELECT * FROM users WHERE phone=?", (phone,), one=True)
                if u and not u["banned"] and check_password_hash(u["password_hash"],
                                                                  request.form.get("password", "")):
                    attempts.pop(key, None)
                    lang = session.get("lang")
                    session.clear()
                    session["uid"] = u["id"]
                    session["lang"] = lang or u["language"]
                    session.permanent = True
                    nxt = request.args.get("next", "")
                    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//")
                                    else url_for("home"))
                attempts[key] = (n + 1, time.time())
                bad("err.login")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings():
        if request.method == "POST":
            try:
                action = request.form.get("action")
                if action == "profile":
                    lang = choice("language", list(LANGS))
                    village = clean("village", 80, False)
                    lat = lon = None
                    d = request.form.get("district", "")
                    if d in DISTRICTS:
                        lat, lon = DISTRICTS[d][0], DISTRICTS[d][1]
                    if request.form.get("lat") and request.form.get("lon"):
                        lat, lon = num("lat", -90, 90), num("lon", -180, 180)
                    if lat is None:
                        lat, lon = g.user["lat"], g.user["lon"]
                    run("UPDATE users SET name=?,language=?,village=?,lat=?,lon=? WHERE id=?",
                        (clean("name", 60), lang, village, lat, lon, g.user["id"]))
                    session["lang"] = lang
                elif action == "password":
                    if not check_password_hash(g.user["password_hash"],
                                               request.form.get("old", "")):
                        raise ValueError
                    new = request.form.get("new", "")
                    if len(new) < 6:
                        raise ValueError
                    run("UPDATE users SET password_hash=? WHERE id=?",
                        (generate_password_hash(new), g.user["id"]))
                flash("ok.saved", "ok")
                return redirect(url_for("settings"))
            except ValueError:
                bad()
        return render_template("settings.html", districts=DISTRICTS)

    # ------------------------------------------------------------ home / guide
    def farmer_weather():
        if g.user["lat"] is None:
            return None
        return weather.get_weather(g.user["lat"], g.user["lon"])

    @app.route("/")
    @login_required
    def home():
        if g.user["role"] == "admin":
            return redirect(url_for("admin"))
        if g.user["role"] == "buyer":
            return redirect(url_for("market"))
        crops = q("SELECT * FROM crops WHERE user_id=?", (g.user["id"],))
        wx = farmer_weather()
        last = {}
        for r in q("""SELECT crop_id,type,MAX(done_on) d FROM tasks
                      WHERE user_id=? AND done=1 AND crop_id IS NOT NULL
                      GROUP BY crop_id,type""", (g.user["id"],)):
            last[(r["crop_id"], r["type"])] = r["d"]
        items = plan_tasks([dict(c) for c in crops], wx, last, today())
        planned = q("""SELECT t.*,c.name crop_name,c.crop_type crop_type FROM tasks t
                       LEFT JOIN crops c ON c.id=t.crop_id
                       WHERE t.user_id=? AND t.done=0 AND t.due_date<=?
                       ORDER BY t.due_date""", (g.user["id"], today().isoformat()))
        return render_template("home.html", items=items, planned=planned, wx=wx,
                               has_loc=g.user["lat"] is not None, ncrops=len(crops))

    @app.route("/more")
    @roles("farmer")
    def more():
        return render_template("more.html")

    @app.route("/guide/done", methods=["POST"])
    @roles("farmer")
    def guide_done():
        try:
            crop = own_or_404("crops", int(request.form.get("crop_id", 0)))
            ttype = choice("type", TASK_TYPES)
        except ValueError:
            abort(400)
        run("INSERT INTO tasks(user_id,crop_id,title,type,due_date,done,done_on)"
            " VALUES(?,?,?,?,?,1,?)",
            (g.user["id"], crop["id"], "", ttype, today().isoformat(), today().isoformat()))
        flash("ok.logged", "ok")
        return redirect(url_for("home"))

    # ------------------------------------------------------------ crops
    @app.route("/crops")
    @roles("farmer")
    def crops():
        rows = q("SELECT * FROM crops WHERE user_id=? ORDER BY planting_date DESC",
                 (g.user["id"],))
        return render_template("crops.html", crops=rows)

    @app.route("/crops/new", methods=["GET", "POST"])
    @app.route("/crops/<int:cid>/edit", methods=["GET", "POST"])
    @roles("farmer")
    def crop_form(cid=None):
        crop = own_or_404("crops", cid) if cid else None
        if request.method == "POST":
            try:
                ctype = choice("crop_type", list(CROPS))
                days, water = CROPS[ctype]
                custom = clean("name", 60, False)
                name = custom  # empty => translated crop-type name is shown at render time
                if request.form.get("duration"):
                    days = int(num("duration", 20, 800))
                if ctype == "other" and request.form.get("water") in WATER_LEVELS:
                    water = request.form["water"]
                vals = (name, ctype, water, clean("field_name", 80, False),
                        num("area", 0, 10000, False), iso_date("planting_date"), days,
                        clean("notes", 500, False))
                if crop:
                    run("""UPDATE crops SET name=?,crop_type=?,water_need=?,field_name=?,
                           area=?,planting_date=?,duration_days=?,notes=? WHERE id=?""",
                        vals + (crop["id"],))
                else:
                    run("""INSERT INTO crops(name,crop_type,water_need,field_name,area,
                           planting_date,duration_days,notes,user_id) VALUES(?,?,?,?,?,?,?,?,?)""",
                        vals + (g.user["id"],))
                return redirect(url_for("crops"))
            except ValueError:
                bad()
        return render_template("crop_form.html", crop=crop, CROPS=CROPS, levels=WATER_LEVELS)

    @app.route("/crops/<int:cid>")
    @roles("farmer")
    def crop_detail(cid):
        crop = own_or_404("crops", cid)
        tasks = q("SELECT * FROM tasks WHERE crop_id=? ORDER BY due_date DESC LIMIT 10", (cid,))
        fin = q("""SELECT kind,SUM(amount) s FROM entries WHERE crop_id=? GROUP BY kind""", (cid,))
        tot = {r["kind"]: r["s"] for r in fin}
        return render_template("crop_detail.html", crop=crop, tasks=tasks,
                               expense=tot.get("expense", 0), income=tot.get("income", 0))

    @app.route("/crops/<int:cid>/delete", methods=["POST"])
    @roles("farmer")
    def crop_delete(cid):
        own_or_404("crops", cid)
        run("DELETE FROM crops WHERE id=?", (cid,))
        return redirect(url_for("crops"))

    # ------------------------------------------------------------ planner
    @app.route("/planner", methods=["GET", "POST"])
    @roles("farmer")
    def planner():
        if request.method == "POST":
            try:
                cid = request.form.get("crop_id")
                if cid:
                    own_or_404("crops", int(cid))
                ttype = choice("type", TASK_TYPES)
                title = clean("title", 120, False)  # empty => translated task type shown at render time
                run("INSERT INTO tasks(user_id,crop_id,title,type,due_date) VALUES(?,?,?,?,?)",
                    (g.user["id"], int(cid) if cid else None, title, ttype, iso_date("due_date")))
                return redirect(url_for("planner"))
            except ValueError:
                bad()
        base = """SELECT t.*,c.name crop_name,c.crop_type crop_type FROM tasks t LEFT JOIN crops c ON c.id=t.crop_id
                  WHERE t.user_id=? AND """
        td = today().isoformat()
        overdue = q(base + "t.done=0 AND t.due_date<? ORDER BY t.due_date", (g.user["id"], td))
        due_today = q(base + "t.done=0 AND t.due_date=?", (g.user["id"], td))
        upcoming = q(base + "t.done=0 AND t.due_date>? ORDER BY t.due_date",
                     (g.user["id"], td))
        done = q(base + "t.done=1 ORDER BY t.done_on DESC LIMIT 10", (g.user["id"],))
        mycrops = q("SELECT id,name,crop_type FROM crops WHERE user_id=?", (g.user["id"],))
        return render_template("planner.html", overdue=overdue, due_today=due_today,
                               upcoming=upcoming, done=done, mycrops=mycrops,
                               types=TASK_TYPES)

    @app.route("/planner/<int:tid>/toggle", methods=["POST"])
    @roles("farmer")
    def task_toggle(tid):
        t = own_or_404("tasks", tid)
        if t["done"]:
            run("UPDATE tasks SET done=0,done_on=NULL WHERE id=?", (tid,))
        else:
            run("UPDATE tasks SET done=1,done_on=? WHERE id=?", (today().isoformat(), tid))
        return redirect(request.referrer or url_for("planner"))

    @app.route("/planner/<int:tid>/delete", methods=["POST"])
    @roles("farmer")
    def task_delete(tid):
        own_or_404("tasks", tid)
        run("DELETE FROM tasks WHERE id=?", (tid,))
        return redirect(url_for("planner"))

    # ------------------------------------------------------------ money
    @app.route("/money", methods=["GET", "POST"])
    @roles("farmer")
    def money():
        if request.method == "POST":
            try:
                own_or_404("crops", int(request.form.get("crop_id", 0)))
                kind = choice("kind", ["expense", "income"])
                cat = choice("category", EXPENSE_CATS) if kind == "expense" else "sale"
                run("""INSERT INTO entries(user_id,crop_id,kind,category,amount,entry_date,note)
                       VALUES(?,?,?,?,?,?,?)""",
                    (g.user["id"], int(request.form["crop_id"]), kind, cat,
                     num("amount", 0.01, 1e8), iso_date("entry_date"),
                     clean("note", 200, False)))
                return redirect(url_for("money"))
            except ValueError:
                bad()
        summary = q("""SELECT c.id,c.name,c.crop_type,
                         COALESCE(SUM(CASE WHEN e.kind='expense' THEN e.amount END),0) expense,
                         COALESCE(SUM(CASE WHEN e.kind='income' THEN e.amount END),0) income
                       FROM crops c LEFT JOIN entries e ON e.crop_id=c.id
                       WHERE c.user_id=? GROUP BY c.id ORDER BY c.name""", (g.user["id"],))
        recent = q("""SELECT e.*,c.name crop_name,c.crop_type crop_type FROM entries e JOIN crops c ON c.id=e.crop_id
                      WHERE e.user_id=? ORDER BY e.entry_date DESC,e.id DESC LIMIT 25""",
                   (g.user["id"],))
        total_e = sum(r["expense"] for r in summary)
        total_i = sum(r["income"] for r in summary)
        return render_template("money.html", summary=summary, recent=recent, cats=EXPENSE_CATS,
                               total_e=total_e, total_i=total_i)

    @app.route("/money/<int:eid>/delete", methods=["POST"])
    @roles("farmer")
    def entry_delete(eid):
        own_or_404("entries", eid)
        run("DELETE FROM entries WHERE id=?", (eid,))
        return redirect(url_for("money"))

    # ------------------------------------------------------------ weather
    @app.route("/weather")
    @login_required
    def weather_page():
        wx = farmer_weather()
        return render_template("weather.html", wx=wx, has_loc=g.user["lat"] is not None)

    # ------------------------------------------------------------ community
    @app.route("/community")
    @login_required
    def community():
        posts = q("""SELECT p.*,u.name author,(SELECT COUNT(*) FROM comments c WHERE c.post_id=p.id) n
                     FROM posts p JOIN users u ON u.id=p.user_id WHERE p.hidden=0
                     ORDER BY p.created DESC LIMIT 100""")
        return render_template("community.html", posts=posts)

    @app.route("/community/new", methods=["GET", "POST"])
    @roles("farmer", "admin")
    def post_new():
        if request.method == "POST":
            try:
                pid = run("INSERT INTO posts(user_id,title,body) VALUES(?,?,?)",
                          (g.user["id"], clean("title", 120), clean("body", 2000)))
                return redirect(url_for("post_view", pid=pid))
            except ValueError:
                bad()
        return render_template("post_new.html")

    @app.route("/community/<int:pid>", methods=["GET", "POST"])
    @login_required
    def post_view(pid):
        post = q("""SELECT p.*,u.name author FROM posts p JOIN users u ON u.id=p.user_id
                    WHERE p.id=?""", (pid,), one=True)
        if not post or (post["hidden"] and g.user["role"] != "admin"):
            abort(404)
        if request.method == "POST":
            try:
                run("INSERT INTO comments(post_id,user_id,body) VALUES(?,?,?)",
                    (pid, g.user["id"], clean("body", 1000)))
                return redirect(url_for("post_view", pid=pid))
            except ValueError:
                bad()
        comments = q("""SELECT c.*,u.name author FROM comments c JOIN users u ON u.id=c.user_id
                        WHERE c.post_id=? ORDER BY c.created""", (pid,))
        return render_template("post_view.html", post=post, comments=comments)

    @app.route("/community/<int:pid>/delete", methods=["POST"])
    @login_required
    def post_delete(pid):
        own_or_404("posts", pid)
        run("DELETE FROM posts WHERE id=?", (pid,))
        return redirect(url_for("community"))

    @app.route("/report/<target>/<int:tid>", methods=["GET", "POST"])
    @login_required
    def report(target, tid):
        if target not in ("post", "listing", "equipment"):
            abort(404)
        table = {"post": "posts", "listing": "listings", "equipment": "equipment"}[target]
        if not q(f"SELECT 1 FROM {table} WHERE id=?", (tid,), one=True):
            abort(404)
        if request.method == "POST":
            try:
                run("INSERT INTO reports(reporter_id,target_type,target_id,reason) VALUES(?,?,?,?)",
                    (g.user["id"], target, tid, clean("reason", 300)))
                flash("ok.reported", "ok")
                return redirect(url_for("home"))
            except ValueError:
                bad()
        return render_template("report.html", target=target, tid=tid)

    # ------------------------------------------------------------ equipment
    @app.route("/equipment")
    @login_required
    def equipment():
        kind = request.args.get("kind", "")
        sql = """SELECT e.*,u.name owner,u.phone FROM equipment e JOIN users u ON u.id=e.user_id
                 WHERE e.hidden=0"""
        args = []
        if kind in EQUIPMENT_KINDS:
            sql += " AND e.kind=?"
            args.append(kind)
        rows = q(sql + " ORDER BY e.available DESC,e.created DESC LIMIT 100", args)
        return render_template("equipment.html", rows=rows, kinds=EQUIPMENT_KINDS, kind=kind)

    @app.route("/equipment/new", methods=["GET", "POST"])
    @roles("farmer")
    def equipment_new():
        if request.method == "POST":
            try:
                run("""INSERT INTO equipment(user_id,kind,title,rate,rate_unit,location,details)
                       VALUES(?,?,?,?,?,?,?)""",
                    (g.user["id"], choice("kind", EQUIPMENT_KINDS), clean("title", 80),
                     num("rate", 1, 1e7), choice("rate_unit", RATE_UNITS),
                     clean("location", 80), clean("details", 400, False)))
                return redirect(url_for("equipment"))
            except ValueError:
                bad()
        return render_template("equipment_new.html", kinds=EQUIPMENT_KINDS, rate_units=RATE_UNITS)

    @app.route("/equipment/<int:eid>/toggle", methods=["POST"])
    @roles("farmer", "admin")
    def equipment_toggle(eid):
        e = own_or_404("equipment", eid)
        run("UPDATE equipment SET available=? WHERE id=?", (0 if e["available"] else 1, eid))
        return redirect(url_for("equipment"))

    @app.route("/equipment/<int:eid>/delete", methods=["POST"])
    @roles("farmer", "admin")
    def equipment_delete(eid):
        own_or_404("equipment", eid)
        run("DELETE FROM equipment WHERE id=?", (eid,))
        return redirect(url_for("equipment"))

    # ------------------------------------------------------------ marketplace
    @app.route("/market")
    @login_required
    def market():
        s = request.args.get("q", "").strip()[:60]
        sql = """SELECT l.*,u.name seller,u.phone FROM listings l JOIN users u ON u.id=l.user_id
                 WHERE l.hidden=0"""
        args = []
        if s:
            sql += " AND (l.produce LIKE ? OR l.location LIKE ?)"
            args += [f"%{s}%", f"%{s}%"]
        rows = q(sql + " ORDER BY l.sold,l.created DESC LIMIT 100", args)
        return render_template("market.html", rows=rows, s=s)

    @app.route("/market/new", methods=["GET", "POST"])
    @roles("farmer")
    def market_new():
        if request.method == "POST":
            try:
                run("""INSERT INTO listings(user_id,produce,quantity,unit,price,location,details)
                       VALUES(?,?,?,?,?,?,?)""",
                    (g.user["id"], clean("produce", 60), num("quantity", 0.01, 1e8),
                     choice("unit", UNITS), num("price", 0.01, 1e8), clean("location", 80),
                     clean("details", 400, False)))
                return redirect(url_for("market"))
            except ValueError:
                bad()
        return render_template("market_new.html", units=UNITS)

    @app.route("/market/<int:lid>/sold", methods=["POST"])
    @roles("farmer", "admin")
    def market_sold(lid):
        l = own_or_404("listings", lid)
        run("UPDATE listings SET sold=? WHERE id=?", (0 if l["sold"] else 1, lid))
        return redirect(url_for("market"))

    @app.route("/market/<int:lid>/delete", methods=["POST"])
    @roles("farmer", "admin")
    def market_delete(lid):
        own_or_404("listings", lid)
        run("DELETE FROM listings WHERE id=?", (lid,))
        return redirect(url_for("market"))

    # ------------------------------------------------------------ admin
    @app.route("/admin")
    @roles("admin")
    def admin():
        users = q("""SELECT * FROM users WHERE role!='admin' ORDER BY created DESC LIMIT 200""")
        reports = q("""SELECT r.*,u.name reporter FROM reports r JOIN users u ON u.id=r.reporter_id
                       WHERE r.status='open' ORDER BY r.created""")
        enriched = []
        for r in reports:
            table = {"post": "posts", "listing": "listings", "equipment": "equipment"}[r["target_type"]]
            col = "title" if r["target_type"] != "listing" else "produce"
            tgt = q(f"SELECT {col} label,hidden FROM {table} WHERE id=?", (r["target_id"],), one=True)
            enriched.append((r, tgt))
        listings = q("""SELECT l.*,u.name seller FROM listings l JOIN users u ON u.id=l.user_id
                        ORDER BY l.created DESC LIMIT 50""")
        equip = q("""SELECT e.*,u.name owner FROM equipment e JOIN users u ON u.id=e.user_id
                     ORDER BY e.created DESC LIMIT 50""")
        counts = {
            "users": q("SELECT COUNT(*) c FROM users WHERE role!='admin'", one=True)["c"],
            "posts": q("SELECT COUNT(*) c FROM posts", one=True)["c"],
            "listings": q("SELECT COUNT(*) c FROM listings", one=True)["c"],
            "reports": len(reports),
        }
        return render_template("admin.html", users=users, reports=enriched,
                               listings=listings, equip=equip, counts=counts)

    @app.route("/admin/user/<int:uid>/ban", methods=["POST"])
    @roles("admin")
    def admin_ban(uid):
        u = q("SELECT * FROM users WHERE id=? AND role!='admin'", (uid,), one=True)
        if not u:
            abort(404)
        run("UPDATE users SET banned=? WHERE id=?", (0 if u["banned"] else 1, uid))
        return redirect(url_for("admin"))

    @app.route("/admin/hide/<target>/<int:tid>", methods=["POST"])
    @roles("admin")
    def admin_hide(target, tid):
        table = {"post": "posts", "listing": "listings", "equipment": "equipment"}.get(target)
        if not table:
            abort(404)
        row = q(f"SELECT hidden FROM {table} WHERE id=?", (tid,), one=True)
        if not row:
            abort(404)
        run(f"UPDATE {table} SET hidden=? WHERE id=?", (0 if row["hidden"] else 1, tid))
        return redirect(url_for("admin"))

    @app.route("/admin/report/<int:rid>/<action>", methods=["POST"])
    @roles("admin")
    def admin_report(rid, action):
        r = q("SELECT * FROM reports WHERE id=?", (rid,), one=True)
        if not r or action not in ("hide", "dismiss"):
            abort(404)
        if action == "hide":
            table = {"post": "posts", "listing": "listings", "equipment": "equipment"}[r["target_type"]]
            run(f"UPDATE {table} SET hidden=1 WHERE id=?", (r["target_id"],))
        run("UPDATE reports SET status=? WHERE id=?",
            ("actioned" if action == "hide" else "dismissed", rid))
        return redirect(url_for("admin"))

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(400)
    def err(e):
        return render_template("error.html", code=e.code), e.code

    @app.post("/api/support-chat")
    def support_chat():
        data = request.get_json(silent=True) or {}
        message = str(data.get("message", "")).strip().lower()[:300]

        if not message:
            reply = "Type a question and I’ll try to help."
        elif any(word in message for word in ("login", "log in", "password", "கடவுச்சொல்", "உள்நுழை")):
            reply = "To log in, enter your registered mobile number and password. Use Settings to change your password."
        elif any(word in message for word in ("weather", "rain", "வானிலை", "மழை")):
            reply = "Choose your district in Settings to get local weather. The Weather page shows the forecast."
        elif any(word in message for word in ("crop", "பயிர்")):
            reply = "Open Crops and choose Add crop. Enter the crop, planting date, and field details."
        elif any(word in message for word in ("task", "guide", "irrigation", "வேலை", "பாசனம்")):
            reply = "Open Today to see the Daily Task Guide. Add a crop and set your district for advice based on crop stage and weather."
        elif any(word in message for word in ("market", "sell", "சந்தை", "விற்பனை")):
            reply = "Open Market to list produce for sale or search listings."
        elif any(word in message for word in ("hello", "hi", "வணக்கம்")):
            reply = "Hello! Ask me about login, crops, weather, daily tasks, or the market."
        else:
            reply = "I can help with login, crops, weather, daily tasks, and the market. Ask about one of these."

        return jsonify({"reply": reply})
      
    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
