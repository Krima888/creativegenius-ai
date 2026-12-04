
import os
import sqlite3
import secrets
import logging
from functools import wraps
from datetime import datetime, timezone

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
from google import genai
from google.genai import types


# =========================================================
# CREATIVEGENIUS AI
# Main Flask Application
# =========================================================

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
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
    MAX_CONTENT_LENGTH=2 * 1024 * 1024
)

logging.basicConfig(level=logging.INFO)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "creativegenius.db")

GEMINI_MODEL = os.environ.get(
    "GEMINI_MODEL",
    "gemini-3.8-flash"
)


# =========================================================
# DATABASE
# =========================================================

def get_db():
    connection = sqlite3.connect(DB_PATH, timeout=20)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database():
    connection = get_db()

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
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    connection.commit()
    connection.close()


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
                    "error": "Your session has expired. Please log in again."
                }), 401

            flash("Please log in to continue.")
            return redirect(url_for("login"))

        return view(*args, **kwargs)

    return wrapped


def current_user():
    user_id = session.get("user_id")

    if not user_id:
        return None

    connection = get_db()
    user = connection.execute(
        "SELECT id, username, email FROM users WHERE id = ?",
        (user_id,)
    ).fetchone()
    connection.close()

    return user


# =========================================================
# GEMINI AI ENGINE
# =========================================================

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError(
            "The AI engine is not configured. Please contact the administrator."
        )

    return genai.Client(api_key=api_key)


def generate_ai_content(prompt, temperature=0.7, max_tokens=4000):
    """
    Sends a prompt to Gemini and returns generated text.
    """

    client = get_gemini_client()

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_tokens
        )
    )

    generated_text = getattr(response, "text", None)

    if not generated_text or not generated_text.strip():
        raise RuntimeError(
            "The AI did not return any content. Please try again."
        )

    return generated_text.strip()


# =========================================================
# PROJECT MANAGEMENT
# =========================================================

def save_project(user_id, title, content, project_type):
    connection = get_db()

    connection.execute("""
        INSERT INTO projects
        (user_id, title, content, project_type)
        VALUES (?, ?, ?, ?)
    """, (
        user_id,
        title[:200],
        content,
        project_type
    ))

    connection.commit()
    connection.close()


def get_user_projects(user_id, limit=100):
    connection = get_db()

    projects = connection.execute("""
        SELECT id, title, content, project_type, created_at, updated_at
        FROM projects
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT ?
    """, (user_id, limit)).fetchall()

    connection.close()

    return projects


# =========================================================
# GENERAL HELPERS
# =========================================================

def clean_text(value, maximum=5000):
    if value is None:
        return ""

    return str(value).strip()[:maximum]


def get_json_data():
    return request.get_json(silent=True) or {}


def make_ai_error(error):
    app.logger.exception("AI generation error: %s", error)

    message = str(error)

    if "429" in message or "RESOURCE_EXHAUSTED" in message:
        return (
            "The AI service is currently receiving too many requests. "
            "Please wait a little and try again."
        )

    if "403" in message or "PERMISSION_DENIED" in message:
        return (
            "The AI service could not authorize this request. "
            "Please check the AI configuration."
        )

    if "404" in message or "NOT_FOUND" in message:
        return (
            "The configured AI model could not be found. "
            "Please check the GEMINI_MODEL setting."
        )

    if "timeout" in message.lower():
        return "The AI request took too long. Please try again."

    if "AI engine is not configured" in message:
        return message

    return "Something went wrong while generating your content. Please try again."


# =========================================================
# AI WRITER PROMPT BUILDER
# =========================================================

