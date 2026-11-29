"""Class XI Result Management - web version.

Run locally:   python app.py   then open http://127.0.0.1:5000
Config (environment variables, all optional locally):
  DATABASE_URL    default: mysql+mysqlconnector://root:root@localhost/result_web
  ADMIN_USERNAME  default: manish
  ADMIN_PASSWORD  default: root   (MUST be set when deployed)
  SECRET_KEY      default: dev key (MUST be set when deployed)
"""
import os
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from sqlalchemy import (create_engine, MetaData, Table, Column, Integer, String,
                        select, delete, insert, update, func)
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

# ---------------------------------------------------------------- config
ON_SERVER = bool(os.environ.get("VERCEL") or os.environ.get("RENDER"))
DATABASE_URL = os.environ.get("DATABASE_URL",
                              "mysql+mysqlconnector://root:root@localhost/result_web")
# Hosting dashboards often give "postgres://" or "postgresql://" - use the psycopg driver.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgresql://"):]

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "manish")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "" if ON_SERVER else "root")

app = Flask(__name__, template_folder=".")
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True)

# ---------------------------------------------------------------- subjects & exams
SUBJECTS = {"english": "English", "physics": "Physics", "chemistry": "Chemistry",
            "maths": "Maths", "biology": "Biology", "cs": "Computer Science", "hindi": "Hindi"}
STREAMS = {
    "PCM+CS":    ["english", "physics", "chemistry", "maths", "cs"],
    "PCB+CS":    ["english", "physics", "chemistry", "biology", "cs"],
    "PCM+Hindi": ["english", "physics", "chemistry", "maths", "hindi"],
    "PCB+Hindi": ["english", "physics", "chemistry", "biology", "hindi"],
}
PRACTICAL = {"physics", "chemistry", "biology", "cs"}   # subjects with a practical exam
EXAMS = {"pt1": "Periodic Test I", "pt2": "Periodic Test II", "hy": "Half Yearly",
         "pe": "Practical Exam", "ae": "Annual Exam"}


def max_marks(exam, subject):
    """Maximum raw marks a teacher can enter (None = no such paper)."""
    if exam in ("pt1", "pt2"):
        return 40
    if exam in ("hy", "ae"):
        return 70 if subject in PRACTICAL else 80
    if exam == "pe":
        return 30 if subject in PRACTICAL else None
    return None


def weight(exam, subject):
    """How much each exam counts towards the final 100."""
    if exam in ("pt1", "pt2"):
        return 10
    if exam == "hy":
        return 30
    if exam == "pe":
        return 15 if subject in PRACTICAL else 0
    if exam == "ae":
        return 35 if subject in PRACTICAL else 50   # no practical -> annual carries 50
    return 0


def grade(total):
    """CBSE-style grade from a total out of 100."""
    for cutoff, g in ((91, "A1"), (81, "A2"), (71, "B1"), (61, "B2"),
                      (51, "C1"), (41, "C2"), (33, "D")):
        if total >= cutoff:
            return g
    return "E"


# ---------------------------------------------------------------- database
def _ensure_mysql_database(url):
    u = make_url(url)
    if u.drivername.startswith("mysql") and u.database:
        eng = create_engine(u.set(database=None))
        with eng.begin() as con:
            con.exec_driver_sql(f"CREATE DATABASE IF NOT EXISTS `{u.database}`")
        eng.dispose()


metadata = MetaData()
school_t = Table("school", metadata,
                 Column("id", Integer, primary_key=True),
                 Column("name", String(100)), Column("address", String(150)),
                 Column("cbse_no", String(20)), Column("school_no", String(20)),
                 Column("website", String(100)), Column("session", String(20)))
students_t = Table("students", metadata,
                   Column("rollno", Integer, primary_key=True, autoincrement=False),
                   Column("name", String(60), nullable=False),
                   Column("father", String(60)), Column("mother", String(60)),
                   Column("dob", String(20)), Column("stream", String(20), nullable=False))
marks_t = Table("marks", metadata,
                Column("rollno", Integer, primary_key=True, autoincrement=False),
                Column("exam", String(5), primary_key=True),
                Column("subject", String(15), primary_key=True),
                Column("marks", Integer, nullable=False))

_engine = None


def db():
    """Create the engine (and tables) on first use."""
    global _engine
    if _engine is None:
        if not DATABASE_URL.startswith("sqlite"):
            try:
                _ensure_mysql_database(DATABASE_URL)
            except Exception as e:
                # e.g. cloud DB without CREATE DATABASE rights - it should already exist
                print("Note: could not auto-create the database:", e)
        kwargs = {"poolclass": NullPool} if ON_SERVER else {"pool_pre_ping": True}
        if DATABASE_URL.startswith("postgresql"):
            # Supabase's connection pooler doesn't support prepared statements
            kwargs["connect_args"] = {"prepare_threshold": None}
        engine = create_engine(DATABASE_URL, **kwargs)
        metadata.create_all(engine)
        _engine = engine   # only remember it once the tables exist
    return _engine


