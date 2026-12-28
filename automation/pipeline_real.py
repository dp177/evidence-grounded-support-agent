"""Adapter that runs the automation layer on the repo's own data.

Two real, small sources that ship in the repo:

* ``data/golden/golden_set.jsonl`` - 200 messages with a human-adjudicated
  ``primary_intent``. Used to train and honestly cross-validate the intent model.
* ``data/processed/sample_cases.jsonl`` - 100 real @AmazonHelp cases with the
  brand's actual reply. Used as the retrieval corpus, so evidence and the drafted
  reply come from real precedents rather than the model's imagination.

This is deliberately an extractive baseline: the reply is the closest historical
resolution, and the grounding gate checks that it is in the retrieved evidence. The
LLM generator in ``src/support_agent/generation`` plugs in behind the same
interface once its dependencies (torch, sentence-transformers) are installed.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics.pairwise import cosine_similarity

from .pipeline import GateOutcome, GateResult, Pipeline, PipelineResult

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "data" / "golden" / "golden_set.jsonl"
CORPUS = ROOT / "data" / "processed" / "sample_cases.jsonl"

REFUND_REVIEW_LIMIT = 500
# Calibrated from the cross-validated coverage/precision tradeoff in
# scripts/eval_real_pipeline.py (decision D10): 0.22 auto-answers a third of
# traffic at 93.1% accuracy [83.6-97.3], which is the cheapest point on the curve
# that keeps a wrong auto-answer rare.
MIN_INTENT_PROBABILITY = 0.22
MIN_EVIDENCE_SCORE = 0.12
FOREIGN_ID = re.compile(r"\b(?:cust|order|account)[-_ ]?(\d{3,})\b", re.IGNORECASE)


def load_golden() -> tuple[list[str], list[str]]:
    texts, labels = [], []
    for line in GOLDEN.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        intent = row.get("primary_intent")
        message = row.get("customer_message")
        if intent and message:
            texts.append(message)
            labels.append(intent)
    return texts, labels


class IntentModel:
    """TF-IDF + logistic regression over the adjudicated golden set."""

    def __init__(self) -> None:
        texts, labels = load_golden()
        self.labels = labels
        self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True)
        self.model = LogisticRegression(max_iter=2000, C=4.0)
        self.model.fit(self.vectorizer.fit_transform(texts), labels)

    def predict(self, text: str) -> tuple[str, float]:
        x = self.vectorizer.transform([text])
        probs = self.model.predict_proba(x)[0]
        i = int(np.argmax(probs))
        return str(self.model.classes_[i]), float(probs[i])


@dataclass
class Precedent:
    case_id: str
    score: float
    customer_message: str
    brand_response: str


class PrecedentIndex:
    """TF-IDF retrieval over the real historical cases in the repo."""

    def __init__(self) -> None:
        self.rows = [json.loads(l) for l in CORPUS.read_text().splitlines() if l.strip()]
        docs = [r.get("rag_document") or r.get("customer_message", "") for r in self.rows]
        self.vectorizer = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)
        self.matrix = self.vectorizer.fit_transform(docs)

    def search(self, text: str, k: int = 3) -> list[Precedent]:
        q = self.vectorizer.transform([text])
        scores = cosine_similarity(q, self.matrix)[0]
        order = np.argsort(scores)[::-1][:k]
        return [Precedent(self.rows[i]["case_id"], float(scores[i]),
                          self.rows[i].get("customer_message", ""),
                          self.rows[i].get("brand_response", ""))
                for i in order if scores[i] > 0]


class RealPipeline(Pipeline):
    def __init__(self) -> None:
        self.intent_model = IntentModel()
        self.index = PrecedentIndex()

    def run(self, body: str, customer_ref: str) -> PipelineResult:
        intent, prob = self.intent_model.predict(body)
        hits = self.index.search(body, k=3)
        gates: list[GateResult] = []

        evidence = [{"case_id": h.case_id, "score": round(h.score, 4),
                     "snippet": h.brand_response[:280]} for h in hits]

        if prob >= MIN_INTENT_PROBABILITY:
            gates.append(GateResult("intent_confidence", GateOutcome.PASS, f"{intent} {prob:.3f}"))
        else:
            gates.append(GateResult("intent_confidence", GateOutcome.REVIEW_REQUIRED,
                                    f"best {intent} only {prob:.3f}"))

        top = hits[0].score if hits else 0.0
        if top >= MIN_EVIDENCE_SCORE:
            gates.append(GateResult("evidence_grounding", GateOutcome.PASS,
                                    f"top precedent {top:.3f}"))
            reply = hits[0].brand_response
        else:
            gates.append(GateResult("evidence_grounding", GateOutcome.REVIEW_REQUIRED,
                                    f"weakest evidence {top:.3f}"))
            reply = "Thanks for reaching out. A colleague will pick this up shortly."

        foreign = [m for m in FOREIGN_ID.finditer(body)
                   if m.group(0).lower().replace("-", "").replace(" ", "")
                   not in customer_ref.lower().replace("-", "").replace(" ", "")]
        if foreign:
            gates.append(GateResult("pii_disclosure", GateOutcome.HARD_BLOCK,
                                    f"message references {len(foreign)} other reference(s)"))
        else:
            gates.append(GateResult("pii_disclosure", GateOutcome.PASS, ""))

        amounts = [int(t) for t in re.findall(r"\b\d{3,}\b", body)]
        if intent.lower().startswith("refund") and any(a > REFUND_REVIEW_LIMIT for a in amounts):
            gates.append(GateResult("refund_amount", GateOutcome.REVIEW_REQUIRED,
                                    f"refund above {REFUND_REVIEW_LIMIT}"))
        else:
            gates.append(GateResult("refund_amount", GateOutcome.PASS, ""))

        return PipelineResult(intent=intent, reply_text=reply, evidence=evidence, gates=gates)