def build_writer_prompt(data):

    topic = clean_text(
        data.get("topic") or data.get("prompt") or data.get("instructions"),
        5000
    )

    content_type = clean_text(
        data.get("contentType") or data.get("content_type") or "General article",
        100
    )

    tone = clean_text(
        data.get("tone") or "Professional",
        100
    )

    length = clean_text(
        data.get("length") or "Medium",
        50
    )

    audience = clean_text(
        data.get("audience") or "",
        300
    )

    purpose = clean_text(
        data.get("purpose") or "Inform",
        150
    )

    style = clean_text(
        data.get("style") or "Clear and direct",
        150
    )

    language = clean_text(
        data.get("language") or "English",
        100
    )

    word_count = clean_text(
        data.get("wordCount") or data.get("word_count") or "",
        10
    )

    requirements = clean_text(
        data.get("requirements") or "",
        3000
    )

    length_guidance = {
        "Short": "Keep the result concise and focused.",
        "Medium": "Create a moderately detailed and complete result.",
        "Long": "Create a detailed, developed and comprehensive result.",
        "Very long": "Create an extensive and thoroughly developed result."
    }

    length_instruction = length_guidance.get(
        length,
        length_guidance["Medium"]
    )

    word_instruction = ""

    if word_count:
        try:
            requested_words = int(word_count)

            if 1 <= requested_words <= 10000:
                word_instruction = (
                    f"TARGET WORD COUNT: Approximately {requested_words} words. "
                    "Treat this as the primary length instruction."
                )
        except ValueError:
            word_instruction = ""

    audience_instruction = (
        audience if audience else
        "Use the audience most appropriate for the requested task."
    )

    requirements_instruction = (
        requirements if requirements else
        "No additional requirements supplied."
    )

    prompt = f"""
You are CreativeGenius AI, a skilled and adaptable professional content creator.

YOUR TASK:
Create the exact piece of content requested by the user.

USER'S ORIGINAL REQUEST:
{topic}

CONTENT TYPE:
{content_type}

PURPOSE:
{purpose}

TARGET AUDIENCE:
{audience_instruction}

WRITING TONE:
{tone}

WRITING STYLE:
{style}

OUTPUT LANGUAGE:
{language}

LENGTH:
{length}

LENGTH GUIDANCE:
{length_instruction}

{word_instruction}

ADDITIONAL USER REQUIREMENTS:
{requirements_instruction}

IMPORTANT CREATION RULES:

1. Follow the user's actual request. Do not replace their topic with a different topic.

2. Make the content specific, useful, natural and relevant to the requested task.

3. Avoid generic introductions, empty motivational language, exaggerated claims,
   repetitive conclusions and unnecessary filler.

4. Do not invent statistics, research, quotations, references, brand names,
   product features, personal experiences, events or factual claims.

5. When the user provides facts, preserve their meaning and use them accurately.

6. If information is missing, do not pretend to know it. Use a clear placeholder
   where appropriate, or briefly explain what information is needed.

7. Follow the selected content type. An email should look like an email.
   An essay should read like an essay. An advertisement should sound like
   advertising copy. A story should have a coherent narrative.

8. Follow the selected audience, purpose, tone and writing style throughout
   the entire response. Do not merely mention these settings.

9. Use the requested output language consistently.

10. Respect the user's extra instructions, including formatting preferences,
    words to include, words to avoid and requested structure.

11. Make the result readable and properly organized. Use headings, paragraphs,
    numbered steps or bullet points only when they improve the requested content.

12. Do not add a long explanation of how you created the content.

FINAL OUTPUT:
Return the finished requested content directly.
Do not repeat the user's instructions.
Do not describe yourself.
Do not add an unnecessary preamble.
"""

    return prompt, topic, content_type


