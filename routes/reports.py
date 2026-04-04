# ============================================================
# KEYSEC Nexus Intelligence — AI Report Writing Routes
# File: routes/reports.py
# ============================================================

import json
import logging
from datetime import datetime, timezone

from flask import (Blueprint, render_template, request,
                   jsonify, current_app, flash, redirect, url_for, Response)
from flask_login import login_required, current_user

from app import db
from models.incident import Incident, IncidentNarrative
from models.entity import Entity
from models.communication import Communication
from models.audit import AuditLog

logger = logging.getLogger(__name__)
reports_bp = Blueprint("reports", __name__)


@reports_bp.route("/")
@login_required
def index():
    """Report writing hub — list recent narratives and start new ones."""
    recent = (
        IncidentNarrative.query
        .order_by(IncidentNarrative.created_at.desc())
        .limit(20)
        .all()
    )
    incidents = (
        Incident.query
        .filter_by(is_deleted=False)
        .order_by(Incident.created_at.desc())
        .limit(50)
        .all()
    )
    from services.narrative_service import NarrativeService
    templates = NarrativeService.get_templates()

    return render_template("reports/index.html",
                           recent=recent,
                           incidents=incidents,
                           templates=templates)


@reports_bp.route("/compose")
@login_required
def compose():
    """AI report composition page."""
    from services.narrative_service import NarrativeService

    incident_id = request.args.get("incident_id", type=int)
    template_key = request.args.get("template", "initial_report")

    incident = None
    if incident_id:
        incident = Incident.query.get_or_404(incident_id)

    incidents = (
        Incident.query
        .filter_by(is_deleted=False)
        .order_by(Incident.created_at.desc())
        .limit(100)
        .all()
    )

    templates = NarrativeService.get_templates()

    return render_template("reports/compose.html",
                           incident=incident,
                           incidents=incidents,
                           templates=templates,
                           selected_template=template_key)


@reports_bp.route("/generate", methods=["POST"])
@login_required
def generate():
    """
    AJAX endpoint — generate a narrative using the AI.
    Returns JSON with the generated content.
    """
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    incident_id   = data.get("incident_id")
    template_key  = data.get("template", "initial_report")
    extra_context = data.get("context", "")
    free_write    = data.get("free_write", "")  # Free-form notes from analyst

    # Build context from free-write if no incident selected
    if not incident_id and not free_write:
        return jsonify({"error": "Provide an incident or free-write notes"}), 400

    incident = None
    entities = []
    comms = []

    if incident_id:
        incident = Incident.query.get(incident_id)
        if not incident:
            return jsonify({"error": "Incident not found"}), 404

        # Load related entities
        subject_ids = []
        if incident.subject_entity_ids:
            try:
                subject_ids = json.loads(incident.subject_entity_ids)
            except (json.JSONDecodeError, TypeError):
                pass

        if subject_ids:
            entities = Entity.query.filter(Entity.id.in_(subject_ids)).all()

        # Load related communications
        comm_ids = []
        if incident.related_comm_ids:
            try:
                comm_ids = json.loads(incident.related_comm_ids)
            except (json.JSONDecodeError, TypeError):
                pass
        if comm_ids:
            comms = Communication.query.filter(Communication.id.in_(comm_ids)).all()

    # Build combined context
    full_context = extra_context
    if free_write:
        full_context = f"{full_context}\n\nANALYST NOTES:\n{free_write}".strip()

    try:
        from services.narrative_service import NarrativeService
        svc = NarrativeService(ai_service=_get_ai())

        if incident:
            result = svc.generate(
                incident=incident,
                template_name=template_key,
                additional_context=full_context,
                communications=comms,
                entities=entities,
            )
        else:
            # Free-write mode — no incident record, just notes
            result = _generate_freewrite(svc, template_key, free_write, full_context)

        if not result["success"]:
            return jsonify({"error": result.get("error", "Generation failed")}), 500

        # Persist to DB if tied to an incident
        narrative_id = None
        if incident:
            narrative = IncidentNarrative(
                incident_id=incident.id,
                narrative_type=template_key,
                content=result["content"],
                ai_model_used=result["model_used"],
                generation_time=result["generation_time"],
                prompt_hash=result["prompt_hash"],
                status="draft",
                generated_by=current_user.id,
            )
            db.session.add(narrative)
            AuditLog.log(
                action=AuditLog.ACTION_NARRATIVE_GEN,
                user_id=current_user.id,
                username=current_user.username,
                resource_type="narrative",
                resource_ref=incident.incident_number,
                description=f"Generated {template_key} narrative for {incident.incident_number}",
            )
            db.session.commit()
            narrative_id = narrative.id

        return jsonify({
            "success": True,
            "content": result["content"],
            "model_used": result["model_used"],
            "generation_time": result["generation_time"],
            "word_count": result["word_count"],
            "narrative_id": narrative_id,
        })

    except Exception as e:
        logger.error(f"Report generation error: {e}")
        return jsonify({"error": str(e)}), 500


