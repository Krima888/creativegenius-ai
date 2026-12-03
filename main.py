
import os
import re
import sqlite3
import secrets
import logging
from datetime import timedelta
from functools import wraps

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash
from google import genai
from google.genai import types


# =========================================================
# APP CONFIGURATION
# =========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, "creativegenius.db")

app = Flask(
    __name__,
    template_folder="templates",
    static_folder="static"
)

app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "true").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=5 * 1024 * 1024
)

logging.basicConfig(level=logging.INFO)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip()


# =========================================================
# DATABASE
# =========================================================

def get_db():
    conn = sqlite3.connect(DATABASE, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize_database():
    conn = get_db()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            project_type TEXT DEFAULT 'General',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    conn.commit()
    conn.close()


initialize_database()


# =========================================================
# AUTHENTICATION
# =========================================================

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return jsonify({
                    "success": False,
                    "error": "Please log in to use this studio."
                }), 401

            flash("Please log in to continue.")
            return redirect(url_for("login"))

        return view(*args, **kwargs)

    return wrapped


# =========================================================
# GEMINI AI ENGINE
# =========================================================

def generate_ai_content(prompt, max_tokens=3000):
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "The AI service is not configured. Please add GEMINI_API_KEY "
            "in your Render environment variables."
        )

    client = genai.Client(api_key=GEMINI_API_KEY)

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.8,
                max_output_tokens=max_tokens
            )
        )

        result = (response.text or "").strip()

        if not result:
            raise RuntimeError(
                "The AI returned an empty response. Please try again."
            )

        return result

    finally:
        close_method = getattr(client, "close", None)
        if callable(close_method):
            close_method()


# =========================================================
# PROJECT MANAGEMENT
# =========================================================

def save_project(user_id, title, content, project_type):
    conn = get_db()

    conn.execute("""
        INSERT INTO projects
        (user_id, title, content, project_type)
        VALUES (?, ?, ?, ?)
    """, (
        user_id,
        title[:150],
        content,
        project_type
    ))

    conn.commit()
    conn.close()


def get_user_projects(user_id, limit=10):
    conn = get_db()

    projects = conn.execute("""
        SELECT id, title, content, project_type,
               created_at, updated_at
        FROM projects
        WHERE user_id = ?
        ORDER BY created_at DESC
        LIMIT ?
    """, (user_id, limit)).fetchall()

    conn.close()
    return projects


# =========================================================
# HOME PAGE
# =========================================================

@app.route("/")
def index():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    return render_template("index.html")


# =========================================================
# REGISTRATION
# =========================================================

@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        if len(username) < 2:
            flash("Your username must contain at least 2 characters.")
            return render_template("register.html")

        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            flash("Please enter a valid email address.")
            return render_template("register.html")

        if len(password) < 8:
            flash("Your password must contain at least 8 characters.")
            return render_template("register.html")

        password_hash = generate_password_hash(password)

        conn = get_db()

        try:
            cursor = conn.execute("""
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
            """, (username, email, password_hash))

            user_id = cursor.lastrowid
            conn.commit()

        except sqlite3.IntegrityError:
            conn.close()
            flash("An account with that email already exists.")
            return render_template("register.html")

        conn.close()

        session.clear()
        session["user_id"] = user_id
        session["username"] = username
        session.permanent = True

        flash("Your account has been created successfully.")
        return redirect(url_for("dashboard"))

    return render_template("register.html")


# =========================================================
# LOGIN
# =========================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        conn = get_db()

        user = conn.execute("""
            SELECT * FROM users WHERE email = ?
        """, (email,)).fetchone()

        conn.close()

        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session.permanent = True

            return redirect(url_for("dashboard"))

        flash("Incorrect email or password.")

    return render_template("login.html")


# =========================================================
# DASHBOARD
# =========================================================

@app.route("/dashboard")
@login_required
def dashboard():
    projects = get_user_projects(session["user_id"], limit=10)

    return render_template(
        "dashboard.html",
        projects=projects
    )


# =========================================================
# AI WRITER STUDIO
# =========================================================

@app.route("/ai-writer")
@login_required
def ai_writer():
    return render_template("ai_writer.html")


@app.route("/api/ai-writer", methods=["POST"])
@login_required
def api_ai_writer():
    data = request.get_json(silent=True) or request.form

    topic = (
        data.get("prompt")
        or data.get("topic")
        or data.get("instructions")
        or ""
    ).strip()

    content_type = (
        data.get("contentType")
        or data.get("content_type")
        or data.get("writingType")
        or "General content"
    ).strip()

    tone = (data.get("tone") or "Engaging").strip()
    length = (data.get("length") or "Medium").strip()

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please enter what you want the AI to write."
        }), 400

    if len(topic) > 10000:
        return jsonify({
            "success": False,
            "error": "Your instructions are too long. Please shorten them."
        }), 400

    prompt = f"""
You are CreativeGenius AI, a professional writing assistant.

Create excellent original content using these instructions.

CONTENT TYPE:
{content_type}

USER'S REQUEST:
{topic}

TONE:
{tone}

LENGTH:
{length}

Writing requirements:
- Follow the user's instructions carefully.
- Make the writing clear, useful and engaging.
- Use appropriate headings and paragraphs where necessary.
- Avoid unnecessary introductions and repetitive wording.
- Do not mention that you are an AI.
- Return the finished content only.
"""

    try:
        generated = generate_ai_content(prompt, max_tokens=4000)

        title = topic[:90]
        save_project(
            session["user_id"],
            title,
            generated,
            "AI Writer"
        )

        return jsonify({
            "success": True,
            "content": generated,
            "result": generated,
            "message": "Your content has been generated and saved."
        })

    except Exception as error:
        app.logger.exception("AI Writer generation failed")

        return jsonify({
            "success": False,
            "error": str(error) if isinstance(error, RuntimeError)
                     else "The AI could not generate your content. Please try again."
        }), 500


