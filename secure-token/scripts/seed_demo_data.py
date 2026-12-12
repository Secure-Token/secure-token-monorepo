"""Demo projects, tasks, feedback and insurance claims for local testing (DEVELOPMENT ONLY).

Called by scripts/seed_demo.py after the demo users exist. Idempotent: each part is skipped when its marker
already exists (the demo project, its tasks, the Core-provider integration), so re-running never duplicates data.

Insurance claims go through the real flow, in process: Core signs and delivers an evidence export, the provider
verifies it and the claimant files the claim, a reviewer decides, the ledger settles, and the signed status
callbacks come back to Core. No network is used; nothing here is real money or insurance.
"""
from __future__ import annotations

import os
import subprocess
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from st_app import core_pool
from st_app.context_service import index_repository
from st_app.core_pool_models import CorePoolIntegration
from st_app.crypto_primitives import utcnow
from st_app.database import SessionLocal
from st_app.feedback_models import FeedbackEvent
from st_app.identity import add_owner_membership
from st_app.identity_models import ProjectMembership
from st_app.main import app
from st_app.models import (
    AcceptanceCriterion,
    ClarificationQuestion,
    CriterionEvaluation,
    EvaluationRun,
    FailureCause,
    FailureInvestigation,
    ModelCall,
    Project,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    Task,
    TokenUsageSnapshot,
    UserAccount,
    WorkflowExecution,
)
from st_app.pool import service, workers
from st_app.pool.auth import PoolError, ProviderActor, active_roles, create_user
from st_app.pool.db import auth_lookup_scope, tenant_scope
from st_app.pool.fixtures import SYNTHETIC_RATE_CARD
from st_app.pool.models import (
    PoolClaim,
    PoolReserve,
    ProviderPolicyVersion,
    ProviderUser,
)
from st_app.pool.rules import default_policy_config

ROOT = Path(__file__).resolve().parents[1]


def _rates(provider: str, model: str, inp: str, out: str) -> list[dict]:
    return [{"provider": provider, "model": model, "category": category, "rate_per_million": rate, "billable": True,
             "effective_from": "2026-01-01T00:00:00Z", "effective_to": None}
            for category, rate in (("input", inp), ("output", out))]


# Simulated prices (SIMCUR, not real money) for the cloud models the demo tasks used.
DEMO_RATE_CARD = {**SYNTHETIC_RATE_CARD, "version": "demo-rate-card-2026-12-v2",
                  "rates": [*SYNTHETIC_RATE_CARD["rates"], *_rates("anthropic", "claude-opus-5-5", "5.00", "25.00"),
                            *_rates("openai", "gpt-5", "1.25", "10.00"),
                            *_rates("mistral", "mistral-medium-latest", "0.40", "2.00")]}
# Older seeds used categories the policy does not cover; tasks not yet claimed are moved to covered ones.
CATEGORY_FIXES = {"TOOL_TIMEOUT": "MODEL_TIMEOUT", "VERIFICATION_FAILED": "TEST_FAILURE"}
API_BASE = os.getenv("ST_PUBLIC_API_URL", "http://127.0.0.1:8000")

SHOP_FILES = {
    "README.md": "# Demo Shop API\n\nA tiny shop service used by the Secure Token demo. `cart.total()` has a bug.\n",
    "shop/__init__.py": "",
    "shop/cart.py": (
        '"""Shopping cart."""\n\n\nclass Cart:\n    def __init__(self):\n        self.items = []\n\n'
        "    def add(self, name, price, quantity=1):\n        self.items.append({\"name\": name, \"price\": price, "
        "\"quantity\": quantity})\n\n    def total(self):\n        # BUG: price arrives as a string from the API\n"
        "        return sum(item[\"price\"] * item[\"quantity\"] for item in self.items)\n"),
    "shop/checkout.py": (
        '"""Checkout."""\nfrom .cart import Cart\n\n\ndef checkout(cart: Cart, coupon: str | None = None) -> dict:\n'
        "    total = cart.total()\n    if coupon == \"SAVE10\":\n        total = total * 0.9\n"
        "    return {\"total\": round(total, 2), \"items\": len(cart.items)}\n"),
    "tests/test_cart.py": (
        "from shop.cart import Cart\n\n\ndef test_total():\n    cart = Cart()\n    cart.add(\"pen\", 2.5, 2)\n"
        "    assert cart.total() == 5.0\n"),
}
WEB_FILES = {
    "README.md": "# Demo Web App\n\nA small front end for the demo shop.\n",
    "src/app.js": ("export function formatPrice(value) {\n  return `$${value.toFixed(2)}`;\n}\n\n"
                   "export function renderCart(items) {\n  return items.map((i) => `${i.name}: ${formatPrice(i.price)}`)"
                   ".join(\"\\n\");\n}\n"),
    "src/index.html": "<!doctype html><title>Demo Web App</title><main id=\"app\"></main>\n",
}