def get_school():
    with db().connect() as con:
        row = con.execute(select(school_t).where(school_t.c.id == 1)).mappings().first()
    return dict(row) if row else None


def get_students():
    with db().connect() as con:
        return [dict(r) for r in con.execute(select(students_t).order_by(students_t.c.rollno)).mappings()]


def get_student(rollno):
    with db().connect() as con:
        r = con.execute(select(students_t).where(students_t.c.rollno == rollno)).mappings().first()
    return dict(r) if r else None


def get_marks(rollno=None, exam=None):
    """Return {(rollno, exam, subject): marks}."""
    q = select(marks_t)
    if rollno is not None:
        q = q.where(marks_t.c.rollno == rollno)
    if exam is not None:
        q = q.where(marks_t.c.exam == exam)
    with db().connect() as con:
        return {(r.rollno, r.exam, r.subject): r.marks for r in con.execute(q)}


def build_result(student, marks):
    """Compute the report-card rows for one student."""
    rows, complete, failed = [], True, []
    for subj in STREAMS[student["stream"]]:
        row = {"subject": SUBJECTS[subj], "cells": {}, "total": 0.0}
        for exam in EXAMS:
            mx = max_marks(exam, subj)
            if mx is None:
                row["cells"][exam] = None          # paper doesn't exist (no practical)
                continue
            raw = marks.get((student["rollno"], exam, subj))
            if raw is None:
                complete = False
                row["cells"][exam] = "missing"
                continue
            scaled = raw * weight(exam, subj) / mx
            row["cells"][exam] = round(scaled, 1)
            row["total"] += scaled
        row["total"] = round(row["total"])
        row["grade"] = grade(row["total"])
        if row["grade"] == "E":
            failed.append(row["subject"])
        rows.append(row)
    grand = sum(r["total"] for r in rows)
    return {"rows": rows, "complete": complete, "grand": grand,
            "percent": round(grand / (len(rows) * 100) * 100, 2) if rows else 0,
            "failed": failed}


