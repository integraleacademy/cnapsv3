"""Targeted CNAPS tracking reads without reminder or notification side effects."""

from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from flask import Blueprint, jsonify, request


TRACKING_FIELDS = (
    "id", "dossier_id", "nom", "prenom", "email", "date_naissance",
    "formation", "session_date", "espace_cnaps", "created_at", "updated_at",
    "statut_cnaps", "nub",
)


def normalized_name(value):
    value = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return "".join(char for char in value if char.isalnum())


def normalized_nub(value):
    """Read a complete identifier without interpreting digits embedded in a note."""
    text = str(value or "").strip()
    match = re.fullmatch(r"(?:NUB\s*[:=-]?\s*)?([0-9](?:[\s-]*[0-9]){6})", text, re.I)
    if match:
        return re.sub(r"\D", "", match[1])
    compact = re.sub(r"[\s-]", "", text).upper()
    if re.fullmatch(r"(?:PRE|CAR)(?:[0-9]{3})?[0-9]{19}|[0-9]{11}(?:PRE|CAR)[A-Z0-9]{2}[0-9]{7}", compact):
        return compact[-7:]
    return ""


def tracking_record(row):
    """Expose only tracking and matching fields, never account or document data."""
    result = {}
    for field in TRACKING_FIELDS:
        value = row.get(field)
        if isinstance(value, (date, datetime)):
            value = value.isoformat()
        elif value is not None and not isinstance(value, (str, int, float, bool)):
            value = None
        if isinstance(value, str):
            value = value.strip()[:512]
        result[field] = value

    result["nub"] = normalized_nub(row.get("nub"))
    return result


def missing_document_types(raw, labels):
    try:
        values = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value for value in values if isinstance(value, str) and value in labels))


def request_review(conn, row, labels):
    history = [
        {"status": status, "date": changed_at[:10]}
        for status, changed_at in conn.execute(
            """SELECT statut_cnaps, changed_at FROM statut_cnaps_history
               WHERE dossier_id = ? ORDER BY changed_at, id""", (row.get("dossier_id"),),
        ) if status and changed_at
    ]
    documents = []
    for kind, conform, review in conn.execute(
        """SELECT doc_type, is_conforme, review_status FROM request_documents
           WHERE request_id = ? AND is_active = 1 ORDER BY doc_type, id""", (row["id"],),
    ):
        status = {1: "conforme", 0: "non_conforme"}.get(conform, "pending")
        if conform == 0 and review == "notified_expected":
            status = "notified_expected"
        documents.append({"label": labels.get(kind, "Autre pièce"), "status": status})
    documents.extend({"label": labels[kind], "status": "missing"}
                     for kind in missing_document_types(row.get("missing_doc_types"), labels))
    return {"status_history": history, "documents": documents}


def register_cnaps_tracking_api(app, *, db_path, token_is_valid, dataset_loader, document_labels=None):
    """Reuse the tracking source through a read-only SQLite connection.

    Both identity fields are mandatory. Ambiguous matches remain separate so the
    calling integration can disambiguate using the candidate's birth date/email.
    Unlike /api/a-traiter, this route never runs CNAPS reminders.
    """
    bp = Blueprint("cnaps_tracking_readonly", __name__)

    @bp.get("/api/cnaps-tracking")
    def tracking():
        authorization = str(request.headers.get("Authorization") or "").strip()
        token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        if not token.isascii() or not token_is_valid(token):
            return jsonify(success=False, error="UNAUTHORIZED"), 401

        last_name = str(request.args.get("nom") or "").strip()
        first_name = str(request.args.get("prenom") or "").strip()
        if any(not value or len(value) > 200 or not normalized_name(value)
               for value in (last_name, first_name)):
            return jsonify(success=False, error="IDENTITY_REQUIRED"), 400

        expected = (normalized_name(last_name), normalized_name(first_name))
        try:
            # mode=ro prevents writes and prevents creating a missing database.
            # query_only also protects the connection if the loader later changes.
            uri = Path(db_path()).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
                conn.execute("PRAGMA query_only=ON")
                conn.execute("BEGIN")
                rows = dataset_loader(conn)
                same_last = [row for row in rows if normalized_name(row.get("nom")) == expected[0]]
                selected = [row for row in same_last if normalized_name(row.get("prenom")) == expected[1]]
                include_review = request.args.get("include") == "review"
                if include_review and not selected:
                    # Older CRM contacts sometimes only contain the first given name.
                    def given_names(value):
                        words = re.findall(r"[^\W_]+", str(value or ""), re.UNICODE)
                        return tuple(normalized_name(word) for word in words)

                    first = given_names(first_name)
                    for row in same_last:
                        stored = given_names(row.get("prenom"))
                        common = min(len(first), len(stored))
                        if common and first[:common] == stored[:common]:
                            selected.append(row)
                    if not selected and len(same_last) == 1 and not same_last[0].get("prenom"):
                        selected = same_last
                matches = []
                for row in selected:
                    record = tracking_record(row)
                    if include_review:
                        record["review"] = request_review(conn, row, document_labels or {})
                    matches.append(record)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            # Do not log the query, applicant identity, credentials or database rows.
            app.logger.warning("Read-only CNAPS tracking unavailable")
            return jsonify(success=False, error="TRACKING_UNAVAILABLE"), 503
        return jsonify(success=True, requests=matches)

    @bp.after_request
    def private(response):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    app.register_blueprint(bp)
