"""Tests for CLI commands and Phase 0 probe in dry-run mode."""

import json

from sp_assistant.cli import main


def test_cli_probe_plan_sim_and_run_json(capsys):
    assert main(["probe", "--dry-run", "--no-save", "--json"]) == 0
    probe_out = json.loads(capsys.readouterr().out)
    assert probe_out["window_found"] is True
    assert probe_out["is_native_1080p"] is True

    assert main(["plan", "--json"]) == 0
    plan_out = json.loads(capsys.readouterr().out)
    assert plan_out["total_stamina"] > 0

    assert main(["combat-sim", "--team", "burst_cinderella", "--seconds", "10", "--json"]) == 0
    sim_out = json.loads(capsys.readouterr().out)
    assert sim_out["team_id"] == "burst_cinderella"
    assert sim_out["total_inputs"] > 5

    assert main(["run", "one_dragon", "--dry-run", "--json"]) == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out["status"] == "success"
    assert len(run_out["results"]) == 5