PAYMENTS_FILES = {
    "README.md": "# Demo Payments Service\n\nCharges, refunds and webhooks for the demo shop.\n",
    "payments/__init__.py": "",
    "payments/refunds.py": ("def refund(amount, captured):\n    if amount > captured:\n"
                            "        raise ValueError(\"refund exceeds capture\")\n    return captured - amount\n"),
    "tests/test_refunds.py": ("from payments.refunds import refund\n\n\ndef test_partial():\n"
                              "    assert refund(5, 10) == 5\n"),
}
MOBILE_FILES = {
    "README.md": "# Demo Mobile Backend\n\nSession and profile API for the demo mobile app.\n",
    "api/__init__.py": "",
    "api/sessions.py": ("import time\n\n\ndef is_expired(created_at, ttl=3600):\n"
                        "    return time.time() - created_at > ttl\n"),
}
PIPELINE_FILES = {
    "README.md": "# Demo Data Pipeline\n\nNightly import of orders into the reporting store.\n",
    "pipeline/__init__.py": "",
    "pipeline/load.py": ("import csv\n\n\ndef load(path):\n    with open(path, newline=\"\") as f:\n"
                         "        return list(csv.DictReader(f))\n"),
}
# Per project: repository folder, files, and the text of its seven tasks.
PROJECTS = [
    {"name": "Demo Shop API", "repo": "demo-shop", "files": SHOP_FILES, "texts": {
        "question": "How does checkout apply coupons?",
        "review": "Fix the TypeError in shop/cart.py: total() fails when price is a string",
        "ready": "Add a SAVE20 coupon to checkout",
        "passed": "Rename Cart.add to Cart.add_item and update callers",
        "build": "Build a /orders endpoint with pagination",
        "fix": "Fix rounding in checkout totals",
        "change": "Speed up the cart total for large carts",
        "file": "shop/cart.py"}},
    {"name": "Demo Web App", "repo": "demo-web", "files": WEB_FILES, "texts": {
        "question": "Where is the price formatted?",
        "review": "Fix formatPrice crashing on undefined prices in src/app.js",
        "ready": "Show the cart total under the list",
        "passed": "Extract renderCart into its own module",
        "build": "Build a checkout page with form validation",
        "fix": "Fix currency symbol for EUR prices",
        "change": "Lazy-load the cart widget",
        "file": "src/app.js"}},
    {"name": "Demo Payments Service", "repo": "demo-payments", "files": PAYMENTS_FILES, "texts": {
        "question": "What happens when a refund is larger than the capture?",
        "review": "Fix refund() so a full refund returns 0 instead of failing on rounding",
        "ready": "Add idempotency keys to the refund endpoint",
        "passed": "Add type hints to payments/refunds.py",
        "build": "Build a webhook receiver for payment status changes",
        "fix": "Fix double refunds when the webhook is retried",
        "change": "Batch refunds into one database transaction",
        "file": "payments/refunds.py"}},
    {"name": "Demo Mobile Backend", "repo": "demo-mobile", "files": MOBILE_FILES, "texts": {
        "question": "How long does a session last?",
        "review": "Fix is_expired() treating a missing created_at as never expired",
        "ready": "Make the session lifetime configurable",
        "passed": "Add tests for api/sessions.py",
        "build": "Build a profile update endpoint with validation",
        "fix": "Fix sessions expiring early across time zones",
        "change": "Cache profile reads for one minute",
        "file": "api/sessions.py"}},
    {"name": "Demo Data Pipeline", "repo": "demo-pipeline", "files": PIPELINE_FILES, "texts": {
        "question": "Which file does the nightly import read?",
        "review": "Fix load() failing on files with a byte-order mark",
        "ready": "Skip rows with an empty order id",
        "passed": "Add a docstring and tests to pipeline/load.py",
        "build": "Build a CSV export of daily totals",
        "fix": "Fix duplicate rows when the import is re-run",
        "change": "Stream the CSV instead of loading it into memory",
        "file": "pipeline/load.py"}},
]


def team_for(index: int, people: dict[str, UserAccount], real_owner: UserAccount | None) -> list[tuple[UserAccount, str]]:
    """Exactly three ADMINs per project, then reviewers, members and viewers, rotated so most people hold different
    roles in different projects (and each admin manages only some projects). With a personal account (the
    organization owner, OWNER of every project) the 'Demo Owner' account is one of the three admins."""
    def pick(prefix: str, pool: int, take: int, fixed: int = 1) -> list[UserAccount]:
        keys = [prefix if i == 1 else f"{prefix}{i}" for i in range(1, pool + 1)]
        rotating = keys[fixed:]
        chosen = keys[:fixed] + [rotating[(index * take + k) % len(rotating)] for k in range(take)]
        return [people[k] for k in dict.fromkeys(chosen)]

    admins = pick("admin", 5, 1 if real_owner else 2)
    if real_owner is not None:
        admins.append(people["owner"])
    team = [(user, "ADMIN") for user in admins]
    team += [(user, "REVIEWER") for user in pick("reviewer", 5, 1)]
    team += [(user, "MEMBER") for user in pick("member", 8, 2, fixed=2)]
    team += [(user, "VIEWER") for user in pick("viewer", 6, 1)]
    # A person appears once per project: if a rotation repeats someone, their first role wins.
    seen: set[str] = set()
    return [(u, r) for u, r in team if not (u.user_id in seen or seen.add(u.user_id))]


# ------------------------------------------------------------------ repositories
def _sample_repo(name: str, files: dict[str, str]) -> Path:
    base = Path(os.getenv("ST_REPOSITORY_ROOT") or ROOT / ".st_repositories")
    root = (base if base.is_absolute() else ROOT / base).resolve() / name
    if (root / ".git").exists():
        return root
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "-c", "user.name=Secure Token Demo", "-c", "user.email=demo@demo.securetoken.local",
                    "add", "-A"], check=True)
    subprocess.run([*git, "-c", "user.name=Secure Token Demo", "-c", "user.email=demo@demo.securetoken.local",
                    "commit", "-q", "-m", "Initial demo commit"], check=True)
    return root


def _user(db, email: str) -> UserAccount:
    return db.scalars(select(UserAccount).where(UserAccount.email == email)).one()


