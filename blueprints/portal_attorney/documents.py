"""blueprints/portal_attorney/documents.py — Client documents: list, upload, delete, download, preview."""

from ._common import *  # noqa: F401,F403 - shared imports and the blueprint
from ._common import portal_attorney_bp  # noqa: F401
from services import doc_collections, document_recovery


@portal_attorney_bp.route("/portal/attorney/documents/<username>")
@require_attorney
def list_documents(username):
    client = load_client_for_attorney(username)
    if not client:
        return jsonify({"error": "Client not found."}), 404
    log_access_atomic(client["username"], "view_documents")
    uname  = client["username"]
    result = {}
    for cat in DOCS_CATEGORIES:
        cat_dir = shared.CLIENT_FILES_DIR / uname / "documents" / cat
        files   = []
        if uname and cat_dir.exists():
            for f in sorted(cat_dir.iterdir()):
                if f.is_file():
                    st = f.stat()
                    files.append({
                        "name":     f.name,
                        "size":     client_files.plain_size(f),
                        "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d"),
                        "category": cat,
                        "mtime":    st.st_mtime,
                        "client_can_see": cat not in shared.ATTORNEY_ONLY_CATEGORIES,
                    })
        result[cat] = files
    return jsonify({"categories": DOCS_CATEGORIES, "files": result, "collections": doc_collections.listing(uname)})


@portal_attorney_bp.route("/portal/attorney/document-collections", methods=["POST"])
@require_attorney
def change_document_collections():
    """Put one document in the collections named, and take it out of the others."""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    client = load_client_for_attorney(str(data.get("username") or ""))
    if not client:
        return jsonify({"error": "Client not found."}), 404
    username, ref, wanted = client["username"], str(data.get("document") or ""), data.get("collections")
    if not isinstance(wanted, list):
        return jsonify({"error": "Missing parameters."}), 400
    try:
        names = list(dict.fromkeys(doc_collections.clean_name(username, n) for n in wanted))
        holding = [n for n, refs in doc_collections.listing(username).items() if ref in refs]
        for name in names:
            if name not in holding:
                doc_collections.change(username, name, add=[ref])
        for name in holding:
            if name not in names:
                doc_collections.change(username, name, remove=[ref])
    except doc_collections.CollectionError as exc:
        return jsonify({"error": str(exc)}), 400
    log_access_atomic(username, "document_collection_changed", ref)
    return jsonify({"success": True, "collections": doc_collections.listing(username)})


@portal_attorney_bp.route("/portal/attorney/upload-document", methods=["POST"])
@require_attorney
def upload_document():
    username = safe_username(request.form.get("username", ""))
    category = request.form.get("category", "Other").strip()
    if category not in DOCS_CATEGORIES:
        category = "Other"
    if not username:
        return jsonify({"error": "Username required."}), 400
    client = load_client_for_attorney(username)
    if not client:
        return jsonify({"error": "Client not found."}), 404
    if "file" not in request.files:
        return jsonify({"error": "No file provided."}), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "No file selected."}), 400
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_DOC_EXTENSIONS:
        return jsonify({"error": f"File type '{ext}' not allowed."}), 400
    dest = client_files.save_upload(file, username, category)
    st   = dest.stat()

    client = load_client(client["username"])
    if client is None:
        return jsonify({"error": "Client not found."}), 404
    entry = billing.auto_entry(
        date=datetime.now().strftime("%Y-%m-%d"), hours=0.1,
        note=f"{category} — \"{dest.name}\" uploaded.",
        type="document_upload", category="Filing")
    client.setdefault("billing_log", []).append(entry)
    recalc_hours(client)
    _log_access(client, "document_upload", f"{category}/{dest.name}")
    save_client(client)
    _log_activity(username, "document_upload", f"{category} — \"{dest.name}\" uploaded.")
    billing_entry = entry
    total_hours   = client["hours_billed"]

    return jsonify({
        "success": True,
        "file": {
            "name":     dest.name,
            "size":     client_files.plain_size(dest),
            "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d"),
            "category": category,
        },
        "billing_entry": billing_entry,
        "total_hours":   total_hours,
    })