@reports_bp.route("/improve", methods=["POST"])
@login_required
def improve():
    """AJAX — improve an existing narrative based on analyst feedback."""
    data = request.get_json()
    content  = data.get("content", "")
    feedback = data.get("feedback", "")
    template = data.get("template", "initial_report")

    if not content or not feedback:
        return jsonify({"error": "Content and feedback are required"}), 400

    try:
        from services.narrative_service import NarrativeService
        svc = NarrativeService(ai_service=_get_ai())
        improved = svc.improve_narrative(content, template, feedback)
        return jsonify({"success": True, "content": improved})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@reports_bp.route("/save", methods=["POST"])
@login_required
def save():
    """Save edited narrative content back to DB."""
    data = request.get_json()
    narrative_id = data.get("narrative_id")
    content      = data.get("content", "")

    if not narrative_id:
        return jsonify({"error": "No narrative ID"}), 400

    narrative = IncidentNarrative.query.get_or_404(narrative_id)
    narrative.content_edited = content
    narrative.status = "pending_review"
    db.session.commit()

    return jsonify({"success": True, "status": narrative.status})


@reports_bp.route("/narrative/<int:narrative_id>")
@login_required
def view_narrative(narrative_id):
    """View a saved narrative."""
    narrative = IncidentNarrative.query.get_or_404(narrative_id)
    from services.narrative_service import NarrativeService
    templates = NarrativeService.get_templates()
    return render_template("reports/narrative_view.html",
                           narrative=narrative,
                           templates=templates)


@reports_bp.route("/narrative/<int:narrative_id>/approve", methods=["POST"])
@login_required
def approve_narrative(narrative_id):
    """Supervisor/admin approval of a narrative."""
    if not current_user.can_approve():
        return jsonify({"error": "Insufficient permissions"}), 403

    narrative = IncidentNarrative.query.get_or_404(narrative_id)
    narrative.status = "approved"
    narrative.approved_by = current_user.id
    narrative.approved_at = datetime.now(timezone.utc)

    AuditLog.log(
        action=AuditLog.ACTION_NARRATIVE_APPROVE,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="narrative",
        resource_id=narrative_id,
        description=f"Approved narrative #{narrative_id}",
    )
    db.session.commit()
    flash("Narrative approved.", "success")
    return redirect(url_for("reports.view_narrative", narrative_id=narrative_id))


# ── Helpers ─────────────────────────────────────────────────

def _get_ai():
    from services.ai_service import AIService
    return AIService(current_app.config)


def _generate_freewrite(svc, template_key, notes, context):
    """Generate from free-write notes with no incident record."""
    from services.narrative_service import NARRATIVE_TEMPLATES
    template = NARRATIVE_TEMPLATES.get(template_key, NARRATIVE_TEMPLATES["initial_report"])

    import time
    t = time.time()
    content = svc.ai.generate(
        prompt=f"""Generate a professional corrections {template['display_name']} 
based on the following analyst notes:

{notes}

Additional context: {context}

Write a complete, professional narrative covering: {', '.join(template['sections'])}.
Use proper corrections department report format.""",
        system=template["system_prompt"],
        temperature=0.4,
    )

    return {
        "success": True,
        "content": content,
        "model_used": svc.ai.model,
        "generation_time": round(time.time() - t, 2),
        "word_count": len(content.split()),
        "prompt_hash": "",
    }


@reports_bp.route("/narrative/<int:narrative_id>/export/<fmt>")
@login_required
def export_narrative(narrative_id, fmt):
    """Export narrative as PDF, DOCX, or TXT."""
    from flask import send_file, make_response
    narrative = IncidentNarrative.query.get_or_404(narrative_id)

    from services.export_service import ExportService
    svc = ExportService(current_app.config)

    AuditLog.log(
        action=AuditLog.ACTION_NARRATIVE_EXPORT,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="narrative",
        resource_id=narrative_id,
        description=f"Exported narrative #{narrative_id} as {fmt.upper()}",
    )
    db.session.commit()

    inc_num = narrative.incident.incident_number if narrative.incident else "narrative"
    base_name = f"KEYSEC_{inc_num}_{narrative.narrative_type}"

    if fmt == "pdf":
        data = svc.narrative_to_pdf(narrative)
        resp = make_response(data)
        resp.headers["Content-Type"] = "application/pdf"
        resp.headers["Content-Disposition"] = f'attachment; filename="{base_name}.pdf"'
        return resp

    elif fmt == "docx":
        data = svc.narrative_to_docx(narrative)
        resp = make_response(data)
        resp.headers["Content-Type"] = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        resp.headers["Content-Disposition"] = f'attachment; filename="{base_name}.docx"'
        return resp

    elif fmt == "txt":
        data = svc.narrative_to_txt(narrative)
        resp = make_response(data)
        resp.headers["Content-Type"] = "text/plain"
        resp.headers["Content-Disposition"] = f'attachment; filename="{base_name}.txt"'
        return resp

    else:
        return jsonify({"error": f"Unknown format: {fmt}"}), 400
