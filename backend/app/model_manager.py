"""Registro, descubrimiento, descarga desde Hugging Face y cambio en caliente de modelos GGUF."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psutil

from .llm_client import LlamaClient

SHARD_RE = re.compile(r"^(?P<stem>.+)-(?P<idx>\d{5})-of-(?P<total>\d{5})\.gguf$", re.IGNORECASE)
QUANT_RE = re.compile(r"(UD-[A-Z0-9_]+|I?Q\d_[A-Z0-9_]+|F16|BF16)", re.IGNORECASE)

CURATED_HF_CATALOG: list[dict[str, str]] = [
    {
        "repo": "unsloth/Qwen4-35B-A3B-GGUF",
        "name": "Qwen4-35B-A3B (MoE)",
        "description": "Modelo principal MoE 35B (3B activos) con soporte multimodal y herramientas.",
        "recommended_note": "UD-Q4_K_M equilibrado (~21 GB) o UD-Q6_K_XL / Q8_0 para maxima precision en 64 GB RAM (n-cpu-moe=25)",
    },
    {
        "repo": "unsloth/Qwen3-14B-GGUF",
        "name": "Qwen3-14B",
        "description": "Modelo denso de 14B muy equilibrado para codigo y razonamiento rapido.",
        "recommended_note": "Cabe 100% en 16 GB VRAM en Q4_K_M (~9 GB)",
    },
    {
        "repo": "unsloth/Qwen3-8B-GGUF",
        "name": "Qwen3-8B",
        "description": "Modelo compacto y muy veloz ideal para respuestas rapidas o sub-tareas.",
        "recommended_note": "Cabe completo en VRAM con amplio contexto (~5 GB)",
    },
    {
        "repo": "Qwen/Qwen2.5-Coder-14B-Instruct-GGUF",
        "name": "Qwen2.5-Coder-14B",
        "description": "Especializado en codigo e ingenieria de software.",
        "recommended_note": "Excelente rendimiento en 16 GB VRAM (Q4_K_M)",
    },
    {
        "repo": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "name": "Qwen2.5-Coder-7B",
        "description": "Especializado en codigo ultraligero y de baja latencia.",
        "recommended_note": "Ultrarrapido (~4.7 GB en Q4_K_M)",
    },
    {
        "repo": "jesdga/Muse-Glimmer-1.5-Basalt",
        "name": "Muse-Glimmer-1.5 (Basalt, vision)",
        "description": (
            "Muse Glimmer 1.5 30B denso NVFP4 con soporte de vision (imagen+texto) "
            "para el motor Basalt. Requiere Basalt >= 0.10.0 y RTX 50 (Blackwell). "
            "Contexto de 262K tokens."
        ),
        "recommended_note": "Pack .basalt nativo (~17.6 GB); requiere Basalt >= 0.10.0",
        "kind": "basalt",
    },
]


def _extract_quant(name: str) -> str:
    m = QUANT_RE.search(name)
    return m.group(1).upper() if m else "GGUF"


def _infer_defaults(name: str, total_bytes: int, enable_vision: bool = True) -> tuple[int, int]:
    """Devuelve (n_cpu_moe, ctx_size) recomendados segun tamano del modelo, vision y VRAM 16 GB."""
    gb = total_bytes / (1024**3)
    lower = name.lower()
    is_moe = "moe" in lower or "a3b" in lower or gb > 15.0
    if is_moe:
        if gb > 38.0:
            return (27 if enable_vision else 25), 65536
        if gb > 16.0:
            return (25 if enable_vision else 24), 65536
        return 0, 65536
    return 0, 65536


def _find_mmproj(folder: Path, models_dir: Path) -> str | None:
    """Busca un archivo mmproj*.gguf en la carpeta del modelo o en su padre inmediato."""
    candidates: list[Path] = []
    for base in (folder, folder.parent):
        if not base.exists() or not base.is_relative_to(models_dir):
            continue
        for item in sorted(base.iterdir()):
            if item.is_file() and item.name.lower().startswith("mmproj") and item.name.lower().endswith(".gguf"):
                candidates.append(item)
        if candidates:
            break
    return str(candidates[0]) if candidates else None


def discover_local_models(
    models_dir: Path,
    profile: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Lista los modelos GGUF locales agrupando shards multiparte y detectando mmproj."""
    if not models_dir.exists() or not models_dir.is_dir():
        return []

    active_path = (profile or {}).get("model_path") or ""
    active_resolved = ""
    if active_path:
        try:
            active_resolved = str(Path(active_path).resolve()).lower()
        except OSError:
            active_resolved = str(active_path).lower()

    grouped: dict[str, dict[str, Any]] = {}
    for gpath in sorted(models_dir.rglob("*.gguf")):
        if not gpath.is_file():
            continue
        lname = gpath.name.lower()
        if lname.startswith("mmproj"):
            continue

        m = SHARD_RE.match(gpath.name)
        if m:
            stem = m.group("stem")
            idx = int(m.group("idx"))
            total_shards = int(m.group("total"))
            group_key = str((gpath.parent / stem).resolve()).lower()
        else:
            stem = gpath.stem
            idx = 1
            total_shards = 1
            group_key = str(gpath.resolve()).lower()

        fsize = gpath.stat().st_size
        entry = grouped.get(group_key)
        if entry is None:
            rel_display = gpath.parent.relative_to(models_dir).as_posix()
            entry = {
                "id": uuid.uuid5(uuid.NAMESPACE_URL, group_key).hex[:12],
                "name": stem,
                "folder": rel_display if rel_display != "." else "",
                "quant": _extract_quant(stem),
                "path": str(gpath),
                "primary_idx": idx,
                "shards": total_shards,
                "shard_files": [str(gpath)],
                "size_bytes": fsize,
                "mmproj_path": _find_mmproj(gpath.parent, models_dir),
            }
            grouped[group_key] = entry
        else:
            entry["size_bytes"] += fsize
            entry["shard_files"].append(str(gpath))
            if idx < entry["primary_idx"]:
                entry["primary_idx"] = idx
                entry["path"] = str(gpath)

    out: list[dict[str, Any]] = []
    for item in grouped.values():
        total_bytes = int(item["size_bytes"])
        rec_moe, rec_ctx = _infer_defaults(item["name"], total_bytes)
        try:
            item_res = str(Path(item["path"]).resolve()).lower()
        except OSError:
            item_res = str(item["path"]).lower()
        is_active = bool(active_resolved and item_res == active_resolved)
        out.append(
            {
                "id": item["id"],
                "name": item["name"],
                "folder": item["folder"],
                "quant": item["quant"],
                "path": item["path"],
                "mmproj_path": item["mmproj_path"],
                "supports_vision": bool(item["mmproj_path"]),
                "shards": item["shards"],
                "shard_files": sorted(item["shard_files"]),
                "size_bytes": total_bytes,
                "size_gb": round(total_bytes / (1024**3), 2),
                "recommended_n_cpu_moe": rec_moe,
                "recommended_ctx_size": rec_ctx,
                "is_active": is_active,
            }
        )

    out.sort(key=lambda x: (not x["is_active"], x["name"].lower()))
    return out


