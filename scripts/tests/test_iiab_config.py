"""The box's config tool (roles/ai-gateway/files/iiab-config) against a scratch settings file:
the check names what the rendered template and the file on disk disagree on."""
import importlib.machinery
import importlib.util
from argparse import Namespace
from pathlib import Path

import pytest

jinja2 = pytest.importorskip("jinja2")   # the tool renders with Jinja; the CI venv has it through ansible-lint

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "roles" / "ai-gateway" / "files" / "iiab-config"

# A shop's box: the retail preset's choices that the gateway's template reads, without the installer's
# placeholders. The lookups stay as written: the tool leaves what only the play can compute as it is.
LOCAL_VARS = """\
ai_gateway_install: True
ai_gateway_enabled: True
ai_gateway_profile: retail
ai_gateway_postgres_uri: ""
ai_gateway_default_persona: shop
ai_gateway_admin_phone: ""
ai_gateway_authorized_users: ""
ai_gateway_jobs: {}
ai_gateway_retail_line_name: "A shop"
ai_gateway_api_key: "k"
ai_gateway_wuzapi_token: "t"
rivebot_gateway_internal_key: "i"
rapidpro_install: True
rapidpro_enabled: True
rapidpro_retail_line: True
wuzapi_install: True
wuzapi_enabled: True
wuzapi_admintoken: "a"
"""


@pytest.fixture
def tool(tmp_path, monkeypatch):
    """The tool loaded as a module, its three layers pointed at the repository's roles and a scratch box."""
    monkeypatch.setenv("IIAB_ROLES", str(REPO / "roles"))
    monkeypatch.setenv("IIAB_LOCAL_VARS", str(tmp_path / "local_vars.yml"))
    monkeypatch.setenv("IIAB_RUNTIME_SETTINGS", str(tmp_path / "settings.json"))
    (tmp_path / "local_vars.yml").write_text(LOCAL_VARS)
    loader = importlib.machinery.SourceFileLoader("iiab_config", str(TOOL))
    spec = importlib.util.spec_from_loader("iiab_config", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.SERVICES["ai-gateway"]["env"] = str(tmp_path / ".env")
    mod.SERVICES["ai-gateway"]["local"] = str(tmp_path / ".env.local")
    return mod


def _check(tool, capsys):
    with pytest.raises(SystemExit) as e:
        tool.cmd_check(Namespace(role="ai-gateway"))
    return e.value.code, capsys.readouterr().out


def test_a_file_that_matches_the_render_has_nothing_to_fix(tool, capsys):
    rendered = tool.render_env("ai-gateway")
    Path(tool.SERVICES["ai-gateway"]["env"]).write_text(rendered)
    code, out = _check(tool, capsys)
    assert code == 0 and "ok: nothing to fix" in out, out


def test_a_variable_the_template_no_longer_writes_is_named(tool, capsys):
    rendered = tool.render_env("ai-gateway")
    env = Path(tool.SERVICES["ai-gateway"]["env"])
    env.write_text(rendered + "RETIRED_PROXY_URL=http://localhost:4000/v1\nRETIRED_PROXY_KEY=x\n")
    code, out = _check(tool, capsys)
    assert code == 1
    line = next(l for l in out.splitlines() if "no longer writes" in l)
    assert "2 variable(s)" in line and "RETIRED_PROXY_URL" in line and "RETIRED_PROXY_KEY" in line
    assert "iiab-config apply ai-gateway" in line
    # the value is not printed: a retired line may still hold a secret
    assert "localhost:4000" not in out
    # and a variable the hand-written override file adds is not drift of the rendered file
    Path(tool.SERVICES["ai-gateway"]["local"]).write_text("GATEWAY_INTERNAL_KEY=override\n")
    env.write_text(rendered)
    code, out = _check(tool, capsys)
    assert code == 0, out


def test_a_value_the_vars_changed_is_named_with_the_apply_to_run(tool, capsys):
    rendered = tool.render_env("ai-gateway")
    env = Path(tool.SERVICES["ai-gateway"]["env"])
    env.write_text(rendered.replace("GATEWAY_PROFILE=retail", "GATEWAY_PROFILE=full"))
    code, out = _check(tool, capsys)
    assert code == 1 and "GATEWAY_PROFILE in .env is not what the vars say (full vs retail); iiab-config apply ai-gateway" in out


def _rendered_vars(tool, extra=""):
    local = Path(tool.LOCAL_VARS)
    local.write_text(LOCAL_VARS + extra)
    return tool.parse_env_text(tool.render_env("ai-gateway"))


def test_a_box_without_a_key_names_no_provider_and_no_endpoint(tool):
    env = _rendered_vars(tool)
    assert env["GATEWAY_PROFILE"] == "retail"
    for retired in ("HERMES_PROVIDER", "OPENAI_API_BASE", "OPENAI_API_KEY", "LITELLM_BASE_URL",
                    "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        assert retired not in env, retired
    assert "localhost:4000" not in tool.render_env("ai-gateway")


def test_a_key_in_local_vars_adds_the_model_and_its_provider(tool):
    env = _rendered_vars(tool, 'ai_gateway_anthropic_api_key: "sk-test"\n')
    assert env["HERMES_PROVIDER"] == "anthropic" and env["ANTHROPIC_API_KEY"] == "sk-test"
    assert "OPENAI_API_BASE" not in env


def test_an_endpoint_named_on_purpose_is_rendered_with_its_key(tool):
    env = _rendered_vars(tool, 'ai_gateway_openai_api_base: "http://models.example.test:8000"\nai_gateway_openai_api_key: "k"\n')
    assert env["OPENAI_API_BASE"] == "http://models.example.test:8000" and env["OPENAI_API_KEY"] == "k"
    assert env["LITELLM_BASE_URL"] == "http://models.example.test:8000/v1"
    assert "HERMES_PROVIDER" not in env