def _project(db, name: str, repo: Path, owner: UserAccount, team: list[tuple[UserAccount, str]]) -> Project:
    # Match on the repository folder, whatever form (relative or absolute) an earlier seed stored it in.
    same = [p for p in db.scalars(select(Project).where(Project.name == name).order_by(Project.created_at))
            if p.repository_path and (ROOT / p.repository_path).resolve() == repo.resolve()]
    project = same[0] if same else None
    for duplicate in same[1:]:  # an earlier seed made a second copy: nobody keeps access to it
        for membership in db.scalars(select(ProjectMembership).where(
                ProjectMembership.project_id == duplicate.project_id, ProjectMembership.membership_status == "ACTIVE")):
            membership.membership_status, membership.removed_at = "REMOVED", utcnow()
        duplicate.name = f"{name} (retired duplicate)"
    if project is not None:
        project.repository_path = str(repo)
    if project is None:
        project = Project(name=name, owner_user_id=owner.user_id, repository_path=str(repo), is_authorized=True)
        db.add(project)
        db.flush()
        add_owner_membership(db, project, owner.user_id)
    else:
        # The organization owner owns every project: hand over a demo project an earlier seed gave to Demo Owner.
        current = db.scalar(select(ProjectMembership).where(ProjectMembership.project_id == project.project_id,
                                                            ProjectMembership.role == "OWNER",
                                                            ProjectMembership.membership_status == "ACTIVE"))
        if current is None or current.user_id != owner.user_id:
            if current is not None:
                current.role = "ADMIN"
                db.flush()
            mine = db.scalar(select(ProjectMembership).where(ProjectMembership.project_id == project.project_id,
                                                             ProjectMembership.user_id == owner.user_id))
            if mine is None:
                add_owner_membership(db, project, owner.user_id)
            else:
                mine.role, mine.membership_status, mine.removed_at = "OWNER", "ACTIVE", None
            project.owner_user_id = owner.user_id
            db.flush()
    for user, role in team:
        membership = db.scalar(select(ProjectMembership).where(ProjectMembership.project_id == project.project_id,
                                                               ProjectMembership.user_id == user.user_id))
        if membership is None:
            db.add(ProjectMembership(project_id=project.project_id, user_id=user.user_id, role=role,
                                     membership_status="ACTIVE", invited_by_user_id=owner.user_id))
        elif membership.role != "OWNER":
            membership.role, membership.membership_status, membership.removed_at = role, "ACTIVE", None
    # Earlier seeds used a different team: demo accounts no longer in it leave the project, so the role counts
    # stay exact (1 owner, 3 admins). Real people's memberships are never touched.
    wanted = {user.user_id for user, _ in team} | {owner.user_id}
    for membership, email in db.execute(select(ProjectMembership, UserAccount.email).join(
            UserAccount, UserAccount.user_id == ProjectMembership.user_id).where(
            ProjectMembership.project_id == project.project_id, ProjectMembership.membership_status == "ACTIVE")).all():
        # accounts without an email are test/system fixtures, never a person who could sign in
        if membership.user_id not in wanted and (not email or email.endswith("@demo.securetoken.local")):
            membership.membership_status, membership.removed_at = "REMOVED", utcnow()
    db.flush()
    return project


# ------------------------------------------------------------------ tasks
def _requirement(db, task: Task, title: str, readiness: str, approved: bool, by: str, criteria: list[str]):
    requirement = Requirement(task_id=task.task_id, stable_identifier=f"REQ-{task.task_id[:6]}", title=title)
    db.add(requirement)
    db.flush()
    now = utcnow()
    version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state=readiness,
                                 approval_state="APPROVED" if approved else "PENDING", description=title,
                                 requirement_hash=uuid4().hex + uuid4().hex,
                                 approved_at=now - timedelta(hours=3) if approved else None,
                                 approved_by_user_id=by if approved else None)
    db.add(version)
    db.flush()
    rows = [AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code=f"AC-{i:02d}",
                                description=text, criticality="MANDATORY") for i, text in enumerate(criteria, 1)]
    db.add_all(rows)
    db.flush()
    return version, rows


def _calls(db, task: Task, execution: WorkflowExecution, usage: list[tuple[str, str, str, int, int]]):
    """(provider, model, CENTRAL|LOCAL, input, output) model calls with provider-reported usage."""
    created = []
    for i, (provider, model, locality, tokens_in, tokens_out) in enumerate(usage):
        call = ModelCall(project_id=task.project_id, task_id=task.task_id, execution_id=execution.execution_id,
                         stage="IMPLEMENTATION", status="SUCCEEDED", provider_id=provider, model_id=model,
                         execution_class=locality, request_hash=uuid4().hex + uuid4().hex, latency_ms=1800 + 400 * i,
                         raw_usage_json={"input_tokens": tokens_in, "output_tokens": tokens_out},
                         started_at=utcnow() - timedelta(hours=2, minutes=-i))
        db.add(call)
        db.flush()
        db.add(TokenUsageSnapshot(model_call_id=call.model_call_id, usage_status="REPORTED",
                                  usage_provenance="PROVIDER_REPORTED", input_tokens=tokens_in,
                                  output_tokens=tokens_out, total_tokens=tokens_in + tokens_out))
        created.append(call)
    return created


def _finished(db, project: Project, user: UserAccount, request: str, kind: str, outcome: str, *,
              criteria: list[str], usage, failure: tuple[str, str] | None = None) -> Task:
    """A task that ran: approved requirement, PRE/POST snapshots, execution, evaluation, model calls, failure."""
    now = utcnow()
    task = Task(project_id=project.project_id, user_id=user.user_id, raw_request=request, state="COMPLETED",
                final_outcome=outcome, task_kind=kind)
    db.add(task)
    db.flush()
    version, acs = _requirement(db, task, request, "R2", True, user.user_id, criteria)
    pre = ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash=uuid4().hex + uuid4().hex)
    db.add(pre)
    db.flush()
    execution = WorkflowExecution(task_id=task.task_id, requirement_version_id=version.requirement_version_id,
                                  pre_snapshot_id=pre.project_snapshot_id, state="EVALUATED",
                                  started_at=now - timedelta(hours=2), completed_at=now - timedelta(hours=1))
    db.add(execution)
    db.add(ProjectSnapshot(task_id=task.task_id, snapshot_kind="POST", snapshot_hash=uuid4().hex + uuid4().hex))
    db.flush()
    run = EvaluationRun(execution_id=execution.execution_id, status=outcome)
    db.add(run)
    db.flush()
    for i, ac in enumerate(acs):
        passed = outcome == "PASS" or i > 0
        db.add(CriterionEvaluation(evaluation_run_id=run.evaluation_run_id, criterion_id=ac.criterion_id,
                                   result_status="PASS" if passed else "FAIL",
                                   evidence_json={"deterministic": True, "check": "pytest"}))
    calls = _calls(db, task, execution, usage)
    if failure:
        category, attribution = failure
        investigation = FailureInvestigation(execution_id=execution.execution_id, status="CLOSED", summary=category)
        db.add(investigation)
        db.flush()
        db.add(FailureCause(investigation_id=investigation.investigation_id, attribution_status=attribution,
                            cause_category=category, cause_role="PRIMARY", confidence=Decimal("0.92"),
                            evidence_json={"model_call_ids": [c.model_call_id for c in calls
                                                              if c.execution_class == "CENTRAL"]}))
    db.flush()
    return task


