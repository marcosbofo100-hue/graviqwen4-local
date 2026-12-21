"""Radar de actualizaciones de Basalt (GitHub) y nuevos modelos compatibles (Hugging Face).

Consulta periodicamente (cache 24 h en disco, o bajo demanda con `force=True`):
1. Ultimo release de `jesdga95/basalt` comparado contra el `basalt.exe` instalado.
2. Paquetes `.basalt` publicados por `jesdga` en Hugging Face, clasificados por
   compatibilidad real con la VRAM y RAM detectadas del equipo.
3. Nuevos lanzamientos upstream de `Qwen` (p. ej. Qwen4.5 / Qwen5) para avisar
   cuando salga una nueva generacion.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import psutil

from .gpu_yield import query_gpu_vram_realtime

CACHE_TTL_S = 86400.0  # 24 horas
GITHUB_LATEST_URL = "https://api.github.com/repos/jesdga95/basalt/releases/latest"
HF_JESDGA_URL = "https://huggingface.co/api/models?author=jesdga&sort=lastModified&direction=-1&limit=20"
HF_QWEN_URL = "https://huggingface.co/api/models?author=Qwen&sort=lastModified&direction=-1&limit=30"

_SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_DENSE_ONLY_HINTS = ("qwen3.8-27b", "gemma-4-31b", "qwen3.6-35b-a3b", "muse-glimmer", "museglimmer")
_QWEN_NEW_GEN_RE = re.compile(r"^Qwen/Qwen(?:4\.5|4\.[1-9]|5(?:\.\d+)?|4-(?!35B-A3B\b))", re.IGNORECASE)


def parse_version_tuple(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    m = _SEMVER_RE.search(str(raw))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def detect_installed_basalt(repo_root: Path) -> dict[str, Any]:
    """Localiza `basalt.exe` instalado y obtiene su version actual."""
    candidates: list[Path] = []
    env_dir = os.environ.get("BASALT_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    for base in (Path(r"C:\basalt"), repo_root / "tools" / "basalt"):
        if base.is_dir():
            candidates.append(base)
            try:
                for sub in sorted(
                    base.iterdir(),
                    key=lambda p: (parse_version_tuple(p.name) or (-1, -1, -1), p.name),
                    reverse=True,
                ):
                    if sub.is_dir():
                        candidates.append(sub)
            except OSError:
                pass

    chosen_dir: Path | None = None
    for cand in candidates:
        exe = cand / "bin" / "basalt.exe"
        if exe.is_file():
            chosen_dir = cand
            break

    if chosen_dir is None:
        return {"installed": False, "version": None, "path": None}

    version: str | None = None
    exe = chosen_dir / "bin" / "basalt.exe"
    try:
        out = subprocess.check_output(
            [str(exe), "--version"],
            text=True,
            timeout=5.0,
            stderr=subprocess.STDOUT,
            creationflags=0x08000000 if os.name == "nt" else 0,
        ).strip()
        if out:
            version = out.splitlines()[0].strip()
    except (OSError, subprocess.SubprocessError):
        pass

    if not version:
        m = _SEMVER_RE.search(chosen_dir.name)
        if m:
            version = f"v{m.group(1)}.{m.group(2)}.{m.group(3)}"

    return {"installed": True, "version": version, "path": str(chosen_dir)}


def list_local_basalt_filenames(models_dir: Path) -> set[str]:
    names: set[str] = set()
    if not models_dir.is_dir():
        return names
    for folder in (models_dir / "basalt", models_dir):
        if not folder.is_dir():
            continue
        try:
            for item in folder.iterdir():
                if item.is_file() and item.name.lower().endswith(".basalt"):
                    names.add(item.name.lower())
        except OSError:
            pass
    return names


def classify_model_fit(
    repo_id: str,
    min_size_gb: float | None,
    *,
    vram_total_mib: int,
    ram_total_gb: float,
) -> tuple[str, str]:
    """Clasifica si un pack `.basalt` cabe en la VRAM + RAM del equipo."""
    if min_size_gb is None or min_size_gb <= 0:
        return "unknown", "Sin archivo .basalt medido"
    vram_gb = vram_total_mib / 1024.0 if vram_total_mib > 0 else 0.0
    low = repo_id.lower()

    if any(h in low for h in _DENSE_ONLY_HINTS):
        if vram_gb > 0 and min_size_gb <= vram_gb - 1.5:
            return "compatible", "Cabe completo en VRAM"
        return "too_large", f"Requiere ~{min_size_gb:.0f} GB de VRAM (sin offload MoE)"

    if vram_gb > 0 and min_size_gb <= vram_gb - 1.5:
        return "compatible", "Cabe 100% en VRAM"

    usable_moe_gb = ram_total_gb * 0.55 + vram_gb * 0.65
    tight_moe_gb = ram_total_gb * 0.70 + vram_gb * 0.75
    if min_size_gb <= usable_moe_gb:
        return "compatible", "Compatible (VRAM + RAM)"
    if min_size_gb <= tight_moe_gb:
        return "tight", "Justo de RAM/VRAM"
    return "too_large", f"Requiere mas RAM/VRAM ({min_size_gb:.1f} GB)"


def _read_cache(cache_path: Path) -> dict[str, Any] | None:
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("checked_at"), (int, float)):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return None


def _write_cache(cache_path: Path, data: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache_path)
    except OSError:
        pass


async def _fetch_repo_basalt_files(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    repo_id: str,
) -> list[dict[str, Any]]:
    url = f"https://huggingface.co/api/models/{repo_id}/tree/main"
    async with sem:
        try:
            r = await client.get(url, timeout=6.0)
            if r.status_code != 200:
                return []
            items = r.json()
            if not isinstance(items, list):
                return []
            files: list[dict[str, Any]] = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                path = str(it.get("path") or "")
                size = int(it.get("size") or 0)
                if path.lower().endswith(".basalt") and size > 0:
                    files.append(
                        {
                            "name": Path(path).name,
                            "size_gb": round(size / (1024**3), 2),
                            "size_bytes": size,
                        }
                    )
            files.sort(key=lambda f: f["size_bytes"])
            return files
        except (httpx.HTTPError, ValueError):
            return []


async def get_updates_radar(
    *,
    repo_root: Path,
    models_dir: Path,
    force: bool = False,
) -> dict[str, Any]:
    """Devuelve estado de actualizaciones de Basalt y radar de modelos compatibles."""
    cache_path = repo_root / "data" / "updates_radar_cache.json"
    installed_info = await asyncio.to_thread(detect_installed_basalt, repo_root)
    local_files = await asyncio.to_thread(list_local_basalt_filenames, models_dir)

    cached = _read_cache(cache_path)
    if not force and cached is not None:
        age = time.time() - float(cached.get("checked_at") or 0.0)
        if age < CACHE_TTL_S:
            # Refrescar campos locales (si el usuario ya instalo/actualizo hoy) sin ir a la red.
            result = json.loads(json.dumps(cached))
            result["from_cache"] = True
            _refresh_local_flags(result, installed_info, local_files)
            return result

    vram_snap = await asyncio.to_thread(query_gpu_vram_realtime)
    vram_total_mib = int(vram_snap.get("vram_total_mib") or 0)
    ram_total_gb = round(psutil.virtual_memory().total / (1024**3), 1)
    hardware = {
        "vram_total_mib": vram_total_mib,
        "vram_total_gb": round(vram_total_mib / 1024.0, 1) if vram_total_mib else 0.0,
        "ram_total_gb": ram_total_gb,
    }

    errors: list[str] = []
    basalt_info: dict[str, Any] = {
        **installed_info,
        "latest_version": None,
        "published_at": None,
        "release_url": "https://github.com/jesdga95/basalt/releases",
        "release_name": None,
        "update_available": False,
    }
    models_list: list[dict[str, Any]] = []
    qwen_upstream: list[dict[str, Any]] = []

    headers = {"User-Agent": "graviqwen4-local-radar/1.0", "Accept": "application/json"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=8.0) as client:
        # 1. GitHub latest release de Basalt
        try:
            r_gh = await client.get(GITHUB_LATEST_URL)
            if r_gh.status_code == 200:
                gh = r_gh.json()
                basalt_info["latest_version"] = gh.get("tag_name")
                basalt_info["published_at"] = gh.get("published_at")
                basalt_info["release_url"] = gh.get("html_url") or basalt_info["release_url"]
                basalt_info["release_name"] = gh.get("name") or gh.get("tag_name")
            else:
                errors.append(f"GitHub Basalt HTTP {r_gh.status_code}")
        except (httpx.HTTPError, ValueError) as exc:
            errors.append(f"GitHub Basalt: {type(exc).__name__}")

        # 2. Repos .basalt de jesdga en Hugging Face
        try:
            r_hf = await client.get(HF_JESDGA_URL)
            if r_hf.status_code == 200:
                repos = [
                    it
                    for it in r_hf.json()
                    if isinstance(it, dict) and str(it.get("id") or "").lower().endswith("-basalt")
                ][:14]
                sem = asyncio.Semaphore(6)
                files_lists = await asyncio.gather(
                    *(_fetch_repo_basalt_files(client, sem, str(it["id"])) for it in repos)
                )
                for it, files in zip(repos, files_lists):
                    rid = str(it["id"])
                    min_gb = files[0]["size_gb"] if files else None
                    fit, fit_label = classify_model_fit(
                        rid,
                        min_gb,
                        vram_total_mib=vram_total_mib,
                        ram_total_gb=ram_total_gb,
                    )
                    installed_here = any(f["name"].lower() in local_files for f in files)
                    models_list.append(
                        {
                            "repo": rid,
                            "name": rid.split("/", 1)[-1].removesuffix("-Basalt"),
                            "url": f"https://huggingface.co/{rid}",
                            "last_modified": it.get("lastModified"),
                            "min_size_gb": min_gb,
                            "files": files[:4],
                            "fit": fit,
                            "fit_label": fit_label,
                            "installed": installed_here,
                        }
                    )
            else:
                errors.append(f"HF jesdga HTTP {r_hf.status_code}")
        except (httpx.HTTPError, ValueError) as exc:
            errors.append(f"HF jesdga: {type(exc).__name__}")

        # 3. Nuevas generaciones upstream en Qwen (Qwen4.5 / Qwen5 / nuevos Qwen4)
        try:
            r_qw = await client.get(HF_QWEN_URL)
            if r_qw.status_code == 200:
                seen_qw: set[str] = set()
                for it in r_qw.json():
                    if not isinstance(it, dict):
                        continue
                    rid = str(it.get("id") or "")
                    if not _QWEN_NEW_GEN_RE.match(rid):
                        continue
                    if any(rid.lower().endswith(suf) for suf in ("-fp8", "-gguf", "-awq", "-gptq")):
                        continue
                    if rid not in seen_qw:
                        seen_qw.add(rid)
                        qwen_upstream.append(
                            {
                                "repo": rid,
                                "url": f"https://huggingface.co/{rid}",
                                "last_modified": it.get("lastModified"),
                            }
                        )
        except (httpx.HTTPError, ValueError):
            pass

    payload: dict[str, Any] = {
        "checked_at": time.time(),
        "from_cache": False,
        "hardware": hardware,
        "basalt": basalt_info,
        "models": models_list,
        "qwen_upstream": qwen_upstream[:6],
        "errors": errors,
    }
    _refresh_local_flags(payload, installed_info, local_files)

    # Si no hubo red y tenemos cache previo, devolver cache con aviso en vez de vaciarlo.
    if errors and not basalt_info.get("latest_version") and not models_list and cached is not None:
        fallback = json.loads(json.dumps(cached))
        fallback["from_cache"] = True
        fallback["errors"] = errors
        _refresh_local_flags(fallback, installed_info, local_files)
        return fallback

    if basalt_info.get("latest_version") or models_list:
        _write_cache(cache_path, payload)
    return payload


def _refresh_local_flags(
    payload: dict[str, Any],
    installed_info: dict[str, Any],
    local_files: set[str],
) -> None:
    b = payload.setdefault("basalt", {})
    b["installed"] = installed_info["installed"]
    b["version"] = installed_info["version"]
    b["path"] = installed_info["path"]
    cur_v = parse_version_tuple(b.get("version"))
    lat_v = parse_version_tuple(b.get("latest_version"))
    b["update_available"] = bool(cur_v and lat_v and lat_v > cur_v)

    compat_new = 0
    for m in payload.get("models") or []:
        files = m.get("files") or []
        is_inst = any(str(f.get("name") or "").lower() in local_files for f in files)
        m["installed"] = is_inst
        if not is_inst and m.get("fit") == "compatible":
            compat_new += 1

    payload["summary"] = {
        "basalt_update_available": bool(b["update_available"]),
        "compatible_uninstalled_count": compat_new,
        "qwen_new_gen_count": len(payload.get("qwen_upstream") or []),
        "has_alert": bool(b["update_available"] or payload.get("qwen_upstream")),
    }