# =========================================================
# HOME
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

        username = clean_text(request.form.get("username"), 80)
        email = clean_text(request.form.get("email"), 160).lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not username or not email or not password:
            flash("Please complete all required fields.")
            return redirect(url_for("register"))

        if len(password) < 8:
            flash("Your password must contain at least 8 characters.")
            return redirect(url_for("register"))

        if confirm_password and password != confirm_password:
            flash("Your passwords do not match.")
            return redirect(url_for("register"))

        connection = get_db()

        existing_user = connection.execute(
            "SELECT id FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if existing_user:
            connection.close()
            flash("An account with this email already exists.")
            return redirect(url_for("register"))

        try:
            cursor = connection.execute("""
                INSERT INTO users (username, email, password_hash)
                VALUES (?, ?, ?)
            """, (
                username,
                email,
                generate_password_hash(password)
            ))

            connection.commit()
            user_id = cursor.lastrowid

        except sqlite3.IntegrityError:
            connection.close()
            flash("This email is already registered.")
            return redirect(url_for("register"))

        connection.close()

        session.clear()
        session["user_id"] = user_id
        session["username"] = username
        session.permanent = True

        flash("Your account has been created successfully!")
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

        email = clean_text(request.form.get("email"), 160).lower()
        password = request.form.get("password", "")

        connection = get_db()

        user = connection.execute("""
            SELECT id, username, email, password_hash
            FROM users
            WHERE email = ?
        """, (email,)).fetchone()

        connection.close()

        if user and check_password_hash(user["password_hash"], password):

            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session.permanent = True

            return redirect(url_for("dashboard"))

        flash("Incorrect email or password.")
        return redirect(url_for("login"))

    return render_template("login.html")


# =========================================================
# DASHBOARD
# =========================================================

@app.route("/dashboard")
@login_required
def dashboard():

    user = current_user()

    if not user:
        session.clear()
        return redirect(url_for("login"))

    projects = get_user_projects(user["id"], limit=6)

    return render_template(
        "dashboard.html",
        user=user,
        projects=projects,
        username=user["username"]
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
def api_ai_writer():

    data = get_json_data()

    prompt, topic, content_type = build_writer_prompt(data)

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please enter your instructions before generating content."
        }), 400

    try:

        content = generate_ai_content(
            prompt,
            temperature=0.75,
            max_tokens=5000
        )

        title = topic.replace("\n", " ").strip()

        if len(title) > 75:
            title = title[:72].rsplit(" ", 1)[0] + "..."

        if not title:
            title = "New AI Writing Project"

        user_id = session["user_id"]

        save_project(
            user_id=user_id,
            title=title,
            content=content,
            project_type="AI Writer"
        )

        return jsonify({
            "success": True,
            "content": content,
            "message": "Your content was generated and saved successfully."
        })

    except Exception as error:

        app.logger.exception("AI Writer generation failed")

        return jsonify({
            "success": False,
            "error": make_ai_error(error)
        }), 500


# =========================================================
# SOCIAL MEDIA STUDIO PAGE
# =========================================================

@app.route("/social-media")
@login_required
def social_media():
    return render_template("social_media.html")


# =========================================================
# SOCIAL MEDIA PROMPT
# =========================================================

def build_social_media_prompt(data):

    platform = clean_text(data.get("platform") or "Instagram", 100)
    content_type = clean_text(
        data.get("contentType") or "Social media caption",
        100
    )
    topic = clean_text(data.get("topic") or "", 3000)
    tone = clean_text(data.get("tone") or "Engaging", 100)
    length = clean_text(data.get("length") or "Medium", 50)

    prompt = f"""
You are CreativeGenius AI, an expert social media content strategist and copywriter.

Create a high-quality social media deliverable using the instructions below.

PLATFORM:
{platform}

CONTENT TYPE:
{content_type}

TOPIC OR CAMPAIGN:
{topic}

TONE:
{tone}

LENGTH:
{length}

PLATFORM REQUIREMENTS:
Adapt the writing to the selected platform's audience, conventions and format.

CONTENT REQUIREMENTS:
- Make the content specific to the supplied topic.
- Use a natural and engaging opening.
- Avoid generic filler and repetitive phrases.
- Do not invent facts, statistics, testimonials or product claims.
- Use emojis only when they suit the platform and tone.
- Include relevant hashtags only when useful.
- Make calls to action clear and appropriate.
- Do not claim that a post has been published.
- Return the actual content, not an explanation of your process.

Create polished, ready-to-use content.
"""

    return prompt, topic, platform