# ---------------------------------------------------------------- auth
def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not session.get("user"):
            return redirect(url_for("login", next=request.path))
        return view(*a, **kw)
    return wrapped


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if not ADMIN_PASSWORD:
            flash("ADMIN_PASSWORD is not set on the server. Add it in your hosting settings.", "error")
        elif (request.form.get("username", "").strip().lower() == ADMIN_USERNAME.lower()
              and request.form.get("password") == ADMIN_PASSWORD):
            session["user"] = ADMIN_USERNAME
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
        else:
            flash("Wrong username or password.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- pages
@app.route("/")
@login_required
def home():
    students = get_students()
    return render_template("home.html", school=get_school(), count=len(students))


@app.route("/school", methods=["GET", "POST"])
@login_required
def school():
    fields = ["name", "address", "cbse_no", "school_no", "website", "session"]
    if request.method == "POST":
        data = {f: request.form.get(f, "").strip() for f in fields}
        if not all(data.values()):
            flash("Please fill in every field.", "error")
            return render_template("school.html", school=data)
        with db().begin() as con:
            con.execute(delete(school_t).where(school_t.c.id == 1))
            con.execute(insert(school_t).values(id=1, **data))
        flash("School details saved.", "ok")
        return redirect(url_for("school"))
    return render_template("school.html", school=get_school() or {})


@app.route("/school/delete", methods=["POST"])
@login_required
def school_delete():
    with db().begin() as con:
        con.execute(delete(school_t))
    flash("School details deleted.", "ok")
    return redirect(url_for("school"))


@app.route("/students")
@login_required
def students():
    return render_template("students.html", students=get_students())


def _student_form_data(rollno=None):
    data = {k: request.form.get(k, "").strip() for k in ("rollno", "name", "father", "mother", "dob", "stream")}
    if rollno is not None:          # editing: roll no can't change
        data["rollno"] = str(rollno)
    errors = []
    if not all(data[k] for k in ("rollno", "name", "father", "mother", "dob")):
        errors.append("Please fill in every field.")
    if data["rollno"] and not data["rollno"].isdigit():
        errors.append("Roll number must be a whole number.")
    if data["stream"] not in STREAMS:
        errors.append("Choose a subject combination.")
    return data, errors


@app.route("/students/new", methods=["GET", "POST"])
@login_required
def student_new():
    if request.method == "POST":
        data, errors = _student_form_data()
        if not errors and get_student(int(data["rollno"])):
            errors.append(f"Roll no {data['rollno']} already exists.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("student_form.html", s=data, new=True)
        data["rollno"] = int(data["rollno"])
        with db().begin() as con:
            con.execute(insert(students_t).values(**data))
        flash(f"Added {data['name']}.", "ok")
        return redirect(url_for("students"))
    return render_template("student_form.html", s={"stream": "PCM+CS"}, new=True)


@app.route("/students/<int:rollno>/edit", methods=["GET", "POST"])
@login_required
def student_edit(rollno):
    s = get_student(rollno) or abort(404)
    if request.method == "POST":
        data, errors = _student_form_data(rollno)
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("student_form.html", s=data, new=False)
        data["rollno"] = rollno
        with db().begin() as con:
            con.execute(update(students_t).where(students_t.c.rollno == rollno).values(**data))
            if data["stream"] != s["stream"]:   # drop marks for subjects no longer taken
                con.execute(delete(marks_t).where(marks_t.c.rollno == rollno,
                                                  marks_t.c.subject.not_in(STREAMS[data["stream"]])))
        flash("Student updated.", "ok")
        return redirect(url_for("students"))
    return render_template("student_form.html", s=s, new=False)


@app.route("/students/<int:rollno>/delete", methods=["POST"])
@login_required
def student_delete(rollno):
    with db().begin() as con:
        con.execute(delete(marks_t).where(marks_t.c.rollno == rollno))
        con.execute(delete(students_t).where(students_t.c.rollno == rollno))
    flash(f"Deleted roll no {rollno}.", "ok")
    return redirect(url_for("students"))


@app.route("/marks")
@login_required
def marks_menu():
    return render_template("marks_menu.html", exams=EXAMS)


@app.route("/marks/<exam>", methods=["GET", "POST"])
@login_required
def marks_entry(exam):
    if exam not in EXAMS:
        abort(404)
    studs = get_students()
    subjects = [s for s in SUBJECTS if max_marks(exam, s) is not None]
    if request.method == "POST":
        errors, to_save, to_clear = [], [], []
        for st in studs:
            for subj in STREAMS[st["stream"]]:
                mx = max_marks(exam, subj)
                if mx is None:
                    continue
                key = f"m_{st['rollno']}_{subj}"
                val = request.form.get(key, "").strip()
                if val == "":
                    to_clear.append((st["rollno"], subj))
                elif not val.isdigit() or int(val) > mx:
                    errors.append(f"Roll {st['rollno']} {SUBJECTS[subj]}: '{val}' is not a number from 0 to {mx}.")
                else:
                    to_save.append((st["rollno"], subj, int(val)))
        if errors:
            for e in errors:
                flash(e, "error")
            entered = {(int(k.split("_")[1]), exam, k.split("_", 2)[2]): v
                       for k, v in request.form.items() if k.startswith("m_")}
            return render_template("marks_entry.html", exam=exam, title=EXAMS[exam], students=studs,
                                   subjects=subjects, marks=entered, streams=STREAMS,
                                   max_marks=max_marks, names=SUBJECTS)
        with db().begin() as con:
            con.execute(delete(marks_t).where(marks_t.c.exam == exam))
            if to_save:
                con.execute(insert(marks_t), [{"rollno": r, "exam": exam, "subject": s, "marks": m}
                                              for r, s, m in to_save])
        flash(f"{EXAMS[exam]} marks saved.", "ok")
        return redirect(url_for("marks_entry", exam=exam))
    return render_template("marks_entry.html", exam=exam, title=EXAMS[exam], students=studs,
                           subjects=subjects, marks=get_marks(exam=exam), streams=STREAMS,
                           max_marks=max_marks, names=SUBJECTS)


@app.route("/results")
@login_required
def results():
    marks = get_marks()
    rows = []
    for st in get_students():
        r = build_result(st, marks)
        status = ("Incomplete" if not r["complete"] else
                  "Promoted" if not r["failed"] else
                  "Supplementary" if len(r["failed"]) <= 2 else "Not promoted")
        rows.append({"s": st, "r": r, "status": status})
    filt = request.args.get("show", "all")
    if filt == "promoted":
        rows = [x for x in rows if x["status"] == "Promoted"]
    elif filt == "supplementary":
        rows = [x for x in rows if x["status"] == "Supplementary"]
    return render_template("results.html", rows=rows, show=filt)


@app.route("/results/<int:rollno>")
@login_required
def report(rollno):
    st = get_student(rollno) or abort(404)
    return render_template("report.html", s=st, school=get_school(), exams=EXAMS,
                           r=build_result(st, get_marks(rollno=rollno)),
                           weight=weight, practical=PRACTICAL)


@app.context_processor
def inject():
    return {"streams": STREAMS}


if __name__ == "__main__":
    print("Open http://127.0.0.1:5000 in your browser")
    app.run(debug=True)
