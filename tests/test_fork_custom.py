"""Unit tests for fork customizations (gateway cache, live filter, Windows release helper, workflows)."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from freehand import ui

ROOT = Path(__file__).resolve().parents[1]


def test_gateway_saved_models_intersect_with_live_v1_models(monkeypatch):
    cfg = {
        "provider": "openai-responses",
        "gateway": {"api_base": "http://gateway.test/v1", "api_key_env": "K"},
    }
    monkeypatch.setattr(ui.connections, "saved_models", lambda _c: ["a", "b", "c"])
    monkeypatch.setattr(ui, "models_now", lambda _c: ["b", "d"])
    assert ui.offered_models(cfg) == ["b"]

    monkeypatch.setattr(ui, "models_now", lambda _c: (_ for _ in ()).throw(RuntimeError("offline")))
    assert ui.offered_models(cfg) == ["a", "b", "c"]


def test_gateway_models_cache_refreshes_synchronously_after_short_ttl(monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(ui, "_fetch_models", lambda _c: calls.append(1) or [f"m{len(calls)}"])
    cfg = {"provider": "openai-responses", "gateway": {"api_base": "http://gw.test/v1", "api_key_env": "K"}}

    assert ui.models_now(cfg) == ["m1"]
    assert ui.models_now(cfg) == ["m1"]
    assert len(calls) == 1

    # Expire beyond gateway TTL (30s) but well below default 600s
    ui._models_seen[ui.models_key(cfg)] = (time.time() - ui.GATEWAY_MODELS_FRESH_S - 1, ["m1"])
    assert ui.models_now(cfg) == ["m2"]
    assert len(calls) == 2

    # Transient failure falls back to last known list
    ui._models_seen[ui.models_key(cfg)] = (time.time() - ui.GATEWAY_MODELS_FRESH_S - 1, ["m2"])
    monkeypatch.setattr(ui, "_fetch_models", lambda _c: (_ for _ in ()).throw(RuntimeError("timeout")))
    assert ui.models_now(cfg) == ["m2"]


def test_fork_windows_packaging_and_release_helper():
    pkg = json.loads((ROOT / "desktop/package.json").read_text(encoding="utf-8"))
    assert pkg["build"]["nsis"]["perMachine"] is True
    assert pkg["build"]["nsis"]["artifactName"] == "Freehand-Setup-${version}.${ext}"
    assert "publish" not in pkg["build"]["win"]
    assert pkg["build"]["publish"][0]["owner"] == "JunchengDong0421"
    assert pkg["build"]["publish"][0]["repo"] == "FreeHand"

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    script = (
        "const assert = require('node:assert/strict');"
        "const { resolveVersion } = require('./desktop/scripts/fork-release-windows');"
        "assert.equal(resolveVersion({ baseVersion: '0.1.6', runNumber: 1, existingTags: [] }), '0.1.6-custom.1');"
        "assert.equal(resolveVersion({ baseVersion: '0.1.6', runNumber: 1, existingTags: ['v0.1.6-custom.1'] }), '0.1.6-custom.2');"
        "assert.equal(resolveVersion({ baseVersion: '0.1.7', runNumber: 2, existingTags: ['v0.1.6-custom.9'] }), '0.1.7-custom.2');"
    )
    res = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, res.stdout + res.stderr
