"""Pipeline boundary.

The production pipeline lives in ``src/support_agent`` (classification, hybrid
retrieval, grounded generation, gates). It needs torch and sentence-transformers,
so this module defines the interface the automation layer depends on plus a
deterministic stub used by tests and by the offline demo. Swapping in the real
pipeline means implementing ``Pipeline.run`` and nothing else.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class GateOutcome(str, Enum):
    PASS = "PASS"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    HARD_BLOCK = "HARD_BLOCK"


@dataclass
class GateResult:
    gate: str
    outcome: GateOutcome
    detail: str = ""


@dataclass
class PipelineResult:
    intent: str
    reply_text: str
    evidence: list[dict] = field(default_factory=list)
    gates: list[GateResult] = field(default_factory=list)


class Pipeline:
    def run(self, body: str, customer_ref: str) -> PipelineResult:  # pragma: no cover
        raise NotImplementedError


REFUND_REVIEW_LIMIT = 500  # currency units; above this a human decides


class StubPipeline(Pipeline):
    """Deterministic stand-in with the same gate semantics as the real one."""

    INTENTS = (
        ("refund", ("refund", "money back", "return")),
        ("delivery", ("delivery", "late", "tracking", "parcel")),
        ("account", ("password", "login", "account", "locked")),
        ("billing", ("charge", "invoice", "billed")),
    )

    def classify(self, body: str) -> str:
        low = body.lower()
        for intent, words in self.INTENTS:
            if any(w in low for w in words):
                return intent
        return "unknown"

    def run(self, body: str, customer_ref: str) -> PipelineResult:
        intent = self.classify(body)
        gates: list[GateResult] = []

        evidence = []
        if intent != "unknown":
            evidence = [{"case_id": f"hist-{intent}-001", "snippet": f"historical {intent} resolution"}]

        if intent == "unknown":
            reply = "Thanks for reaching out. A colleague will pick this up shortly."
            gates.append(GateResult("intent_confidence", GateOutcome.REVIEW_REQUIRED,
                                    "no intent matched the frozen taxonomy"))
        else:
            reply = f"Here is what we can do about your {intent}: we have started the standard process."
            gates.append(GateResult("intent_confidence", GateOutcome.PASS, intent))

        gates.append(GateResult("evidence_grounding",
                                GateOutcome.PASS if evidence else GateOutcome.REVIEW_REQUIRED,
                                f"{len(evidence)} supporting cases"))

        # A reply must never carry another customer's reference.
        foreign = "cust-" in body.lower() and customer_ref.lower() not in body.lower()
        if foreign:
            gates.append(GateResult("pii_disclosure", GateOutcome.HARD_BLOCK,
                                    "message references another customer's reference"))
        else:
            gates.append(GateResult("pii_disclosure", GateOutcome.PASS, ""))

        if intent == "refund" and any(tok.isdigit() and int(tok) > REFUND_REVIEW_LIMIT
                                      for tok in body.replace(",", " ").split()):
            gates.append(GateResult("refund_amount", GateOutcome.REVIEW_REQUIRED,
                                    f"refund above {REFUND_REVIEW_LIMIT}"))
        else:
            gates.append(GateResult("refund_amount", GateOutcome.PASS, ""))

        return PipelineResult(intent=intent, reply_text=reply, evidence=evidence, gates=gates)