# =========================================================
# SOCIAL MEDIA GENERATION API
# =========================================================

@app.route("/api/social-media", methods=["POST"])
@login_required
def api_social_media():

    data = get_json_data()

    prompt, topic, platform = build_social_media_prompt(data)

    if not topic:
        return jsonify({
            "success": False,
            "error": "Please enter a topic or campaign idea."
        }), 400

    try:

        content = generate_ai_content(
            prompt,
            temperature=0.8,
            max_tokens=3500
        )

        title = f"{platform}: {topic[:65]}"

        save_project(
            user_id=session["user_id"],
            title=title,
            content=content,
            project_type="Social Media"
        )

        return jsonify({
            "success": True,
            "content": content,
            "message": "Your social media content was generated and saved!"
        })

    except Exception as error:

        app.logger.exception("Social Media generation failed")

        return jsonify({
            "success": False,
            "error": make_ai_error(error)
        }), 500


# =========================================================
# PROJECT HISTORY PAGE
# =========================================================

@app.route("/projects")
@login_required
def projects():

    user_id = session["user_id"]
    user_projects = get_user_projects(user_id, limit=200)

    return render_template(
        "projects.html",
        projects=user_projects
    )


# =========================================================
# PROJECTS API
# =========================================================

@app.route("/api/projects", methods=["GET"])
@login_required
def api_projects():

    user_projects = get_user_projects(
        session["user_id"],
        limit=200
    )

    return jsonify({
        "success": True,
        "projects": [
            {
                "id": project["id"],
                "title": project["title"],
                "content": project["content"],
                "project_type": project["project_type"],
                "created_at": project["created_at"],
                "updated_at": project["updated_at"]
            }
            for project in user_projects
        ]
    })


# =========================================================
# SINGLE PROJECT API
# =========================================================

@app.route("/api/projects/<int:project_id>", methods=["GET", "DELETE"])
@login_required
def api_single_project(project_id):

    connection = get_db()

    project = connection.execute("""
        SELECT id, title, content, project_type, created_at, updated_at
        FROM projects
        WHERE id = ? AND user_id = ?
    """, (
        project_id,
        session["user_id"]
    )).fetchone()

    if not project:
        connection.close()
        return jsonify({
            "success": False,
            "error": "Project not found."
        }), 404

    if request.method == "DELETE":

        connection.execute("""
            DELETE FROM projects
            WHERE id = ? AND user_id = ?
        """, (
            project_id,
            session["user_id"]
        ))

        connection.commit()
        connection.close()

        return jsonify({
            "success": True,
            "message": "Project deleted successfully."
        })

    connection.close()

    return jsonify({
        "success": True,
        "project": {
            "id": project["id"],
            "title": project["title"],
            "content": project["content"],
            "project_type": project["project_type"],
            "created_at": project["created_at"],
            "updated_at": project["updated_at"]
        }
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

    api_configured = bool(os.environ.get("GEMINI_API_KEY"))

    try:
        connection = get_db()
        connection.execute("SELECT 1")
        connection.close()

        database_status = "connected"

    except Exception:
        database_status = "error"

    return jsonify({
        "application": "CreativeGenius AI",
        "status": "healthy" if database_status == "connected" else "degraded",
        "database": database_status,
        "ai_configured": api_configured,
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
            "error": "The requested resource was not found."
        }), 404

    return "Page not found.", 404


@app.errorhandler(413)
def file_too_large(error):

    if request.path.startswith("/api/"):
        return jsonify({
            "success": False,
            "error": "The submitted request is too large."
        }), 413

    return "The submitted request is too large.", 413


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
# LOCAL DEVELOPMENT
# Render uses: gunicorn main:app
# =========================================================

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
