"""QoL-17: the screen language of this PC (docs/language-and-units.md#french): GET/PUT /api/ui-language, kept in the
per-user config.json only; never in workspace.json, the share files or the .ics."""
import json


def test_default_is_auto_and_choice_is_kept_in_config_only(env):
    assert env.get("/api/ui-language").json() == {"language": "auto"}
    before = env.folder.joinpath("workspace.json").read_bytes()
    assert env.put("/api/ui-language", {"language": "fr"}).json() == {"language": "fr"}
    assert env.get("/api/ui-language").json() == {"language": "fr"}
    cfg = json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert cfg["ui_language"] == "fr"
    # the plan is untouched, and nothing of the choice is in it
    assert env.folder.joinpath("workspace.json").read_bytes() == before
    assert "ui_language" not in before.decode("utf-8")
    # back to auto removes the key and keeps the others
    env.put("/api/ai-access", {"mode": "read"})
    assert env.put("/api/ui-language", {"language": "auto"}).json() == {"language": "auto"}
    cfg = json.loads((env.state.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert "ui_language" not in cfg and cfg["ai_access"] == "read"


def test_unknown_language_is_refused(env):
    assert env.put("/api/ui-language", {"language": "de"}).status_code == 422
    assert env.get("/api/ui-language").json() == {"language": "auto"}

