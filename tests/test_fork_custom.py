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


def test_desktop_window_maximize_menu_and_custom_about():
    main = (ROOT / "desktop/main.js").read_text(encoding="utf-8")
    preload = (ROOT / "desktop/preload.js").read_text(encoding="utf-8")
    app_js = (ROOT / "src/freehand/web/app.js").read_text(encoding="utf-8")
    assert "maximized: win.isMaximized()" in main
    assert "if (savedState.maximized) win.maximize();" in main
    assert "Service Health & Recovery" not in main
    assert "About Freehand && Local Service" in main
    assert 'ipcMain.handle("app-version"' in main
    assert "win.setProgressBar(" in main
    assert 'webContents.send("update-progress"' in main
    assert "appVersion:" in preload and "onUpdateProgress:" in preload
    assert "formatVersionLabel(" in app_js and "showUpdateProgress(" in app_js


def test_anthropic_cache_points_always_cache_current_turn_tail_within_limit():
    from freehand.runtime import providers

    # Turn 1: single user message gets an explicit breakpoint immediately
    turn1 = [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]
    assert providers.Anthropic.cache_points([], turn1) == [0]

    # Turn 2+: trailing mid-conversation system harness note is skipped back to current tool_result
    turn2 = [
        {"role": "user", "content": [{"type": "text", "text": "hello"}]},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "t", "signature": "s"}, {"type": "tool_use", "id": "1", "name": "bash", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "big output"}]},
        {"role": "system", "content": "[harness] turn 1"},
    ]
    assert providers.Anthropic.cache_points([1], turn2) == [0, 2]

    # Multi-turn: keeps current turn tail + up to 2 prior ends (max 3 explicit + 1 top-level = 4)
    turn5 = list(turn2)
    for idx in range(2, 5):
        turn5.extend([
            {"role": "assistant", "content": [{"type": "tool_use", "id": str(idx), "name": "bash", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(idx), "content": f"out {idx}"}]},
            {"role": "system", "content": f"[harness] turn {idx}"},
        ])
    pts = providers.Anthropic.cache_points([1, 4, 7, 10], turn5)
    assert pts == [5, 8, 11]
    assert len(pts) == providers.CACHE_BREAKPOINTS - 1


def test_fork_sync_workflow_targets_fork_repo_never_upstream():
    wf = (ROOT / ".github/workflows/fork-sync-upstream.yml").read_text(encoding="utf-8")
    assert 'gh issue create --repo "${GITHUB_REPOSITORY}"' in wf
    assert 'gh issue list --repo "${GITHUB_REPOSITORY}"' in wf
    assert 'gh issue comment "$EXISTING_ISSUE" --repo "${GITHUB_REPOSITORY}"' in wf
    assert "gh issue create --title" not in wf
