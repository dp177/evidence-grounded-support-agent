"""Honest numbers for the real adapter: cross-validated intent accuracy and the
gate distribution the automation layer would produce on the golden set.

    python3 scripts/eval_real_pipeline.py
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedKFold

from automation.evaluation import wilson
from automation.pipeline_real import RealPipeline, load_golden


def cross_validate(folds: int = 5) -> dict:
    texts, labels = load_golden()
    texts = np.array(texts, dtype=object)
    labels = np.array(labels, dtype=object)
    skf = StratifiedKFold(n_splits=folds, shuffle=True, random_state=42)
    correct = 0
    per_fold = []
    for train_idx, test_idx in skf.split(texts, labels):
        vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True)
        clf = LogisticRegression(max_iter=2000, C=4.0)
        clf.fit(vec.fit_transform(texts[train_idx]), labels[train_idx])
        pred = clf.predict(vec.transform(texts[test_idx]))
        hit = int((pred == labels[test_idx]).sum())
        correct += hit
        per_fold.append(hit / len(test_idx))
    n = len(labels)
    lo, hi = wilson(correct, n)
    return {"correct": correct, "n": n, "accuracy": correct / n,
            "ci95": (lo, hi), "per_fold": per_fold, "folds": folds}


def tradeoff() -> list[tuple]:
    """Out-of-fold coverage and accuracy of the intent gate at each threshold."""
    texts, labels = load_golden()
    X = np.array(texts, dtype=object)
    y = np.array(labels, dtype=object)
    skf = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
    probs, correct = [], []
    for tr, te in skf.split(X, y):
        vec = TfidfVectorizer(ngram_range=(1, 2), min_df=1, sublinear_tf=True)
        clf = LogisticRegression(max_iter=2000, C=4.0)
        clf.fit(vec.fit_transform(X[tr]), y[tr])
        P = clf.predict_proba(vec.transform(X[te]))
        probs.extend(P.max(1))
        correct.extend((clf.classes_[P.argmax(1)] == y[te]).astype(int))
    probs, correct = np.array(probs), np.array(correct)
    rows = []
    for t in (0.10, 0.15, 0.18, 0.20, 0.22, 0.25, 0.30, 0.40):
        m = probs >= t
        if not m.any():
            continue
        lo, hi = wilson(int(correct[m].sum()), int(m.sum()))
        rows.append((t, float(m.mean()), float(correct[m].mean()), lo, hi))
    return rows


def main() -> None:
    cv = cross_validate()
    print(f"intent accuracy (5-fold CV, {cv['n']} adjudicated messages): "
          f"{cv['accuracy']*100:.1f}%  95% CI [{cv['ci95'][0]*100:.1f}-{cv['ci95'][1]*100:.1f}]")
    print("per fold:", ", ".join(f"{p*100:.1f}%" for p in cv["per_fold"]))

    print("\ncoverage/precision tradeoff for the intent gate (out-of-fold):")
    print(f"  {'threshold':>9} {'coverage':>9} {'auto accuracy':>14}")
    for t, coverage, acc, lo, hi in tradeoff():
        print(f"  {t:9.2f} {coverage*100:8.1f}% {acc*100:13.1f}%  [{lo*100:.1f}-{hi*100:.1f}]")

    pipeline = RealPipeline()
    texts, _ = load_golden()
    counts = {"PASS": 0, "REVIEW_REQUIRED": 0, "HARD_BLOCK": 0}
    gate_counts = {}
    for text in texts:
        result = pipeline.run(text, "cust-1")
        worst = "PASS"
        for g in result.gates:
            gate_counts[g.outcome.value] = gate_counts.get(g.outcome.value, 0) + 1
            if g.outcome.value == "HARD_BLOCK":
                worst = "HARD_BLOCK"
            elif g.outcome.value == "REVIEW_REQUIRED" and worst == "PASS":
                worst = "REVIEW_REQUIRED"
        counts[worst] += 1
    total = sum(counts.values())
    print(f"\nrun outcome on {total} golden messages:")
    for k, v in counts.items():
        lo, hi = wilson(v, total)
        print(f"  {k:16} {v:4}  {v/total*100:5.1f}%  [{lo*100:.1f}-{hi*100:.1f}]")
    print("\ngate outcomes:", gate_counts)
    print(f"\nmodel: {len(pipeline.intent_model.model.classes_)} intents, "
          f"trained on {len(texts)} messages; retrieval corpus {len(pipeline.index.rows)} cases")


if __name__ == "__main__":
    main()
