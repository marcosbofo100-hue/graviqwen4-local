"""Lock de recursos compartido entre proyectos (Qwen4 Local <-> CanalInfantil).

Un unico owner puede retener el lock con TTL. El lock se persiste en
data/broker_lock.json para sobrevivir reinicios del broker. Al leer,
los locks expirados se descartan automaticamente.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_TTL = 300.0
MAX_TTL = 3600.0
MIN_TTL = 5.0


class LockConflict(Exception):
    """El lock esta activo y pertenece a otro owner."""

    def __init__(self, owner: str) -> None:
        self.owner = owner
        super().__init__(f"Lock activo en manos de otro proyecto: {owner}")


@dataclass
class LockInfo:
    owner: str
    acquired_at: float
    expires_at: float
    ttl_seconds: float

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.expires_at - time.time())

    def to_dict(self) -> dict:
        data = asdict(self)
        data["remaining_seconds"] = round(self.remaining_seconds, 1)
        return data


class LockManager:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._mutex = threading.Lock()

    # -- interno ---------------------------------------------------------
    def _read(self) -> LockInfo | None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            info = LockInfo(
                owner=str(data["owner"]),
                acquired_at=float(data["acquired_at"]),
                expires_at=float(data["expires_at"]),
                ttl_seconds=float(data["ttl_seconds"]),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if info.expires_at <= time.time():
            return None
        return info

    def _write(self, info: LockInfo) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(info), ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._path)

    def _clear(self) -> None:
        try:
            self._path.unlink()
        except OSError:
            pass

    @staticmethod
    def _clamp_ttl(ttl: float | None) -> float:
        if ttl is None:
            return DEFAULT_TTL
        return max(MIN_TTL, min(MAX_TTL, float(ttl)))

    # -- API publica ------------------------------------------------------
    def get(self) -> LockInfo | None:
        with self._mutex:
            info = self._read()
            if info is None:
                self._clear()
            return info

    def acquire(self, owner: str, ttl: float | None = None) -> LockInfo:
        owner = (owner or "").strip()
        if not owner:
            raise ValueError("owner es obligatorio")
        ttl = self._clamp_ttl(ttl)
        with self._mutex:
            current = self._read()
            if current is not None and current.owner != owner:
                raise LockConflict(current.owner)
            now = time.time()
            info = LockInfo(
                owner=owner,
                acquired_at=current.acquired_at if current else now,
                expires_at=now + ttl,
                ttl_seconds=ttl,
            )
            self._write(info)
            return info

    def renew(self, owner: str, ttl: float | None = None) -> LockInfo:
        owner = (owner or "").strip()
        ttl = self._clamp_ttl(ttl)
        with self._mutex:
            current = self._read()
            if current is None or current.owner != owner:
                raise LockConflict(current.owner if current else "<libre>")
            info = LockInfo(
                owner=current.owner,
                acquired_at=current.acquired_at,
                expires_at=time.time() + ttl,
                ttl_seconds=ttl,
            )
            self._write(info)
            return info

    def release(self, owner: str) -> None:
        owner = (owner or "").strip()
        with self._mutex:
            current = self._read()
            if current is None:
                self._clear()
                return
            if current.owner != owner:
                raise LockConflict(current.owner)
            self._clear()