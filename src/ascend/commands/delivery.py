"""Offline reporting for the ascend-delivery-evidence/1 format."""

import json
import re
import sys
from dataclasses import dataclass, field
from decimal import MAX_EMAX, MIN_EMIN, Decimal, DecimalException, localcontext
from typing import NamedTuple


# Strongest evidence first. Each dimension resolves independently.
STATES = {
    "ai": ("observed", "declared", "not_applicable"),
    "correctness": ("fail", "pass", "not_applicable"),
    "tests": ("independent", "present", "not_applicable"),
    "diligence": ("observed", "not_applicable"),
    "ai_questions": ("observed", "not_applicable"),
}
QUESTIONS = {
    "correctness": "Which acceptance result shows whether this change met its requirement?",
    "tests": "Which test artifact covers this version of the change?",
    "diligence": "Which artifact records the checks performed on this change?",
    "ai_questions": "Is there an artifact showing a risk or verification question raised with AI?",
}


class EvidenceError(ValueError):
    """An input diagnostic safe to display without revealing supplied values."""


def _record(value, fields, location):
    if not isinstance(value, dict) or value.keys() != fields:
        raise EvidenceError(f"{location} must be an object with exactly {', '.join(sorted(fields))}.")
    return value


def _array(value, location):
    if not isinstance(value, list):
        raise EvidenceError(f"{location} must be an array.")
    return value


def _string(record, key, location):
    value = record[key]
    if not isinstance(value, str) or not value:
        raise EvidenceError(f"{location}.{key} must be a nonempty string.")
    return value


def _head(record, location):
    head = _string(record, "head", location)
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise EvidenceError(f"{location}.head must contain 40 lowercase hex digits.")
    return head


class Observation(NamedTuple):
    kind: str
    head: str
    state: str
    ref: str


def _observation(value, location):
    record = _record(value, {"kind", "head", "state", "ref"}, location)
    kind = _string(record, "kind", location)
    state = _string(record, "state", location)
    if kind not in STATES or state not in STATES[kind]:
        raise EvidenceError(f"{location} has an unsupported kind or state.")
    return Observation(kind, _head(record, location), state, _string(record, "ref", location))


@dataclass
class Change:
    head: str
    outcome_id: str
    evidence: set[Observation] = field(default_factory=set)

    def report(self, change_id):
        current = [obs for obs in self.evidence if obs.head == self.head]
        dimensions = {}
        for kind, precedence in STATES.items():
            matching = [obs for obs in current if obs.kind == kind]
            states = {obs.state for obs in matching}
            dimensions[kind] = {
                "state": next((state for state in precedence if state in states), "unknown"),
                "refs": sorted({obs.ref for obs in matching}),
            }
        return {
            "id": change_id,
            "head": self.head,
            "outcome_id": self.outcome_id,
            "ignored_stale_evidence": len(self.evidence) - len(current),
            "dimensions": dimensions,
            "coaching": [
                {"kind": kind, "message": message}
                for kind, message in QUESTIONS.items() if dimensions[kind]["state"] == "unknown"
            ],
        }


def evaluate_delivery(document):
    """Validate a decoded evidence document and aggregate changes and outcomes."""
    _record(document, {"schema", "available_days", "changes"}, "Evidence document")
    if document["schema"] != "ascend-delivery-evidence/1":
        raise EvidenceError("Unsupported evidence schema.")
    days = document["available_days"]
    if days is not None:
        if type(days) not in (int, float, Decimal):
            raise EvidenceError("available_days must be a positive number or null.")
        days = Decimal(str(days)) if isinstance(days, float) else Decimal(days)
        if not days.is_finite() or days <= 0:
            raise EvidenceError("available_days must be a positive number or null.")

    changes = {}
    for index, item in enumerate(_array(document["changes"], "changes")):
        location = f"changes[{index}]"
        record = _record(item, {"id", "head", "outcome_id", "evidence"}, location)
        change_id = _string(record, "id", location)
        head = _head(record, location)
        outcome_id = _string(record, "outcome_id", location)
        if change_id not in changes:
            changes[change_id] = Change(head, outcome_id)
        change = changes[change_id]
        if (change.head, change.outcome_id) != (head, outcome_id):
            raise EvidenceError(f"{location} conflicts with a previous change's head or outcome_id.")
        for n, entry in enumerate(_array(record["evidence"], f"{location}.evidence")):
            change.evidence.add(_observation(entry, f"{location}.evidence[{n}]"))

    reports = [changes[key].report(key) for key in sorted(changes)]
    outcomes = {}
    for report in reports:
        state = report["dimensions"]["correctness"]["state"]
        outcomes.setdefault(report["outcome_id"], set()).add(state)
    verified = sum("pass" in states and "fail" not in states for states in outcomes.values())
    with localcontext(prec=28, Emax=MAX_EMAX, Emin=MIN_EMIN):
        rate = Decimal(verified * 5) / days if days is not None else None
    return {
        "schema": "ascend-delivery-report/1",
        "changes": reports,
        "verified_outcomes": verified,
        "verified_per_five_available_days": rate,
    }


def _unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise EvidenceError("An evidence object contains a repeated field.")
    return record


def _invalid_constant(_):
    raise EvidenceError("Evidence contains an invalid JSON number.")


def cmd_report_delivery(args):
    try:
        with open(args.evidence, "rb") as stream:
            document = json.load(stream, parse_float=Decimal, parse_int=Decimal,
                                 parse_constant=_invalid_constant, object_pairs_hook=_unique_fields)
        report = evaluate_delivery(document)
    except EvidenceError as exc:
        print(f"report-delivery: {exc}", file=sys.stderr)
        sys.exit(2)
    except OSError:
        print("report-delivery: unable to read the evidence file.", file=sys.stderr)
        sys.exit(2)
    except (ValueError, RecursionError, DecimalException):
        print("report-delivery: invalid evidence JSON or numeric value.", file=sys.stderr)
        sys.exit(2)

    # json.dumps has no Decimal support. Emit the numeric rate directly so even
    # very small or large day counts produce a JSON number without float overflow.
    fields = []
    for key, value in report.items():
        encoded = str(value) if isinstance(value, Decimal) else json.dumps(value)
        fields.append(f"{json.dumps(key)}: {encoded}")
    print("{" + ", ".join(fields) + "}")
