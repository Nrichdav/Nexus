# ============================================================
# KEYSEC Nexus Intelligence — Incident Routes
# File: routes/incidents.py
# ============================================================

import json
import logging
from datetime import datetime
from flask import (Blueprint, render_template, redirect, url_for,
                   flash, request, current_app, abort, jsonify)
from flask_login import login_required, current_user
from app import db
from models.incident import Incident, IncidentNarrative
from models.entity import Entity
from models.audit import AuditLog
from services.narrative_service import NARRATIVE_TEMPLATES

logger = logging.getLogger(__name__)
incidents_bp = Blueprint("incidents", __name__)


@incidents_bp.route("/")
@login_required
def index():
    page     = request.args.get("page", 1, type=int)
    search   = request.args.get("q", "").strip()
    itype    = request.args.get("type", "")
    severity = request.args.get("severity", "")
    status   = request.args.get("status", "")
    per_page = current_app.config.get("ITEMS_PER_PAGE", 25)

    query = Incident.query.filter_by(is_deleted=False)

    if search:
        query = query.filter(
            db.or_(
                Incident.incident_number.ilike(f"%{search}%"),
                Incident.title.ilike(f"%{search}%"),
                Incident.description.ilike(f"%{search}%"),
            )
        )
    if itype:
        query = query.filter_by(incident_type=itype)
    if severity:
        query = query.filter_by(severity=severity)
    if status:
        query = query.filter_by(status=status)

    incidents = query.order_by(Incident.occurred_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return render_template(
        "incidents/index.html",
        incidents=incidents,
        search=search,
        itype=itype,
        severity=severity,
        status=status,
    )


@incidents_bp.route("/<int:incident_id>")
@login_required
def detail(incident_id):
    incident = Incident.query.filter_by(id=incident_id, is_deleted=False).first_or_404()
    narratives = incident.narratives.order_by(IncidentNarrative.created_at.desc()).all()
    templates  = list(NARRATIVE_TEMPLATES.items())

    # Resolve entity IDs to entity objects
    subject_ids = json.loads(incident.subject_entity_ids or "[]")
    subjects = Entity.query.filter(Entity.id.in_(subject_ids)).all() if subject_ids else []

    return render_template(
        "incidents/detail.html",
        incident=incident,
        narratives=narratives,
        templates=templates,
        subjects=subjects,
    )


@incidents_bp.route("/new", methods=["GET", "POST"])
@login_required
def create():
    if not current_user.can_edit():
        abort(403)

    entities = Entity.query.filter_by(is_deleted=False).order_by(Entity.display_name).all()

    if request.method == "POST":
        occurred_at = _parse_datetime(request.form.get("occurred_at"))
        if not occurred_at:
            flash("Invalid date/time format.", "danger")
            return render_template("incidents/form.html", entities=entities, incident=None)

        # Collect subject entity IDs (multi-select)
        subject_ids = request.form.getlist("subject_entity_ids")
        subject_ids = [int(i) for i in subject_ids if i.isdigit()]

        incident = Incident(
            incident_number = "PENDING",  # Will be set after flush
            incident_type   = request.form.get("incident_type", "other"),
            severity        = request.form.get("severity", "medium"),
            status          = "open",
            facility_id     = current_app.config.get("FACILITY_ID"),
            housing_unit    = request.form.get("housing_unit", "").strip() or None,
            location_detail = request.form.get("location_detail", "").strip() or None,
            occurred_at     = occurred_at,
            title           = request.form.get("title", "").strip(),
            description     = request.form.get("description", "").strip() or None,
            subject_entity_ids = json.dumps(subject_ids),
            is_prea         = bool(request.form.get("is_prea")),
            is_use_of_force = bool(request.form.get("is_use_of_force")),
            is_gang_related = bool(request.form.get("is_gang_related")),
            created_by      = current_user.id,
        )

        db.session.add(incident)
        db.session.flush()

        # Generate incident number after we have the ID
        incident.generate_incident_number(
            facility_id=current_app.config.get("FACILITY_ID", "UNK")
        )

        AuditLog.log(
            action=AuditLog.ACTION_INCIDENT_CREATE,
            user_id=current_user.id,
            username=current_user.username,
            resource_type="incident",
            resource_id=incident.id,
            resource_ref=incident.incident_number,
            description=f"Created incident: {incident.incident_number} — {incident.title}",
        )
        db.session.commit()

        flash(f"Incident {incident.incident_number} created.", "success")
        return redirect(url_for("incidents.detail", incident_id=incident.id))

    return render_template("incidents/form.html", entities=entities, incident=None)


@incidents_bp.route("/<int:incident_id>/generate-narrative", methods=["POST"])
@login_required
def generate_narrative(incident_id):
    """Generate an AI narrative for an incident."""
    if not current_user.can_edit():
        abort(403)

    incident = Incident.query.filter_by(id=incident_id, is_deleted=False).first_or_404()
    template_name = request.form.get("template_name", "initial_report")
    additional    = request.form.get("additional_context", "").strip() or None

    # Gather related entities
    subject_ids = json.loads(incident.subject_entity_ids or "[]")
    entities = Entity.query.filter(Entity.id.in_(subject_ids)).all() if subject_ids else []

    # Gather related communications
    comm_ids = json.loads(incident.related_comm_ids or "[]")
    comms = []
    if comm_ids:
        from models.communication import Communication
        comms = Communication.query.filter(
            Communication.id.in_(comm_ids), Communication.is_deleted == False
        ).all()

    from services.ai_service import AIService
    from services.narrative_service import NarrativeService

    ai  = AIService(current_app.config)
    svc = NarrativeService(ai)

    result = svc.generate(
        incident=incident,
        template_name=template_name,
        additional_context=additional,
        communications=comms,
        entities=entities,
    )

    if not result["success"]:
        flash(f"Narrative generation failed: {result.get('error', 'Unknown error')}", "danger")
        return redirect(url_for("incidents.detail", incident_id=incident_id))

    # Save the narrative
    template_display = NARRATIVE_TEMPLATES.get(template_name, {}).get("display_name", template_name)
    narrative = IncidentNarrative(
        incident_id      = incident.id,
        narrative_type   = template_name,
        narrative_template = template_name,
        title            = f"{template_display} — {incident.incident_number}",
        content          = result["content"],
        ai_model_used    = result["model_used"],
        ai_prompt_hash   = result["prompt_hash"],
        generation_time  = result["generation_time"],
        status           = "draft",
        generated_by     = current_user.id,
    )
    db.session.add(narrative)

    AuditLog.log(
        action=AuditLog.ACTION_NARRATIVE_GEN,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="narrative",
        resource_ref=incident.incident_number,
        description=(
            f"Generated {template_name} narrative for {incident.incident_number} "
            f"using {result['model_used']} in {result['generation_time']}s"
        ),
    )
    db.session.commit()

    flash(
        f"Narrative generated ({result['word_count']} words, "
        f"{result['generation_time']}s). Review before approving.",
        "success"
    )
    return redirect(url_for("incidents.view_narrative", narrative_id=narrative.id))


@incidents_bp.route("/narrative/<int:narrative_id>")
@login_required
def view_narrative(narrative_id):
    narrative = IncidentNarrative.query.get_or_404(narrative_id)
    incident  = narrative.incident
    return render_template(
        "incidents/narrative.html",
        narrative=narrative,
        incident=incident,
    )


@incidents_bp.route("/narrative/<int:narrative_id>/approve", methods=["POST"])
@login_required
def approve_narrative(narrative_id):
    if not current_user.can_approve():
        abort(403)

    narrative = IncidentNarrative.query.get_or_404(narrative_id)
    from datetime import datetime, timezone
    narrative.status      = "approved"
    narrative.approved_by = current_user.id
    narrative.approved_at = datetime.now(timezone.utc)

    # Use edited content if analyst modified it
    edited = request.form.get("edited_content", "").strip()
    if edited:
        narrative.content_edited = edited

    AuditLog.log(
        action=AuditLog.ACTION_NARRATIVE_APPROVE,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="narrative",
        resource_id=narrative.id,
        resource_ref=narrative.incident.incident_number,
        description=f"Approved narrative {narrative.id} for {narrative.incident.incident_number}",
    )
    db.session.commit()

    # Persistent Learning Loop: auto-ingest approved narrative into knowledge base
    try:
        from services.rag_service import RAGService
        rag = RAGService(current_app.config)
        incident = narrative.incident
        rag.ingest_incident(incident, [narrative])
        current_app.logger.info(f"[LEARN] Ingested approved narrative {narrative.id} into RAG")
    except Exception as e:
        current_app.logger.warning(f"[LEARN] RAG ingest failed (non-fatal): {e}")

    flash("Narrative approved and added to knowledge base.", "success")
    return redirect(url_for("incidents.view_narrative", narrative_id=narrative.id))


def _parse_datetime(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
