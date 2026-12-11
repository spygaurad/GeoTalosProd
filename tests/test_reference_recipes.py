"""The recipes' fetch step: pinned files only, and nothing half downloaded is kept."""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "reference_layers" / "recipes"))
import common  # noqa: E402


@pytest.fixture()
def entry(tmp_path, monkeypatch):
    server = tmp_path / "server"
    server.mkdir()
    (server / "a.zip").write_bytes(b"pinned")
    monkeypatch.setattr(common, "SRC", tmp_path / "src")
    return {"source": {"download": server.as_uri() + "/", "sha256": {"x/a.zip": hashlib.sha256(b"pinned").hexdigest()}}}


def test_missing_file_is_downloaded(entry):
    common.fetch("x", entry)

    assert (common.SRC / "x/a.zip").read_bytes() == b"pinned"


def test_changed_download_is_refused(entry):
    entry["source"]["sha256"]["x/a.zip"] = "0" * 64

    with pytest.raises(SystemExit, match="the manifest pins"):
        common.fetch("x", entry)
    assert not (common.SRC / "x/a.zip").exists()


def test_snapshot_only_source_says_so(entry):
    del entry["source"]["download"]

    with pytest.raises(SystemExit, match="put the saved snapshot"):
        common.fetch("x", entry)


def test_changed_local_file_is_refused(entry):
    common.fetch("x", entry)
    (common.SRC / "x/a.zip").write_bytes(b"edited")

    with pytest.raises(SystemExit, match="the manifest pins"):
        common.fetch("x", entry)
