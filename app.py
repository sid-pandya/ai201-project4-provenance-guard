"""
app.py — Provenance Guard HTTP API (Flask).

Endpoints:
    POST /submit   {text, creator_id}            -> classify content, return verdict + label
    POST /appeal   {content_id, creator_reasoning} -> contest a classification
    GET  /log                                     -> recent structured audit entries
    GET  /health                                  -> liveness check

Submission flow: rate limiter -> detector.classify (Groq + stylometrics + calibrate)
-> audit.record_submission (SQLite) -> JSON response.
Appeal flow: audit.record_appeal (status -> under_review + audit entry) -> JSON response.
"""

import uuid

from dotenv import load_dotenv

load_dotenv()

from flask import Flask, jsonify, request  # noqa: E402
from flask_limiter import Limiter  # noqa: E402
from flask_limiter.util import get_remote_address  # noqa: E402

import audit  # noqa: E402
import detector  # noqa: E402

app = Flask(__name__)

# Rate limiting (see README for chosen limits + reasoning). In-memory storage is
# fine for a single-process dev/grading deployment.
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

# Limit applied to /submit only: a real creator submits a handful of pieces per
# session, so 10/min covers legitimate editing bursts while stopping a scripted
# flood; 100/day caps sustained single-IP abuse while staying generous.
SUBMIT_LIMITS = "10 per minute;100 per day"

audit.init_db()


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "service": "provenance-guard"})


@app.route("/submit", methods=["POST"])
@limiter.limit(SUBMIT_LIMITS)
def submit():
    """Classify a piece of text and return the attribution, confidence, and label."""
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    creator_id = (data.get("creator_id") or "").strip()

    if not text:
        return jsonify({"error": "Field 'text' is required and must be non-empty."}), 400
    if not creator_id:
        return jsonify({"error": "Field 'creator_id' is required and must be non-empty."}), 400

    content_id = str(uuid.uuid4())
    decision = detector.classify(text)
    audit.record_submission(content_id, creator_id, text, decision)

    return jsonify(
        {
            "content_id": content_id,
            "creator_id": creator_id,
            "attribution": decision["attribution"],
            "confidence": decision["confidence"],
            "signals": {
                "groq_score": decision["groq_score"],
                "stylometric_score": decision["stylometric_score"],
            },
            "label": decision["label"],
            "status": "classified",
        }
    )


@app.route("/appeal", methods=["POST"])
def appeal():
    """Let a creator contest a classification: status -> under_review, logged."""
    data = request.get_json(silent=True) or {}
    content_id = (data.get("content_id") or "").strip()
    creator_reasoning = (data.get("creator_reasoning") or "").strip()

    if not content_id:
        return jsonify({"error": "Field 'content_id' is required."}), 400
    if not creator_reasoning:
        return jsonify({"error": "Field 'creator_reasoning' is required."}), 400

    submission = audit.get_submission(content_id)
    if submission is None:
        return jsonify({"error": f"No content found with id '{content_id}'."}), 404

    # Eligibility: only AI / uncertain verdicts can be contested (planning.md §4).
    if submission["attribution"] == "likely_human":
        return (
            jsonify(
                {
                    "error": "This content was classified as likely human-written; "
                    "there is no AI attribution to appeal.",
                    "content_id": content_id,
                    "attribution": submission["attribution"],
                }
            ),
            409,
        )

    if submission["status"] == "under_review":
        return (
            jsonify(
                {
                    "error": "An appeal for this content is already under review.",
                    "content_id": content_id,
                    "status": "under_review",
                }
            ),
            409,
        )

    audit.record_appeal(content_id, creator_reasoning)

    return jsonify(
        {
            "content_id": content_id,
            "status": "under_review",
            "message": "Appeal received. This content is now under human review.",
        }
    )


@app.route("/log", methods=["GET"])
def log():
    """Return recent audit-log entries (no auth; for documentation/grading)."""
    limit = request.args.get("limit", default=50, type=int)
    return jsonify({"entries": audit.get_log(limit=limit)})


@app.errorhandler(429)
def ratelimit_handler(e):
    return (
        jsonify(
            {
                "error": "Rate limit exceeded. Please slow down.",
                "limit": str(e.description),
            }
        ),
        429,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
