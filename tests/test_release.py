"""Gate tests: release hygiene. One version everywhere, a CHANGELOG entry for it, no weights in git."""
import re
import subprocess
from pathlib import Path

import pytest

from semaje_tts import __version__

ROOT = Path(__file__).resolve().parents[1]
WEIGHTS = (".onnx", ".pt", ".pth", ".ckpt", ".safetensors", ".bin", ".parquet", ".wav", ".mp3")


def test_version_is_semver_and_matches_pyproject():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    # regex, not tomllib: the service supports Python 3.10
    match = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.MULTILINE)
    assert match and match.group(1) == __version__


def test_changelog_has_an_entry_for_this_version():
    assert re.search(rf"^## \[{re.escape(__version__)}\]", (ROOT / "CHANGELOG.md").read_text(), re.MULTILINE)


def test_no_model_weights_or_audio_tracked_in_git():
    try:
        files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    tracked = [f for f in files.splitlines() if f.lower().endswith(WEIGHTS)]
    assert tracked == [], f"weights/audio must be downloaded at runtime, not committed: {tracked}"


def test_gitignore_and_dockerignore_block_weights():
    assert "*.onnx" in (ROOT / ".gitignore").read_text()  # gitignore patterns match at any depth
    docker = (ROOT / ".dockerignore").read_text().split()
    for ext in ("onnx", "ckpt", "safetensors", "pt", "bin"):  # dockerignore needs **/ to match nested files
        assert f"**/*.{ext}" in docker, ext


def test_dockerfile_declares_oci_labels_and_runs_as_non_root():
    text = (ROOT / "Dockerfile").read_text()
    for label in ("org.opencontainers.image.source", "org.opencontainers.image.title",
                  "org.opencontainers.image.version"):
        assert label in text
    assert re.search(r"^USER semaje$", text, re.MULTILINE)

