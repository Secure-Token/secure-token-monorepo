import pytest
from pydantic import ValidationError

from src.st_app.schemas import InvestigationDecision


def test_investigation_decision_supports_nonterminal_review_actions():
    payload = InvestigationDecision(decision="REQUEST_EVIDENCE", reason="Usage source is missing")
    assert payload.decision == "REQUEST_EVIDENCE"
    assert payload.findings == []


def test_investigation_decision_requires_reason():
    with pytest.raises(ValidationError):
        InvestigationDecision(decision="ESCALATE", reason=" ")
