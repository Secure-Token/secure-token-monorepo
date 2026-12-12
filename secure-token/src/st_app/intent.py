"""Intake intent: what kind of work a request is, so the user gets the spec they can rely on.

FIX       a defect: a fix spec (located code, root cause, planned edits, agent workflow, verification) - no PRD.
CHANGE    a modification of existing behaviour: a change spec with an impact map - no PRD.
BUILD     new capability: requirements review, then the selected PRD/SDD/architecture/UI/test documents.
RESEARCH  an investigation or comparison: a cited research brief, no execution plan.
QUESTION  a question about the code or a topic: a direct, cited answer, no execution plan.

Deterministic rules decide first and record their evidence. Only when they are unsure (confidence below
``MODEL_FALLBACK_BELOW``) is a small model classification asked for (spec 07 DEV-ART-02 fallback); the model can
only pick one of the five kinds, and the rule evidence is kept alongside its answer.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

KINDS = ("FIX", "CHANGE", "BUILD", "RESEARCH", "QUESTION")
EXECUTABLE_KINDS = ("FIX", "CHANGE", "BUILD")
MODEL_FALLBACK_BELOW = 0.55
# planner mode for each executable kind (planner.classify reads formal_spec.task_category)
PLANNER_CATEGORY = {"FIX": "BUG", "CHANGE": "CHANGE", "BUILD": "FEATURE"}

SIGNALS: dict[str, list[tuple[re.Pattern[str], float, str]]] = {
    "FIX": [
        (re.compile(r"Traceback \(most recent call last\)|^\s+at [\w.$<>]+\(.*:\d+\)|\b\w+(Error|Exception)\b",
                    re.MULTILINE), 3.0, "error or stack trace in the request"),
        (re.compile(r"\b(fix\w*|bug\w*|broken|crash\w*|fails?|failing|failure|regression|defect|hotfix)\b", re.IGNORECASE),
         2.0, "defect wording"),
        (re.compile(r"\b(doesn'?t|does not|isn'?t|is not|won'?t|cannot|can'?t)\s+(work|load|start|run|compile|"
                    r"build|save|open|connect|render)\w*", re.IGNORECASE), 2.0, "describes something not working"),
        (re.compile(r"\b(wrong|incorrect|unexpected|instead of|off[- ]by[- ]one|null pointer|undefined is not)\b",
                    re.IGNORECASE), 1.0, "describes wrong behaviour"),
    ],
    "CHANGE": [
        (re.compile(r"\b(refactor\w*|rename\w*|migrat\w*|upgrad\w*|bump|deprecat\w*|clean ?up|optimi[sz]\w*|"
                    r"speed up|simplif\w*|extract|move|split|merge|replace)\b", re.IGNORECASE), 2.0, "modification wording"),
        (re.compile(r"\b(change|update|modify|adjust|tweak|improve|extend|make)\b.{0,40}\b(existing|current|the)\b",
                    re.IGNORECASE), 1.5, "changes existing behaviour"),
        (re.compile(r"\badd\b.{0,30}\b(to|in|into)\b.{0,30}\b(existing|current|the)\b", re.IGNORECASE), 1.0,
         "adds to existing code"),
    ],
    "BUILD": [
        (re.compile(r"\b(build|create|develop|implement|design|scaffold|bootstrap|set up|make)\b.{0,40}"
                    r"\b(new|an?|the)\b.{0,40}\b(app\w*|application|system|service|platform|feature|module|"
                    r"product|website|site|dashboard|api|tool|portal|game|bot|integration|workflow)\b", re.IGNORECASE),
         2.5, "asks for a new capability"),
        (re.compile(r"\b(from scratch|greenfield|mvp|prototype|end[- ]to[- ]end|prd|product requirements?)\b", re.IGNORECASE),
         2.0, "greenfield or product wording"),
        (re.compile(r"\b(users? (should|can|must)|as an? \w+,? i want)\b", re.IGNORECASE), 1.0, "user-story wording"),
    ],
    "RESEARCH": [
        (re.compile(r"\b(research|investigate|compare|comparison|evaluate|assess|survey|pros and cons|trade-?offs?|"
                    r"which (is|one|should)|best (ways?|practices?|options?|librar(?:y|ies)|frameworks?)|alternatives?|"
                    r"state of the art|benchmark)\b", re.IGNORECASE), 2.0, "investigation or comparison wording"),
    ],
    "QUESTION": [
        (re.compile(r"^\s*(how|what|why|where|when|which|who|is|are|does|do|can|could|explain|tell me)\b", re.IGNORECASE),
         1.5, "phrased as a question"),
        (re.compile(r"\?\s*$"), 1.5, "ends with a question mark"),
        (re.compile(r"\b(explain|walk me through|what does|how does|where is|meaning of)\b", re.IGNORECASE), 1.5,
         "asks for an explanation"),
    ],
}
ACTION_VERBS = re.compile(r"\b(fix|build|create|implement|add|change|update|refactor|remove|delete|make|write|"
                          r"migrate|upgrade|rename|plan|execute|debug|deploy|generate|integrate)\b", re.IGNORECASE)
SMALL_TALK = re.compile(r"^\s*(h(i|ey+|ello|owdy)|yo|sup|good (morning|afternoon|evening|night)|thanks?( you)?|"
                        r"thx|ty|ok(ay)?|cool|great|nice|bye|cheers|lol|hmm+|yes|no|sure)\b[\s!.?]*$", re.IGNORECASE)
STATUS_QUESTION = re.compile(r"\b(progress|status|how('?s| is| are) (it|things|the (task|work|agent)s?) going|"
                             r"where are we|what('?s| is) (happening|left|next|done)|any updates?|eta)\b", re.IGNORECASE)
PLANNING_WORDS = re.compile(r"\b(plan|roadmap|spec|prd|design doc|architecture|step[- ]by[- ]step|proposal)\b",
                            re.IGNORECASE)


GREETING = re.compile(r"^\s*(h(i+|ey+|ello+|owdy)|yo|good (morning|afternoon|evening))\b[\s,!.]*", re.IGNORECASE)
QUESTION_START = re.compile(r"(how|what|why|where|when|which|who|is|are|does|do|did|can|could|would|will|should|"
                            r"may|have|has)\b", re.IGNORECASE)
# "provide me the constraints", "get me the readme", "summarise the docs": asks to be told something, not for work.
TELL_ME = re.compile(r"(provide|give|get|show|tell|list|describe|summari[sz]e|read|explain)\b(\s+(me|us))?\b",
                     re.IGNORECASE)
SMALL_TALK_TAIL = re.compile(r"\b(how('?s| is| are) (your|ur|you)|how are (you|u)|what'?s up|you there|"
                             r"nice to meet)\b", re.IGNORECASE)


def is_conversational(text: str) -> bool:
    """Casual messages and questions get a normal chat reply, not a spec: greetings, thanks, progress questions,
    and questions that ask for no work ("how does X work?"). Anything asking to plan, build, fix, change or
    execute goes through intake and gets its spec or documents."""
    stripped = text.strip()
    if not stripped:
        return True
    if SMALL_TALK.match(stripped) or STATUS_QUESTION.search(stripped) or SMALL_TALK_TAIL.search(stripped):
        return True
    body = GREETING.sub("", stripped, count=1).strip() or stripped  # "hey can u read ..." is the question after "hey"
    if not ACTION_VERBS.search(body) and (QUESTION_START.match(body) or TELL_ME.match(body)):
        return True  # a question or "tell me" with or without "?", and no request for work
    if PLANNING_WORDS.search(stripped) and ACTION_VERBS.search(stripped):
        return False
    if re.match(r"(how|what|why|where|when|which|who|is|are|does|do|can|could|should)\b", stripped, re.IGNORECASE) \
            and stripped.endswith("?"):
        return True  # "how do I fix X?" asks for an answer; "fix X" asks for the work
    intent = classify_rules(stripped)
    if intent.kind == "QUESTION" and not ACTION_VERBS.search(stripped):
        return True
    return len(stripped.split()) <= 3 and intent.confidence <= 0.3  # "heyyy", "you there" - no work signal at all


@dataclass
class Intent:
    kind: str
    confidence: float
    evidence: list[str] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    source: str = "RULES"  # RULES | MODEL

    @property
    def executable(self) -> bool:
        return self.kind in EXECUTABLE_KINDS

    def as_json(self) -> dict:
        return {"kind": self.kind, "confidence": self.confidence, "evidence": self.evidence,
                "scores": self.scores, "source": self.source}


ModelClassifier = Callable[[str], str | None]


def classify_rules(raw_request: str, located: list[dict] | None = None) -> Intent:
    text = raw_request.strip()
    scores = dict.fromkeys(KINDS, 0.0)
    evidence: dict[str, list[str]] = {kind: [] for kind in KINDS}
    for kind, signals in SIGNALS.items():
        for pattern, weight, reason in signals:
            if pattern.search(text):
                scores[kind] += weight
                evidence[kind].append(reason)
    if located:
        # the request points at existing code: a defect or a change, not a greenfield build
        strong = [hit for hit in located if hit.get("score", 0) >= 6]
        if strong:
            scores["FIX"] += 1.0 if scores["FIX"] else 0.0
            scores["CHANGE"] += 1.0
            evidence["CHANGE"].append(f"names existing code ({strong[0]['path']})")
    if ACTION_VERBS.search(text):  # "how do I fix X" is a question; "fix X" is work
        scores["QUESTION"] *= 0.4 if not text.rstrip().endswith("?") else 0.8
    if scores["RESEARCH"]:  # "what are the best options for X?" asks for research, not a quick answer
        scores["QUESTION"] *= 0.5
    if scores["FIX"] and scores["CHANGE"] and scores["FIX"] >= scores["CHANGE"]:
        scores["CHANGE"] *= 0.5  # "fix ... update the handler" is still a fix
    total = sum(scores.values())
    if total == 0:
        return Intent("CHANGE" if located else "BUILD", 0.3, ["no strong signal"], scores)
    kind = max(KINDS, key=lambda k: (scores[k], -KINDS.index(k)))
    confidence = round(scores[kind] / total, 2)
    return Intent(kind, confidence, evidence[kind], {k: round(v, 2) for k, v in scores.items()})


def classify_intake(raw_request: str, located: list[dict] | None = None,
                    model: ModelClassifier | None = None) -> Intent:
    intent = classify_rules(raw_request, located)
    if intent.confidence >= MODEL_FALLBACK_BELOW or model is None:
        return intent
    try:
        answer = (model(raw_request) or "").strip().upper()
    except Exception:  # noqa: BLE001 - the model is advisory; the rule result stands
        return intent
    if answer in KINDS:
        return Intent(answer, max(intent.confidence, MODEL_FALLBACK_BELOW), intent.evidence +
                      [f"model classified as {answer} (rules were unsure: {intent.kind})"], intent.scores, "MODEL")
    return intent
