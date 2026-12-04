
import os
import re
import sqlite3
import logging
import threading
from datetime import datetime, timezone

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, jsonify, flash
)
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps

from google import genai
from google.genai import types


# =========================================================
# APPLICATION CONFIGURATION
# =========================================================

app = Flask(
    __name__,
    template_folder="templates",
    static_folder="static"
)

app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(32).hex()

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "true").lower() == "true",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 7,
    MAX_CONTENT_LENGTH=10 * 1024 * 1024
)

logging.basicConfig(level=logging.INFO)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "creativegenius.db")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()

# Serialize database writes within this application worker.
DB_WRITE_LOCK = threading.RLock()


# =========================================================
# DATABASE CONNECTION
# =========================================================

def get_db():
    connection = sqlite3.connect(
        DB_PATH,
        timeout=60,
        check_same_thread=False
    )

    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 60000")
    connection.execute("PRAGMA foreign_keys = ON")

    return connection


def execute_write(query, parameters=()):
    """Execute a short database write with serialized access."""
    with DB_WRITE_LOCK:
        connection = get_db()

        try:
            cursor = connection.execute(query, parameters)
            connection.commit()
            return cursor.lastrowid

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()


def initialize_database():
    connection = get_db()

    try:
        # WAL allows readers while a writer is working.
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.OperationalError:
            app.logger.exception("Could not enable SQLite WAL mode")

        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                project_type TEXT DEFAULT 'AI Writer',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # Safely update older projects tables without deleting existing records.
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(projects)").fetchall()
        }

        if "updated_at" not in columns:
            connection.execute("""
                ALTER TABLE projects
                ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_projects_user
            ON projects(user_id)
        """)

        connection.commit()
        app.logger.info("CreativeGenius AI database initialized.")

    finally:
        connection.close()


initialize_database()


# =========================================================
# USER HELPERS
# =========================================================

def get_current_user():
    user_id = session.get("user_id")

    if not user_id:
        return None

    connection = get_db()

    try:
        return connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()
    finally:
        connection.close()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))

        user = get_current_user()

        if not user:
            session.clear()
            return redirect(url_for("login"))

        return view(*args, **kwargs)

    return wrapped


# =========================================================
# PROJECT HELPERS
# =========================================================

def save_project(user_id, title, content, project_type="AI Writer"):
    return execute_write("""
        INSERT INTO projects
        (user_id, title, content, project_type, created_at, updated_at)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
    """, (user_id, title, content, project_type))


def get_user_projects(user_id, limit=None):
    connection = get_db()

    try:
        query = """
            SELECT * FROM projects
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
        """

        parameters = [user_id]

        if limit:
            query += " LIMIT ?"
            parameters.append(limit)

        return connection.execute(query, parameters).fetchall()

    finally:
        connection.close()


# =========================================================
# GEMINI AI ENGINE
# =========================================================

def generate_ai_content(prompt, temperature=0.8, max_tokens=4096):
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "AI is not configured. Please check the GEMINI_API_KEY setting."
        )

    client = genai.Client(api_key=GEMINI_API_KEY)

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_tokens
        )
    )

    result = response.text

    if not result or not result.strip():
        raise RuntimeError(
            "The AI returned an empty response. Please try again."
        )

    return result.strip()


def get_output_tokens(length, word_count=None):
    if word_count:
        try:
            count = max(50, min(int(word_count), 6000))
            return min(8192, max(1024, int(count * 1.8)))
        except (ValueError, TypeError):
            pass

    length = str(length or "Medium").lower()

    if length == "short":
        return 1200

    if length == "long":
        return 6000

    return 3000


# =========================================================
# ERROR RESPONSE HELPERS
# =========================================================

@app.errorhandler(404)
def page_not_found(error):
    if request.path.startswith("/api/"):
        return jsonify({
            "success": False,
            "error": "The requested API endpoint was not found."
        }), 404

    return "Page not found.", 404


@app.errorhandler(500)
def internal_server_error(error):
    app.logger.exception("Internal server error")

    if request.path.startswith("/api/"):
        return jsonify({
            "success": False,
            "error": "An unexpected server error occurred."
        }), 500

    return "An unexpected server error occurred.", 500


# =========================================================
# HOME PAGE
# =========================================================

@app.route("/")
def index():
    return render_template("index.html")


