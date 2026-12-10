import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from eval_checks import SET, found_flags, norm, redlines, score, summary

from lease_redflag_detector.agent.registry import LeaseRegistry
from lease_redflag_detector.extraction.schema import RedFlagType
from lease_redflag_detector.rag.redline import Verdict

LEASES = tomllib.loads(SET.read_text(encoding="utf-8"))["lease"]


def test_the_set_names_known_types_and_verdicts_and_quotes_its_leases():
    registry = LeaseRegistry()
    for lease in LEASES:
        text = norm(" ".join(s.text for s in registry.sections(lease["id"])))
        for item in lease["flag"]:
            assert item["type"] in set(RedFlagType), item
            assert set(item["verdicts"]) <= set(Verdict), item
            # each fragment is in the lease as the registry gives it
            assert all(norm(m) in text for m in item["match"]), item
    assert sum(i["required"] for lease in LEASES for i in lease["flag"]) == 6
    # one lease with nothing to find, for the red flags that are not there
    assert any(not any(i["required"] for i in lease["flag"]) for lease in LEASES)


def tool(name, content, args=None, error_kind=None):
    return {"kind": "tool", "name": name, "args": args or {}, "error_kind": error_kind,
            "content": json.dumps(content, ensure_ascii=False)}  # fmt: skip


def test_the_flags_of_a_check_carry_the_verdicts_of_their_redlines():
    flags = [
        {"type": "tenant_break_option", "quote": "Орендар має право…"},
        {"type": "sublease_permitted", "quote": "Суборенда з повідомленням."},
    ]
    events = [
        tool("extract_red_flags", {"red_flags": [{"type": "x", "quote": "old"}]}),
        tool("extract_red_flags", {"red_flags": flags}),  # the last one counts
        tool(
            "draft_redline",
            {
                "verdict": "unacceptable",
                "needs_decision": True,
                "risk_reason": {"text": "строк", "sources": ["S1"]},
                "findings": [{"text": "п. 4.1", "sources": ["S1"]}],
            },
            {"type": "tenant_break_option", "quote": "орендар має право"},  # norm
        ),
        tool(
            "draft_redline",
            {"verdict": "compliant"},
            {"type": "sublease_permitted", "quote": "Суборенда з повідомленням."},
            error_kind="timeout",  # failed: no verdict
        ),
    ]
    got = found_flags(events)
    assert [(f["type"], f["verdict"]) for f in got] == [
        ("tenant_break_option", "unacceptable"),
        ("sublease_permitted", None),
    ]
    # the reasons are kept for the run's folder, the failed redline is not
    assert redlines(events) == [
        {"type": "tenant_break_option", "quote": "орендар має право",
         "verdict": "unacceptable", "needs_decision": True, "risk_reason": "строк",
         "findings": ["п. 4.1"]}
    ]  # fmt: skip


LEASE = {
    "flag": [
        {"type": "tenant_break_option", "clause": "8.4", "required": True,
         "match": ["з будь-яких підстав"], "verdicts": ["unacceptable"]},
        {"type": "indexation_limited", "clause": "2.7", "required": True,
         "match": ["тільки за згодою"], "verdicts": ["unacceptable"]},
        {"type": "landlord_repairs", "clause": "4.7", "required": False,
         "match": ["поліпшень"], "verdicts": ["concession"]},
    ]
}  # fmt: skip


def test_a_check_is_scored_by_type_and_fragment():
    flags = [
        {"type": "tenant_break_option", "quote": "…З БУДЬ-ЯКИХ підстав…",
         "verdict": "unacceptable"},
        {"type": "tenant_break_option", "quote": "з будь-яких підстав, знову",
         "verdict": "compliant"},  # a duplicate: the first verdict counts
        {"type": "sublease_permitted", "quote": "тільки за згодою",
         "verdict": "unacceptable"},  # the fragment of 2.7, the wrong type: extra
        {"type": "landlord_repairs", "quote": "вартість поліпшень",
         "verdict": None},  # optional, found, no redline: wrong
    ]  # fmt: skip
    got = score(LEASE, flags)
    assert (got["required"], got["found_required"], got["missed"]) == (2, 1, ["2.7"])
    assert [e["type"] for e in got["extra"]] == ["sublease_permitted"]
    assert [(v["clause"], v["right"]) for v in got["verdicts"]] == [
        ("8.4", True),
        ("4.7", False),
    ]


def test_the_summary_counts_failed_checks_apart():
    ok = {
        "lease": "a",
        "ok": True,
        "cost_usd": 0.01,
        **score(
            LEASE,
            [
                {
                    "type": "tenant_break_option",
                    "quote": "з будь-яких підстав",
                    "verdict": "unacceptable",
                }
            ],
        ),
    }
    failed = {"lease": "a", "ok": False, "cost_usd": 0.0, **score(LEASE, [])}
    got = summary([ok, failed])
    assert got["all"]["recall"] == 0.5 and got["all"]["failed"] == 1
    assert got["all"]["required_found"] == "1 of 2"
    assert got["all"]["verdicts_right"] == "1 of 1"
    assert got["by_lease"]["a"]["extra_per_check"] == 0
