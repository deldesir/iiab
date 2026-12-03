"""The gateway role's promises about a shop's line, read from its task files and defaults."""
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles" / "ai-gateway"


def test_the_shop_bridge_user_is_made_without_a_webhook_unless_one_is_named():
    install = yaml.safe_load((ROLE / "tasks" / "install.yml").read_text())
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    make = next(t for t in install if t.get("ansible.builtin.uri", {}).get("method") == "POST"
                and "token" in t["ansible.builtin.uri"].get("body", {}))
    body = make["ansible.builtin.uri"]["body"]
    # the webhook comes from the variable, and the variable is empty by default: the flow engine's claim sets it (D-032)
    assert body["webhook"] == "{{ ai_gateway_bridge_webhook }}"
    assert defaults["ai_gateway_bridge_webhook"] == ""
    assert "/v1/bridge/wuzapi" not in str(body)
    # the user is still the shop's line: its name and token, made once
    assert body["name"] == "{{ ai_gateway_retail_line_name }}" and body["token"] == "{{ ai_gateway_wuzapi_token }}"
    conditions = " ".join(make["when"])
    assert "ai_gateway_profile == 'retail'" in conditions and "ai_gateway_retail_line_name not in" in conditions