# =========================================================
# REGISTER
# =========================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":

        username = (
            request.form.get("username")
            or request.form.get("name")
            or ""
        ).strip()

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = (
            request.form.get("confirm_password")
            or request.form.get("confirm-password")
            or ""
        )

        if not username or not email or not password:
            flash("Please complete all required fields.", "error")
            return render_template("register.html")

        if len(username) < 2:
            flash("Your username must contain at least 2 characters.", "error")
            return render_template("register.html")

        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            flash("Please enter a valid email address.", "error")
            return render_template("register.html")

        if len(password) < 8:
            flash("Your password must contain at least 8 characters.", "error")
            return render_template("register.html")

        if confirm_password and password != confirm_password:
            flash("Your passwords do not match.", "error")
            return render_template("register.html")

        connection = get_db()

        try:
            existing = connection.execute("""
                SELECT id FROM users
                WHERE email = ? OR username = ?
            """, (email, username)).fetchone()

            if existing:
                flash("That email or username is already registered.", "error")
                return render_template("register.html")

        finally:
            connection.close()

        try:
            execute_write("""
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
            """, (
                username,
                email,
                generate_password_hash(password)
            ))

            flash("Your account has been created. Please log in.", "success")
            return redirect(url_for("login"))

        except sqlite3.IntegrityError:
            flash("That email or username is already registered.", "error")

        except sqlite3.OperationalError:
            app.logger.exception("Database error during registration")
            flash(
                "The database is busy. Please wait a moment and try again.",
                "error"
            )

        except Exception:
            app.logger.exception("Registration failed")
            flash("Registration failed. Please try again.", "error")

    return render_template("register.html")


# =========================================================
# LOGIN
# =========================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":

        email = (
            request.form.get("email")
            or request.form.get("username")
            or ""
        ).strip().lower()

        password = request.form.get("password", "")

        connection = get_db()

        try:
            user = connection.execute("""
                SELECT * FROM users
                WHERE email = ? OR username = ?
            """, (email, email)).fetchone()

        finally:
            connection.close()

        if user and check_password_hash(user["password_hash"], password):

            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session.permanent = True

            return redirect(url_for("dashboard"))

        flash("Incorrect email/username or password.", "error")

    return render_template("login.html")


# =========================================================
# LOGOUT
# =========================================================

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


# =========================================================
# DASHBOARD
# =========================================================

@app.route("/dashboard")
@login_required
def dashboard():

    user = get_current_user()
    projects = get_user_projects(user["id"], limit=6)

    connection = get_db()

    try:
        project_count = connection.execute("""
            SELECT COUNT(*) AS total
            FROM projects
            WHERE user_id = ?
        """, (user["id"],)).fetchone()["total"]

    finally:
        connection.close()

    return render_template(
        "dashboard.html",
        user=user,
        username=user["username"],
        projects=projects,
        recent_projects=projects,
        project_count=project_count
    )


# =========================================================
# AI WRITER PAGE
# =========================================================

@app.route("/ai-writer")
@login_required
def ai_writer():
    return render_template(
        "ai_writer.html",
        user=get_current_user()
    )


# =========================================================
# AI WRITER API
# =========================================================

@app.route("/api/ai-writer", methods=["POST"])
@login_required
def api_ai_writer():

    data = request.get_json(silent=True) or {}

    topic = (
        data.get("topic")
        or data.get("prompt")
        or data.get("instructions")
        or ""
    ).strip()

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please enter your instructions first."
        }), 400

    if len(topic) > 10000:
        return jsonify({
            "success": False,
            "error": "Your instructions are too long."
        }), 400

    content_type = data.get("contentType") or data.get("content_type") or "General content"
    tone = data.get("tone", "Professional")
    length = data.get("length", "Medium")
    audience = data.get("audience", "General audience")
    purpose = data.get("purpose", "Inform and engage")
    style = data.get("style", "Clear and engaging")
    language = data.get("language", "English")
    word_count = data.get("wordCount") or data.get("word_count") or ""
    requirements = data.get("requirements", "")

    prompt = f"""
You are CreativeGenius AI, a professional content creation assistant.

Create a high-quality, original piece of content based on the user's instructions.

USER INSTRUCTIONS:
{topic}

CONTENT TYPE:
{content_type}

TARGET AUDIENCE:
{audience}

PURPOSE:
{purpose}

TONE:
{tone}

WRITING STYLE:
{style}

LANGUAGE:
{language}

LENGTH:
{length}

REQUESTED WORD COUNT:
{word_count if word_count else "Use an appropriate length based on the selected length."}

ADDITIONAL REQUIREMENTS:
{requirements if requirements else "None"}

IMPORTANT INSTRUCTIONS:
- Follow the user's actual instructions closely.
- Produce the requested content, not an explanation of how to create it.
- Make the result specific, useful, natural and engaging.
- Avoid generic filler, repetitive paragraphs and unnecessary introductions.
- Use appropriate headings and formatting where useful.
- Do not invent statistics, quotations, sources or factual claims.
- If information is uncertain, clearly qualify it.
- Respect the requested language, tone, audience and format.
- Return the finished content only.
"""

    try:
        content = generate_ai_content(
            prompt,
            temperature=0.8,
            max_tokens=get_output_tokens(length, word_count)
        )

        user = get_current_user()

        title = topic[:75].strip()
        if not title:
            title = "AI Writer Project"

        project_id = save_project(
            user["id"],
            title,
            content,
            "AI Writer"
        )

        return jsonify({
            "success": True,
            "content": content,
            "project_id": project_id,
            "message": "Your content has been created and saved."
        })

    except Exception as error:
        app.logger.exception("AI Writer generation failed")

        return jsonify({
            "success": False,
            "error": str(error) or "AI generation failed. Please try again."
        }), 500


