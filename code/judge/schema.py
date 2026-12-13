"""JSON schema the model must fill (structured outputs). All fields are required;
optional values are nullable so the schema stays strict."""
from __future__ import annotations

S = {"type": "string"}
NS = {"type": ["string", "null"]}
NN = {"type": ["number", "null"]}
LIST_S = {"type": "array", "items": S}


def obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA = obj({
    "creative_recommendations": {"type": "array", "items": obj({
        "ad_variant_id": NS, "element": S, "action": {"type": "string", "enum": ["keep", "edit", "make"]},
        "proposed_change": S,
        "reference_kind": {"type": "string", "enum": ["video_window", "image_detail", "copy_line", "none"]},
        "window_start_s": NN, "window_end_s": NN, "reference_text": NS,
        "reason": S, "source_id": NS})},
    "proposed_tests": {"type": "array", "items": obj({
        "arms": LIST_S, "varied": LIST_S, "held_fixed": LIST_S, "decision_rule": S, "base_ad_id": NS})},
    "creative_condition_verdicts": {"type": "array", "items": obj({
        "limit_id": S, "ad_id": S, "verdict": {"type": "string", "enum": ["meets", "fails", "unclear"]},
        "quoted_condition": S, "observed": S})},
    "reference_verdicts": {"type": "array", "items": obj({
        "delivery_id": S, "usable_as_benchmark": {"type": "boolean"}, "why": S})},
    "ask_answers": {"type": "array", "items": obj({"ask_number": {"type": "integer"}, "answer": S})},
    "rationale_addition": NS,
})