@portal_attorney_bp.route("/portal/attorney/delete-document", methods=["POST"])
@require_attorney
def delete_document():
    data     = request.get_json() or {}
    username = data.get("username", "").strip()
    category = data.get("category", "").strip()
    filename = data.get("filename", "").strip()
    if not all([username, category, filename]):
        return jsonify({"error": "Missing parameters."}), 400
    client = load_client_for_attorney(username, assigned_only=True)
    if not client:
        return jsonify({"error": "Client not found."}), 404
    path = resolve_doc_path(client["username"], category, filename)
    if path is None:
        return jsonify({"error": "File not found."}), 404
    safe_name = path.name
    try:
        client_files.delete(path, by=session.get("username", ""))
    except OSError as exc:
        current_app.logger.error("Document could not be removed: %s (errno %s)", type(exc).__name__, exc.errno)
        return jsonify({"error": "The document could not be removed. Nothing was changed."}), 500
    _log_access(client, "document_delete", f"{category}/{safe_name}")
    save_client(client)
    _log_activity(username, "document_delete", f"{category} — \"{safe_name}\" removed (kept in Recently removed).")
    return jsonify({"success": True})


@portal_attorney_bp.route("/portal/attorney/removed-documents/<username>")
@require_attorney
def removed_documents(username):
    client = load_client_for_attorney(username, assigned_only=True)
    if not client:
        return jsonify({"error": "Client not found."}), 404
    log_access_atomic(client["username"], "view_removed_documents")
    return jsonify({"items": document_recovery.items(client["username"])})


def _removed_document(action):
    """Restore or permanently delete one removed document (the request's id)."""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    username, item = data.get("username"), data.get("id")
    if not isinstance(username, str) or not isinstance(item, str) or not username or not item:
        return jsonify({"error": "Missing parameters."}), 400
    client = load_client_for_attorney(username, assigned_only=True)
    if not client:
        return jsonify({"error": "Client not found."}), 404
    try:
        doc = action(client["username"], item)
    except document_recovery.RecoveryError as exc:
        return jsonify({"error": str(exc)}), 404
    except OSError as exc:
        current_app.logger.error("Removed document could not be changed: %s (errno %s)", type(exc).__name__, exc.errno)
        return jsonify({"error": "That didn't work. The document is still in Recently removed."}), 500
    restored = action is document_recovery.restore
    kind = "document_restore" if restored else "document_purge"
    log_access_atomic(client["username"], kind, f"{doc['category']}/{doc['filename']}")
    _log_activity(client["username"], kind, f"{doc['category']} — \"{doc['filename']}\" "
                  + ("restored." if restored else "permanently deleted."))
    return jsonify({"success": True, **doc})


@portal_attorney_bp.route("/portal/attorney/restore-document", methods=["POST"])
@require_attorney
def restore_document():
    return _removed_document(document_recovery.restore)


@portal_attorney_bp.route("/portal/attorney/purge-document", methods=["POST"])
@require_attorney
def purge_document():
    return _removed_document(document_recovery.purge)


@portal_attorney_bp.route("/portal/attorney/document/<username>/<category>/<filename>")
@require_attorney
def serve_document(username, category, filename):
    client = load_client_for_attorney(username)
    if not client:
        return "File not found.", 404
    path = resolve_doc_path(client["username"], category, filename)
    if path is None:
        return "File not found.", 404
    log_access_atomic(client["username"], "download_document", f"{category}/{path.name}")
    return client_files.send(path, as_attachment=True)


@portal_attorney_bp.route("/portal/attorney/preview/<username>/<category>/<filename>")
@require_attorney
def preview_document(username, category, filename):
    client = load_client_for_attorney(username)
    if not client:
        return "File not found.", 404
    path = resolve_doc_path(client["username"], category, filename)
    if path is None:
        return "File not found.", 404
    log_access_atomic(client["username"], "view_document_preview", f"{category}/{path.name}")
    return client_files.send(path, as_attachment=False)


@portal_attorney_bp.route("/portal/attorney/docx-preview/<username>/<category>/<filename>")
@require_attorney
def docx_preview(username, category, filename):
    client = load_client_for_attorney(username)
    if not client:
        return "File not found.", 404
    if not MAMMOTH_AVAILABLE:
        return "mammoth not installed — run: python -m pip install mammoth", 503
    path = resolve_doc_path(client["username"], category, filename)
    if path is None:
        return "File not found.", 404
    log_access_atomic(client["username"], "view_document_preview", f"{category}/{path.name}")
    try:
        import io
        import mammoth
        result = mammoth.convert_to_html(io.BytesIO(client_files.read_bytes(path)))
    except Exception:
        current_app.logger.exception("DOCX preview failed")
        return "Could not convert this document for preview. Download it instead.", 500
    # An uploaded Word file is untrusted: keep only safe markup, then serve it
    # in the same script-free sandbox as other HTML documents.
    return client_files.send_html(html_document(path.name, result.value), path.name)
