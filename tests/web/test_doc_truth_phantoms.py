"""Living install and Docker docs must not name deleted scripts or fake GitHub orgs."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Strings that used to appear in install/docker docs after the consolidation rename.
# Keep each token as a real past mistake agents still copy.
PHANTOM_STRINGS = (
    "install.sh",
    "install script",
    "compose.yaml",
    "github.com/downstream-dl/downstream",
    "github.com/downstream-dl/mediaexport",
)

PHANTOM_DOCS = (
    REPO_ROOT / "docs/downloader/index.md",
    REPO_ROOT / "docs/downloader/getting-started/installation.md",
    REPO_ROOT / "docs/downloader/getting-started/quickstart.md",
    REPO_ROOT / "docs/downloader/guide/docker.md",
    REPO_ROOT / "docs/downloader/guide/downloading.md",
    REPO_ROOT / "docs/DEPLOYMENT.md",
    REPO_ROOT / "CONTRIBUTING.md",
    REPO_ROOT / "README.md",
    REPO_ROOT / "downstream/downloader/commands/setup.py",
)


def test_living_docs_omit_phantom_install_and_compose_paths() -> None:
    hits: list[str] = []
    for doc in PHANTOM_DOCS:
        text = doc.read_text(encoding="utf-8")
        rel = doc.relative_to(REPO_ROOT).as_posix()
        for phantom in PHANTOM_STRINGS:
            if phantom in text:
                hits.append(f"{rel}: {phantom}")
    assert hits == [], "living docs still name deleted scripts or fake GitHub orgs: " + "; ".join(hits)


def test_repo_ships_docker_compose_yml_not_compose_yaml() -> None:
    assert (REPO_ROOT / "docker-compose.yml").is_file()
    assert not (REPO_ROOT / "compose.yaml").exists()
    assert not (REPO_ROOT / "install.sh").exists()
