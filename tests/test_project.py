from agentsync.config import default_projects_dir
from agentsync.project import project_for_cwd


def test_project_names(tmp_path):
    home = tmp_path; repo = home / "p" / "pet" / "agentsync"; (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    assert project_for_cwd(str(repo / "src"), "claude", home) == "~/p/pet/agentsync"   # git root, no projects dir
    assert project_for_cwd(str(home / "dotfiles"), "claude", home) == "~/dotfiles"     # no repo
    assert project_for_cwd(str(home / "Library/Application Support/Claude/scratch-workspaces/a/b"), "claude", home) == "Claude scratch"
    assert project_for_cwd("/any/where", "kimi", home) == "Kimi"
    assert project_for_cwd(None, "pi", home) == "(unknown)"
    assert project_for_cwd("/opt/x", "pi", home) == "/opt/x"


def test_project_names_relative_to_projects_dir(tmp_path):
    home = tmp_path; projects = home / "p"; repo = projects / "pet" / "agentsync"; (repo / ".git").mkdir(parents=True)
    assert project_for_cwd(str(repo), "claude", home, projects) == "pet/agentsync"
    assert project_for_cwd(str(projects), "claude", home, projects) == "~/p"
    assert project_for_cwd(str(home / "dotfiles"), "claude", home, projects) == "~/dotfiles"


def test_projects_dir_from_env(monkeypatch):
    monkeypatch.delenv("AGENTSYNC_PROJECTS_DIR", raising=False)
    assert default_projects_dir() is None
    monkeypatch.setenv("AGENTSYNC_PROJECTS_DIR", "~/code")
    assert str(default_projects_dir()).endswith("/code") and "~" not in str(default_projects_dir())
