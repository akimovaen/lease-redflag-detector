"""The alerting rule reads metrics the code makes (monitoring/alerts.yml): a metric
renamed in api/metrics.py fails here, not silently in Prometheus. The rule's own
behaviour is tested by promtool (monitoring/alerts_test.yml, in CI)."""

import re
from pathlib import Path

import yaml

from lease_redflag_detector.api import metrics

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "monitoring" / "alerts.yml"


def rules() -> list[dict]:
    data = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    return [rule for group in data["groups"] for rule in group["rules"]]


def test_every_metric_and_label_of_the_rule_is_made_by_the_code():
    families = {f.name: f for f in metrics.REGISTRY.collect()}
    labels = {
        "model_calls": {"provider", "model", "outcome"},
    }
    for rule in rules():
        for name, selector in re.findall(r"(\w+)\{([^}]*)\}", rule["expr"]):
            family = name.removesuffix("_total")
            assert family in families, name
            used = set(re.findall(r"(\w+)\s*[!=]~?", selector))
            assert used <= labels[family], (name, used)


def test_the_outcomes_it_compares_are_the_ones_the_code_writes():
    [rule] = rules()
    assert 'provider="anthropic"' in rule["expr"] and 'outcome!="ok"' in rule["expr"]
    assert metrics.provider("claude-haiku-5-5") == "anthropic"
    families = {f.name: f for f in metrics.REGISTRY.collect()}
    documented = families["model_calls"].documentation
    for outcome in ("ok", "skipped", "server", "timeout", "rate_limit", "connection"):
        assert outcome in documented


def test_the_runbook_it_points_to_exists():
    [rule] = rules()
    path, _, anchor = rule["annotations"]["runbook"].partition("#")
    headings = re.findall(r"^#+ (.+)$", (ROOT / path).read_text(), re.MULTILINE)
    assert anchor in {h.strip().lower() for h in headings}


def test_an_error_of_the_request_counts_as_a_failure_for_the_alert():
    """A revoked key (401) does not fall back, and every call fails: it must page."""
    labels = {"provider": "anthropic", "model": "claude-w", "outcome": "other"}
    before = metrics.REGISTRY.get_sample_value("model_calls_total", labels) or 0.0
    m = metrics.TraceMetrics()
    m.observe({"kind": "request", "model": "claude-w"})
    m.observe({"kind": "model_error", "error": "AuthenticationError: Error code: 401"})
    after = metrics.REGISTRY.get_sample_value("model_calls_total", labels)
    assert after - before == 1  # outcome!="ok" in the rule takes it
    [rule] = rules()
    assert 'outcome!="ok"' in rule["expr"]
    runbook = (ROOT / "monitoring" / "README.md").read_text()
    assert "| `other` |" in runbook  # and the runbook says what to do