BASALT_QUANT_RE = re.compile(r"(NVFP4|MXFP8|STQ-[0-9.]+bpw(?:-\d+GB)?|EXL3|FP8)", re.IGNORECASE)


def discover_basalt_packs(
    models_dir: Path,
    *,
    is_basalt_running: bool = False,
    active_model_name: str | None = None,
) -> list[dict[str, Any]]:
    """Lista los paquetes .basalt locales (NVFP4, MXFP8, STQ) en models_dir y subcarpetas."""
    if not models_dir.exists() or not models_dir.is_dir():
        return []

    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    active_norm = (active_model_name or "").strip().lower()

    for bpath in sorted(models_dir.rglob("*.basalt")):
        if not bpath.is_file():
            continue
        try:
            key = str(bpath.resolve()).lower()
        except OSError:
            key = str(bpath).lower()
        if key in seen:
            continue
        seen.add(key)
        fsize = bpath.stat().st_size
        if fsize <= 0:
            continue
        stem = bpath.stem
        qm = BASALT_QUANT_RE.search(stem)
        quant = qm.group(1).upper() if qm else "BASALT"
        rel_dir = bpath.parent.relative_to(models_dir).as_posix()
        is_active = bool(
            is_basalt_running
            and (
                (active_norm and active_norm in stem.lower())
                or (not active_norm and len(out) == 0)
            )
        )
        out.append(
            {
                "id": uuid.uuid5(uuid.NAMESPACE_URL, key).hex[:12],
                "name": stem,
                "folder": rel_dir if rel_dir != "." else "",
                "quant": quant,
                "path": str(bpath),
                "size_bytes": fsize,
                "size_gb": round(fsize / (1024**3), 2),
                "supports_vision": True,
                "is_active": is_active,
            }
        )

    out.sort(key=lambda x: (not x["is_active"], x["name"].lower()))
    return out


