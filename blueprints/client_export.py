"""blueprints/client_export.py — the firm Mac's nightly pull of every client's file.

No session: the request is signed with the Mac's own key and the response is
encrypted to it (services/client_export.py, docs/CLIENT_EXPORT_MAC.md). Every
refusal looks like a missing page, except "too soon" (429), which only a
correctly signed request can reach.
"""

import logging

from flask import Blueprint, Response, abort, request, stream_with_context

import shared
from shared import portal_public
from services import audit, client_export
from services.export_crypto import ExportCryptoError
from services.security import rate_limited

log = logging.getLogger(__name__)

client_export_bp = Blueprint("client_export", __name__)


@client_export_bp.route("/export/client-files", methods=["POST"])
@portal_public
@shared.csrf_exempt
def export_client_files():
    if not client_export.enabled():
        abort(404)
    ip = request.remote_addr or ""
    if rate_limited("client_export", ip, 20, 3600):
        abort(404)
    try:
        box_key = client_export.check_request(request.headers.get("X-Export-Timestamp", ""),
                                              request.headers.get("X-Export-Nonce", ""),
                                              request.headers.get("X-Export-Signature", ""))
    except client_export.Refused as exc:
        audit.record("client_export_refused", detail=exc.reason, actor="mac-export", role="export")
        if exc.status == 429:
            return {"error": "An export ran in the last 10 minutes. Try again later."}, 429
        abort(404)
    except ExportCryptoError:
        log.error("CLIENT_EXPORT_PUBLIC_KEY is not a valid export key")
        abort(404)

    def done(summary):
        audit.record("client_export",
                     detail=f"{summary['clients']} clients, {summary['documents']} documents, "
                            f"{len(summary['problems'])} problems",
                     actor="mac-export", role="export", ip=ip)

    resp = Response(stream_with_context(client_export.export_stream(box_key, on_done=done)),
                    mimetype="application/octet-stream")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Content-Disposition"] = 'attachment; filename="mt-legal-clients.mtlexp"'
    return resp