def seed_tasks(db, project: Project, people: dict[str, UserAccount], texts: dict[str, str],
               me: UserAccount | None) -> list[Task]:
    """Seven tasks covering every state. ``me`` (your own account, when there is one) owns two of them, so your
    "My ..." numbers are not empty."""
    if db.scalar(select(Task.task_id).where(Task.project_id == project.project_id).limit(1)):
        return []
    owner, admin, member, viewer = people["owner"], people["admin"], people["member"], people["viewer"]
    you = me or admin
    tasks: list[Task] = []
    question = Task(project_id=project.project_id, user_id=member.user_id, state="ANSWERED", task_kind="QUESTION",
                    raw_request=texts["question"])
    db.add(question)
    db.flush()
    tasks.append(question)
    review = Task(project_id=project.project_id, user_id=member.user_id, state="REVIEW_PENDING", task_kind="FIX",
                  raw_request=texts["review"])
    db.add(review)
    db.flush()
    version, _ = _requirement(db, review, review.raw_request, "R1", False, member.user_id,
                              ["The failing case returns the right value", "Existing tests still pass"])
    db.add(ClarificationQuestion(requirement_version_id=version.requirement_version_id, status="OPEN",
                                 question="Should invalid input raise an error or be treated as empty?"))
    tasks.append(review)
    ready = Task(project_id=project.project_id, user_id=admin.user_id, state="READY_FOR_EXECUTION", task_kind="CHANGE",
                 raw_request=texts["ready"])
    db.add(ready)
    db.flush()
    _requirement(db, ready, ready.raw_request, "R2", True, admin.user_id, ["The new behaviour works", "Nothing else changes"])
    tasks.append(ready)
    tasks.append(_finished(db, project, you, texts["passed"], "CHANGE", "PASS",
                           criteria=["All callers updated", "Tests pass"],
                           usage=[("ollama", "qwen3:4b", "LOCAL", 6200, 900), ("ollama", "qwen3:4b", "LOCAL", 3100, 450)]))
    tasks.append(_finished(db, project, owner, texts["build"], "BUILD", "FAIL",
                           criteria=["The endpoint returns pages of 20", "The response matches the schema"],
                           usage=[("ollama", "qwen3:4b", "LOCAL", 5200, 800), ("ollama", "qwen3:4b", "LOCAL", 5400, 820),
                                  ("mistral", "mistral-medium-latest", "CENTRAL", 38000, 7000)],
                           failure=("OUTPUT_SCHEMA_INVALID", "CONFIRMED")))
    tasks.append(_finished(db, project, you, texts["fix"], "FIX", "FAIL",
                           criteria=["Values round half up to cents", "Discounts apply before rounding"],
                           usage=[("anthropic", "claude-opus-5-5", "CENTRAL", 21000, 3500)],
                           failure=("MODEL_TIMEOUT", "CONFIRMED")))
    tasks.append(_finished(db, project, member, texts["change"], "CHANGE", "FAIL",
                           criteria=["10k items under 50 ms"],
                           usage=[("openai", "gpt-5", "CENTRAL", 15000, 2600)],
                           failure=("TEST_FAILURE", "SUSPECTED")))
    for task, who, category, reason in [
            (tasks[4], member, "WRONG", "It ignores the page size and returns everything."),
            (tasks[5], viewer, "INCOMPLETE", "Fixed for one currency but not the others."),
            (tasks[0], member, "INCOMPLETE", "The answer left out the edge case I asked about.")]:
        db.add(FeedbackEvent(project_id=project.project_id, task_id=task.task_id, target_type="TASK",
                             target_id=task.task_id, actor_id=who.user_id, category=category, severity="MEDIUM",
                             reason=reason))
    db.flush()
    return tasks