async def inspect_hf_repo(repo_id: str) -> dict[str, Any]:
    """Consulta archivos GGUF disponibles en un repositorio de Hugging Face."""
    clean_repo = repo_id.strip().strip("/")
    if not clean_repo or "/" not in clean_repo:
        raise ValueError("Usa el formato 'autor/repositorio', por ejemplo 'unsloth/Qwen3-8B-GGUF'.")

    url = f"https://huggingface.co/api/models/{clean_repo}/tree/main?recursive=true"
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url)
        if resp.status_code == 404:
            raise ValueError(f"Repositorio no encontrado en Hugging Face: {clean_repo}")
        resp.raise_for_status()
        items = resp.json()

    if not isinstance(items, list):
        raise ValueError("Respuesta inesperada desde la API de Hugging Face.")

    mmproj_files: list[dict[str, Any]] = []
    variants: dict[str, dict[str, Any]] = {}

    for node in items:
        if not isinstance(node, dict) or node.get("type") != "file":
            continue
        rpath = str(node.get("path") or "")
        if not rpath.lower().endswith(".gguf"):
            continue
        size = int(node.get("size") or 0)
        fname = Path(rpath).name
        if fname.lower().startswith("mmproj"):
            mmproj_files.append({"path": rpath, "filename": fname, "size_bytes": size})
            continue

        m = SHARD_RE.match(fname)
        key = f"{Path(rpath).parent.as_posix()}::{m.group('stem')}" if m else rpath
        stem = m.group("stem") if m else Path(fname).stem
        v = variants.get(key)
        if v is None:
            variants[key] = {
                "id": uuid.uuid5(uuid.NAMESPACE_URL, f"{clean_repo}:{key}").hex[:10],
                "name": stem,
                "quant": _extract_quant(fname),
                "files": [{"path": rpath, "size_bytes": size}],
                "size_bytes": size,
            }
        else:
            v["files"].append({"path": rpath, "size_bytes": size})
            v["size_bytes"] += size

    result_variants = []
    for v in variants.values():
        v["files"].sort(key=lambda f: f["path"])
        result_variants.append(
            {
                **v,
                "size_gb": round(v["size_bytes"] / (1024**3), 2),
                "shards": len(v["files"]),
            }
        )
    result_variants.sort(key=lambda x: x["size_bytes"])
    mmproj_files.sort(key=lambda m: (0 if "f16" in m["filename"].lower() else 1, m["size_bytes"]))

    return {
        "repo": clean_repo,
        "variants": result_variants,
        "mmproj_files": mmproj_files,
    }


# Cache simple en memoria para busquedas de HF (evita saturar la API publica).
_HF_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_HF_SEARCH_TTL = 300.0  # segundos


