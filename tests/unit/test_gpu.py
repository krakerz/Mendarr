import logging
import os

import pytest

from mendarr.worker import gpu


@pytest.fixture(autouse=True)
def _fresh_detect():
    gpu.detect.cache_clear()
    yield
    gpu.detect.cache_clear()


def _node(tmp_path):
    node = tmp_path / "renderD128"
    node.touch()
    return node


def test_auto_with_node(tmp_path):
    _node(tmp_path)
    state = gpu.detect("auto", str(tmp_path))
    assert state.active and state.device.endswith("renderD128")


@pytest.mark.parametrize("sub", ["", "missing"])
def test_auto_without_node(tmp_path, sub):
    state = gpu.detect("auto", str(tmp_path / sub))
    assert not state.active and state.device == ""


def test_off_with_node(tmp_path):
    _node(tmp_path)
    assert gpu.detect("off", str(tmp_path)) == gpu.GpuState("off", False)


def test_on_without_node_warns(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger=gpu.__name__):
        state = gpu.detect("on", str(tmp_path))
    assert state.active and state.device == ""
    assert "MENDARR_GPU=on" in caplog.text


def test_inaccessible_node_names_the_group(tmp_path, monkeypatch, caplog):
    node = _node(tmp_path)
    monkeypatch.setattr(gpu.os, "access", lambda *a: False)
    with caplog.at_level(logging.WARNING, logger=gpu.__name__):
        state = gpu.detect("auto", str(tmp_path))
    assert not state.active and state.device == ""
    assert f'group_add: ["{os.stat(node).st_gid}"]' in caplog.text


def test_renderer_is_stripped_and_cut(monkeypatch):
    monkeypatch.setattr(gpu, "_renderer", "")
    gpu.note_renderer(" x ")
    assert gpu.renderer() == "x"
    gpu.note_renderer("y" * 500)
    assert gpu.renderer() == "y" * 200
