"""Pruebas unitarias del radar de actualizaciones de Basalt y modelos compatibles."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.updates_radar import (
    classify_model_fit,
    get_updates_radar,
    parse_version_tuple,
)


def test_parse_version_tuple() -> None:
    assert parse_version_tuple("v0.8.0") == (0, 8, 0)
    assert parse_version_tuple("0.8.1") == (0, 8, 1)
    assert parse_version_tuple("basalt v1.2.10 (windows)") == (1, 2, 10)
    assert parse_version_tuple(None) is None
    assert parse_version_tuple("unknown") is None


def test_classify_model_fit_rtx5070ti_64gb() -> None:
    # 16 GB VRAM (16303 MiB) + 61.6 GB RAM usable
    fit, _ = classify_model_fit("jesdga/Qwen4-35B-A3B-Basalt", 32.0, vram_total_mib=16303, ram_total_gb=61.6)
    assert fit == "compatible"

    fit_small, _ = classify_model_fit("jesdga/Inkling-2-Mini-Basalt", 18.3, vram_total_mib=16303, ram_total_gb=61.6)
    assert fit_small == "compatible"

    fit_dense, _ = classify_model_fit("jesdga/Qwen3.8-27B-Basalt", 19.7, vram_total_mib=16303, ram_total_gb=61.6)
    assert fit_dense == "too_large"

    fit_muse_16gb, label_muse = classify_model_fit(
        "jesdga/Muse-Glimmer-1.5-Basalt", 17.98, vram_total_mib=16303, ram_total_gb=61.6
    )
    assert fit_muse_16gb == "too_large"
    assert "sin offload MoE" in label_muse

    fit_muse_32gb, _ = classify_model_fit(
        "jesdga/Muse-Glimmer-1.5-Basalt", 17.98, vram_total_mib=32768, ram_total_gb=64.0
    )
    assert fit_muse_32gb == "compatible"

    fit_huge, _ = classify_model_fit("jesdga/DeepSeek-V4.1-Flash-1214-Basalt", 206.7, vram_total_mib=16303, ram_total_gb=61.6)
    assert fit_huge == "too_large"


def test_detect_installed_basalt_prefers_semver_0_10_over_0_9(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.updates_radar import detect_installed_basalt

    tools_basalt = tmp_path / "tools" / "basalt"
    for name in ("basalt-v0.9.0-windows-x64", "basalt-v0.10.0-windows-x64"):
        bin_dir = tools_basalt / name / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "basalt.exe").write_bytes(b"")

    monkeypatch.delenv("BASALT_DIR", raising=False)
    monkeypatch.setattr("app.updates_radar.subprocess.check_output", lambda *a, **kw: (_ for _ in ()).throw(OSError()))
    # Aislar C:\basalt real de la maquina durante la prueba
    orig_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path,
        "is_dir",
        lambda self: False if str(self).lower() == r"c:\basalt" else orig_is_dir(self),
    )

    info = detect_installed_basalt(tmp_path)
    assert info["installed"] is True
    assert info["version"] == "v0.10.0"
    assert "basalt-v0.10.0-windows-x64" in str(info["path"])


@pytest.mark.asyncio
async def test_get_updates_radar_detects_update_and_caches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models_dir = tmp_path / "models"
    (models_dir / "basalt").mkdir(parents=True)
    (models_dir / "basalt" / "Qwen4-35B-A3B-NVFP4.basalt").write_bytes(b"x")

    monkeypatch.setattr(
        "app.updates_radar.detect_installed_basalt",
        lambda _root: {"installed": True, "version": "v0.8.0", "path": r"C:\basalt\basalt-v0.8.0-windows-x64"},
    )
    monkeypatch.setattr(
        "app.updates_radar.query_gpu_vram_realtime",
        lambda: {"gpu_available": True, "vram_total_mib": 16303, "vram_used_mib": 2000, "vram_free_mib": 14303},
    )

    net_calls = {"count": 0}

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_MockAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, **kwargs: Any) -> httpx.Response:
            net_calls["count"] += 1
            if "api.github.com" in url:
                return httpx.Response(
                    200,
                    json={
                        "tag_name": "v0.8.1",
                        "name": "Basalt v0.8.1",
                        "published_at": "2026-12-20T00:00:00Z",
                        "html_url": "https://github.com/jesdga95/basalt/releases/tag/v0.8.1",
                    },
                )
            if "author=jesdga" in url:
                return httpx.Response(
                    200,
                    json=[
                        {"id": "jesdga/Qwen4-35B-A3B-Basalt", "lastModified": "2026-12-15T00:00:00Z"},
                        {"id": "jesdga/Inkling-2-Mini-Basalt", "lastModified": "2026-12-15T00:00:00Z"},
                    ],
                )
            if "Qwen4-35B-A3B-Basalt/tree/main" in url:
                return httpx.Response(
                    200,
                    json=[{"path": "Qwen4-35B-A3B-NVFP4.basalt", "size": int(32.0 * (1024**3))}],
                )
            if "Inkling-2-Mini-Basalt/tree/main" in url:
                return httpx.Response(
                    200,
                    json=[{"path": "Inkling-2-Mini-NVFP4.basalt", "size": int(18.3 * (1024**3))}],
                )
            if "author=Qwen" in url:
                return httpx.Response(
                    200,
                    json=[
                        {"id": "Qwen/Qwen4-35B-A3B"},
                        {"id": "Qwen/Qwen4.5-35B-A3B"},
                        {"id": "Qwen/Qwen4.5-35B-A3B-FP8"},
                    ],
                )
            return httpx.Response(404)

    monkeypatch.setattr("app.updates_radar.httpx.AsyncClient", _MockAsyncClient)

    res = await get_updates_radar(repo_root=tmp_path, models_dir=models_dir, force=True)
    assert res["from_cache"] is False
    assert res["basalt"]["update_available"] is True
    assert res["basalt"]["latest_version"] == "v0.8.1"
    assert len(res["models"]) == 2
    q4 = next(m for m in res["models"] if m["name"] == "Qwen4-35B-A3B")
    assert q4["installed"] is True
    assert q4["fit"] == "compatible"
    assert res["summary"]["compatible_uninstalled_count"] == 1
    assert res["summary"]["qwen_new_gen_count"] == 1
    assert res["summary"]["has_alert"] is True
    calls_after_first = net_calls["count"]

    # Segunda llamada dentro de 24h debe usar cache sin tocar red
    res_cached = await get_updates_radar(repo_root=tmp_path, models_dir=models_dir, force=False)
    assert res_cached["from_cache"] is True
    assert net_calls["count"] == calls_after_first
