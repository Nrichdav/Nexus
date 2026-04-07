# ============================================================
# KEYSEC Nexus Intelligence — Communications Routes
# File: routes/communications.py
# ============================================================

import os
import hashlib
import logging
from pathlib import Path
from datetime import datetime
from flask import (Blueprint, render_template, redirect, url_for,
                   flash, request, current_app, abort, jsonify)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from app import db
from models.communication import Communication, CommunicationFlag
from models.entity import Entity
from models.audit import AuditLog

logger = logging.getLogger(__name__)
comms_bp = Blueprint("comms", __name__)


def _allowed_file(filename: str, allowed: set) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in allowed


@comms_bp.route("/")
@login_required
def index():
    page     = request.args.get("page", 1, type=int)
    search   = request.args.get("q", "").strip()
    ctype    = request.args.get("type", "")
    risk     = request.args.get("risk", "")
    flagged  = request.args.get("flagged", "")
    per_page = current_app.config.get("ITEMS_PER_PAGE", 25)

    query = Communication.query.filter_by(is_deleted=False)

    if search:
        query = query.filter(
            db.or_(
                Communication.entity_name.ilike(f"%{search}%"),
                Communication.transcript.ilike(f"%{search}%"),
                Communication.raw_text.ilike(f"%{search}%"),
                Communication.counterparty.ilike(f"%{search}%"),
            )
        )
    if ctype:
        query = query.filter_by(comm_type=ctype)
    if risk:
        query = query.filter_by(risk_level=risk)
    if flagged == "1":
        query = query.filter_by(is_flagged=True)

    comms = query.order_by(Communication.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return render_template(
        "comms/index.html",
        comms=comms,
        search=search,
        ctype=ctype,
        risk=risk,
        flagged=flagged,
    )


@comms_bp.route("/<int:comm_id>")
@login_required
def detail(comm_id):
    comm = Communication.query.filter_by(id=comm_id, is_deleted=False).first_or_404()
    flags = comm.flags.all()
    return render_template("comms/detail.html", comm=comm, flags=flags)


@comms_bp.route("/new", methods=["GET", "POST"])
@login_required
def create():
    if not current_user.can_edit():
        abort(403)

    entities = Entity.query.filter_by(is_deleted=False).order_by(Entity.display_name).all()

    if request.method == "POST":
        entity_id = request.form.get("entity_id", type=int)
        entity = db.session.get(Entity, entity_id) if entity_id else None

        comm = Communication(
            comm_type       = request.form.get("comm_type", "phone"),
            direction       = request.form.get("direction", "outbound"),
            entity_id       = entity_id,
            entity_name     = entity.display_name if entity else request.form.get("entity_name", ""),
            counterparty    = request.form.get("counterparty", "").strip() or None,
            phone_number    = request.form.get("phone_number", "").strip() or None,
            raw_text        = request.form.get("raw_text", "").strip() or None,
            notes           = request.form.get("notes", "").strip() or None,
            occurred_at     = _parse_datetime(request.form.get("occurred_at")),
            facility_id     = current_app.config.get("FACILITY_ID"),
            housing_unit    = entity.housing_unit if entity else None,
            created_by      = current_user.id,
        )

        # Handle audio file upload
        audio_file = request.files.get("audio_file")
        if audio_file and audio_file.filename:
            allowed = current_app.config.get("ALLOWED_AUDIO_EXTENSIONS", set())
            if _allowed_file(audio_file.filename, allowed):
                filename  = secure_filename(audio_file.filename)
                timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
                filename  = f"{timestamp}_{filename}"
                save_path = Path(current_app.config["UPLOAD_FOLDER"]) / "audio" / filename
                audio_file.save(str(save_path))
                comm.audio_file_path = str(save_path)
                comm.file_hash = _hash_file(save_path)
            else:
                flash("Invalid audio file type.", "danger")
                return render_template("comms/form.html", entities=entities, comm=None)

        db.session.add(comm)
        db.session.flush()

        AuditLog.log(
            action=AuditLog.ACTION_COMM_CREATE,
            user_id=current_user.id,
            username=current_user.username,
            resource_type="communication",
            resource_id=comm.id,
            description=f"Created {comm.comm_type} communication for {comm.entity_name}",
        )
        db.session.commit()

        flash("Communication logged successfully.", "success")

        # Auto-trigger analysis if audio uploaded or text provided
        if comm.audio_file_path or comm.raw_text:
            return redirect(url_for("comms.analyze", comm_id=comm.id))

        return redirect(url_for("comms.detail", comm_id=comm.id))

    return render_template("comms/form.html", entities=entities, comm=None)


@comms_bp.route("/<int:comm_id>/analyze", methods=["GET", "POST"])
@login_required
def analyze(comm_id):
    """Re-run full AI analysis on an existing communication record."""
    if not current_user.can_edit():
        abort(403)

    comm = Communication.query.filter_by(id=comm_id, is_deleted=False).first_or_404()
    text = comm.transcript or comm.raw_text or ""

    if not text:
        flash("No transcript available to analyze.", "warning")
        return redirect(url_for("comms.detail", comm_id=comm.id))

    from services.ai_service import AIService
    from services.slang_service import SlangService
    from datetime import datetime as _dt, timezone

    ai    = AIService(current_app.config)
    slang = SlangService(ai)

    # Step 1: Slang detection
    slang_result = slang.analyze_text(text, use_ai=False, communication_id=comm.id)
    comm.slang_detected = slang_result["detection_count"] > 0
    comm.slang_summary  = slang_result["summary"]
    if slang_result["detection_count"] > 0:
        comm.is_flagged  = True
        comm.flag_reason = slang_result["summary"]
        comm.risk_score  = max(comm.risk_score or 0.0, slang_result["risk_score"])
        comm.risk_level  = slang_result["risk_level"]

    # Step 2: PREA keyword pre-screen — runs independently of AI
    _prea_keywords = [
        "semen","rape","sexual","sex act","intercourse","genitals","penis","vagina",
        "fondle","grope","naked","nude","pornograph","touch me","touch you",
        "blow job","hand job","finger","masturbat","erection","breast","ass",
        "coerce","solicit","proposition","inappropriate touch"
    ]
    _text_lower = text.lower()
    _prea_hit = any(kw in _text_lower for kw in _prea_keywords)
    _prea_evidence = [kw for kw in _prea_keywords if kw in _text_lower]

    # Step 3: PREA flag immediately if keywords found — don't wait for AI
    if _prea_hit:
        comm.is_flagged = True
        comm.priority   = "urgent"
        comm.risk_score = max(comm.risk_score or 0.0, 9.5)
        comm.risk_level = "critical"
        comm.flag_reason = (
            f"PREA ALERT — Sexual content detected: {', '.join(_prea_evidence[:5])}. "
            f"Mandatory reporting required per 28 CFR Part 115."
        )
        from models.communication import CommunicationFlag
        existing_prea = CommunicationFlag.query.filter_by(
            communication_id=comm.id, flag_type="PREA"
        ).first()
        if not existing_prea:
            db.session.add(CommunicationFlag(
                communication_id = comm.id,
                flag_type        = "PREA",
                severity         = "critical",
                description      = f"PREA mandatory report — sexual content detected: {', '.join(_prea_evidence[:5])}",
                evidence_text    = text[:500],
                auto_detected    = True,
                created_by       = current_user.id,
            ))
        db.session.flush()

    # Step 4: Full AI analysis
    _now = _dt.now().strftime("%Y-%m-%d %H:%M hrs")
    _comm_date = comm.occurred_at.strftime("%Y-%m-%d %H:%M hrs") if comm.occurred_at else _now
    _entity    = comm.entity_name or "Unknown"
    _phone     = comm.phone_number or "Unknown"
    _direction = (comm.direction or "outbound").upper()
    _duration  = f"{comm.call_duration}s" if comm.call_duration else "Unknown"

    _prea_note = ""
    if _prea_hit:
        _prea_note = (
            f"\n\nPREA ALERT: The following sexual content keywords were detected: "
            f"{', '.join(_prea_evidence[:5])}. "
            f"This communication HAS BEEN FLAGGED for mandatory PREA reporting per 28 CFR Part 115."
        )

    ai_raw = ai.generate(
        prompt=(
            f"INTERCEPT DATE/TIME: {_comm_date}\n"
            f"ANALYSIS DATE/TIME: {_now}\n"
            f"ENTITY: {_entity} | PHONE: {_phone} ({_direction}) | DURATION: {_duration}\n"
            f"{_prea_note}\n"
            f"TRANSCRIPT: {text[:2500]}\n\n"
            f"Write a corrections intelligence report. Include:\n"
            f"1. INTERCEPT DETAILS (use the values above)\n"
            f"2. CONTENT SUMMARY (2-3 sentences)\n"
            f"3. FINDINGS: Contraband / Threats / Gang Activity / Escape Planning / PREA\n"
            f"4. RISK LEVEL: {'CRITICAL' if _prea_hit else 'assess from content'}\n"
            f"5. RECOMMENDATION (be specific about required actions)"
        ),
        system=(
            "You are a corrections intelligence analyst. Write concise professional reports. "
            "Use only the real data provided. Do not use placeholders. "
            "If PREA is mentioned in the prompt, include it prominently in findings and recommendations."
        ),
        temperature=0.2,
    )

    comm.ai_summary     = ai_raw
    comm.ai_analyzed_at = _dt.now(timezone.utc)

    # Parse risk level from AI output and update record
    _risk_map = {"CRITICAL": ("critical", 9.5), "HIGH": ("high", 7.5),
                 "MEDIUM": ("medium", 5.0), "LOW": ("low", 2.5), "NONE": ("low", 0.0)}
    for _label, (_level, _score) in _risk_map.items():
        if f"RISK LEVEL: {_label}" in ai_raw.upper():
            if _score > (comm.risk_score or 0.0):
                comm.risk_score = _score
                comm.risk_level = _level
            break

    _prea_flagged = _prea_hit  # Already handled above before AI call

    AuditLog.log(
        action=AuditLog.ACTION_COMM_ANALYZE,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="communication",
        resource_id=comm.id,
        description=f"Re-analyzed comm {comm.id} — PREA={_prea_flagged} risk={comm.risk_level}",
    )
    db.session.commit()

    # Push real-time alert to staff dashboards
    try:
        from routes.alerts import push_alert
        from flask import url_for as _uf
        if _prea_flagged:
            push_alert(
                alert_type="prea_flag",
                title="PREA Flag Detected",
                body=f"{comm.entity_name or 'Unknown'} — mandatory reporting required.",
                level="critical",
                entity_id=comm.entity_id,
                comm_id=comm.id,
                url=_uf("comms.detail", comm_id=comm.id),
            )
        elif comm.risk_level in ("critical", "high"):
            push_alert(
                alert_type="flag_review",
                title=f"{comm.risk_level.upper()} Risk Communication",
                body=f"{comm.entity_name or 'Unknown'}: {(comm.flag_reason or '')[:80]}",
                level="high" if comm.risk_level == "high" else "critical",
                entity_id=comm.entity_id,
                comm_id=comm.id,
                url=_uf("comms.detail", comm_id=comm.id),
            )
    except Exception:
        pass

    flash(
        f"Analysis complete. Risk: {comm.risk_level.upper()}."
        + (" ⚠ PREA FLAG — mandatory reporting required." if _prea_flagged else ""),
        "danger" if _prea_flagged else "success"
    )
    return redirect(url_for("comms.detail", comm_id=comm.id))


@comms_bp.route("/<int:comm_id>/review", methods=["POST"])
@login_required
def review(comm_id):
    """Mark a communication as reviewed."""
    comm = Communication.query.filter_by(id=comm_id, is_deleted=False).first_or_404()
    from datetime import datetime, timezone
    comm.reviewed    = True
    comm.reviewed_by = current_user.id
    comm.reviewed_at = datetime.now(timezone.utc)

    AuditLog.log(
        action=AuditLog.ACTION_COMM_REVIEW,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="communication",
        resource_id=comm.id,
        description=f"Marked communication {comm.id} as reviewed",
    )
    db.session.commit()

    flash("Communication marked as reviewed.", "success")
    return redirect(url_for("comms.detail", comm_id=comm.id))


def _parse_datetime(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _hash_file(path: Path) -> str:
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


@comms_bp.route("/upload-audio", methods=["GET", "POST"])
@login_required
def upload_audio():
    """Upload audio file — saves file immediately, runs transcription in background."""
    if request.method == "GET":
        return render_template("comms/upload.html")

    # POST — save file then kick off background job
    if "audio_file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files["audio_file"]
    if not file.filename:
        return jsonify({"error": "Empty filename"}), 400

    allowed = current_app.config.get("ALLOWED_AUDIO_EXTENSIONS", {"mp3","wav","m4a","ogg","flac","mp4"})
    if not _allowed_file(file.filename, allowed):
        return jsonify({"error": f"File type not allowed"}), 400

    # Save file immediately
    filename  = secure_filename(file.filename)
    ts        = int(datetime.now().timestamp())
    save_name = f"{ts}_{filename}"
    save_path = Path(str(current_app.config["UPLOAD_FOLDER"])) / "audio" / save_name
    save_path.parent.mkdir(parents=True, exist_ok=True)
    file.save(str(save_path))

    # Hash for chain of custody
    sha256 = hashlib.sha256()
    with open(save_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            sha256.update(chunk)
    file_hash = sha256.hexdigest()

    # Create DB record immediately — transcript will be filled by background thread
    entity_id   = request.form.get("entity_id", type=int)
    entity_name = ""
    if entity_id:
        ent = Entity.query.get(entity_id)
        if ent:
            entity_name = ent.display_name

    comm = Communication(
        comm_type       = "phone",
        direction       = request.form.get("direction", "outbound"),
        entity_id       = entity_id,
        entity_name     = entity_name,
        counterparty    = request.form.get("counterparty", "").strip() or None,
        phone_number    = request.form.get("phone_number", "").strip() or None,
        transcript      = "[Transcription in progress...]",
        audio_file_path = str(save_path),
        file_hash       = file_hash,
        language        = "en",
        notes           = "processing:transcription",
        occurred_at     = datetime.now(),
        created_by      = current_user.id,
    )
    db.session.add(comm)
    db.session.flush()

    AuditLog.log(
        action=AuditLog.ACTION_COMM_CREATE,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="communication",
        resource_id=comm.id,
        description=f"Audio uploaded for transcription: {filename}",
    )
    db.session.commit()
    comm_id = comm.id

    # Build context hint for Whisper
    hint_key    = request.form.get("context_hint", "general")
    custom_hint = request.form.get("custom_hint", "").strip()
    context_hint = custom_hint if (hint_key == "custom" and custom_hint) else hint_key

    # Kick off background transcription — returns immediately
    from services.background import run_transcription
    run_transcription(
        flask_app     = current_app._get_current_object(),
        comm_id       = comm_id,
        save_path     = save_path,
        whisper_model = request.form.get("whisper_model", "medium"),
        run_slang     = request.form.get("run_slang") == "1",
        run_ai        = request.form.get("run_ai") == "1",
        app_config    = dict(current_app.config),
        context_hint  = context_hint,
    )

    # Return immediately — frontend polls /api/v1/comms/<id>/status
    return jsonify({
        "success": True,
        "comm_id": comm_id,
        "status":  "processing",
        "message": "File received. Transcription running in background.",
    })


@comms_bp.route("/<int:comm_id>/flag", methods=["POST"])
@login_required
def flag(comm_id):
    """Manually flag a communication for review."""
    if not current_user.can_edit():
        abort(403)

    comm = Communication.query.filter_by(id=comm_id, is_deleted=False).first_or_404()
    reason = request.form.get("flag_reason", "Manually flagged").strip()

    comm.is_flagged  = True
    comm.flag_reason = reason

    from models.communication import CommunicationFlag
    f = CommunicationFlag(
        communication_id = comm.id,
        flag_type        = request.form.get("flag_type", "other"),
        severity         = request.form.get("severity", "medium"),
        description      = reason,
        auto_detected    = False,
        created_by       = current_user.id,
    )
    db.session.add(f)

    AuditLog.log(
        action=AuditLog.ACTION_COMM_FLAG,
        user_id=current_user.id,
        username=current_user.username,
        resource_type="communication",
        resource_id=comm.id,
        description=f"Manually flagged communication {comm.id}: {reason}",
    )
    db.session.commit()

    # Push real-time alert
    try:
        from routes.alerts import push_alert
        push_alert(
            alert_type="flag_review",
            title="Communication Manually Flagged",
            body=f"{comm.entity_name or 'Unknown'}: {reason[:80]}",
            level="warning",
            entity_id=comm.entity_id,
            comm_id=comm.id,
            url=url_for("comms.detail", comm_id=comm.id),
        )
    except Exception:
        pass

    flash("Communication flagged.", "warning")
    return redirect(url_for("comms.detail", comm_id=comm.id))


@comms_bp.route("/<int:comm_id>/speakers", methods=["POST"])
@login_required
def label_speakers(comm_id):
    """Save analyst-confirmed speaker labels for a communication."""
    if not current_user.can_edit():
        return jsonify({"error": "Insufficient permissions"}), 403

    comm = Communication.query.filter_by(id=comm_id, is_deleted=False).first_or_404()
    import json as _json

    labels = {}
    for key, val in request.form.items():
        if key.startswith("speaker_") and val.strip():
            speaker_id = key.replace("speaker_", "SPEAKER_")
            labels[speaker_id] = val.strip()

    comm.speaker_labels = _json.dumps(labels)

    AuditLog.log(
        action="comm.speaker_labels",
        user_id=current_user.id,
        username=current_user.username,
        resource_type="communication",
        resource_id=comm.id,
        description=f"Labeled speakers for comm {comm_id}: {labels}",
    )
    db.session.commit()
    flash("Speaker labels saved.", "success")
    return redirect(url_for("comms.detail", comm_id=comm_id))


@comms_bp.route("/<int:comm_id>/rediarize", methods=["POST"])
@login_required
def rediarize(comm_id):
    """Re-run diarization on an existing communication."""
    if not current_user.can_edit():
        return jsonify({"error": "Insufficient permissions"}), 403

    comm = Communication.query.filter_by(id=comm_id, is_deleted=False).first_or_404()
    if not comm.audio_file_path:
        return jsonify({"error": "No audio file available"}), 400

    from services.diarization_service import DiarizationService
    from services.whisper_service import WhisperService
    import json as _json

    try:
        diar = DiarizationService(current_app.config)
        result = diar.diarize(comm.audio_file_path)

        if result["ok"]:
            ws = WhisperService(current_app.config)
            whisper_result = ws.transcribe(comm.audio_file_path)
            turns = diar.merge_with_transcript(result["segments"], whisper_result)
            comm.speaker_segments = _json.dumps(turns)
            comm.speaker_count    = result["speaker_count"]
            comm.diarization_done = True

            # Auto-detect gender
            try:
                from services.diarization_service import detect_speaker_gender
                genders = detect_speaker_gender(comm.audio_file_path, result["segments"])
                if genders:
                    existing = _json.loads(comm.speaker_labels) if comm.speaker_labels else {}
                    for spk, g in genders.items():
                        if spk not in existing:
                            existing[spk] = f"Unknown ({g['gender']})"
                    comm.speaker_labels = _json.dumps(existing)
            except Exception:
                pass

            db.session.commit()
            return jsonify({
                "ok": True,
                "speaker_count": result["speaker_count"],
                "turns": len(turns),
                "engine": result["engine"],
            })
        else:
            return jsonify({"ok": False, "error": result["error"]}), 500

    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
