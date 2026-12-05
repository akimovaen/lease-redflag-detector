from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_compose_passes_every_setting_of_the_template():
    """A setting of .env.example that compose.yaml does not pass would be ignored in
    the containers, silently."""
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    passed = set(compose["x-app"]["environment"])
    template = {
        line.split("=", 1)[0]
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    }
    assert "AGENT_CONFIG" in template
    assert template <= passed, template - passed