# =========================================================
# SOCIAL MEDIA STUDIO
# =========================================================

@app.route("/social-media")
@login_required
def social_media():
    return render_template("social_media.html")


@app.route("/api/social-media", methods=["POST"])
@login_required
def api_social_media():
    data = request.get_json(silent=True) or request.form

    platform = (data.get("platform") or "Instagram").strip()
    content_type = (
        data.get("contentType")
        or data.get("content_type")
        or "Caption"
    ).strip()

    topic = (data.get("topic") or "").strip()
    tone = (data.get("tone") or "Engaging").strip()
    length = (data.get("length") or "Medium").strip()

    allowed_platforms = [
        "Instagram",
        "TikTok",
        "Facebook",
        "X",
        "Twitter",
        "LinkedIn",
        "YouTube"
    ]

    if platform not in allowed_platforms:
        return jsonify({
            "success": False,
            "error": "Please select a valid social media platform."
        }), 400

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please describe what your post should be about."
        }), 400

    if len(topic) > 5000:
        return jsonify({
            "success": False,
            "error": "Your topic is too long. Please shorten it."
        }), 400

    prompt = f"""
You are CreativeGenius AI Social Media Studio.

Create high-quality social media content for the user.

PLATFORM:
{platform}

CONTENT TYPE:
{content_type}

TOPIC OR PRODUCT:
{topic}

TONE:
{tone}

LENGTH:
{length}

Instructions:
- Make the content suitable for the selected platform.
- Create an engaging opening or hook.
- Use natural, original language.
- Use emojis only where appropriate.
- Include relevant hashtags when useful.
- Avoid generic filler and repetitive phrases.
- Do not invent facts about the user's product or business.
- Return the finished post only.
"""

    try:
        generated = generate_ai_content(prompt, max_tokens=3000)

        save_project(
            session["user_id"],
            f"{platform}: {topic[:75]}",
            generated,
            "Social Media Studio"
        )

        return jsonify({
            "success": True,
            "content": generated,
            "result": generated,
            "message": "Your social media content has been generated and saved."
        })

    except Exception as error:
        app.logger.exception("Social Media generation failed")

        return jsonify({
            "success": False,
            "error": str(error) if isinstance(error, RuntimeError)
                     else "The AI could not generate your post. Please try again."
        }), 500


# =========================================================
# PROJECT HISTORY
# =========================================================

@app.route("/projects")
@login_required
def projects():
    all_projects = get_user_projects(session["user_id"], limit=100)

    return render_template(
        "projects.html",
        projects=all_projects
    )


@app.route("/api/projects/<int:project_id>", methods=["GET"])
@login_required
def get_project(project_id):
    conn = get_db()

    project = conn.execute("""
        SELECT id, title, content, project_type, created_at
        FROM projects
        WHERE id = ? AND user_id = ?
    """, (project_id, session["user_id"])).fetchone()

    conn.close()

    if not project:
        return jsonify({
            "success": False,
            "error": "Project not found."
        }), 404

    return jsonify({
        "success": True,
        "project": dict(project)
    })


@app.route("/api/projects/<int:project_id>", methods=["DELETE"])
@login_required
def delete_project(project_id):
    conn = get_db()

    cursor = conn.execute("""
        DELETE FROM projects
        WHERE id = ? AND user_id = ?
    """, (project_id, session["user_id"]))

    conn.commit()
    deleted = cursor.rowcount
    conn.close()

    if not deleted:
        return jsonify({
            "success": False,
            "error": "Project not found."
        }), 404

    return jsonify({
        "success": True,
        "message": "Project deleted successfully."
    })


# =========================================================
# LOGOUT
# =========================================================

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.")
    return redirect(url_for("index"))


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route("/health")
def health():
    return jsonify({
        "status": "healthy",
        "application": "CreativeGenius AI",
        "ai_configured": bool(GEMINI_API_KEY),
        "model": GEMINI_MODEL
    })


# =========================================================
# ERROR HANDLERS
# =========================================================

@app.errorhandler(404)
def page_not_found(error):
    if request.path.startswith("/api/"):
        return jsonify({
            "success": False,
            "error": "The requested API endpoint was not found."
        }), 404

    return "Page not found.", 404


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({
        "success": False,
        "error": "The submitted request is too large."
    }), 413


# =========================================================
# LOCAL DEVELOPMENT
# Render uses: gunicorn main:app
# =========================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
