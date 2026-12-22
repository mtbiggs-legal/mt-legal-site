"""blueprints/backup.py — Insights > Backups: download an encrypted backup
(services/backup.py). It can't be opened without BACKUP_ENCRYPTION_KEY."""

import logging

from flask import Blueprint, Response, jsonify

from shared import require_attorney
from services import audit, backup

log = logging.getLogger(__name__)

backup_bp = Blueprint("backup", __name__)


@backup_bp.route("/portal/attorney/backup/status")
@require_attorney
def backup_status():
    return jsonify(backup.status())


@backup_bp.route("/portal/attorney/backup/download", methods=["POST"])
@require_attorney
def backup_download():
    try:
        path = backup.prepare()
    except backup.BackupError as exc:
        return Response(str(exc), status=409, mimetype="text/plain")
    except Exception as exc:
        log.error("Backup failed: %s", type(exc).__name__)
        return Response("The backup could not be made. Try again, or check the server log.",
                        status=500, mimetype="text/plain")
    try:
        size = path.stat().st_size
        audit.record("backup_download", detail=f"{size} bytes")
        resp = Response(backup.download(path), mimetype="application/octet-stream")
        resp.call_on_close(lambda: backup.finish(path))    # also when the browser gives up
    except BaseException:
        backup.finish(path)
        raise
    resp.headers["Content-Length"] = str(size)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Content-Disposition"] = f'attachment; filename="{backup.file_name()}"'
    return resp
