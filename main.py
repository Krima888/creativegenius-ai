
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
from google import genai
from google.genai import types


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
# DATABASE INITIALIZATION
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
# REGISTRATION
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
            flash(
                "Your password must contain between 8 and 128 characters.",
                "error"
            )
            return render_template("register.html")

        password_hash = generate_password_hash(password)

        db = get_db()

        try:
            db.execute("""
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
            """, (username, email, password_hash))

            db.commit()

            flash(
                "Your account has been created. You can now log in.",
                "success"
            )

            return redirect(url_for("login"))

        except sqlite3.IntegrityError:
            flash("An account with that email already exists.", "error")

    return render_template("register.html")


# =========================================================
# LOGIN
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

        if user and check_password_hash(
            user["password_hash"], password
        ):

            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["username"] = user["username"]

            flash("Welcome back!", "success")

            return redirect(url_for("dashboard"))

        flash("Incorrect email or password.", "error")

    return render_template("login.html")


# =========================================================
# DASHBOARD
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
# AI WRITER PAGE
# =========================================================

@app.route("/ai-writer")
@login_required
def ai_writer():
    return render_template("ai_writer.html")


# =========================================================
# GEMINI AI CONTENT GENERATION
# =========================================================

@app.route("/api/ai-writer", methods=["POST"])
@login_required
def generate_ai_content():

    data = request.get_json(silent=True) or {}

    topic = str(data.get("topic", "")).strip()
    content_type = str(data.get("contentType", "Blog post")).strip()
    tone = str(data.get("tone", "Professional")).strip()
    length = str(data.get("length", "Medium")).strip()

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please enter your instructions."
        }), 400

    if len(topic) > 5000:
        return jsonify({
            "success": False,
            "error": "Your instructions are too long. Maximum is 5,000 characters."
        }), 400

    allowed_types = {
        "Blog post",
        "Essay",
        "Social media caption",
        "Professional email",
        "Story",
        "Product description",
        "Advertisement",
        "Speech",
        "General article"
    }

    allowed_tones = {
        "Professional",
        "Friendly",
        "Creative",
        "Persuasive",
        "Academic",
        "Casual",
        "Inspirational"
    }

    allowed_lengths = {
        "Short",
        "Medium",
        "Long"
    }

    if content_type not in allowed_types:
        return jsonify({
            "success": False,
            "error": "Invalid content type."
        }), 400

    if tone not in allowed_tones:
        return jsonify({
            "success": False,
            "error": "Invalid writing tone."
        }), 400

    if length not in allowed_lengths:
        return jsonify({
            "success": False,
            "error": "Invalid content length."
        }), 400

    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        return jsonify({
            "success": False,
            "error": "AI service is not configured yet. Please add GEMINI_API_KEY to your environment variables."
        }), 503

    length_instructions = {
        "Short": "Write approximately 150 to 250 words.",
        "Medium": "Write approximately 400 to 600 words.",
        "Long": "Write approximately 800 to 1200 words."
    }

    prompt = f"""
You are CreativeGenius AI, a skilled and helpful professional writer.

Create original, high-quality content using the instructions below.

USER INSTRUCTIONS:
{topic}

CONTENT TYPE:
{content_type}

WRITING TONE:
{tone}

LENGTH:
{length_instructions[length]}

IMPORTANT REQUIREMENTS:
- Follow the user's instructions carefully.
- Make the writing clear, useful and engaging.
- Use appropriate headings and paragraphs where necessary.
- Avoid unnecessary repetition.
- Do not invent facts, statistics or sources.
- Return the finished content directly.
- Do not explain your internal process.
"""

    client = None

    try:

        client = genai.Client(api_key=api_key)

        response = client.models.generate_content(
            model=os.environ.get(
                "GEMINI_MODEL",
                "gemini-3.8-flash"
            ),
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.7,
                max_output_tokens=3000
            )
        )

        generated_text = response.text

        if not generated_text or not generated_text.strip():
            return jsonify({
                "success": False,
                "error": "The AI did not return any text. Please try again."
            }), 502

        generated_text = generated_text.strip()

        # Save the generated content to the user's projects.
        db = get_db()

        title = topic[:75].strip()

        db.execute("""
            INSERT INTO projects (
                user_id,
                title,
                content,
                project_type,
                updated_at
            )
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, (
            session["user_id"],
            title,
            generated_text,
            "AI Writer"
        ))

        db.commit()

        return jsonify({
            "success": True,
            "content": generated_text,
            "message": "Your content has been generated and saved."
        })

    except Exception:
        app.logger.exception("Gemini content generation failed.")

        return jsonify({
            "success": False,
            "error": "Content generation failed. Please check your API configuration, usage limits and connection, then try again."
        }), 502

    finally:
        if client is not None:
            client.close()


# =========================================================
# LOGOUT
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
