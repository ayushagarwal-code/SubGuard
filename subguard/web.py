"""Loopback-only hardened Flask web UI and JSON API for SubGuard."""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
import sys
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from flask import Flask, Response, jsonify, render_template, request, session

from . import __app_name__, __version__
from .analyzer import build_full_report, export_summary_json, export_transactions_csv
from .categorizer import DEFAULT_CATEGORIES, is_valid_category
from .money import CURRENCY_LABELS, SUPPORTED_CURRENCIES, normalize_currency_code, parse_amount_to_minor
from .parser import (
    PDF_BACKEND,
    PdfPasswordError,
    PdfPasswordRequiredError,
    generate_demo_bundle,
    parse_statement_bytes,
)
from .store import DEFAULT_ACCOUNT_LABEL, SubGuardStore, sanitize_account_label

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5064
ALLOWED_UPLOAD_EXTENSIONS = {".csv", ".tsv", ".txt", ".pdf"}
MAX_UPLOAD_BYTES = 16 * 1024 * 1024  # 16 MB

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def _resource_base_dir() -> Path:
    """Resolve template/static base directory for both source and PyInstaller --onefile."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass_pkg = Path(sys._MEIPASS) / "subguard"
        if meipass_pkg.exists():
            return meipass_pkg
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def is_loopback_host(host: str) -> bool:
    """Return True strictly for loopback bind addresses."""
    cleaned = (host or "").strip().lower().strip("[]")
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _build_allowed_hosts(port: int) -> set[str]:
    names = ("127.0.0.1", "localhost", "[::1]")
    allowed: set[str] = set()
    for name in names:
        allowed.add(name)
        allowed.add(f"{name}:{port}")
    allowed.add(f"127.0.0.1:{DEFAULT_PORT}")
    allowed.add(f"localhost:{DEFAULT_PORT}")
    allowed.add(f"[::1]:{DEFAULT_PORT}")
    return allowed


def _host_without_port_is_allowed(raw_host: str, allowed_hosts: set[str]) -> bool:
    host = (raw_host or "").strip().lower()
    if not host:
        return False
    if host in allowed_hosts:
        return True
    # Allow explicit testserver only if configured inside ALLOWED_HOSTS.
    if host.startswith("["):
        return host in allowed_hosts
    return False


def _ensure_csrf_token() -> str:
    token = session.get("csrf_token")
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def _validate_csrf_and_origin(allowed_hosts: set[str]) -> Response | None:
    expected = session.get("csrf_token")
    if not isinstance(expected, str) or not expected:
        return jsonify({"ok": False, "error": "Missing session CSRF token. Reload the page."}), 403

    provided = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or ""
    ).strip()
    if not provided or not hmac.compare_digest(provided, expected):
        return jsonify({"ok": False, "error": "Invalid CSRF token."}), 403

    origin = request.headers.get("Origin", "").strip()
    if origin:
        parsed_origin = urlparse(origin)
        if parsed_origin.netloc.lower() not in allowed_hosts:
            return jsonify({"ok": False, "error": "Blocked cross-origin request."}), 403

    referer = request.headers.get("Referer", "").strip()
    if referer and not origin:
        parsed_ref = urlparse(referer)
        if parsed_ref.netloc.lower() not in allowed_hosts:
            return jsonify({"ok": False, "error": "Blocked cross-site referer."}), 403

    return None


def _json_body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _parse_bool_flag(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return int(raw) != 0
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def create_app(
    data_dir: str | Path | None = None,
    port: int = DEFAULT_PORT,
    allowed_hosts: set[str] | None = None,
) -> Flask:
    """Create and configure the hardened local Flask application."""
    base_dir = _resource_base_dir()
    app = Flask(
        __name__,
        template_folder=str(base_dir / "templates"),
        static_folder=str(base_dir / "static"),
        static_url_path="/static",
    )
    app.config["SECRET_KEY"] = os.environ.get("SUBGUARD_SECRET_KEY") or secrets.token_bytes(32)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
    app.config["SESSION_COOKIE_NAME"] = "subguard_session"
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    app.config["ALLOWED_HOSTS"] = (
        set(h.lower() for h in allowed_hosts)
        if allowed_hosts is not None
        else _build_allowed_hosts(int(port))
    )

    store = SubGuardStore(data_dir=data_dir)
    app.config["STORE"] = store

    @app.before_request
    def _security_gate() -> Response | None:
        # Host header allowlist mitigates DNS rebinding attacks.
        allowed: set[str] = app.config["ALLOWED_HOSTS"]
        if not _host_without_port_is_allowed(request.host, allowed):
            return jsonify({"ok": False, "error": "Forbidden host header."}), 403

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            return _validate_csrf_and_origin(allowed)
        return None

    @app.after_request
    def _security_headers(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = STRICT_CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    @app.errorhandler(413)
    def _payload_too_large(_err: Any) -> tuple[Response, int]:
        return jsonify({"ok": False, "error": "File is too large (max 16 MB)."}), 413

    @app.errorhandler(404)
    def _not_found(_err: Any) -> tuple[Response, int]:
        return jsonify({"ok": False, "error": "Endpoint not found."}), 404

    @app.route("/", methods=["GET"])
    def index() -> str:
        token = _ensure_csrf_token()
        currencies = [
            {"code": k, "symbol": v, "label": CURRENCY_LABELS[k]}
            for k, v in SUPPORTED_CURRENCIES.items()
        ]
        return render_template(
            "index.html",
            app_name=__app_name__,
            version=__version__,
            csrf_token=token,
            active_currency=store.get_currency(),
            currencies=currencies,
            categories=list(DEFAULT_CATEGORIES),
            default_account_label=DEFAULT_ACCOUNT_LABEL,
            pdf_backend=PDF_BACKEND or "unavailable",
        )

    @app.route("/api/health", methods=["GET"])
    def api_health() -> Response:
        return jsonify(
            {
                "ok": True,
                "app": __app_name__,
                "version": __version__,
                "pdf_backend": PDF_BACKEND or "unavailable",
            }
        )

    @app.route("/api/dashboard", methods=["GET"])
    def api_dashboard() -> Response:
        _ensure_csrf_token()
        month = request.args.get("month", "").strip()
        currency = request.args.get("currency", "").strip()
        account = request.args.get("account", "").strip()
        include_reimbursable = _parse_bool_flag(request.args.get("include_reimbursable", ""))
        report = build_full_report(
            store,
            currency=currency,
            month=month,
            include_reimbursable=include_reimbursable,
            account=account,
        )
        report["ok"] = True
        return jsonify(report)

    @app.route("/api/accounts", methods=["GET"])
    def api_accounts() -> Response:
        return jsonify({"ok": True, "accounts": store.list_accounts()})

    @app.route("/api/transactions", methods=["GET"])
    def api_transactions() -> Response:
        search = request.args.get("search", "").strip()
        category = request.args.get("category", "").strip()
        direction = request.args.get("direction", "").strip()
        month = request.args.get("month", "").strip()
        account = request.args.get("account", "").strip()
        reimbursable = request.args.get("reimbursable", "").strip().lower()
        transfer = request.args.get("transfer", "").strip().lower()
        sort = request.args.get("sort", "date_desc").strip()
        limit_raw = request.args.get("limit", "1000").strip()
        try:
            limit = max(1, min(int(limit_raw), 5000))
        except ValueError:
            limit = 1000
        txns = store.list_transactions(
            search=search,
            category=category,
            direction=direction,
            month=month,
            account=account,
            reimbursable=reimbursable,
            transfer=transfer,
            sort=sort,
            limit=limit,
            currency=request.args.get("currency", "").strip(),
        )
        return jsonify(
            {
                "ok": True,
                "transactions": txns,
                "count": len(txns),
                "accounts": store.list_accounts(),
            }
        )

    @app.route("/api/settings/currency", methods=["POST"])
    def api_set_currency() -> tuple[Response, int]:
        body = _json_body()
        raw_curr = str(body.get("currency", "")).strip().upper()
        if raw_curr not in SUPPORTED_CURRENCIES:
            return jsonify({"ok": False, "error": "Unsupported currency code."}), 400
        saved = store.set_currency(raw_curr)
        return jsonify({"ok": True, "currency": saved}), 200

    @app.route("/api/import", methods=["POST"])
    def api_import() -> tuple[Response, int]:
        uploaded = request.files.get("file")
        if not uploaded or not uploaded.filename:
            return jsonify({"ok": False, "error": "Please select a CSV or PDF statement file."}), 400

        safe_name = Path(uploaded.filename).name
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": f"Unsupported file type '{ext or 'unknown'}'. Use CSV, TSV, TXT, or PDF.",
                    }
                ),
                400,
            )

        raw_bytes = uploaded.read()
        if not raw_bytes:
            return jsonify({"ok": False, "error": "Uploaded file is empty."}), 400

        requested_curr = request.form.get("currency", "").strip()
        account_label = sanitize_account_label(request.form.get("account_label", ""))
        fallback_curr = (
            normalize_currency_code(requested_curr) if requested_curr else store.get_currency()
        )
        # Memory-only PDF password: never logged, never stored in SQLite/session, never echoed.
        pdf_password = request.form.get("pdf_password", "")
        try:
            parsed = parse_statement_bytes(
                safe_name,
                raw_bytes,
                default_currency=fallback_curr,
                pdf_password=pdf_password if pdf_password else None,
            )
        except (PdfPasswordRequiredError, PdfPasswordError) as exc:
            return jsonify({"ok": False, "error": str(exc), "needs_password": True}), 400
        except Exception as exc:
            msg = str(exc)
            if pdf_password:
                msg = msg.replace(pdf_password, "[REDACTED]")
            return jsonify({"ok": False, "error": msg}), 400
        finally:
            pdf_password = ""

        if not parsed.transactions:
            return (
                jsonify(
                    {
                        "ok": False,
                        "error": parsed.warnings[0]
                        if parsed.warnings
                        else "No valid transactions found in the uploaded file.",
                        "warnings": parsed.warnings,
                    }
                ),
                400,
            )

        # Persist detected currency when user has not imported data yet.
        existing = store.list_transactions(limit=1)
        if not existing and parsed.detected_currency in SUPPORTED_CURRENCIES:
            store.set_currency(parsed.detected_currency)

        summary = store.import_drafts(
            parsed.transactions,
            filename=safe_name,
            file_type=parsed.file_type,
            currency=parsed.detected_currency,
            skipped_rows=parsed.skipped_rows,
            account_label=account_label,
        )
        return (
            jsonify(
                {
                    "ok": True,
                    "import": summary,
                    "warnings": parsed.warnings,
                    "detected_currency": parsed.detected_currency,
                    "detected_encoding": parsed.detected_encoding,
                }
            ),
            200,
        )

    @app.route("/api/demo", methods=["POST"])
    def api_load_demo() -> tuple[Response, int]:
        body = _json_body()
        raw_curr = str(body.get("currency", "")).strip()
        active_curr = (
            normalize_currency_code(raw_curr) if raw_curr else store.get_currency()
        )
        store.set_currency(active_curr)
        bundle = generate_demo_bundle(active_curr)
        total_rows = 0
        inserted_rows = 0
        duplicate_rows = 0
        skipped_rows = 0
        auto_transfers = 0
        last_summary: dict[str, object] = {}
        for filename, drafts in bundle:
            acct = drafts[0].account_label if drafts else DEFAULT_ACCOUNT_LABEL
            res = store.import_drafts(
                drafts,
                filename=filename,
                file_type="demo",
                currency=active_curr,
                skipped_rows=0,
                account_label=acct,
            )
            total_rows += int(res["total_rows"])
            inserted_rows += int(res["inserted_rows"])
            duplicate_rows += int(res["duplicate_rows"])
            skipped_rows += int(res["skipped_rows"])
            auto_transfers += int(res.get("auto_transfers_flagged", 0))
            last_summary = res

        combined = {
            "import_id": last_summary.get("import_id", 0),
            "filename": f"alex-demo-multi-account-{active_curr.lower()} ({len(bundle)} files)",
            "file_type": "demo",
            "currency": active_curr,
            "total_rows": total_rows,
            "inserted_rows": inserted_rows,
            "duplicate_rows": duplicate_rows,
            "skipped_rows": skipped_rows,
            "auto_transfers_flagged": auto_transfers,
        }
        return jsonify({"ok": True, "import": combined, "currency": active_curr}), 200

    @app.route("/api/clear", methods=["POST"])
    def api_clear() -> tuple[Response, int]:
        body = _json_body()
        if body.get("confirm") is not True:
            return jsonify({"ok": False, "error": "Confirmation required to clear all data."}), 400
        store.clear_all_data()
        return jsonify({"ok": True}), 200

    @app.route("/api/transactions/<int:txn_id>", methods=["PATCH", "PUT"])
    def api_update_transaction(txn_id: int) -> tuple[Response, int]:
        body = _json_body()
        category: str | None = None
        if "category" in body and body.get("category") is not None:
            category = str(body.get("category", "")).strip()
            if not is_valid_category(category):
                return jsonify({"ok": False, "error": "Invalid category."}), 400
        create_rule = _parse_bool_flag(body.get("create_rule", False))

        account_label: str | None = None
        if "account_label" in body and body.get("account_label") is not None:
            account_label = sanitize_account_label(str(body.get("account_label", "")))

        is_reimbursable: bool | None = None
        if "is_reimbursable" in body and body.get("is_reimbursable") is not None:
            is_reimbursable = _parse_bool_flag(body.get("is_reimbursable"))

        is_transfer: bool | None = None
        if "is_transfer" in body and body.get("is_transfer") is not None:
            is_transfer = _parse_bool_flag(body.get("is_transfer"))

        if category is None and account_label is None and is_reimbursable is None and is_transfer is None:
            return jsonify({"ok": False, "error": "No transaction fields provided to update."}), 400

        try:
            updated = store.update_transaction(
                txn_id,
                category=category,
                create_rule=create_rule,
                account_label=account_label,
                is_reimbursable=is_reimbursable,
                is_transfer=is_transfer,
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        if not updated:
            return jsonify({"ok": False, "error": "Transaction not found."}), 404
        return jsonify({"ok": True, "transaction": updated}), 200

    @app.route("/api/transactions/<int:txn_id>", methods=["DELETE"])
    def api_delete_transaction(txn_id: int) -> tuple[Response, int]:
        deleted = store.delete_transaction(txn_id)
        if not deleted:
            return jsonify({"ok": False, "error": "Transaction not found."}), 404
        return jsonify({"ok": True}), 200

    @app.route("/api/subscriptions/state", methods=["POST"])
    def api_subscription_state() -> tuple[Response, int]:
        body = _json_body()
        merchant = str(body.get("merchant", "")).strip()
        status = str(body.get("status", "")).strip().lower()
        note = str(body.get("note", "")).strip()
        try:
            saved = store.set_subscription_state(merchant, status, note=note)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "state": saved}), 200

    @app.route("/api/budgets", methods=["POST"])
    def api_upsert_budget() -> tuple[Response, int]:
        body = _json_body()
        category = str(body.get("category", "")).strip()
        raw_limit = body.get("limit")
        if raw_limit is None or str(raw_limit).strip() == "":
            return jsonify({"ok": False, "error": "Budget limit is required."}), 400
        try:
            limit_minor, is_neg, _ = parse_amount_to_minor(str(raw_limit))
            if is_neg or limit_minor <= 0:
                return jsonify({"ok": False, "error": "Budget limit must be positive."}), 400
            saved = store.upsert_budget(category, limit_minor)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "budget": saved}), 200

    @app.route("/api/budgets/<path:category>", methods=["DELETE"])
    def api_delete_budget(category: str) -> tuple[Response, int]:
        deleted = store.delete_budget(category.strip())
        if not deleted:
            return jsonify({"ok": False, "error": "Budget not found."}), 404
        return jsonify({"ok": True}), 200

    @app.route("/api/rules", methods=["POST"])
    def api_upsert_rule() -> tuple[Response, int]:
        body = _json_body()
        pattern = str(body.get("pattern", "")).strip()
        category = str(body.get("category", "")).strip()
        match_type = str(body.get("match_type", "exact")).strip().lower()
        try:
            saved = store.upsert_rule(pattern, category, match_type=match_type, recategorize=True)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "rule": saved}), 200

    @app.route("/api/rules/<int:rule_id>", methods=["DELETE"])
    def api_delete_rule(rule_id: int) -> tuple[Response, int]:
        deleted = store.delete_rule(rule_id, recategorize=True)
        if not deleted:
            return jsonify({"ok": False, "error": "Rule not found."}), 404
        return jsonify({"ok": True}), 200

    @app.route("/api/export/csv", methods=["GET"])
    def api_export_csv() -> Response:
        txns = store.list_transactions(
            search=request.args.get("search", "").strip(),
            category=request.args.get("category", "").strip(),
            direction=request.args.get("direction", "").strip(),
            month=request.args.get("month", "").strip(),
            account=request.args.get("account", "").strip(),
            reimbursable=request.args.get("reimbursable", "").strip().lower(),
            transfer=request.args.get("transfer", "").strip().lower(),
            sort="date_desc",
            currency=request.args.get("currency", "").strip(),
        )
        payload = export_transactions_csv(txns)
        return Response(
            payload,
            status=200,
            mimetype="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="subguard-transactions.csv"'
            },
        )

    @app.route("/api/export/json", methods=["GET"])
    def api_export_json() -> Response:
        month = request.args.get("month", "").strip()
        currency = request.args.get("currency", "").strip()
        account = request.args.get("account", "").strip()
        include_reimbursable = _parse_bool_flag(request.args.get("include_reimbursable", ""))
        report = build_full_report(
            store,
            currency=currency,
            month=month,
            include_reimbursable=include_reimbursable,
            account=account,
        )
        payload = export_summary_json(report)
        return Response(
            payload,
            status=200,
            mimetype="application/json; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="subguard-summary.json"'
            },
        )

    return app


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    data_dir: str | Path | None = None,
    open_browser: bool = True,
) -> int:
    """Start the loopback-only SubGuard local web server."""
    if not is_loopback_host(host):
        print(
            f"Refusing non-loopback host '{host}'. SubGuard binds strictly to loopback (e.g. 127.0.0.1).",
            file=sys.stderr,
        )
        return 2
    app = create_app(data_dir=data_dir, port=port)
    url = f"http://{host}:{port}"
    print(f"{__app_name__} v{__version__} running offline at {url}")
    print(f"Data directory: {app.config['STORE'].data_dir}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    app.run(host=host, port=port, debug=False, use_reloader=False)
    return 0
