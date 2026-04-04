# ============================================================
# KEYSEC Nexus Intelligence — Intelligence & Nexus Routes
# File: routes/intelligence.py
# ============================================================

import json
import logging
from flask import (Blueprint, render_template, request,
                   jsonify, current_app, abort)
from flask_login import login_required, current_user
from app import db
from models.entity import Entity
from models.nexus import NexusLink
from models.audit import AuditLog

logger = logging.getLogger(__name__)
intel_bp = Blueprint("intel", __name__)


@intel_bp.route("/nexus")
@login_required
def nexus():
    """Main nexus/link analysis visualization page."""
    entities = (
        Entity.query
        .filter_by(is_deleted=False)
        .order_by(Entity.risk_score.desc())
        .limit(200)
        .all()
    )
    return render_template("intel/nexus.html", entities=entities)


@intel_bp.route("/nexus/graph")
@login_required
def nexus_graph_data():
    """
    Return vis.js-ready graph JSON for the nexus visualization.
    Optionally filter to a specific entity and depth.
    """
    entity_id = request.args.get("entity_id", type=int)
    depth     = request.args.get("depth", 2, type=int)
    depth     = min(depth, current_app.config.get("NEXUS_MAX_DEPTH", 4))

    from services.nexus_engine import NexusEngine
    engine = NexusEngine(current_app.config).build_graph()

    if entity_id:
        AuditLog.log(
            action=AuditLog.ACTION_NEXUS_QUERY,
            user_id=current_user.id,
            username=current_user.username,
            resource_type="entity",
            resource_id=entity_id,
            description=f"Nexus graph query for entity {entity_id} depth={depth}",
        )
        db.session.commit()
        graph_data = engine.to_vis_json(entity_ids=[entity_id], depth=depth)
    else:
        graph_data = engine.to_vis_json()

    return jsonify(graph_data)


@intel_bp.route("/nexus/paths")
@login_required
def nexus_paths():
    """Find connection paths between two entities."""
    source_id = request.args.get("source", type=int)
    target_id = request.args.get("target", type=int)

    if not source_id or not target_id:
        return jsonify({"error": "source and target entity IDs required"}), 400

    from services.nexus_engine import NexusEngine
    engine = NexusEngine(current_app.config).build_graph()
    paths  = engine.find_paths(source_id, target_id)
    degrees = engine.degrees_of_separation(source_id, target_id)

    return jsonify({
        "source_id": source_id,
        "target_id": target_id,
        "degrees_of_separation": degrees,
        "paths": paths,
    })


@intel_bp.route("/nexus/centrality")
@login_required
def nexus_centrality():
    """Return top entities by network centrality (key influencers)."""
    from services.nexus_engine import NexusEngine
    engine = NexusEngine(current_app.config).build_graph()
    data   = engine.compute_centrality(top_n=20)
    return jsonify({"centrality": data, "stats": engine.get_stats()})


@intel_bp.route("/nexus/clusters")
@login_required
def nexus_clusters():
    """Detect network clusters / criminal organizations."""
    from services.nexus_engine import NexusEngine
    engine   = NexusEngine(current_app.config).build_graph()
    clusters = engine.find_clusters()
    return jsonify({"clusters": clusters, "total": len(clusters)})


@intel_bp.route("/links/add", methods=["POST"])
@login_required
def add_link():
    """Add a nexus link between two entities."""
    if not current_user.can_edit():
        abort(403)

    source_id = request.form.get("source_entity_id", type=int)
    target_id = request.form.get("target_entity_id", type=int)
    link_type = request.form.get("link_type", "associate")
    strength  = float(request.form.get("strength", 1.0))
    desc      = request.form.get("description", "").strip() or None
    bidir     = bool(request.form.get("is_bidirectional"))

    if not source_id or not target_id:
        return jsonify({"error": "source and target required"}), 400

    if source_id == target_id:
        return jsonify({"error": "Cannot link entity to itself"}), 400

    # Check for existing link
    existing = NexusLink.query.filter_by(
        source_entity_id=source_id,
        target_entity_id=target_id,
        link_type=link_type,
    ).first()

    if existing:
        existing.strength    = strength
        existing.description = desc
        existing.is_active   = True
        link = existing
    else:
        link = NexusLink(
            source_entity_id = source_id,
            target_entity_id = target_id,
            link_type        = link_type,
            strength         = strength,
            description      = desc,
            is_bidirectional = bidir,
            created_by       = current_user.id,
        )
        db.session.add(link)

    db.session.flush()

    AuditLog.log(
        action="nexus.link_add",
        user_id=current_user.id,
        username=current_user.username,
        resource_type="nexus_link",
        resource_id=link.id,
        description=(
            f"Added {link_type} link: entity {source_id} -> {target_id} "
            f"strength={strength}"
        ),
    )
    db.session.commit()

    return jsonify({"success": True, "link_id": link.id})


@intel_bp.route("/slang")
@login_required
def slang_index():
    """Slang dictionary management page."""
    from models.slang import SlangTerm
    page     = request.args.get("page", 1, type=int)
    search   = request.args.get("q", "").strip()
    category = request.args.get("category", "")
    risk     = request.args.get("risk", "")
    per_page = current_app.config.get("ITEMS_PER_PAGE", 25)

    query = SlangTerm.query
    if search:
        query = query.filter(
            db.or_(
                SlangTerm.term.ilike(f"%{search}%"),
                SlangTerm.meaning.ilike(f"%{search}%"),
            )
        )
    if category:
        query = query.filter_by(category=category)
    if risk:
        query = query.filter_by(risk_level=risk)

    terms = query.order_by(SlangTerm.hit_count.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    return render_template(
        "intel/slang.html",
        terms=terms,
        search=search,
        category=category,
        risk=risk,
    )


@intel_bp.route("/slang/add", methods=["POST"])
@login_required
def slang_add():
    """Add a new slang term to the dictionary."""
    if not current_user.can_edit():
        abort(403)

    from models.slang import SlangTerm
    term = request.form.get("term", "").strip().lower()
    if not term:
        from flask import flash, redirect, url_for
        flash("Term cannot be empty.", "danger")
        return redirect(url_for("intel.slang_index"))

    existing = SlangTerm.query.filter_by(term=term).first()
    if existing:
        from flask import flash, redirect, url_for
        flash(f"Term '{term}' already exists in dictionary.", "warning")
        return redirect(url_for("intel.slang_index"))

    new_term = SlangTerm(
        term       = term,
        term_lower = term,
        meaning    = request.form.get("meaning", "").strip(),
        category   = request.form.get("category", "other"),
        risk_level = request.form.get("risk_level", "medium"),
        context    = request.form.get("context", "").strip() or None,
        confirmed  = True,
        active     = True,
        source     = "analyst",
        created_by = current_user.id,
    )
    db.session.add(new_term)
    db.session.commit()

    from flask import flash, redirect, url_for
    flash(f"Slang term '{term}' added.", "success")
    return redirect(url_for("intel.slang_index"))
