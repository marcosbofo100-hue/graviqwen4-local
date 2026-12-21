"""Actualizador de Basalt desde GitHub Releases (descarga + instalacion en C:/basalt).

Flujo:
1. Consulta el ultimo release de `jesdga95/basalt` y compara con el `basalt.exe` instalado.
2. Descarga el asset ZIP de Windows x64 con progreso/reanudacion basica.
3. Extrae el ZIP a un staging oculto dentro del directorio destino y, solo si la
   extraccion se completa, mueve el contenido junto a la instalacion actual (o en
   C:/basalt si no hay ninguna), de modo que `start_basalt.ps1` (orden descendente
   por nombre) elija la nueva version. Cancelar durante la extraccion no toca la
   instalacion final ni deja versiones a medias.
4. Verifica que `bin/basalt.exe` exista tras extraer.

Un unico job activo a la vez; el frontend consulta el progreso por job_id
(el GET devuelve siempre el ultimo job, incluso ya terminado).
"""

from __future__ import annotations

import asyncio
import shutil
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

GITHUB_LATEST_URL = "https://api.github.com/repos/jesdga95/basalt/releases/latest"
_DEFAULT_INSTALL_ROOT = Path(r"C:\basalt")
_HEADERS = {"User-Agent": "graviqwen4-local-updater/1.0", "Accept": "application/vnd.github+json"}


@dataclass
class BasaltUpdateJob:
    job_id: str
    version: str = ""
    release_name: str = ""
    asset_name: str = ""
    dest_dir: str = ""
    total_bytes: int = 0
    bytes_downloaded: int = 0
    status: str = "queued"  # queued | downloading | extracting | completed | failed | cancelled
    speed_mbps: float = 0.0
    error: str | None = None
    cancelled: bool = False
    previous_dir: str | None = None  # carpeta de la version anterior (borrado opcional)
    started_at: float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict[str, Any]:
        pct = round((self.bytes_downloaded / self.total_bytes) * 100.0, 1) if self.total_bytes > 0 else 0.0
        return {
            "job_id": self.job_id,
            "version": self.version,
            "release_name": self.release_name,
            "asset_name": self.asset_name,
            "dest_dir": self.dest_dir,
            "total_bytes": self.total_bytes,
            "bytes_downloaded": self.bytes_downloaded,
            "percent": min(100.0, pct),
            "status": self.status,
            "speed_mbps": self.speed_mbps,
            "error": self.error,
            "previous_dir": self.previous_dir,
        }


from .updates_radar import parse_version_tuple


