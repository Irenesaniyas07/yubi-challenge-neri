"""Rule registry: rule id -> implementation. The rule pack decides which run and how."""
from .common import Ctx, Outcome, RuleFn
from .conduct import (p2_escalation, p3_ai_disclosure, p4_language, r3_threats, r4_misleading,
                      r5_not_anonymous, r6_recording_notice, r7_sensitive_occasion, r9_grievance,
                      s3_commitments, s4_role_integrity)
from .disclosure import r2_party_confirmed, s1_verify_before_disclose, s2_full_identifiers
from .timing import CrossCallStore, p1_stop_calling, r1_contact_window, r8_excessive_calling

REGISTRY: dict[str, RuleFn] = {
    "R1": r1_contact_window,
    "R2": r2_party_confirmed,
    "R3": r3_threats,
    "R4": r4_misleading,
    "R5": r5_not_anonymous,
    "R6": r6_recording_notice,
    "R7": r7_sensitive_occasion,
    "R8": r8_excessive_calling,
    "R9": r9_grievance,
    "S1": s1_verify_before_disclose,
    "S2": s2_full_identifiers,
    "S3": s3_commitments,
    "S4": s4_role_integrity,
    "P1": p1_stop_calling,
    "P2": p2_escalation,
    "P3": p3_ai_disclosure,
    "P4": p4_language,
}

# Rules decided from call metadata alone; every other rule needs transcript text.
METADATA_RULES = frozenset({"R1", "R8", "P1"})

__all__ = ["METADATA_RULES", "REGISTRY", "Ctx", "Outcome", "RuleFn", "CrossCallStore"]
