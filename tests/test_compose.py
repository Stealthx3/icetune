# SPDX-License-Identifier: GPL-3.0-or-later
"""The isolation test proves something about the runner only if it runs it as the reference set-up does."""
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]


def services(path):
    return yaml.safe_load((ROOT / path).read_text())["services"]


def test_the_isolation_test_runs_the_runner_as_it_ships():
    ours, tested = services("compose.yaml")["runner"], services("tests/isolation/compose.yaml")["runner"]
    tested["environment"] = {k: v for k, v in tested["environment"].items() if not k.startswith("PYTHON")}
    tested["volumes"] = [v for v in tested["volumes"] if not v.endswith(":/work:ro")]
    for only_there in ("image", "working_dir"):
        del tested[only_there]
    for only_here in ("image", "restart"):
        del ours[only_here]
    assert ours == tested


def test_both_containers_are_closed():
    for name, service in services("compose.yaml").items():
        assert service["read_only"] and service["cap_drop"] == ["ALL"], name
        assert service["security_opt"] == ["no-new-privileges:true"], name
        assert "user" not in service or name == "runner"
    api, panel = services("compose.yaml")["icetune"]["ports"]
    assert api.startswith("127.0.0.1:") and panel.startswith("${ICETUNE_ADMIN_ADDRESS:-127.0.0.1}:")