# ------------------------------------------------------------------ agent activity, evaluation, threads, agents
def seed_activity(db, project: Project, people: dict[str, UserAccount], texts: dict[str, str]) -> None:
    """For each finished task: the plan the agents ran, every step (tool calls with targets, the commit), and the
    internal evaluation, including a step that failed twice on the local model and once on another model."""
    from st_app.agent_catalog import select_agent
    from st_app.harness_models import ExecutionPlan, PlanTask, TaskEvent
    from st_app.quality_models import CriterionResult, PlanEvaluation

    finished = db.scalars(select(Task).where(Task.project_id == project.project_id, Task.state == "COMPLETED")
                          .order_by(Task.created_at)).all()
    owner = people["owner"]
    for task in finished:
        if db.scalar(select(ExecutionPlan.plan_id).where(ExecutionPlan.task_id == task.task_id).limit(1)):
            continue
        version = db.scalar(select(RequirementVersion).join(Requirement).where(Requirement.task_id == task.task_id))
        pre = db.scalar(select(ProjectSnapshot).where(ProjectSnapshot.task_id == task.task_id,
                                                      ProjectSnapshot.snapshot_kind == "PRE"))
        if version is None or pre is None:
            continue
        criteria = db.scalars(select(AcceptanceCriterion).where(
            AcceptanceCriterion.requirement_version_id == version.requirement_version_id)).all()
        passed = task.final_outcome == "PASS"
        start = utcnow() - timedelta(hours=2)
        budgets = {"central_token_budget": 60000, "local_token_budget": 30000, "model_call_budget": 30,
                   "tool_call_budget": 120, "wall_clock_seconds": 3600}
        plan = ExecutionPlan(project_id=project.project_id, task_id=task.task_id,
                             requirement_version_id=version.requirement_version_id,
                             requirement_hash=version.requirement_hash, pre_snapshot_id=pre.project_snapshot_id,
                             snapshot_hash=pre.snapshot_hash, created_by_user_id=task.user_id,
                             status="COMPLETED" if passed else "FAILED", completed_at=start + timedelta(minutes=40),
                             **budgets)
        db.add(plan)
        db.flush()
        target = texts["file"]
        steps = [("CONTEXT_CURATOR", "DISCOVERY", "Find the code involved", "SUCCEEDED",
                  [("index_search", task.raw_request[:40]), ("read_file", target)], []),
                 ("IMPLEMENTER", "IMPLEMENTATION", "Make the change", "SUCCEEDED" if passed else "FAILED",
                  [("read_file", target), ("apply_patch", target), ("run_tests", "pytest -q")],
                  [] if passed else ["qwen3:4b", "qwen3:4b", "mistral-medium-latest"]),
                 ("TESTER", "TEST", "Verify against the acceptance criteria", "SUCCEEDED" if passed else "SKIPPED",
                  [("run_tests", "pytest -q")], [])]
        implementer = None
        for index, (role, kind, title, state, actions, attempts) in enumerate(steps):
            agent_id = select_agent(db, project.project_id, role, owner.user_id)
            row = PlanTask(plan_id=plan.plan_id, project_id=project.project_id, task_key=f"{role.lower()}-{index}",
                           title=title, task_type=kind, role=role, objective=f"{title}: {task.raw_request}",
                           owner_type="AGENT", owner_id=agent_id, state=state,
                           read_only=role != "IMPLEMENTER", write_paths=[target] if role == "IMPLEMENTER" else [],
                           allowed_tools=sorted({a for a, _ in actions}),
                           idempotency_key=f"seed:{task.task_id}:{index}", attempt_no=max(1, len(attempts)),
                           attempt_model_keys=attempts, **budgets)
            db.add(row)
            db.flush()
            implementer = row if role == "IMPLEMENTER" else implementer
            at = start + timedelta(minutes=10 * index)
            events = [("TRANSITION", "READY", "RUNNING", None, {})]
            for attempt, model in enumerate(attempts or ["qwen3:4b"], 1):
                events.append(("AGENT_STEP", None, None, None, {
                    "step": attempt, "summary": (f"Attempt {attempt} with {model}: " if attempts else "")
                    + {"CONTEXT_CURATOR": f"Located the code for this request in {target}.",
                       "IMPLEMENTER": f"Edited {target} with apply_patch inside the task workspace, then ran the tests.",
                       "TESTER": "Ran the test suite in the sandbox and mapped each result to a criterion."}[role],
                    "actions": [{"tool": tool, "target": tgt, "status": "SUCCESS",
                                 "result": "+3 -1" if tool == "apply_patch" else ("exit 0" if tool == "run_tests" and
                                                                                  (passed or role != "IMPLEMENTER")
                                                                                  else ("exit 1" if tool == "run_tests" else "ok"))}
                                for tool, tgt in actions],
                    "done": True}))
                if attempts and attempt < len(attempts):
                    events.append(("TRANSITION", "RUNNING", "RETRY_WAIT",
                                   "evaluation failed: the output still misses the acceptance criteria",
                                   {"next_model": attempts[attempt]}))
            if role == "IMPLEMENTER" and passed:
                events.append(("TRANSITION", "REVIEW_REQUIRED", "SUCCEEDED", "independent review approved; merged",
                               {"git": {"branch": f"st/task-{task.task_id[:8]}", "commit": uuid4().hex[:12],
                                        "files": [target]}}))
            else:
                events.append(("TRANSITION", "RUNNING", state, None, {}))
            for offset, (etype, frm, to, reason, evidence) in enumerate(events):
                db.add(TaskEvent(plan_task_id=row.plan_task_id, plan_id=plan.plan_id, event_type=etype, row_version=1,
                                 attempt_no=1, actor_type="WORKER", actor_id="seed-worker", from_state=frm,
                                 to_state=to, reason=reason, evidence=evidence,
                                 occurred_at=at + timedelta(seconds=30 * offset)))
        db.flush()
        evaluation = PlanEvaluation(project_id=project.project_id, task_id=task.task_id, plan_id=plan.plan_id,
                                    plan_task_id=implementer.plan_task_id if implementer else None,
                                    requirement_version_id=version.requirement_version_id,
                                    requirement_hash=version.requirement_hash, snapshot_hash=pre.snapshot_hash,
                                    post_manifest_hash=uuid4().hex + uuid4().hex,
                                    overall_status="PASS" if passed else "FAIL",
                                    gate_reasons=[] if passed else ["MANDATORY_CRITERION_FAILED"],
                                    dimensions={"functional": 1.0 if passed else 0.5}, evaluator_version="seed-v1",
                                    triggered_by="TASK_COMPLETION", created_by_type="WORKER", created_by_id="seed-worker")
        db.add(evaluation)
        db.flush()
        for i, criterion in enumerate(criteria):
            ok = passed or i > 0
            db.add(CriterionResult(evaluation_id=evaluation.evaluation_id, criterion_id=criterion.criterion_id,
                                   criterion_code=criterion.criterion_code, criticality=criterion.criticality,
                                   verification_family="DETERMINISTIC", evidence_refs=["pytest -q"] if ok else [],
                                   status="PASS" if ok else "FAIL", evaluator_type="DETERMINISTIC",
                                   evaluator_version="seed-v1",
                                   rationale="Test passed." if ok else "The test for this criterion failed."))
    db.flush()


def seed_threads(db, project: Project, people: dict[str, UserAccount]) -> None:
    """Stored conversations: each member's workspace thread with chat and task cards; each task's own thread."""
    from st_app.conversation_models import Conversation
    from st_app.threads import append, task_thread, workspace_thread

    if db.scalar(select(Conversation.conversation_id).where(Conversation.project_id == project.project_id).limit(1)):
        return
    tasks = {t.raw_request: t for t in db.scalars(select(Task).where(Task.project_id == project.project_id))}
    by_user: dict[str, list[Task]] = {}
    for task in sorted(tasks.values(), key=lambda t: t.created_at):
        by_user.setdefault(task.user_id, []).append(task)
    for user_id, own in by_user.items():
        thread = workspace_thread(db, project.project_id, user_id)
        append(db, thread, "user", "Hi, what's the status of this project?", author_id=user_id)
        append(db, thread, "assistant", f"{len(tasks)} tasks so far: {sum(t.state == 'COMPLETED' for t in tasks.values())} "
               "finished, one spec is waiting for review and one change is ready to run.")
        for task in own:
            append(db, thread, "user", task.raw_request, author_id=user_id)
            if task.task_kind == "QUESTION":
                append(db, thread, "assistant", "It is handled in the checkout step; see the task for the details.",
                       task_id=task.task_id)
            else:
                append(db, thread, "event", f"Started: {task.raw_request[:80]}", task_id=task.task_id,
                       meta={"card": True})
    for task in tasks.values():
        thread = task_thread(db, task)
        append(db, thread, "user", task.raw_request, author_id=task.user_id, task_id=task.task_id)
        if task.state == "REVIEW_PENDING":
            append(db, thread, "assistant", "## Fix spec\n- **Problem**: the failing case described above.\n"
                   "- **Change**: handle the input safely and add a regression test.", task_id=task.task_id,
                   meta={"kind": "spec", "spec_kind": "fix"})
            append(db, thread, "assistant", "Before I continue I need a few details. Reply here:\n"
                   "1. Should invalid input raise an error or be treated as empty?", task_id=task.task_id,
                   meta={"kind": "questions"})
        elif task.final_outcome == "FAIL":
            append(db, thread, "assistant", "I could not finish this: after 3 attempts (the same model twice, then a "
                   "different one) the result still misses the first acceptance criterion. Tell me the expected "
                   "behaviour with an example and I'll try again.", task_id=task.task_id, meta={"kind": "needs_user"})
        elif task.final_outcome == "PASS":
            append(db, thread, "assistant", "Done. The change was reviewed, merged into the local clone and "
                   "committed on its own branch.", task_id=task.task_id, meta={"kind": "status"})
    db.flush()