async def search_hf_models(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Busca modelos GGUF en Hugging Face por texto libre (nombre, tags, etc.)."""
    clean_query = query.strip()
    if not clean_query:
        return []
    limit = max(1, min(int(limit), 50))

    cache_key = f"{clean_query.lower()}::{limit}"
    now = time.monotonic()
    cached = _HF_SEARCH_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _HF_SEARCH_TTL:
        return cached[1]

    url = "https://huggingface.co/api/models"
    params = {
        "search": clean_query,
        "filter": "gguf",
        "sort": "downloads",
        "direction": "-1",
        "limit": limit,
    }
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        models = resp.json()

    if not isinstance(models, list):
        raise ValueError("Respuesta inesperada desde la API de Hugging Face.")

    results: list[dict[str, Any]] = []
    for m in models:
        if not isinstance(m, dict):
            continue
        repo_id = str(m.get("id") or m.get("modelId") or "").strip()
        if not repo_id:
            continue
        tags = m.get("tags") or []
        results.append(
            {
                "repo": repo_id,
                "name": repo_id.split("/")[-1] if "/" in repo_id else repo_id,
                "author": repo_id.split("/")[0] if "/" in repo_id else "",
                "downloads": int(m.get("downloads") or 0),
                "likes": int(m.get("likes") or 0),
                "updated_at": str(m.get("lastModified") or ""),
                "tags": [str(t) for t in tags[:8] if isinstance(t, str)],
            }
        )

    _HF_SEARCH_CACHE[cache_key] = (now, results)
    # Purga entradas expiradas para no crecer sin limite.
    for key in [k for k, (ts, _) in _HF_SEARCH_CACHE.items() if (now - ts) >= _HF_SEARCH_TTL]:
        _HF_SEARCH_CACHE.pop(key, None)
    return results


@dataclass
class ModelInstallJob:
    job_id: str
    repo: str
    variant_name: str
    dest_dir: str
    total_bytes: int
    bytes_downloaded: int = 0
    status: str = "queued"  # queued | downloading | completed | failed | cancelled
    current_file: str = ""
    speed_mbps: float = 0.0
    error: str | None = None
    cancelled: bool = False
    started_at: float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict[str, Any]:
        pct = round((self.bytes_downloaded / self.total_bytes) * 100.0, 1) if self.total_bytes > 0 else 0.0
        return {
            "job_id": self.job_id,
            "repo": self.repo,
            "variant_name": self.variant_name,
            "dest_dir": self.dest_dir,
            "total_bytes": self.total_bytes,
            "bytes_downloaded": self.bytes_downloaded,
            "percent": min(100.0, pct),
            "status": self.status,
            "current_file": self.current_file,
            "speed_mbps": self.speed_mbps,
            "error": self.error,
        }


class ModelManager:
    """Coordina catalogo, instalacion desde Hugging Face y cambio activo de llama-server."""

    def __init__(self, *, models_dir: Path, profile_path: Path, repo_root: Path) -> None:
        self.models_dir = models_dir
        self.profile_path = profile_path
        self.repo_root = repo_root
        self.jobs: dict[str, ModelInstallJob] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    def start_install(
        self,
        *,
        repo: str,
        variant_name: str,
        files: list[dict[str, Any]],
        mmproj_file: dict[str, Any] | None = None,
    ) -> ModelInstallJob:
        if not files:
            raise ValueError("Debes seleccionar al menos un archivo .gguf para descargar.")
        clean_repo = repo.strip().strip("/")
        repo_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", clean_repo.split("/")[-1])
        variant_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", variant_name)
        dest_dir = (self.models_dir / repo_slug / variant_slug).resolve()
        if not dest_dir.is_relative_to(self.models_dir.resolve()):
            raise ValueError("Ruta de destino fuera del directorio de modelos.")

        all_files = list(files)
        if mmproj_file:
            all_files.append(mmproj_file)

        total_bytes = sum(int(f.get("size_bytes") or 0) for f in all_files)
        job_id = uuid.uuid4().hex[:12]
        job = ModelInstallJob(
            job_id=job_id,
            repo=clean_repo,
            variant_name=variant_name,
            dest_dir=str(dest_dir),
            total_bytes=total_bytes,
            status="downloading",
        )
        self.jobs[job_id] = job
        task = asyncio.create_task(self._download_job(job, dest_dir, all_files))
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))
        return job

    def cancel_install(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job:
            return False
        job.cancelled = True
        if job.status in ("queued", "downloading"):
            job.status = "cancelled"
        return True

    _CHUNK_SIZE = 32 * 1024 * 1024  # 32 MiB
    _PARALLEL_WORKERS = 4
    _PARALLEL_THRESHOLD = 64 * 1024 * 1024  # 64 MiB

    async def _download_parallel_chunks(
        self,
        *,
        client: httpx.AsyncClient,
        job: ModelInstallJob,
        hf_url: str,
        dest_file: Path,
        expected: int,
    ) -> bool:
        """Descarga archivos grandes en paralelo mediante peticiones HTTP Range con reanudacion."""
        try:
            head_resp = await client.head(hf_url, follow_redirects=True, timeout=20.0)
            if head_resp.status_code >= 400:
                return False
            accept_ranges = (head_resp.headers.get("accept-ranges") or "").lower()
            clen_hdr = head_resp.headers.get("content-length")
            if accept_ranges == "none":
                return False
            if clen_hdr and expected > 0 and int(clen_hdr) != expected:
                return False
            resolved_url = str(head_resp.url)
        except Exception:
            return False

        chunk_size = self._CHUNK_SIZE
        total_chunks = (expected + chunk_size - 1) // chunk_size
        part_file = Path(f"{dest_file}.part")
        chunks_file = Path(f"{dest_file}.chunks.json")

        completed: set[int] = set()
        if chunks_file.exists() and part_file.exists():
            try:
                state = json.loads(chunks_file.read_text(encoding="utf-8"))
                if state.get("expected_bytes") == expected and state.get("chunk_size") == chunk_size:
                    completed = {int(i) for i in state.get("completed", [])}
            except (OSError, ValueError):
                completed = set()
        elif part_file.exists() and not chunks_file.exists():
            full_chunks = min(total_chunks - 1, part_file.stat().st_size // chunk_size)
            if full_chunks > 0:
                completed = set(range(full_chunks))

        def _preallocate() -> None:
            mode = "r+b" if part_file.exists() else "wb"
            with part_file.open(mode) as fh:
                fh.truncate(expected)

        await asyncio.to_thread(_preallocate)

        already_bytes = sum(
            min(expected, (i + 1) * chunk_size) - i * chunk_size for i in completed
        )
        job.bytes_downloaded += already_bytes
        pending = [i for i in range(total_chunks) if i not in completed]
        if not pending:
            if chunks_file.exists():
                chunks_file.unlink()
            part_file.replace(dest_file)
            return True

        url_lock = asyncio.Lock()
        resolved_at = time.monotonic()
        file_lock = asyncio.Lock()
        sem = asyncio.Semaphore(self._PARALLEL_WORKERS)
        t_last = time.monotonic()
        bytes_window = 0

        async def _get_url(force: bool = False) -> str:
            nonlocal resolved_url, resolved_at
            async with url_lock:
                if force or (time.monotonic() - resolved_at) > 1800:
                    hr = await client.head(hf_url, follow_redirects=True, timeout=20.0)
                    hr.raise_for_status()
                    resolved_url = str(hr.url)
                    resolved_at = time.monotonic()
                return resolved_url

        def _save_chunks_sync(done_set: set[int]) -> None:
            chunks_file.write_text(
                json.dumps(
                    {"expected_bytes": expected, "chunk_size": chunk_size, "completed": sorted(done_set)}
                ),
                encoding="utf-8",
            )

        def _write_slice_sync(offset: int, data: bytes) -> None:
            with part_file.open("r+b") as fh:
                fh.seek(offset)
                fh.write(data)

        async def _fetch_chunk(idx: int) -> None:
            nonlocal t_last, bytes_window
            start = idx * chunk_size
            end = min(expected - 1, start + chunk_size - 1)
            expected_len = end - start + 1
            force_refresh = False

            async with sem:
                for attempt in range(1, 9):
                    if job.cancelled:
                        return
                    target_url = await _get_url(force=force_refresh)
                    force_refresh = False
                    try:
                        async with client.stream(
                            "GET",
                            target_url,
                            headers={"Range": f"bytes={start}-{end}"},
                            timeout=httpx.Timeout(20.0, read=60.0),
                        ) as resp:
                            if resp.status_code in (403, 410):
                                force_refresh = True
                                raise RuntimeError(f"HTTP {resp.status_code}")
                            if resp.status_code == 429:
                                force_refresh = True
                                raise RuntimeError("HTTP 429")
                            if resp.status_code != 206:
                                raise RuntimeError(f"HTTP inesperado {resp.status_code}")

                            buf = bytearray()
                            async for piece in resp.aiter_bytes(chunk_size=1024 * 512):
                                if job.cancelled:
                                    return
                                buf.extend(piece)
                                plen = len(piece)
                                job.bytes_downloaded += plen
                                bytes_window += plen
                                now = time.monotonic()
                                dt = now - t_last
                                if dt >= 0.5:
                                    job.speed_mbps = round((bytes_window / (1024 * 1024)) / dt, 2)
                                    bytes_window = 0
                                    t_last = now
                            if len(buf) != expected_len:
                                job.bytes_downloaded = max(0, job.bytes_downloaded - len(buf))
                                raise RuntimeError(f"Chunk {idx} incompleto ({len(buf)} != {expected_len})")

                        async with file_lock:
                            await asyncio.to_thread(_write_slice_sync, start, bytes(buf))
                            completed.add(idx)
                            if len(completed) % 4 == 0 or len(completed) == total_chunks:
                                await asyncio.to_thread(_save_chunks_sync, set(completed))
                        return
                    except Exception:
                        if attempt == 8 or job.cancelled:
                            raise
                        await asyncio.sleep(min(15.0, 1.2 * (1.5 ** min(attempt, 5))))

        await asyncio.gather(*(_fetch_chunk(i) for i in pending))
        if job.cancelled:
            return False

        if part_file.stat().st_size != expected or len(completed) != total_chunks:
            raise RuntimeError(f"Verificacion fallida para {dest_file.name}")
        if chunks_file.exists():
            chunks_file.unlink()
        part_file.replace(dest_file)
        return True

    async def _download_job(
        self,
        job: ModelInstallJob,
        dest_dir: Path,
        files: list[dict[str, Any]],
    ) -> None:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            async with httpx.AsyncClient(
                limits=httpx.Limits(max_connections=12, max_keepalive_connections=8),
                timeout=httpx.Timeout(20.0, read=120.0),
                follow_redirects=True,
            ) as client:
                t_last = time.monotonic()
                bytes_window = 0

                for f in files:
                    if job.cancelled:
                        job.status = "cancelled"
                        return
                    rel_path = str(f["path"]).lstrip("/")
                    expected = int(f.get("size_bytes") or 0)
                    fname = Path(rel_path).name
                    dest_file = dest_dir / fname
                    job.current_file = fname

                    if dest_file.exists() and (expected == 0 or dest_file.stat().st_size == expected):
                        job.bytes_downloaded += dest_file.stat().st_size
                        continue

                    url = f"https://huggingface.co/{job.repo}/resolve/main/{rel_path}"
                    if expected >= self._PARALLEL_THRESHOLD:
                        used_parallel = await self._download_parallel_chunks(
                            client=client,
                            job=job,
                            hf_url=url,
                            dest_file=dest_file,
                            expected=expected,
                        )
                        if job.cancelled:
                            job.status = "cancelled"
                            return
                        if used_parallel:
                            continue

                    part_file = Path(f"{dest_file}.part")
                    resume_from = part_file.stat().st_size if part_file.exists() else 0
                    if expected > 0 and resume_from > expected:
                        resume_from = 0
                    if resume_from > 0:
                        job.bytes_downloaded += resume_from

                    headers = {"Range": f"bytes={resume_from}-"} if resume_from > 0 else {}

                    async with client.stream("GET", url, headers=headers) as resp:
                        if resp.status_code == 416 and expected > 0 and resume_from == expected:
                            part_file.replace(dest_file)
                            continue
                        resp.raise_for_status()
                        if resp.status_code == 200 and resume_from > 0:
                            # Servidor no soporto Range; reiniciar archivo limpio
                            job.bytes_downloaded = max(0, job.bytes_downloaded - resume_from)
                            resume_from = 0

                        mode = "ab" if resume_from > 0 else "wb"
                        with part_file.open(mode) as fh:
                            async for chunk in resp.aiter_bytes(chunk_size=1024 * 512):
                                if job.cancelled:
                                    job.status = "cancelled"
                                    return
                                fh.write(chunk)
                                clen = len(chunk)
                                job.bytes_downloaded += clen
                                bytes_window += clen
                                now = time.monotonic()
                                dt = now - t_last
                                if dt >= 0.5:
                                    job.speed_mbps = round((bytes_window / (1024 * 1024)) / dt, 2)
                                    bytes_window = 0
                                    t_last = now

                    part_file.replace(dest_file)

            job.status = "completed"
            job.speed_mbps = 0.0
        except Exception as exc:
            if not job.cancelled:
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"
                job.speed_mbps = 0.0

    def delete_local_model(self, model_path: str, profile: dict[str, Any]) -> list[str]:
        """Elimina los archivos shard del modelo indicado si no es el activo."""
        models = discover_local_models(self.models_dir, profile)
        target = next((m for m in models if os.path.normcase(m["path"]) == os.path.normcase(model_path)), None)
        if not target:
            raise FileNotFoundError("Modelo no encontrado en la carpeta local.")
        if target["is_active"]:
            raise ValueError("No puedes eliminar el modelo que esta activo actualmente.")

        deleted: list[str] = []
        root_res = self.models_dir.resolve()
        for shard in target["shard_files"]:
            sp = Path(shard).resolve()
            if sp.is_relative_to(root_res) and sp.exists():
                sp.unlink()
                deleted.append(str(sp))
        return deleted

    def _stop_running_llama_servers(self, port: int) -> None:
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if "llama-server" not in pname:
                    continue
                cmd = " ".join(proc.info.get("cmdline") or [])
                if f"--port {port}" in cmd or f"--port={port}" in cmd or not cmd:
                    proc.terminate()
                    try:
                        proc.wait(timeout=6)
                    except psutil.TimeoutExpired:
                        proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    async def activate_model(
        self,
        *,
        model_path: str,
        llama_client: LlamaClient,
        n_cpu_moe: int | None = None,
        ctx_size: int | None = None,
        enable_vision: bool = True,
    ) -> dict[str, Any]:
        """Actualiza config/llama_profile.json y reinicia llama-server con el modelo elegido."""
        profile: dict[str, Any] = {}
        if self.profile_path.exists():
            try:
                profile = json.loads(self.profile_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                profile = {}

        models = discover_local_models(self.models_dir, profile)
        chosen = next((m for m in models if os.path.normcase(m["path"]) == os.path.normcase(model_path)), None)
        if not chosen:
            raise FileNotFoundError(f"Modelo no encontrado: {model_path}")

        llama_exe = Path(str(profile.get("llama_server_exe") or r"C:\tools\llama.cpp\llama-server.exe"))
        if not llama_exe.exists():
            raise FileNotFoundError(f"No existe llama-server en {llama_exe}")

        host = str(profile.get("host") or "127.0.0.1")
        port = int(profile.get("port") or 8080)
        vision_on = bool(enable_vision and chosen["mmproj_path"])
        rec_moe, rec_ctx = _infer_defaults(
            chosen["name"],
            int(chosen["size_bytes"]),
            enable_vision=vision_on,
        )
        eff_ctx = int(ctx_size or rec_ctx or profile.get("ctx_size") or 65536)
        eff_moe = int(rec_moe if n_cpu_moe is None else n_cpu_moe)
        threads = int(profile.get("threads") or 6)
        ctk = str(profile.get("cache_type_k") or "q8_0")
        ctv = str(profile.get("cache_type_v") or "q8_0")
        load_mode = str(profile.get("load_mode") or ("none" if eff_moe > 0 else "mmap"))

        profile.update(
            {
                "model_path": chosen["path"],
                "mmproj_path": chosen["mmproj_path"] if vision_on else None,
                "enable_vision": vision_on,
                "ctx_size": eff_ctx,
                "n_cpu_moe": eff_moe,
                "load_mode": load_mode,
                "lazy_mode": "on" if load_mode == "mmap" else "off",
                "active_model_name": chosen["name"],
            }
        )
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        self.profile_path.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        await asyncio.to_thread(self._stop_running_llama_servers, port)

        cmd = [
            str(llama_exe),
            "-m",
            chosen["path"],
            "-c",
            str(eff_ctx),
            "-np",
            "1",
            "-ngl",
            "99",
            "--threads",
            str(threads),
            "--load-mode",
            load_mode,
            "--flash-attn",
            "on",
            "-ctk",
            ctk,
            "-ctv",
            ctv,
            "--jinja",
            "--reasoning-format",
            "deepseek",
            "--no-webui",
            "--metrics",
            "--host",
            host,
            "--port",
            str(port),
        ]
        if load_mode == "mmap":
            cmd.extend(["--lazy-mode", "on"])
        if vision_on:
            cmd.extend(["--mmproj", str(chosen["mmproj_path"]), "--image-min-tokens", "1024"])
        else:
            cmd.extend(["--cache-reuse", "256"])
        if eff_moe > 0:
            cmd.extend(["--n-cpu-moe", str(eff_moe), "-ot", "per_layer_token_embd=CPU"])
        if profile.get("mtp_enabled"):
            cmd.extend(["--spec-type", "draft-mtp", "--spec-draft-n-max", str(int(profile.get("spec_draft_n_max") or 3))])

        log_path = self.repo_root / "data" / "llama_server.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
                backup_log = log_path.with_suffix(".log.1")
                log_path.replace(backup_log)
        except OSError:
            pass
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

        log_f = log_path.open("ab")
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
        finally:
            log_f.close()

        deadline = time.monotonic() + 45.0
        online = False
        while time.monotonic() < deadline:
            h = await llama_client.health()
            if h.get("online"):
                online = True
                break
            await asyncio.sleep(0.8)

        if not online:
            raise RuntimeError("llama-server tardo demasiado en iniciar con el nuevo modelo. Revisa data/llama_server.log.")

        return {
            "ok": True,
            "active_model": chosen["path"],
            "active_model_name": chosen["name"],
            "ctx_size": eff_ctx,
            "n_cpu_moe": eff_moe,
            "supports_vision": vision_on,
        }
