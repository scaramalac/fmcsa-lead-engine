from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy_production.sh"


def test_deploy_script_installs_requirements_before_restart():
    text = SCRIPT.read_text(encoding="utf-8")
    git_reset = "git fetch -q origin && git reset -q --hard origin/master"
    pip_install = "venv/bin/pip install -r requirements.txt"
    restart = "sudo systemctl restart fmcsa.service"

    assert git_reset in text
    assert pip_install in text
    assert restart in text

    git_idx = text.index(git_reset)
    pip_idx = text.index(pip_install)
    restart_idx = text.index(restart)

    assert git_idx < pip_idx < restart_idx
