
import os
import sqlite3
from pathlib import Path
from functools import wraps
from datetime import timedelta

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    session,
    g,
    jsonify
)

from werkzeug.security import generate_password_hash, check_password_hash


# =========================================================
# APPLICATION CONFIGURATION
# =========================================================

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "creativegenius.db"

app = Flask(
    __name__,
    template_folder="templates",
    static_folder="static"
)

app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY",
    "development-key-change-before-deployment"
)

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("COOKIE_SECURE", "false").lower() == "true"
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)


# =========================================================
# DATABASE CONNECTION
# =========================================================

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")

    return g.db


@app.teardown_appcontext
def close_db(error=None):
    db = g.pop("db", None)

    if db is not None:
        db.close()


# =========================================================
# DATABASE TABLES
# =========================================================

def initialize_database():
    db = sqlite3.connect(DATABASE)

    db.execute("PRAGMA foreign_keys = ON")

    db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    db.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            content TEXT,
            project_type TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
                ON DELETE CASCADE
        )
    """)

    db.commit()
    db.close()


initialize_database()


# =========================================================
# LOGIN PROTECTION
# =========================================================

def login_required(function):
    @wraps(function)
    def decorated_function(*args, **kwargs):

        if "user_id" not in session:
            flash("Please log in to access your workspace.", "error")
            return redirect(url_for("login"))

        return function(*args, **kwargs)

    return decorated_function


# =========================================================
# HOMEPAGE
# =========================================================

@app.route("/")
def index():
    return render_template("index.html")


# =========================================================
# USER REGISTRATION
# =========================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not email or not password:
            flash("Please complete all fields.", "error")
            return render_template("register.html")

        if len(username) > 50:
            flash("Your username must be 50 characters or fewer.", "error")
            return render_template("register.html")

        if len(email) > 254 or "@" not in email:
            flash("Please enter a valid email address.", "error")
            return render_template("register.html")

        if len(password) < 8 or len(password) > 128:
            flash("Your password must contain between 8 and 128 characters.", "error")
            return render_template("register.html")

        password_hash = generate_password_hash(password)

        db = get_db()

        try:
            db.execute("""
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
            """, (username, email, password_hash))

            db.commit()

            flash("Your account has been created. You can now log in.", "success")
            return redirect(url_for("login"))

        except sqlite3.IntegrityError:
            flash("An account with that email already exists.", "error")

    return render_template("register.html")


# =========================================================
# USER LOGIN
# =========================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        db = get_db()

        user = db.execute("""
            SELECT * FROM users
            WHERE email = ?
        """, (email,)).fetchone()

        if user and check_password_hash(user["password_hash"], password):

            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["username"] = user["username"]

            flash("Welcome back!", "success")

            return redirect(url_for("dashboard"))

        flash("Incorrect email or password.", "error")

    return render_template("login.html")


# =========================================================
# USER DASHBOARD
# =========================================================

@app.route("/dashboard")
@login_required
def dashboard():

    db = get_db()

    projects = db.execute("""
        SELECT *
        FROM projects
        WHERE user_id = ?
        ORDER BY updated_at DESC
        LIMIT 10
    """, (session["user_id"],)).fetchall()

    return render_template(
        "dashboard.html",
        username=session.get("username", "Creator"),
        projects=projects
    )


# =========================================================
# AI WRITER
# =========================================================

@app.route("/ai-writer", methods=["GET", "POST"])
@login_required
def ai_writer():

    if request.method == "POST":
        flash(
            "The AI Writer interface is ready. AI generation will be "
            "connected in the next development step.",
            "info"
        )

    return render_template("ai_writer.html")


# =========================================================
# USER LOGOUT
# =========================================================

@app.route("/logout")
def logout():

    session.clear()

    flash("You have been logged out.", "success")

    return redirect(url_for("index"))


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route("/health")
def health():

    try:
        db = get_db()
        db.execute("SELECT 1").fetchone()

        return jsonify({
            "status": "healthy",
            "application": "CreativeGenius AI",
            "database": "connected"
        })

    except Exception:
        return jsonify({
            "status": "error",
            "application": "CreativeGenius AI",
            "database": "unavailable"
        }), 500


# =========================================================
# APPLICATION START
# =========================================================

if __name__ == "__main__":

    port = int(os.environ.get("PORT", 5000))

    app.run(
        host="0.0.0.0",
        port=port,
        debug=False
    )
