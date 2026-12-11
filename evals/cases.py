"""Pin the public interface used by the independent acceptance checks."""

from dataclasses import replace

from orchestrator.approvals import Answers, InputRequest, ScriptedGateway
from orchestrator.scenarios import Scenario, load_scenario

PROFILES = {
    "greenfield": (
        "Use the existing project demo interface: expose shortener.app.create_app() and read "
        "DATABASE_URL and RATE_LIMIT_PER_MINUTE from the environment. POST /links with "
        '{"url": "…"} returns 201 with a code. GET /{code} returns a redirect to the target. '
        "GET /links/{code}/stats returns total_clicks, clicks_by_day (rows with clicks), and "
        "top_referrers (rows with referrer and clicks). Repeating the same Idempotency-Key and "
        "body returns the original code without creating another link, with status 200 or 201. "
        "Limit create requests with 429 and Retry-After. GET /healthz and /readyz return 200 "
        "when healthy."
    ),
    "brownfield": (
        "Use DELETE /links/{code} (204) to deactivate. Redirect requests on retired codes return "
        "410. Preserve the existing analytics response. Authentication is outside this prototype."
    ),
}


def load_case(name: str) -> Scenario:
    """Load a scenario and extend it with the interface the acceptance checks rely on.

    The greenfield and brownfield requirements gain an explicit interface profile. The ambiguous
    scenario stays vague and reveals its counter endpoint in the first amendment instead.

    Args:
        name: Scenario name: ``greenfield``, ``brownfield`` or ``ambiguous``.

    Returns:
        A copy of the scenario with the interface details added.
    """
    scenario = load_scenario(name)
    if name == "ambiguous":
        # Keep the initial request vague and reveal the measurement interface with the amendment.
        event = scenario.events[0]
        return replace(scenario, events=[{
            **event,
            "text": event["text"] + (
                " Expose the counter as blocked_domain_attempts on GET /ops/safety."
            ),
        }, *scenario.events[1:]])
    return replace(scenario, requirement=f"{scenario.requirement}\n\n{PROFILES[name]}")


class EvalGateway(ScriptedGateway):
    """Give each model the same stakeholder brief, regardless of its question IDs."""

    def answer(self, req: InputRequest) -> Answers | None:
        """Answer every clarifying question with one brief shared by all models.

        Args:
            req: The input request raised by the pipeline.

        Returns:
            Answers keyed by question ID, or whatever the scripted gateway returns when no scripted
            answers exist.
        """
        if not self.answers:
            return super().answer(req)
        brief = ". ".join([
            *self.answers.values(),
            "Read the comma-separated denylist from BLOCKED_DOMAINS",
            "Return HTTP 400 when POST /links refuses a denylisted host",
        ])
        return Answers({q["id"]: brief for q in req.questions}, f"auto:{self.label}")