# =========================================================
# SOCIAL MEDIA STUDIO PAGE
# =========================================================

@app.route("/social-media")
@login_required
def social_media():
    return render_template(
        "social_media.html",
        user=get_current_user()
    )


# =========================================================
# SOCIAL MEDIA STUDIO API
# =========================================================

@app.route("/api/social-media", methods=["POST"])
@login_required
def api_social_media():

    data = request.get_json(silent=True) or {}

    topic = (
        data.get("topic")
        or data.get("prompt")
        or data.get("idea")
        or ""
    ).strip()

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please describe what you want to post."
        }), 400

    platform = data.get("platform", "Instagram")
    content_type = data.get("contentType") or data.get("content_type") or "Post caption"
    tone = data.get("tone", "Engaging")
    audience = data.get("audience", "General audience")
    extra = data.get("requirements", "")

    prompt = f"""
You are CreativeGenius AI Social Media Studio.

Create excellent social media content using the following details.

TOPIC OR IDEA:
{topic}

PLATFORM:
{platform}

CONTENT FORMAT:
{content_type}

TONE:
{tone}

TARGET AUDIENCE:
{audience}

EXTRA REQUIREMENTS:
{extra if extra else "None"}

GUIDELINES:
- Make the content suitable for the selected platform.
- Create an engaging opening.
- Use natural, original language.
- Use relevant hashtags when appropriate.
- Include a suitable call to action when useful.
- Avoid unnecessary filler.
- Do not invent facts or claims.
- Return the finished social media content only.
"""

    try:
        content = generate_ai_content(
            prompt,
            temperature=0.9,
            max_tokens=3000
        )

        user = get_current_user()

        project_id = save_project(
            user["id"],
            f"{platform}: {topic[:60]}",
            content,
            "Social Media Studio"
        )

        return jsonify({
            "success": True,
            "content": content,
            "project_id": project_id
        })

    except Exception as error:
        app.logger.exception("Social Media generation failed")

        return jsonify({
            "success": False,
            "error": str(error) or "Social media generation failed."
        }), 500


# =========================================================
# PROJECT HISTORY PAGE
# =========================================================

@app.route("/projects")
@login_required
def projects():

    user = get_current_user()
    all_projects = get_user_projects(user["id"])

    return render_template(
        "projects.html",
        user=user,
        projects=all_projects
    )


# =========================================================
# PROJECTS API
# =========================================================

@app.route("/api/projects", methods=["GET"])
@login_required
def api_projects():

    user = get_current_user()
    all_projects = get_user_projects(user["id"])

    return jsonify({
        "success": True,
        "projects": [
            {
                "id": project["id"],
                "title": project["title"],
                "content": project["content"],
                "project_type": project["project_type"],
                "created_at": project["created_at"]
            }
            for project in all_projects
        ]
    })


@app.route("/api/projects/<int:project_id>", methods=["GET", "DELETE"])
@login_required
def api_project_detail(project_id):

    user = get_current_user()
    connection = get_db()

    try:
        project = connection.execute("""
            SELECT * FROM projects
            WHERE id = ? AND user_id = ?
        """, (project_id, user["id"])).fetchone()

    finally:
        connection.close()

    if not project:
        return jsonify({
            "success": False,
            "error": "Project not found."
        }), 404

    if request.method == "GET":
        return jsonify({
            "success": True,
            "project": {
                "id": project["id"],
                "title": project["title"],
                "content": project["content"],
                "project_type": project["project_type"],
                "created_at": project["created_at"]
            }
        })

    try:
        execute_write("""
            DELETE FROM projects
            WHERE id = ? AND user_id = ?
        """, (project_id, user["id"]))

        return jsonify({
            "success": True,
            "message": "Project deleted."
        })

    except Exception:
        app.logger.exception("Project deletion failed")

        return jsonify({
            "success": False,
            "error": "Could not delete this project."
        }), 500


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route("/health")
def health():

    database_status = "healthy"

    try:
        connection = get_db()
        connection.execute("SELECT 1")
        connection.close()

    except Exception:
        database_status = "error"
        app.logger.exception("Database health check failed")

    return jsonify({
        "application": "CreativeGenius AI",
        "status": "healthy" if database_status == "healthy" else "degraded",
        "database": database_status,
        "ai_configured": bool(GEMINI_API_KEY),
        "model": GEMINI_MODEL
    })


# =========================================================
# RUN LOCALLY
# =========================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
