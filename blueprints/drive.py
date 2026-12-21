"""blueprints/drive.py — Google Drive document storage: status and "sync now"."""

import threading

from flask import Blueprint, jsonify

from shared import require_attorney
from services import audit, drive_store

drive_bp = Blueprint("drive", __name__)


@drive_bp.route("/portal/attorney/drive/status")
@require_attorney
def drive_status():
    return jsonify(drive_store.status())


@drive_bp.route("/portal/attorney/drive/sync", methods=["POST"])
@require_attorney
def drive_sync():
    if not drive_store.enabled():
        return jsonify({"error": "Google Drive storage is off (DRIVE_STORAGE)."}), 400
    # In the background: a slow Google reply must not hold this request.
    threading.Thread(target=drive_store.tick, daemon=True, name="drive-sync-now").start()
    audit.record("drive_sync_requested")
    return jsonify({"success": True})
