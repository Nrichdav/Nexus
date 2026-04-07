# ============================================================
# KEYSEC Nexus Intelligence — Models Package
# File: models/__init__.py
# ============================================================
# Import all models here so Flask-Migrate / SQLAlchemy
# can discover them during db.create_all() and migrations.
# ============================================================

# AuditLog MUST be imported before User so SQLAlchemy can resolve
# the "AuditLog" string in User.audit_logs relationship.
from models.facility import Facility
from models.siem_event import SIEMEvent
from models.audit import AuditLog
from models.user import User
from models.entity import Entity, EntityAlias, EntityTag
from models.nexus import NexusLink
from models.communication import Communication, CommunicationFlag
from models.incident import Incident, IncidentNarrative
from models.slang import SlangTerm, SlangDetection
from models.compliance import ComplianceEvent, Grievance


def import_all_models():
    """No-op — imports happen at module level above. Call this to ensure models are registered."""
    pass


__all__ = [
    "AuditLog",
    "User",
    "Entity", "EntityAlias", "EntityTag",
    "NexusLink",
    "Communication", "CommunicationFlag",
    "Incident", "IncidentNarrative",
    "SlangTerm", "SlangDetection",
]
