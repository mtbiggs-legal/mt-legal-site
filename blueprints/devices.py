"""blueprints/devices.py — adding, listing and removing trusted attorney devices.

See services/trusted_devices.py for how the hosted attorney side is locked.
"""

from flask import Blueprint, current_app, jsonify, make_response, redirect, render_template, \
    request, session, url_for

import shared
from shared import portal_public, require_attorney
from services import audit, trusted_devices
from services.security import rate_limited

devices_bp = Blueprint("devices", __name__)


@devices_bp.route("/device/enroll/<code>", methods=["GET", "POST"])
@portal_public
def enroll(code):
    """Trust this browser for the attorney side, with a link or the setup code.
    An unknown or used code looks like any other missing page. Ten tries an
    hour per IP, so the codes can't be guessed."""
    if rate_limited("device_enroll", request.remote_addr or "", 10, 3600):
        return render_template("device_enroll.html", invalid=True), 404
    if not trusted_devices.code_valid(code):
        return render_template("device_enroll.html", invalid=True), 404
    if request.method == "POST":
        cookie = trusted_devices.enroll(code, request.form.get("name", ""), request.remote_addr or "")
        if not cookie:
            return render_template("device_enroll.html", invalid=True), 404
        audit.record("device_trusted", actor="", role="",
                     detail=(request.form.get("name", "") or "Unnamed device")[:60])
        resp = make_response(redirect(url_for("auth.attorney_login")))
        resp.set_cookie(trusted_devices.COOKIE, cookie, max_age=trusted_devices.COOKIE_DAYS * 86400,
                        httponly=True, samesite="Lax",
                        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")))
        return resp
    return render_template("device_enroll.html", invalid=False)


@devices_bp.route("/portal/attorney/devices")
@require_attorney
def list_devices():
    return jsonify({"devices": trusted_devices.list_devices(request.cookies.get(trusted_devices.COOKIE, "")),
                    "locked": trusted_devices.lock_active(current_app.config.get("APP_KIND", ""))})


@devices_bp.route("/portal/attorney/devices/link", methods=["POST"])
@require_attorney
def new_link():
    code, expires = trusted_devices.new_link(session["username"])
    audit.record("device_link_created")
    base = shared.PORTAL_URL or request.host_url.rstrip("/")
    return jsonify({"success": True, "link": f"{base}/device/enroll/{code}", "expires": expires})


@devices_bp.route("/portal/attorney/devices/remove", methods=["POST"])
@require_attorney
def remove_device():
    dev_id = str((request.get_json(silent=True) or {}).get("id") or "")
    if not trusted_devices.remove(dev_id):
        return jsonify({"error": "Device not found."}), 404
    audit.record("device_removed", detail=dev_id)
    return jsonify({"success": True,
                    "devices": trusted_devices.list_devices(request.cookies.get(trusted_devices.COOKIE, ""))})
