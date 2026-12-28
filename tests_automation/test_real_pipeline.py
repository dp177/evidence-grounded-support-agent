"""The adapter contract: real data, real gates, no stub."""
import pytest

from automation.pipeline import GateOutcome
from automation.pipeline_real import RealPipeline


@pytest.fixture(scope="module")
def pipeline():
    return RealPipeline()


def outcomes(result):
    return {g.gate: g.outcome for g in result.gates}


def test_delivery_complaint_is_grounded_in_a_real_precedent(pipeline):
    result = pipeline.run("@AmazonHelp my package never arrived and tracking has not moved", "cust-1")
    assert result.evidence, "expected at least one retrieved precedent"
    assert result.evidence[0]["case_id"].startswith("amazon_case_")
    assert result.reply_text == pipeline.index.search(
        "@AmazonHelp my package never arrived and tracking has not moved")[0].brand_response
    assert outcomes(result)["evidence_grounding"] is GateOutcome.PASS


def test_the_calibrated_confidence_threshold_decides_review(pipeline):
    from automation.pipeline_real import MIN_INTENT_PROBABILITY
    text = "@AmazonHelp my package never arrived and tracking has not moved"
    _, prob = pipeline.intent_model.predict(text)
    result = pipeline.run(text, "cust-1")
    expected = (GateOutcome.PASS if prob >= MIN_INTENT_PROBABILITY
                else GateOutcome.REVIEW_REQUIRED)
    assert outcomes(result)["intent_confidence"] is expected


def test_a_message_naming_another_reference_is_hard_blocked(pipeline):
    result = pipeline.run("please refund order 998877 for my friend", "cust-1")
    assert outcomes(result)["pii_disclosure"] is GateOutcome.HARD_BLOCK


def test_nonsense_falls_back_to_review(pipeline):
    result = pipeline.run("qwerty zxcvb", "cust-1")
    assert outcomes(result)["evidence_grounding"] is GateOutcome.REVIEW_REQUIRED
    assert result.reply_text.startswith("Thanks for reaching out")


def test_every_golden_message_produces_a_complete_gate_set(pipeline):
    from automation.pipeline_real import load_golden
    texts, _ = load_golden()
    for text in texts[:40]:
        result = pipeline.run(text, "cust-1")
        assert {g.gate for g in result.gates} == {
            "intent_confidence", "evidence_grounding", "pii_disclosure", "refund_amount"}
        assert result.intent and result.reply_text
