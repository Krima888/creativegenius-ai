
import os
import sqlite3
from pathlib import Path
from functools import wraps
from datetime import timedelta

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g, jsonify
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

app.secret_key = os.environ.get(
    "SECRET_KEY",
    "development-key-change-before-deployment"
)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "true").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7)
)


# =========================================================
# DATABASE
# =========================================================

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")

    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)

    if db is not None:
        db.close()


def initialize_database():
    with sqlite3.connect(DATABASE) as db:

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
                content TEXT NOT NULL,
                project_type TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id)
                    REFERENCES users(id)
                    ON DELETE CASCADE
            )
        """)

        db.commit()


initialize_database()


# =========================================================
# LOGIN PROTECTION
# =========================================================

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):

        if not session.get("user_id"):
            flash("Please log in to continue.")
            return redirect(url_for("login"))

        return view(*args, **kwargs)

    return wrapped


# =========================================================
# HOME PAGE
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

        if not username or len(username) > 50:
            flash("Enter a valid username.")
            return render_template("register.html")

        if not email or len(email) > 254 or "@" not in email:
            flash("Enter a valid email address.")
            return render_template("register.html")

        if len(password) < 8 or len(password) > 128:
            flash("Your password must contain between 8 and 128 characters.")
            return render_template("register.html")

        password_hash = generate_password_hash(password)

        try:
            db = get_db()

            db.execute(
                """
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
                """,
                (username, email, password_hash)
            )

            db.commit()

            flash("Account created successfully. Please log in.")
            return redirect(url_for("login"))

        except sqlite3.IntegrityError:
            flash("An account with that email already exists.")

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

        user = db.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if user and check_password_hash(
            user["password_hash"], password
        ):

            session.clear()
            session.permanent = True
            session["user_id"] = user["id"]
            session["username"] = user["username"]

            return redirect(url_for("dashboard"))

        flash("Incorrect email or password.")

    return render_template("login.html")


# =========================================================
# USER DASHBOARD
# =========================================================

@app.route("/dashboard")
@login_required
def dashboard():

    db = get_db()

    projects = db.execute(
        """
        SELECT *
        FROM projects
        WHERE user_id = ?
        ORDER BY created_at DESC
        LIMIT 10
        """,
        (session["user_id"],)
    ).fetchall()

    return render_template(
        "dashboard.html",
        username=session.get("username"),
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
# AI WRITER GENERATION API
# =========================================================

@app.route("/api/ai-writer", methods=["POST"])
@login_required
def generate_ai_writer():

    data = request.get_json(silent=True) or {}

    topic = str(data.get("topic", "")).strip()
    content_type = str(data.get("contentType", "")).strip()
    tone = str(data.get("tone", "")).strip()
    length = str(data.get("length", "")).strip()

    allowed_types = [
        "Blog post",
        "Essay",
        "Social media caption",
        "Professional email",
        "Story",
        "Product description",
        "Advertisement",
        "Speech",
        "General article"
    ]

    allowed_tones = [
        "Professional",
        "Friendly",
        "Creative",
        "Persuasive",
        "Academic",
        "Casual",
        "Inspirational"
    ]

    allowed_lengths = ["Short", "Medium", "Long"]

    if not topic or len(topic) > 5000:
        return jsonify({
            "success": False,
            "error": "Enter a topic of up to 5000 characters."
        }), 400

    if content_type not in allowed_types:
        return jsonify({
            "success": False,
            "error": "Invalid content type."
        }), 400

    if tone not in allowed_tones or length not in allowed_lengths:
        return jsonify({
            "success": False,
            "error": "Invalid writing settings."
        }), 400

    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        return jsonify({
            "success": False,
            "error": "AI service is not configured. Please contact the administrator."
        }), 503

    word_targets = {
        "Short": "150–250 words",
        "Medium": "400–600 words",
        "Long": "800–1200 words"
    }

    prompt = f"""
You are CreativeGenius AI, an expert professional writer.

Create original, high-quality content using the following instructions.

Topic: {topic}
Content type: {content_type}
Writing tone: {tone}
Desired length: {word_targets[length]}