def seed_proof_and_comments(db, project: Project) -> None:
    """Runs on every seed and adds only what is missing: a real commit on the finished task's own branch in the
    sample repository with its "What changed" record, and a reviewer's comment on the spec under review (which
    notifies the task's owner in their workspace thread)."""
    from st_app.conversation_models import ConversationMessage
    from st_app.threads import append, notify_workspace, task_thread

    def has(task: Task, kind: str) -> bool:
        return db.scalar(select(ConversationMessage.message_id).where(
            ConversationMessage.task_id == task.task_id,
            ConversationMessage.meta_json["kind"].as_string() == kind).limit(1)) is not None

    tasks = db.scalars(select(Task).where(Task.project_id == project.project_id)).all()
    done = next((t for t in tasks if t.final_outcome == "PASS"), None)
    root = Path(project.repository_path)
    if done is not None and (root / ".git").exists() and not has(done, "changes"):
        git = ["git", "-C", str(root), "-c", "user.name=Secure Token Agent", "-c",
               "user.email=agent@demo.securetoken.local"]
        branch = f"st/task-{done.task_id[:8]}"
        exists = subprocess.run([*git, "rev-parse", "--verify", "-q", branch], check=False,
                                capture_output=True).returncode == 0
        if not exists:
            subprocess.run([*git, "checkout", "-q", "-b", branch, "main"], check=True)
            notes = root / "CHANGELOG.md"
            notes.write_text((notes.read_text(encoding="utf-8") if notes.exists() else "# Changelog\n\n")
                             + f"- {done.raw_request}\n", encoding="utf-8")
            subprocess.run([*git, "add", "CHANGELOG.md"], check=True)
            subprocess.run([*git, "commit", "-q", "-m", f"{done.raw_request} (task {done.task_id[:8]})"], check=True)
            subprocess.run([*git, "checkout", "-q", "main"], check=True)
        commit = subprocess.run([*git, "rev-parse", branch], capture_output=True, text=True, check=True).stdout.strip()
        diff = subprocess.run([*git, "diff", f"main...{branch}"], capture_output=True, text=True, check=True).stdout
        lines = diff.splitlines()
        files = [{"path": "CHANGELOG.md", "category": "DOCUMENTATION",
                  "added": sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++")),
                  "removed": sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---")),
                  "status": "modified", "diff": diff}]
        text = "\n".join([f"**What changed: {done.raw_request}**", "",
                          f"- `CHANGELOG.md` (modified, +{files[0]['added']} −{files[0]['removed']})", "",
                          "No automated check was configured for this step; an independent reviewer approved it.",
                          f"Committed on branch `{branch}` ({commit[:10]}) in `{root}`."])
        append(db, task_thread(db, done), "assistant", text, task_id=done.task_id,
               meta={"kind": "changes", "files": files, "git": {"branch": branch, "commit": commit},
                     "repository": str(root), "check": None})
    reviewing = next((t for t in tasks if t.state == "REVIEW_PENDING"), None)
    reviewer = db.scalar(select(UserAccount).join(ProjectMembership, ProjectMembership.user_id == UserAccount.user_id)
                         .where(ProjectMembership.project_id == project.project_id,
                                ProjectMembership.role == "REVIEWER", ProjectMembership.membership_status == "ACTIVE").limit(1))
    if reviewing is not None and reviewer is not None and not has(reviewing, "review_comment"):
        comment = "Please also cover the empty-input case in the regression test before this is approved."
        append(db, task_thread(db, reviewing), "user", comment, author_id=reviewer.user_id, task_id=reviewing.task_id,
               meta={"kind": "review_comment"})
        notify_workspace(db, project.project_id, reviewing.user_id,
                         f"**{reviewer.display_name}** (reviewer) commented on *{reviewing.raw_request[:60]}*: "
                         f"{comment}", reviewing.task_id)
    db.flush()


def seed_custom_agent(db, project: Project, owner: UserAccount) -> None:
    from st_app.identity_models import AgentIdentity

    if db.scalar(select(AgentIdentity.agent_id).where(AgentIdentity.project_id == project.project_id,
                                                      AgentIdentity.instructions_md.is_not(None)).limit(1)):
        return
    db.add(AgentIdentity(project_id=project.project_id, agent_name="careful-implementer", agent_type="IMPLEMENTER",
                         created_by_user_id=owner.user_id, instructions_md=(
                             "# How to work in this project\n- Keep changes small: one concern per change.\n"
                             "- Every fix gets a regression test that fails before the fix.\n"
                             "- Use type hints on new functions.")))
    db.flush()


# ------------------------------------------------------------------ insurance
class _InProcess:
    """Core <-> provider HTTP routed into this same app, so the real signed flow runs without a network."""

    def __init__(self):
        self.client = TestClient(app)

    def core_sender(self, method, url, body, headers):
        response = self.client.request(method, url.removeprefix(API_BASE), json=body, headers=headers)
        return response.status_code, response.json()

    def provider_sender(self, url, body):
        return self.client.post(url.removeprefix(API_BASE), json=body).status_code, None


