"""blueprints/jobs.py — daily background jobs (Insights tab): status and "Run now"."""

import threading

from flask import Blueprint, jsonify, request

from shared import require_attorney
from services import audit, jobs

jobs_bp = Blueprint("jobs", __name__)


@jobs_bp.route("/portal/attorney/jobs/status")
@require_attorney
def jobs_status():
    return jsonify({"jobs": jobs.status()})


@jobs_bp.route("/portal/attorney/jobs/run", methods=["POST"])
@require_attorney
def jobs_run():
    job = jobs.find(str((request.get_json() or {}).get("name") or ""))
    if job is None:
        return jsonify({"error": "No job by that name."}), 400
    # In the background: a review or an email send must not hold this request.
    threading.Thread(target=jobs.run_job, args=(job,), daemon=True, name=f"job-{job.name}").start()
    audit.record("job_run_requested", detail=job.name)
    return jsonify({"success": True})
