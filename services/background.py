# ============================================================
# KEYSEC Nexus — Background Thread Runner
# File: services/background.py
# ============================================================
import threading
import logging
from datetime import datetime, timezone
from pathlib import Path as _Path

logger = logging.getLogger(__name__)

_PREA_KEYWORDS = [
    "semen", "rape", "sexual", "sex act", "intercourse",
    "genitals", "penis", "vagina", "fondle", "grope",
    "naked", "nude", "pornograph", "touch me", "touch you",
    "blow job", "hand job", "finger", "masturbat", "erection",
    "breast", "coerce", "solicit", "proposition",
    "inappropriate touch", "abuse",
]

_RISK_MAP = {
    "CRITICAL": ("critical", 9.5),
    "HIGH":     ("high",     7.5),
    "MEDIUM":   ("medium",   5.0),
    "LOW":      ("low",      2.5),
    "NONE":     ("low",      0.0),
}


def run_transcription(flask_app, comm_id, save_path, whisper_model,
                      run_slang, run_ai, app_config, context_hint="general"):
    def job():
        with flask_app.app_context():
            from app import db
            from models.communication import Communication

            comm = db.session.get(Communication, comm_id)
            if not comm:
                return

            try:
                # Step 1: ffmpeg PATH + Whisper STT
                logger.info(f"[BG] Starting pipeline: comm={comm_id}")
                import os
                _proj   = _Path(__file__).resolve().parent.parent
                _ffmpeg = _proj / "ffmpeg.exe"
                if _ffmpeg.exists():
                    os.environ["PATH"] = str(_proj) + os.pathsep + os.environ.get("PATH", "")

                from services.whisper_service import WhisperService
                cfg = dict(app_config)
                cfg["WHISPER_MODEL_SIZE"] = whisper_model
                ws     = WhisperService(cfg)
                result = ws.transcribe(str(save_path), context_hint=context_hint)

                transcript_text = ""
                if result["success"]:
                    transcript_text    = result["text"]
                    comm.transcript    = transcript_text
                    comm.call_duration = int(result["duration"]) if result["duration"] else None
                    comm.language      = result["language"]
                else:
                    comm.transcript = f"[Transcription failed: {result.get('error','')}]"

                # Step 1b: Speaker diarization (runs after transcription)
                if result.get("success") and transcript_text:
                    try:
                        from services.diarization_service import DiarizationService
                        diar = DiarizationService(app_config)
                        diar_result = diar.diarize(str(save_path))
                        if diar_result["ok"] and diar_result["segments"]:
                            turns = diar.merge_with_transcript(diar_result["segments"], result)
                            import json as _json
                            comm.speaker_segments = _json.dumps(turns)
                            comm.speaker_count    = diar_result["speaker_count"]
                            comm.diarization_done = True
                            logger.info(f"[BG] Diarization: {diar_result['speaker_count']} speakers, {len(turns)} turns")

                            # Detect speaker gender from audio
                            try:
                                from services.diarization_service import detect_speaker_gender
                                genders = detect_speaker_gender(str(save_path), diar_result["segments"])
                                if genders:
                                    # Auto-label with gender hints
                                    existing = _json.loads(comm.speaker_labels) if comm.speaker_labels else {}
                                    for spk, g in genders.items():
                                        if spk not in existing:
                                            label = f"Unknown ({g['gender']})"
                                            existing[spk] = label
                                    comm.speaker_labels = _json.dumps(existing)
                                    logger.info(f"[BG] Gender detection: {genders}")
                            except Exception as ge:
                                logger.warning(f"[BG] Gender detection failed: {ge}")
                    except Exception as e:
                        logger.warning(f"[BG] Diarization failed (non-fatal): {e}")

                comm.notes = "processing:prea"
                db.session.commit()

                # Step 2: PREA pre-screen
                _text_lower   = transcript_text.lower()
                _prea_hits    = [kw for kw in _PREA_KEYWORDS if kw in _text_lower]
                _prea_flagged = bool(_prea_hits)

                if _prea_flagged and transcript_text:
                    comm.is_flagged  = True
                    comm.priority    = "urgent"
                    comm.risk_score  = 9.5
                    comm.risk_level  = "critical"
                    comm.flag_reason = (
                        f"PREA ALERT: {', '.join(_prea_hits[:5])}. "
                        f"Mandatory reporting per 28 CFR Part 115."
                    )
                    from models.communication import CommunicationFlag
                    existing = CommunicationFlag.query.filter_by(
                        communication_id=comm.id, flag_type="PREA"
                    ).first()
                    if not existing:
                        db.session.add(CommunicationFlag(
                            communication_id = comm.id,
                            flag_type        = "PREA",
                            severity         = "critical",
                            description      = f"PREA: {', '.join(_prea_hits[:5])}",
                            evidence_text    = transcript_text[:500],
                            auto_detected    = True,
                        ))
                    db.session.flush()

                comm.notes = "processing:slang"
                db.session.commit()

                # Step 3: Slang detection
                if run_slang and transcript_text:
                    try:
                        from services.ai_service import AIService
                        from services.slang_service import SlangService
                        ai    = AIService(app_config)
                        slang = SlangService(ai).analyze_text(transcript_text, use_ai=False)
                        comm.slang_detected = bool(slang.get("detection_count", 0) > 0)
                        comm.slang_summary  = slang.get("summary")
                        slang_score = slang.get("risk_score", 0.0)
                        if slang_score > (comm.risk_score or 0.0):
                            comm.risk_score = slang_score
                            comm.risk_level = slang.get("risk_level", "low")
                            comm.is_flagged = slang.get("risk_level") in ("high", "critical")
                    except Exception as e:
                        logger.error(f"[BG] Slang error: {e}")

                comm.notes = "processing:rag"
                db.session.commit()

                # Step 4: RAG retrieval
                rag_context    = ""
                policy_context = ""
                if run_ai and transcript_text:
                    try:
                        from services.rag_service import RAGService
                        rag   = RAGService(app_config)
                        stats = rag.get_stats()
                        if sum(stats.values()) > 0:
                            policy_context = rag.retrieve_policy_violations(transcript_text)
                            rag_context    = rag.retrieve_similar_cases(transcript_text)
                            logger.info(f"[BG] RAG retrieved {len(rag_context)+len(policy_context)} chars")
                    except Exception as e:
                        logger.warning(f"[BG] RAG retrieval failed (non-fatal): {e}")

                comm.notes = "processing:ai"
                db.session.commit()

                # Step 5: AI analysis with RAG context
                if run_ai and transcript_text:
                    try:
                        from services.ai_service import AIService
                        ai = AIService(app_config)

                        _now       = datetime.now().strftime("%Y-%m-%d %H:%M hrs")
                        _comm_date = comm.occurred_at.strftime("%Y-%m-%d %H:%M hrs") if comm.occurred_at else _now
                        _entity    = comm.entity_name or "Unknown"
                        _phone     = comm.phone_number or "Unknown"
                        _direction = (comm.direction or "outbound").upper()
                        _duration  = f"{comm.call_duration}s" if comm.call_duration else "Unknown"

                        _prea_note = ""
                        if _prea_flagged:
                            _prea_note = (
                                f"\n\nPREA ALERT: Sexual content detected: {', '.join(_prea_hits[:5])}. "
                                f"Flagged for mandatory PREA reporting per 28 CFR Part 115.\n"
                            )

                        _rag_block = ""
                        if policy_context or rag_context:
                            _rag_block = "\n\n"
                            if policy_context:
                                _rag_block += policy_context + "\n"
                            if rag_context:
                                _rag_block += rag_context + "\n"

                        prompt = (
                            f"INTERCEPT DATE/TIME: {_comm_date}\n"
                            f"ANALYSIS DATE/TIME: {_now}\n"
                            f"ENTITY: {_entity} | PHONE: {_phone} ({_direction}) | DURATION: {_duration}"
                            f"{_prea_note}"
                            f"{_rag_block}"
                            f"\nTRANSCRIPT:\n{transcript_text[:2500]}\n\n"
                            f"Write a corrections intelligence report with:\n"
                            f"1. INTERCEPT DETAILS\n"
                            f"2. CONTENT SUMMARY\n"
                            f"3. FINDINGS: Contraband / Threats / Gang Activity / Escape Planning / PREA\n"
                            f"4. POLICY VIOLATIONS (cite specific rules from context if available)\n"
                            f"5. SIMILAR PAST CASES (reference matching cases from context if available)\n"
                            f"6. RISK LEVEL: {'CRITICAL' if _prea_flagged else 'assess from content'}\n"
                            f"7. RECOMMENDATION"
                        )

                        system = (
                            "You are a certified corrections intelligence analyst and PREA compliance officer. "
                            "STRICT RULES: "
                            "(1) Never assign gender (male/female/he/she/mother/father) to any speaker from audio alone — use Speaker A / Speaker B or the entity name if known. "
                            "(2) PREA means sexual abuse, assault, or coercion ONLY — never flag family discussions, discipline, or interpersonal tone as PREA. "
                            "(3) Report only what is in the provided transcript. Never invent names, relationships, or events. "
                            "(4) If evidence for a finding is absent, write: NOT OBSERVED IN PROVIDED DATA. "
                            "Write professional DOC intelligence reports using only real data. Be concise and factual."
                        )

                        comm.ai_summary     = ai.generate(prompt=prompt, system=system, temperature=0.15)
                        comm.ai_analyzed_at = datetime.now(timezone.utc)

                        # Parse AI risk and update record if higher
                        ai_upper = (comm.ai_summary or "").upper()
                        for label, (level, score) in _RISK_MAP.items():
                            if f"RISK LEVEL: {label}" in ai_upper:
                                if score > (comm.risk_score or 0.0):
                                    comm.risk_score = score
                                    comm.risk_level = level
                                break

                    except Exception as e:
                        logger.error(f"[BG] AI error: {e}")

                # Step 6: Auto-ingest into knowledge base
                if transcript_text and comm.ai_summary:
                    try:
                        from services.rag_service import RAGService
                        RAGService(app_config).ingest_communication(comm)
                        logger.info(f"[BG] Comm {comm_id} auto-ingested into knowledge base")
                    except Exception as e:
                        logger.warning(f"[BG] KB ingest failed (non-fatal): {e}")

                comm.notes = "complete"
                db.session.commit()
                logger.info(f"[BG] Complete: comm={comm_id} risk={comm.risk_level} prea={_prea_flagged}")

            except Exception as e:
                logger.error(f"[BG] Pipeline failed comm={comm_id}: {e}")
                try:
                    comm.notes = f"error:{str(e)[:200]}"
                    db.session.commit()
                except Exception:
                    pass

    t = threading.Thread(target=job, daemon=True)
    t.start()