def _actor(org_id: str, email: str) -> ProviderActor:
    with tenant_scope(org_id) as db:
        user = db.scalars(select(ProviderUser).where(ProviderUser.email == email)).one()
        return ProviderActor(org_id, user.provider_user_id, "HUMAN", active_roles(db, org_id, user.provider_user_id))


def _login(email: str, password: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    response.raise_for_status()
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client


def _review(org_id: str, admin: ProviderActor, claim_id: str, *, approve: bool) -> str:
    with tenant_scope(org_id) as db:
        view = service.claim_view(db, admin, db.get_one(PoolClaim, claim_id))
    reviewers = view.get("assigned_reviewers") or []
    if not reviewers:
        return view["status"]
    with tenant_scope(org_id) as db:
        reviewer = ProviderActor(org_id, reviewers[0], "HUMAN", active_roles(db, org_id, reviewers[0]))
        decided = service.decide(
            db, reviewer, claim_id, outcome="APPROVE" if approve else "REJECT",
            rationale=("Deterministic acceptance failures and confirmed model fault; billable tokens are covered."
                       if approve else "Attribution is only suspected and the change itself made the totals wrong."),
            evidence_refs=["AC-01"], expected_version=view["state_version"])
    return decided["status"]


_QUEUE = {"n": 0}


def _queue_turn() -> bool:
    """Every other project leaves its third claim in the shared review queue; the rest show a rejection."""
    _QUEUE["n"] += 1
    return _QUEUE["n"] % 2 == 1


def seed_insurance(project_id: str, owner_login: tuple[str, str], provider_emails: dict[str, str],
                   claim_tasks: list[tuple[str, str]]) -> list[dict]:
    """claim_tasks: (task_id, request) of failed tasks to claim for."""
    with SessionLocal() as db:
        if db.scalar(select(CorePoolIntegration).where(CorePoolIntegration.project_id == project_id)):
            return []
    with auth_lookup_scope() as db:
        org_id = db.scalars(select(ProviderUser.provider_org_id).where(
            ProviderUser.email == provider_emails["admin"])).one()
    admin, author = _actor(org_id, provider_emails["admin"]), _actor(org_id, provider_emails["author"])
    approver, owner = _actor(org_id, provider_emails["approver"]), _actor(org_id, provider_emails["owner"])
    suffix = uuid4().hex[:6]
    services: dict[str, ProviderActor] = {}
    tokens: dict[str, str] = {}
    for name, role in (("integration", "INTEGRATION_SERVICE"), ("ledger", "SYSTEM_LEDGER")):
        with tenant_scope(org_id) as db:
            created = create_user(db, owner, f"{name}-{suffix}@service.demo.securetoken.local",
                                  f"Demo {name} service", [role], password=None)
        services[name] = ProviderActor(org_id, created["provider_user_id"], "SERVICE", {role})
        tokens[name] = created["service_token"]
    with tenant_scope(org_id) as db:
        active = db.scalar(select(ProviderPolicyVersion).where(ProviderPolicyVersion.state == "ACTIVE"))
        current_card = ((active.config_json or {}).get("rate_card") or {}).get("version") if active else None
    if current_card != DEMO_RATE_CARD["version"]:  # a new version supersedes the active one; history is kept
        with tenant_scope(org_id) as db:
            draft = service.create_policy_draft(db, author, "Demo coverage", default_policy_config(DEMO_RATE_CARD))
        with tenant_scope(org_id) as db:
            submitted = service.submit_policy(db, author, draft["policy_version_id"], draft["state_version"])
        with tenant_scope(org_id) as db:
            approved = service.approve_policy(db, approver, draft["policy_version_id"], submitted["state_version"])
        with tenant_scope(org_id) as db:
            service.activate_policy(db, admin, draft["policy_version_id"], approved["state_version"])
    client_ref = f"demo-{project_id[:8]}"
    transport = _InProcess()
    core_pool.SENDER["send"] = transport.core_sender
    core = _login(*owner_login)
    key = core.get("/api/v1/pool/core-signing-key").json()
    with tenant_scope(org_id) as db:
        registered = service.register_integration(
            db, admin, core_issuer=key["issuer"], client_ref=client_ref, allowed_project_refs=[project_id],
            callback_url=f"{API_BASE}/core/v1/pool-callbacks/claim-status", core_key_id=key["key_id"],
            core_public_key=key["public_key"])
    with tenant_scope(org_id) as db:
        service.confirm_integration(db, services["integration"], registered["integration_id"])
    # Connecting a project to the Pool is the project OWNER's decision (the organization owner, whose password the
    # seed never knows): the trusted seed acts for them in-process, exactly as the route would.
    from st_app.authz import Principal

    with SessionLocal() as db:
        project_owner = db.get(Project, project_id).owner_user_id
        acting = Principal(user_id=project_owner, session_id="seed", email=None, display_name="seed",
                           project_id=project_id, project_role="OWNER")
        enabled = core_pool.enable_integration(db, acting, project_id, {
            "provider_org_id": org_id, "provider_integration_id": registered["integration_id"],
            "provider_name": "Demo Insurance Pool", "provider_base_url": API_BASE, "client_ref": client_ref,
            "callback_key_id": registered["callback_key_id"], "callback_public_key": registered["callback_public_key"],
            "service_token": tokens["integration"], "simulation_acknowledged": True}, core_pool.SENDER["send"])
        db.commit()
    with tenant_scope(org_id) as db:
        reserve = db.scalar(select(PoolReserve).where(PoolReserve.client_ref == client_ref))
    if reserve is None:
        now = utcnow()
        with tenant_scope(org_id) as db:
            service.open_reserve_cycle(db, services["ledger"], client_ref=client_ref, currency="SIMCUR",
                                       monthly_limit=Decimal(5000), funding=Decimal(5000),
                                       cycle_start=now - timedelta(days=1), cycle_end=now + timedelta(days=29))
    claimant = _actor(org_id, provider_emails["claimant"])
    reasons = ["The agent's output never matched the response schema, so the endpoint could not ship.",
               "The test run timed out twice while the cloud model was still billing tokens.",
               "Verification failed; the speed-up made the totals wrong for large carts."]
    results = []
    for (task_id, request), reason in zip(claim_tasks, reasons, strict=False):
        exported = core.post(f"/api/v1/projects/{project_id}/tasks/{task_id}/pool-exports", json={
            "integration_id": enabled["integration_id"], "reason": reason}).json()
        with tenant_scope(org_id) as db:
            claim = service.submit_claim(db, claimant, export_id=exported["export_id"],
                                         claim_token=exported["claim_token"], idempotency_key=f"demo-{uuid4().hex}")
        results.append({"task": request, "claim_id": claim["claim_id"], "status": claim["status"]})
    # Drive the claims to a realistic mix: the first is approved and settled, the second waits for settlement,
    # the third is rejected by a reviewer or left in the review queue. Whatever the policy engine decided first is kept if a step is refused.
    for index, entry in enumerate(results):
        if index == 2 and entry["status"] == "MANUAL_REVIEW" and _queue_turn():
            continue  # left unassigned: claim reviewers pick it up with "Take next claim"
        try:
            if entry["status"] == "MANUAL_REVIEW":
                entry["status"] = _review(org_id, admin, entry["claim_id"], approve=index < 2)
            if index == 0 and entry["status"] == "SETTLEMENT_PENDING":
                with tenant_scope(org_id) as db:
                    entry["status"] = service.settle(db, services["ledger"], entry["claim_id"])["status"]
        except PoolError as exc:
            print(f"  (claim {entry['claim_id'][:8]} stays {entry['status']}: {exc})")
    workers.deliver_outbox(transport.provider_sender, org_ids=[org_id])
    core_pool.SENDER["send"] = core_pool.http_sender
    return results


def seed(core_people: dict[str, str], passwords: dict[str, str], provider_emails: dict[str, str],
         real_owner_id: str | None) -> dict:
    """Create the five demo projects with tasks, agent activity, threads, feedback, custom agents and claims.
    Returns a summary for docs/USERS_INFO.md."""
    summary: dict = {"projects": [], "claims": [], "memberships": {}}
    created: list[Project] = []
    with SessionLocal() as db:
        people = {key: _user(db, email) for key, email in core_people.items()}
        me = db.get(UserAccount, real_owner_id) if real_owner_id else None
        if me is not None and me.user_id == people["owner"].user_id:
            me = None
        org_owner = me or people["owner"]
        for holder in db.scalars(select(UserAccount).where(UserAccount.org_role == "OWNER",
                                                          UserAccount.user_id != org_owner.user_id)):
            holder.org_role = "MEMBER"
        db.flush()
        org_owner.org_role = "OWNER"
        db.flush()
        summary["owner_name"] = org_owner.display_name
        for index, spec in enumerate(PROJECTS):
            repo = _sample_repo(spec["repo"], spec["files"])
            team = team_for(index, people, me)
            project = _project(db, spec["name"], repo, org_owner, team)
            roles = dict(team)
            seed_tasks(db, project, {
                "owner": org_owner,
                "admin": next(u for u, r in team if r == "ADMIN"),
                "member": next(u for u, r in team if r == "MEMBER"),
                "viewer": next((u for u, r in team if r == "VIEWER"), people["viewer"])}, spec["texts"], me)
            seed_custom_agent(db, project, org_owner)
            db.flush()
            seed_activity(db, project, people, spec["texts"])
            seed_threads(db, project, people)
            seed_proof_and_comments(db, project)
            db.commit()
            created.append(project)
            summary["projects"].append({
                "name": project.name, "project_id": project.project_id, "repo": str(repo),
                "admins": ", ".join((u.display_name or "") for u, r in team if r == "ADMIN")})
            for user, role in [(org_owner, "OWNER"), *roles.items()]:
                if user.email:
                    summary["memberships"].setdefault(user.email, []).append(f"{role.title()} in {project.name}")
        for project in created:
            repo = Path(project.repository_path or "")
            try:
                index_repository(db, project.project_id, actor_type="SYSTEM", actor_id="seed", root=repo)
                db.commit()
            except Exception as exc:  # noqa: BLE001 - the code index is optional for the demo; report and continue
                db.rollback()
                print(f"  (code index skipped for {project.name}: {exc})")
        targets = []
        for project in created:
            if db.scalar(select(CorePoolIntegration.integration_id).where(
                    CorePoolIntegration.project_id == project.project_id)):
                continue
            failed = db.scalars(select(Task).where(Task.project_id == project.project_id, Task.final_outcome == "FAIL")
                                .order_by(Task.created_at)).all()
            for cause in db.scalars(select(FailureCause).join(
                    FailureInvestigation, FailureInvestigation.investigation_id == FailureCause.investigation_id).join(
                    WorkflowExecution, WorkflowExecution.execution_id == FailureInvestigation.execution_id).where(
                    WorkflowExecution.task_id.in_([t.task_id for t in failed]))).all():
                cause.cause_category = CATEGORY_FIXES.get(cause.cause_category, cause.cause_category)
            targets.append((project.project_id, [(t.task_id, t.raw_request) for t in failed]))
        db.commit()
    for project_id, claim_tasks in targets:
        if claim_tasks:
            seed_insurance(project_id, (core_people["owner"], passwords["owner"]), provider_emails, claim_tasks)
    summary["claims"] = demo_claims([p["project_id"] for p in summary["projects"]])
    return summary


def demo_claims(project_ids: list[str]) -> list[dict]:
    """Every claim on the demo projects as Core sees it now (so re-runs keep the doc complete)."""
    from st_app.core_pool_models import CoreEvidenceExport, PoolClaimStatusProjection

    with SessionLocal() as db:
        rows = db.execute(select(PoolClaimStatusProjection, CoreEvidenceExport, Task, Project).join(
            CoreEvidenceExport, CoreEvidenceExport.export_id == PoolClaimStatusProjection.export_id).join(
            Task, Task.task_id == CoreEvidenceExport.task_id).join(Project, Project.project_id == Task.project_id).where(
            Project.project_id.in_(project_ids)).order_by(Project.name, CoreEvidenceExport.issued_at)).all()
        return [{"project": project.name, "task": task.raw_request, "claim_id": claim.claim_ref,
                 "status": claim.status, "credits": core_pool._amount(claim.credit_quantity),
                 "settled": core_pool._amount(claim.settled_credits)} for claim, _e, task, project in rows]
