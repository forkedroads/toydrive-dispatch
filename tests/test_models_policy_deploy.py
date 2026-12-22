"""Tests for model personalization, generated OpenShell policy, workspace + InstaBox deploy."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from setup.deploy import (
    DeployError,
    deploy_instabox,
    install_workspace,
    merge_openclaw_config,
)
from setup.models import generate_openclaw_models, normalize_models
from setup.policy import generate_policy, generate_policy_dict
from setup.wizard import normalize_answers, write_setup

REPO_ROOT = Path(__file__).resolve().parents[1]

AUSTIN = {
    "display_name": "Alex Austin",
    "metro": "Austin, TX",
    "state": "TX",
    "home_area": "East Austin, TX",
    "timezone": "America/Chicago",
    "personality": "warm",
    "regions": [
        {"name": "Central Austin", "city": "Austin", "lat": 30.2672, "lng": -97.7431, "radius_m": 20000}
    ],
    "eventbrite_cities": ["Austin"],
    "extra_sources": [{"name": "Austin Toy Drive", "url": "https://example.org/austin-drive"}],
    "models": {"preset": "openrouter", "model_id": "nvidia/nemotron-3.5-lightning:free"},
    "keys": {"openrouter": "sk-or-test-secret"},
    "test_recipient_email": "newcomer@example.com",
}


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #
def test_model_presets_normalize_and_render():
    default = normalize_models({"preset": "default"}, keys={"openrouter": "x", "meta_model": "y"})
    assert default["primary"] == "meta/muse-ember-1.1"
    assert len(default["fallbacks"]) == 4
    assert {ep["host"] for ep in default["inference_endpoints"]} == {
        "api.meta.ai",
        "openrouter.ai",
        "generativelanguage.googleapis.com",
    }
    frag = json.loads(generate_openclaw_models(default))
    assert frag["env"]["OPENROUTER_API_KEY"] == "${OPENROUTER_API_KEY}"
    assert "GEMINI_API_KEY" not in frag["env"]  # only keys the user provided
    assert frag["agents"]["defaults"]["model"]["primary"] == "meta/muse-ember-1.1"
    assert "meta" in frag["models"]["providers"]

    openrouter = normalize_models({"preset": "openrouter", "model_id": "z-ai/glm:free"}, keys={"openrouter": "x"})
    assert openrouter["primary"] == "openrouter/z-ai/glm:free"
    assert openrouter["inference_endpoints"] == [{"host": "openrouter.ai", "port": 443}]

    custom = normalize_models(
        {
            "preset": "openai_compatible",
            "base_url": "https://llm.example.com/v1",
            "model_id": "my-model",
            "name": "My Model",
        },
        keys={"custom_model": "secret"},
    )
    assert custom["primary"] == "custom/my-model"
    assert custom["providers"]["custom"]["apiKey"] == "${CUSTOM_MODEL_API_KEY}"
    assert custom["inference_endpoints"] == [{"host": "llm.example.com", "port": 443}]

    local = normalize_models(
        {"preset": "local", "base_url": "http://host.docker.internal:11434/v1", "model_id": "llama3.1"}
    )
    assert local["primary"] == "local/llama3.1"
    assert "apiKey" not in local["providers"]["local"]
    assert local["inference_endpoints"] == [{"host": "host.docker.internal", "port": 11434}]

    skip = normalize_models({"preset": "skip"})
    assert skip["primary"] == ""
    assert json.loads(generate_openclaw_models(skip)) == {}


def test_model_presets_reject_bad_values():
    with pytest.raises(ValueError, match="preset"):
        normalize_models({"preset": "nope"})
    with pytest.raises(ValueError, match="(?i)base url"):
        normalize_models({"preset": "openai_compatible", "base_url": "not-a-url", "model_id": "m"})
    with pytest.raises(ValueError, match="Model ID"):
        normalize_models({"preset": "openai_compatible", "base_url": "https://x.example/v1", "model_id": ""})
    with pytest.raises(ValueError, match="Model ID"):
        normalize_models({"preset": "openrouter", "model_id": "has space"})


# --------------------------------------------------------------------------- #
# Generated OpenShell policy
# --------------------------------------------------------------------------- #
def test_policy_is_personalized_not_bay_area():
    answers = normalize_answers(AUSTIN)
    text = generate_policy(answers, answers["models"])
    assert "&id" not in text  # no YAML anchors/aliases
    data = yaml.safe_load(text)
    policies = data["network_policies"]
    assert data["version"] == 1
    assert "nonprofit_sources" in policies
    hosts = {e["host"] for e in policies["nonprofit_sources"]["endpoints"]}
    assert hosts == {"example.org"}
    for bay_area in ("www.cityteam.org", "www.glide.org", "www.shfb.org", "www.marinclinic.org"):
        assert bay_area not in text
    msg_hosts = {e["host"] for e in policies["messaging_and_inference"]["endpoints"]}
    assert msg_hosts == {"openrouter.ai"}  # no Telegram/Google because not configured
    assert "optional_scaledown_compression" not in policies
    assert "www.eventbrite.com" in {e["host"] for e in policies["eventbrite_discovery_feed"]["endpoints"]}
    assert "nsv3auess7-dsn.algolia.net" in {e["host"] for e in policies["idealist_volunteer_feed"]["endpoints"]}
    smtp = policies["test_smtp_relay"]["endpoints"][0]
    assert smtp["host"] == "smtp-relay.brevo.com" and smtp["port"] == 2525 and smtp["tls"] == "skip"


def test_policy_reflects_integrations_and_custom_model_hosts():
    answers = normalize_answers(
        {
            **AUSTIN,
            "telegram_user_id": "12345",
            "keys": {"openrouter": "x", "telegram": "t", "scaledown": "s", "smtp_password": "p"},
            "google_calendar_id": "cal@group.calendar.google.com",
            "smtp_host": "smtp.example.org",
            "smtp_port": 587,
            "models": {
                "preset": "openai_compatible",
                "base_url": "https://llm.internal.example:8443/v1",
                "model_id": "my-model",
            },
            "eventbrite_cities": [],
        }
    )
    data = generate_policy_dict(answers, answers["models"])
    policies = data["network_policies"]
    msg_hosts = {e["host"] for e in policies["messaging_and_inference"]["endpoints"]}
    assert {"api.telegram.org", "llm.internal.example", "www.googleapis.com", "oauth2.googleapis.com"} <= msg_hosts
    custom_ep = next(e for e in policies["messaging_and_inference"]["endpoints"] if e["host"] == "llm.internal.example")
    assert custom_ep["port"] == 8443
    assert "optional_scaledown_compression" in policies  # key present
    assert "eventbrite_discovery_feed" not in policies
    smtp = policies["test_smtp_relay"]["endpoints"][0]
    assert smtp["host"] == "smtp.example.org" and smtp["port"] == 587


def test_policy_omits_optional_groups_when_not_configured():
    answers = normalize_answers(
        {
            **AUSTIN,
            "keys": {},
            "test_recipient_email": "",
            "eventbrite_cities": [],
            "extra_sources": [],
            "models": {"preset": "skip"},
        }
    )
    policies = generate_policy_dict(answers, answers["models"])["network_policies"]
    assert set(policies) == {"geocoding", "idealist_volunteer_feed"}


# --------------------------------------------------------------------------- #
# Workspace / plugin install
# --------------------------------------------------------------------------- #
def test_install_workspace_merges_models_and_backs_up(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    assert write_setup(config_dir, {**AUSTIN, "deploy": "local"})["written"]
    home = tmp_path / "home" / ".openclaw"
    home.mkdir(parents=True)
    existing = {"theme": "dark", "agents": {"defaults": {"model": {"primary": "old/model"}}}}
    (home / "openclaw.json").write_text(json.dumps(existing))

    res = install_workspace(config_dir, openclaw_home=home, target="local")
    assert res["ok"] is True
    workspace = home / "workspace"
    for rel in (
        "skills/toydrive/SKILL.md",
        "skills/toydrive/toydrive_cli.py",
        "SOUL.md",
        "IDENTITY.md",
        "config/preferences.yaml",
        "config/regions.yaml",
        "config/sources.yaml",
        "config/openclaw.models.json",
        "db/schema.sql",
    ):
        assert (workspace / rel).is_file(), rel
    merged = json.loads((home / "openclaw.json").read_text())
    assert merged["theme"] == "dark"
    assert merged["agents"]["defaults"]["model"]["primary"] == "openrouter/nvidia/nemotron-3.5-lightning:free"
    assert "sandbox" not in merged["agents"]["defaults"]
    assert "openshell" not in merged.get("plugins", {}).get("entries", {})
    backups = list(home.glob("openclaw.json.bak-*"))
    assert backups and json.loads(backups[0].read_text()) == existing
    assert stat.S_IMODE((home / "openclaw.json").stat().st_mode) == 0o600


def test_install_workspace_instabox_target_adds_sandbox_and_plugin(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    write_setup(config_dir, {**AUSTIN, "deploy": "instabox", "target": "instabox"})
    home = tmp_path / ".openclaw"
    res = install_workspace(config_dir, openclaw_home=home, target="instabox")
    assert res["ok"] is True
    merged = json.loads((home / "openclaw.json").read_text())
    sandbox = merged["agents"]["defaults"]["sandbox"]
    assert sandbox["backend"] == "openshell"
    assert sandbox["docker"]["env"]["TOYDRIVE_DB_PATH"] == "/sandbox/data/toydrive.db"
    assert sandbox["docker"]["env"]["TEST_RECIPIENT_EMAIL"] == "newcomer@example.com"
    # Inference keys stay on the gateway host, never inside the sandbox env.
    assert "OPENROUTER_API_KEY" not in sandbox["docker"]["env"]
    plugin = merged["plugins"]["entries"]["openshell"]
    assert plugin["enabled"] is True
    assert plugin["config"]["from"] == "toydrive-sandbox:latest"
    assert plugin["config"]["policy"] == str((config_dir / "openshell" / "policy.yaml").resolve())


def test_install_workspace_dry_run_writes_nothing(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    write_setup(config_dir, AUSTIN)
    home = tmp_path / ".openclaw"
    res = install_workspace(config_dir, openclaw_home=home, target="local", dry_run=True)
    assert res["dry_run"] is True
    assert any("Would copy" in a for a in res["actions"])
    assert not home.exists()


def test_merge_openclaw_config_deep_merges():
    merged = merge_openclaw_config(
        {"env": {"A": "1"}, "agents": {"defaults": {"model": {"primary": "old"}, "other": 1}}},
        {"env": {"B": "2"}, "agents": {"defaults": {"model": {"primary": "new", "fallbacks": ["f"]}}}},
        sandbox_config={"agents": {"defaults": {"sandbox": {"mode": "all"}}}},
    )
    assert merged["env"] == {"A": "1", "B": "2"}
    assert merged["agents"]["defaults"]["model"] == {"primary": "new", "fallbacks": ["f"]}
    assert merged["agents"]["defaults"]["other"] == 1
    assert merged["agents"]["defaults"]["sandbox"] == {"mode": "all"}


# --------------------------------------------------------------------------- #
# InstaBox deploy (mocked CLI)
# --------------------------------------------------------------------------- #
FAKE_INSTABOX = r'''#!__PYTHON__
import json, os, sys
from pathlib import Path

state = Path(os.environ["FAKE_STATE"])
log = Path(os.environ["FAKE_LOG"])
args = sys.argv[1:]
with log.open("a") as fh:
    fh.write(json.dumps(args) + "\n")

def machine_exists():
    return os.environ.get("FAKE_MACHINE_EXISTS") == "1" or (state / "created").exists()

if args[:1] == ["ls"]:
    if os.environ.get("FAKE_AUTHED", "1") != "1":
        print("not signed in", file=sys.stderr); sys.exit(3)
    machines = [{"name": "toydrive", "id": "m_1", "state": "running"}] if machine_exists() else []
    print(json.dumps(machines)); sys.exit(0)
if args[:1] == ["get"]:
    if not machine_exists():
        print("not found", file=sys.stderr); sys.exit(4)
    print(json.dumps({"name": args[1], "id": "m_1", "state": "running"})); sys.exit(0)
if args[:1] == ["create"]:
    (state / "created").write_text("1"); print("created"); sys.exit(0)
if args[:1] in (["wake"], ["resume"], ["start"]):
    sys.exit(0)
if args[:1] == ["push"]:
    sys.exit(0)
if args[:1] == ["port"] and args[1:2] == ["ls"]:
    if os.environ.get("FAKE_PORT_EXISTS") == "1":
        print(json.dumps([{"port": 8080, "private": True, "tokenUrl": "https://8080-m_1.instabox.test/?_token=ibp_existing"}]))
    else:
        print("[]")
    sys.exit(0)
if args[:1] == ["port"] and args[1:2] == ["publish"]:
    print(json.dumps({"port": 8080, "private": True, "tokenUrl": "https://8080-m_1.instabox.test/?_token=ibp_new"})); sys.exit(0)
if args[:1] == ["exec"]:
    if "--" not in args:
        sys.exit(0)
    cmd = args[args.index("--") + 1:]
    if cmd[:1] == ["bash"] and "OS=" in " ".join(cmd):
        repo = os.environ.get("FAKE_REPO_EXISTS", "0") == "1"
        ts = os.environ.get("FAKE_TAILSCALE_UP", "0") == "1"
        print("OS=Debian 13\nUSER=dev\nHOME=/data/home\nREPO=%s\nENV=%s\nDOCKER=yes\nOPENCLAW=yes\nOPENSHELL=yes\nTAILSCALE=%s\nTAILSCALE_UP=%s\nSUDO=yes" % (
            "yes" if repo else "no", "yes" if repo else "no", "yes" if ts else "no", "yes" if ts else "no"
        ))
        sys.exit(0)
    if cmd[:1] == ["curl"]:
        print('{"status":"ok","db":"connected"}'); sys.exit(0)
    if cmd[:1] == ["python3"] and "--stdin" in args:
        sys.stdin.read(); sys.exit(0)
    sys.exit(0)
sys.exit(0)
'''


def _fake_instabox(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    script = tmp_path / "fake-instabox"
    script.write_text(FAKE_INSTABOX.replace("__PYTHON__", sys.executable))
    script.chmod(0o755)
    log = tmp_path / "instabox.log"
    state = tmp_path / "instabox-state"
    state.mkdir()
    env = {
        **os.environ,
        "TOYDRIVE_INSTABOX_BIN": str(script),
        "FAKE_LOG": str(log),
        "FAKE_STATE": str(state),
    }
    return log, env


def _calls(log: Path) -> list[list[str]]:
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def test_instabox_deploy_dry_run_plan_has_no_mutations(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    write_setup(config_dir, AUSTIN)
    log, env = _fake_instabox(tmp_path)
    env["FAKE_MACHINE_EXISTS"] = "1"
    env["FAKE_REPO_EXISTS"] = "1"
    res = deploy_instabox(config_dir, machine="toydrive", dry_run=True, env=env)
    assert res["ok"] is True and res["dry_run"] is True
    assert res["machine_exists"] is True
    assert any("Push clean repo" in a for a in res["actions"])
    calls = _calls(log)
    flat = [" ".join(c) for c in calls]
    assert any(c.startswith("ls") for c in flat)
    assert any(c.startswith("get toydrive") for c in flat)
    assert not any(c.startswith("create") for c in flat)
    assert not any(c.startswith("push") for c in flat)
    assert not any(c.startswith("port publish") for c in flat)
    assert not any("bootstrap_instabox" in c for c in flat)


def test_instabox_deploy_guides_when_not_authed_in_dry_run(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    write_setup(config_dir, AUSTIN)
    log, env = _fake_instabox(tmp_path)
    env["FAKE_AUTHED"] = "0"
    res = deploy_instabox(config_dir, machine="toydrive", dry_run=True, env=env)
    assert res["dry_run"] is True and res["authed"] is False
    assert any("Sign in to InstaBox" in a for a in res["actions"])
    with pytest.raises(DeployError, match="Not signed in"):
        deploy_instabox(config_dir, machine="toydrive", env=env)


def test_instabox_full_deploy_with_fake_cli(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    write_setup(config_dir, {**AUSTIN, "deploy": "instabox", "target": "instabox"})
    log, env = _fake_instabox(tmp_path)
    env["FAKE_MACHINE_EXISTS"] = "0"
    res = deploy_instabox(config_dir, machine="toydrive", create=True, env=env)
    assert res["ok"] is True
    assert res["machine_created"] is True
    assert res["board_url"] == "https://8080-m_1.instabox.test/?_token=ibp_new"
    assert res["health"] is True
    assert res["reused_tailscale"] is False
    assert any("Tailscale" in s for s in res["manual_steps"])
    assert any("Android" in s for s in res["manual_steps"])
    assert any("PUBLIC_BOARD_URL=https://8080-m_1.instabox.test" in line for line in (config_dir / ".env").read_text().splitlines())

    calls = _calls(log)
    flat = [" ".join(c) for c in calls]
    assert any(c.startswith("create --name toydrive") for c in flat)
    assert any(c.startswith("push toydrive") and "--all" in c for c in flat)
    assert any("bootstrap_instabox.sh" in c for c in flat)
    assert any("setup.deploy" in c and "--install-workspace" in c for c in flat)
    assert any(c.startswith("port publish toydrive 8080 --private") for c in flat)
    assert any("systemctl restart toydrive-web.service" in c for c in flat)


def test_instabox_full_deploy_reuses_existing_machine_port_and_tailscale(tmp_path):
    config_dir = tmp_path.resolve() / "cfg"
    write_setup(config_dir, {**AUSTIN, "deploy": "instabox", "target": "instabox"})
    (config_dir / ".env").write_text(
        (config_dir / ".env").read_text().replace(
            "PUBLIC_BOARD_URL=", "PUBLIC_BOARD_URL=https://8080-m_1.instabox.test/?_token=ibp_existing"
        )
    )
    log, env = _fake_instabox(tmp_path)
    env["FAKE_MACHINE_EXISTS"] = "1"
    env["FAKE_REPO_EXISTS"] = "1"
    env["FAKE_PORT_EXISTS"] = "1"
    env["FAKE_TAILSCALE_UP"] = "1"
    res = deploy_instabox(config_dir, machine="toydrive", create=False, env=env)
    assert res["ok"] is True
    assert res["machine_created"] is False
    assert res["reused_tailscale"] is True
    assert res["board_url"] == "https://8080-m_1.instabox.test/?_token=ibp_existing"
    assert not any("Tailscale (private phone app access)" in s for s in res["manual_steps"])
    flat = [" ".join(c) for c in _calls(log)]
    assert not any(c.startswith("create") for c in flat)
    assert not any(c.startswith("port publish") for c in flat)
    assert any("setup-backups" in c for c in flat)


def test_wizard_cli_workspace_deploy_installs_into_openclaw_home(tmp_path):
    out = tmp_path.resolve() / "out"
    openclaw_home = tmp_path / "openclaw-home"
    answers_file = tmp_path / "answers.json"
    answers_file.write_text(json.dumps({**AUSTIN, "deploy": "workspace"}))
    env = {
        **os.environ,
        "TOYDRIVE_SKIP_DOTENV": "1",
        "NO_COLOR": "1",
        "OPENCLAW_HOME": str(openclaw_home),
    }
    proc = subprocess.run(
        [sys.executable, "-m", "setup.wizard", "--answers", str(answers_file), "--out", str(out), "--plain"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert (openclaw_home / "workspace" / "skills" / "toydrive" / "SKILL.md").is_file()
    assert (openclaw_home / "openclaw.json").is_file()
    merged = json.loads((openclaw_home / "openclaw.json").read_text())
    assert merged["agents"]["defaults"]["model"]["primary"] == "openrouter/nvidia/nemotron-3.5-lightning:free"
    assert "Installed ToyDrive into" in proc.stdout