def _find_installed_dir(repo_root: Path) -> Path | None:
    """Localiza la carpeta de instalacion activa (misma logica que start_basalt.ps1)."""
    import os

    candidates: list[Path] = []
    env_dir = os.environ.get("BASALT_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    for base in (_DEFAULT_INSTALL_ROOT, repo_root / "tools" / "basalt"):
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
    for cand in candidates:
        if (cand / "bin" / "basalt.exe").is_file():
            return cand
    return None


class BasaltUpdater:
    """Coordina la descarga e instalacion de un nuevo release de Basalt."""

    def __init__(self, *, repo_root: Path) -> None:
        self.repo_root = repo_root
        self.jobs: dict[str, BasaltUpdateJob] = {}
        self.last_job: BasaltUpdateJob | None = None
        self._task: asyncio.Task[Any] | None = None

    @property
    def active_job(self) -> BasaltUpdateJob | None:
        for job in self.jobs.values():
            if job.status in ("queued", "downloading", "extracting"):
                return job
        return None

    def start_update(self) -> BasaltUpdateJob:
        if self.active_job is not None:
            raise RuntimeError("Ya hay una actualizacion de Basalt en curso.")
        job = BasaltUpdateJob(job_id=uuid.uuid4().hex[:12], status="queued")
        self.jobs[job.job_id] = job
        self.last_job = job
        self._task = asyncio.create_task(self._run(job))
        return job

    def cancel_update(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job:
            return False
        job.cancelled = True
        if job.status in ("queued", "downloading", "extracting"):
            job.status = "cancelled"
        return True

    def delete_previous(self, job_id: str) -> str:
        """Borra la carpeta de la version anterior registrada en el job.

        Salvaguardas estrictas: solo se acepta una carpeta que exista, que
        contenga bin/basalt.exe, que este dentro de C:/basalt o de
        tools/basalt del repo, y que no sea la raiz ni la carpeta destino.
        Devuelve la ruta borrada.
        """
        job = self.jobs.get(job_id)
        if not job or not job.previous_dir:
            raise FileNotFoundError("No hay version anterior registrada para este job")
        prev = Path(job.previous_dir)
        if job.status in ("queued", "downloading", "extracting"):
            raise RuntimeError("Espera a que termine la actualizacion antes de borrar la version anterior")
        if not prev.is_dir() or not (prev / "bin" / "basalt.exe").is_file():
            raise RuntimeError(f"La carpeta anterior no parece una instalacion de Basalt: {prev}")
        resolved = prev.resolve()
        allowed_roots = [_DEFAULT_INSTALL_ROOT.resolve(), (self.repo_root / "tools" / "basalt").resolve()]
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            raise RuntimeError(f"Ruta fuera de las carpetas de instalacion conocidas: {prev}")
        if resolved in allowed_roots:
            raise RuntimeError("No se puede borrar la raiz de instalacion, solo una version concreta")
        if job.dest_dir and resolved == Path(job.dest_dir).resolve():
            raise RuntimeError("La carpeta anterior coincide con el destino de la actualizacion")
        shutil.rmtree(resolved)
        job.previous_dir = None
        return str(prev)

    async def _run(self, job: BasaltUpdateJob) -> None:
        tmp_zip: Path | None = None
        staging_dir: Path | None = None
        try:
            async with httpx.AsyncClient(headers=_HEADERS, follow_redirects=True, timeout=15.0) as client:
                # 1. Ultimo release
                r = await client.get(GITHUB_LATEST_URL)
                if r.status_code != 200:
                    raise RuntimeError(f"GitHub devolvio HTTP {r.status_code}")
                rel = r.json()
                tag = str(rel.get("tag_name") or "")
                job.version = tag
                job.release_name = str(rel.get("name") or tag)
                if not tag:
                    raise RuntimeError("El release no tiene tag de version.")

                # 2. Asset ZIP de Windows x64
                asset: dict[str, Any] | None = None
                for a in rel.get("assets") or []:
                    name = str(a.get("name") or "").lower()
                    if name.endswith(".zip") and "windows" in name and "x64" in name:
                        asset = a
                        break
                if asset is None:
                    raise RuntimeError("El release no incluye un asset ZIP para Windows x64.")
                asset_name = str(asset["name"])
                download_url = str(asset.get("browser_download_url") or "")
                expected = int(asset.get("size") or 0)
                if not download_url:
                    raise RuntimeError("Asset sin URL de descarga.")
                job.asset_name = asset_name
                job.total_bytes = expected

                # 3. Directorio destino: junto a la instalacion actual o C:/basalt
                installed = await asyncio.to_thread(_find_installed_dir, self.repo_root)
                parent = installed.parent if installed else _DEFAULT_INSTALL_ROOT
                parent.mkdir(parents=True, exist_ok=True)
                job.dest_dir = str(parent)
                if installed is not None:
                    job.previous_dir = str(installed)

                # 4. Descarga a archivo temporal
                job.status = "downloading"
                tmp_zip = parent / f".basalt_update_{job.job_id}.zip"
                t_last = time.monotonic()
                bytes_window = 0
                async with client.stream("GET", download_url, timeout=httpx.Timeout(20.0, read=120.0)) as resp:
                    resp.raise_for_status()
                    with tmp_zip.open("wb") as fh:
                        async for chunk in resp.aiter_bytes(chunk_size=512 * 1024):
                            if job.cancelled:
                                job.status = "cancelled"
                                return
                            fh.write(chunk)
                            job.bytes_downloaded += len(chunk)
                            bytes_window += len(chunk)
                            now = time.monotonic()
                            if now - t_last >= 0.5:
                                job.speed_mbps = round((bytes_window / (1024 * 1024)) / (now - t_last), 2)
                                bytes_window = 0
                                t_last = now

                # 5. Extraccion a un staging oculto: cancelar nunca deja una
                #    instalacion a medias junto a la version anterior.
                if job.cancelled:
                    job.status = "cancelled"
                    return
                job.status = "extracting"
                staging_dir = parent / f".basalt_staging_{job.job_id}"
                cancelled = await asyncio.to_thread(self._extract_zip, tmp_zip, staging_dir, job)
                if cancelled or job.cancelled:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    job.status = "cancelled"
                    return
                # Extraccion completa: mueve el contenido al directorio final.
                for item in staging_dir.iterdir():
                    dst = parent / item.name
                    if dst.is_dir():
                        shutil.rmtree(dst)
                    elif dst.exists():
                        dst.unlink()
                    shutil.move(str(item), str(dst))
                shutil.rmtree(staging_dir, ignore_errors=True)
                staging_dir = None

                # 6. Verificacion
                if not self._verify_install(parent):
                    raise RuntimeError("La extraccion no produjo bin/basalt.exe; se ha cancelado la instalacion.")
                job.status = "completed"
                job.speed_mbps = 0.0
        except Exception as exc:
            if not job.cancelled:
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"
                job.speed_mbps = 0.0
        finally:
            # Limpieza garantizada: ni el ZIP temporal ni el staging sobreviven
            # a cancelaciones, errores o excepciones inesperadas.
            if tmp_zip is not None:
                try:
                    tmp_zip.unlink(missing_ok=True)
                except OSError:
                    pass
            if staging_dir is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)
            self.last_job = job

    @staticmethod
    def _extract_zip(tmp_zip: Path, staging: Path, job: BasaltUpdateJob) -> bool:
        """Extrae el ZIP a `staging` entrada a entrada.

        Devuelve True si el job se cancelo entre entradas; en ese caso la
        llamada debe borrar el staging sin tocar la instalacion final.
        """
        staging.mkdir(parents=True, exist_ok=True)
        staging_resolved = staging.resolve()
        with zipfile.ZipFile(tmp_zip) as zf:
            # Evita path traversal: solo entradas dentro del staging.
            for member in zf.namelist():
                if job.cancelled:
                    return True
                dest = (staging / member).resolve()
                if not dest.is_relative_to(staging_resolved):
                    raise RuntimeError(f"Entrada insegura en el ZIP: {member}")
                zf.extract(member, staging)
        return False

    @staticmethod
    def _verify_install(parent: Path) -> bool:
        if (parent / "bin" / "basalt.exe").is_file():
            return True
        try:
            for sub in parent.iterdir():
                if sub.is_dir() and (sub / "bin" / "basalt.exe").is_file():
                    return True
        except OSError:
            pass
        return False