Instructions:
- Write clearly and naturally.
- Organize the content appropriately.
- Make it useful and engaging.
- Avoid unnecessary introductions about being an AI.
- Return the finished content.
"""

    client = None

    try:

        client = genai.Client(api_key=api_key)

        response = client.models.generate_content(
            model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.7,
                max_output_tokens=3000
            )
        )

        generated_text = (response.text or "").strip()

        if not generated_text:
            return jsonify({
                "success": False,
                "error": "The AI returned an empty response. Please try again."
            }), 502

        db = get_db()

        db.execute(
            """
            INSERT INTO projects
                (user_id, title, content, project_type)
            VALUES (?, ?, ?, ?)
            """,
            (
                session["user_id"],
                topic[:75],
                generated_text,
                "AI Writer"
            )
        )

        db.commit()

        return jsonify({
            "success": True,
            "content": generated_text,
            "message": "Your content has been generated and saved!"
        })

    except Exception:
        app.logger.exception("AI Writer generation failed")

        return jsonify({
            "success": False,
            "error": "Content generation failed. Please try again."
        }), 502

    finally:
        if client is not None:
            client.close()


# =========================================================
# SOCIAL MEDIA STUDIO PAGE
# =========================================================

@app.route("/social-media")
@login_required
def social_media():
    return render_template("social_media.html")


# =========================================================
# SOCIAL MEDIA STUDIO GENERATION API
# =========================================================

@app.route("/api/social-media", methods=["POST"])
@login_required
def generate_social_media():

    data = request.get_json(silent=True) or {}

    platform = str(data.get("platform", "")).strip()
    content_type = str(data.get("contentType", "")).strip()
    topic = str(data.get("topic", "")).strip()
    tone = str(data.get("tone", "")).strip()
    length = str(data.get("length", "")).strip()

    allowed_platforms = [
        "Instagram",
        "TikTok",
        "Facebook",
        "X (Twitter)",
        "LinkedIn",
        "YouTube"
    ]

    allowed_types = [
        "Caption",
        "Promotional post",
        "Product advertisement",
        "Educational post",
        "Motivational post",
        "Hashtag ideas",
        "Content announcement"
    ]

    allowed_tones = [
        "Engaging",
        "Professional",
        "Funny",
        "Persuasive",
        "Friendly",
        "Inspirational",
        "Trendy"
    ]

    allowed_lengths = ["Short", "Medium", "Long"]

    if not topic or len(topic) > 3000:
        return jsonify({
            "success": False,
            "error": "Enter a content idea of up to 3000 characters."
        }), 400

    if platform not in allowed_platforms:
        return jsonify({
            "success": False,
            "error": "Invalid social media platform."
        }), 400

    if content_type not in allowed_types:
        return jsonify({
            "success": False,
            "error": "Invalid content type."
        }), 400

    if tone not in allowed_tones or length not in allowed_lengths:
        return jsonify({
            "success": False,
            "error": "Invalid writing settings."
        }), 400

    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        return jsonify({
            "success": False,
            "error": "AI service is not configured. Please contact the administrator."
        }), 503

    word_targets = {
        "Short": "approximately 50–100 words",
        "Medium": "approximately 100–200 words",
        "Long": "approximately 200–350 words"
    }

    prompt = f"""
You are CreativeGenius AI, an expert social media content creator.

Create original social media content using these instructions:

Platform: {platform}
Content type: {content_type}
Topic or idea: {topic}
Writing tone: {tone}
Desired length: {word_targets[length]}

Requirements:
- Adapt the writing style to the selected platform.
- Make the content engaging and suitable for the audience.
- Use emojis where appropriate.
- Include relevant hashtags where appropriate.
- Do not invent facts, prices, offers or business details.
- Avoid unnecessary explanations.
- Return only the finished content.
"""

    client = None

    try:

        client = genai.Client(api_key=api_key)

        response = client.models.generate_content(
            model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.8,
                max_output_tokens=2000
            )
        )

        generated_text = (response.text or "").strip()

        if not generated_text:
            return jsonify({
                "success": False,
                "error": "The AI returned an empty response. Please try again."
            }), 502

        db = get_db()

        db.execute(
            """
            INSERT INTO projects
                (user_id, title, content, project_type)
            VALUES (?, ?, ?, ?)
            """,
            (
                session["user_id"],
                f"{platform}: {topic[:60]}",
                generated_text,
                "Social Media Studio"
            )
        )

        db.commit()

        return jsonify({
            "success": True,
            "content": generated_text,
            "message": "Your social media content has been generated and saved!"
        })

    except Exception:
        app.logger.exception("Social Media generation failed")

        return jsonify({
            "success": False,
            "error": "Content generation failed. Please try again."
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

    flash("You have been logged out.")

    return redirect(url_for("login"))


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route("/health")
def health():
    return jsonify({
        "status": "healthy",
        "application": "CreativeGenius AI"
    })


# =========================================================
# APPLICATION START
# =========================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
