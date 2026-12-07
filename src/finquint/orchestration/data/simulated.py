"""Deterministic simulated data agent and blind data reviewer for CI and roadmap Phase 11 evals."""
import json

from ..context.tags import parse_line
from ..models.socket import SOCKET_VERSION, Capabilities, ModelReply, Usage


def _usage(request, body):
    return Usage(len(request.text()) // 4, len(body) // 4, exact=False)


def _section(request, title):
    for segment in request.segments:
        if segment.content.startswith(title):
            return json.loads(segment.content.split("\n", 1)[1])
    return None


class SimulatedDataAgent:
    """Follows a script, one step per attempt (count of 'Previous attempts'): a proposal dict,
    {'escalate': reason}, or {'raw': text} for schema faults. Repeats the last step when exhausted."""

    socket_version = SOCKET_VERSION

    def __init__(self, script, name="simulated-data-agent-v1"):
        self.name, self.script, self.calls = name, list(script), 0
        self.capabilities = Capabilities(context_window=200_000)
        self.seen = []

    def complete(self, request):
        self.calls += 1
        self.seen.append(request.text())
        attempt = len(_section(request, "Previous attempts") or [])
        step = self.script[min(attempt, len(self.script) - 1)]
        body = step["raw"] if isinstance(step, dict) and "raw" in step else json.dumps(step, sort_keys=True)
        return ModelReply(body, self.name, _usage(request, body))


class SimulatedDataReviewer:
    """Blind data reviewer for tests and evals: gives one finding per card criterion."""

    socket_version = SOCKET_VERSION

    def __init__(self, *, reject=False, reason="dataset does not match the task card",
                 name="simulated-data-reviewer-v1"):
        self.name, self.reject, self.reason, self.calls = name, reject, reason, 0
        self.capabilities = Capabilities(context_window=200_000)
        self.seen = []

    def complete(self, request):
        self.calls += 1
        text = request.text()
        self.seen.append(text)
        criteria = [t.positional[0] for t in map(parse_line, text.splitlines())
                    if t is not None and t.kind == "criterion" and t.positional]
        ok = not self.reject
        findings = [
            {"id": c, "satisfied": ok,
             "finding": "satisfied by the dataset profile" if ok else self.reason}
            for c in criteria
        ]
        body = json.dumps({
            "verdict": "accept" if ok else "reject",
            "reasons": ["every criterion is satisfied" if ok else self.reason],
            "criteria": findings,
        }, sort_keys=True)
        return ModelReply(body, self.name, _usage(request, body))


__all__ = ["SimulatedDataAgent", "SimulatedDataReviewer"]
