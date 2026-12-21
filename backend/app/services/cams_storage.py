"""Immutable NetCDF file storage and integrity verification for CAMS Global data.

Uses only the Python standard library. Raw NetCDF bytes are never modified or
unit-converted during storage. Every write uses a same-directory temporary file
followed by fsync and atomic ``os.replace``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import tempfile

_SAFE_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_CHUNK_SIZE = 65536


class CamsStorageError(Exception):
    """Base error for CAMS NetCDF storage operations."""


class UnsafeCamsPathError(CamsStorageError):
    """Raised when a path is invalid, absolute, or escapes the CAMS storage directory."""


class CamsIntegrityError(CamsStorageError):
    """Raised when a stored file is missing or fails size/SHA-256 verification."""


class CamsFileExistsError(CamsStorageError):
    """Raised when attempting to overwrite an immutable stored CAMS file."""


@dataclass(frozen=True)
class StoredFileInfo:
    """Metadata describing a verified file inside CAMS storage."""

    relative_path: str
    file_bytes: int
    file_sha256: str


def compute_sha256(path: Path) -> str:
    """Calculate the lowercase hex SHA-256 digest of a file using streamed reads."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_utc_reference_time(raw_ts: str) -> datetime:
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        raise ValueError("forecast_reference_time_utc must be a non-empty ISO-8601 string.")
    normalized = raw_ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError("forecast_reference_time_utc must include an explicit UTC timezone.")
    return dt.astimezone(timezone.utc)


def build_cams_filename(
    forecast_reference_time_utc: str,
    lead_hours_min: int,
    lead_hours_max: int,
    *,
    lead_step_hours: int = 1,
    dataset_prefix: str = "cams_global",
) -> str:
    """Generate a deterministic, collision-safe NetCDF filename.

    Example: ``cams_global_20261218_00Z_lt000_024_s1.nc``
    """
    prefix = dataset_prefix.strip().lower()
    if not _SAFE_PREFIX_RE.match(prefix):
        raise ValueError(f"Invalid dataset_prefix {dataset_prefix!r}; use lowercase alphanumeric, '_', or '-'.")
    if lead_hours_min < 0 or lead_hours_max < lead_hours_min:
        raise ValueError(
            f"Invalid lead-time range [{lead_hours_min}, {lead_hours_max}]; expected 0 <= min <= max."
        )
    if lead_step_hours < 1:
        raise ValueError(f"lead_step_hours must be >= 1, got {lead_step_hours}.")

    ref_dt = _parse_utc_reference_time(forecast_reference_time_utc)
    if ref_dt.minute != 0 or ref_dt.second != 0:
        stamp = ref_dt.strftime("%Y%m%d_%H%M%SZ")
    else:
        stamp = ref_dt.strftime("%Y%m%d_%HZ")
    return f"{prefix}_{stamp}_lt{lead_hours_min:03d}_{lead_hours_max:03d}_s{lead_step_hours}.nc"


class CamsStorageManager:
    """Manages safe, atomic, immutable storage of raw CAMS NetCDF files.

    Concurrency note (single-writer assumption):
    Writes use a same-directory temp file, ``fsync``, and atomic ``os.replace``.
    However, when ``overwrite=False``, there is a TOCTOU window between checking
    ``target.exists()`` and calling ``os.replace()``. Callers MUST serialize
    concurrent writers externally (e.g., via the ingestion lock planned for
    Milestone 6B.2).
    """

    def __init__(self, base_dir: Path | str) -> None:
        self._base_dir = Path(base_dir).resolve()

    @property
    def base_dir(self) -> Path:
        """Resolved root directory for CAMS NetCDF storage."""
        return self._base_dir

    def ensure_base_dir(self) -> Path:
        """Create the configured CAMS storage directory if it does not exist."""
        self._base_dir.mkdir(parents=True, exist_ok=True)
        return self._base_dir

    def resolve_safe_path(self, relative_path: str | Path) -> Path:
        """Resolve a relative path strictly inside ``base_dir``.

        Rejects empty values, null bytes, drive letters, absolute paths,
        parent-directory traversal (``..``), and resolved symlink escapes.
        """
        raw = str(relative_path)
        if not raw or not raw.strip():
            raise UnsafeCamsPathError("CAMS storage path must not be empty.")
        if "\x00" in raw:
            raise UnsafeCamsPathError("CAMS storage path must not contain null bytes.")

        win_path = PureWindowsPath(raw)
        if win_path.is_absolute() or win_path.drive or win_path.root:
            raise UnsafeCamsPathError(f"Absolute paths are not allowed: {raw!r}")

        rel = Path(raw)
        if rel.is_absolute():
            raise UnsafeCamsPathError(f"Absolute paths are not allowed: {raw!r}")
        if ".." in rel.parts:
            raise UnsafeCamsPathError(f"Path traversal ('..') is not allowed: {raw!r}")

        candidate = (self._base_dir / rel).resolve()
        try:
            candidate.relative_to(self._base_dir)
        except ValueError as exc:
            raise UnsafeCamsPathError(
                f"Resolved path escapes CAMS storage directory: {raw!r}"
            ) from exc
        if candidate == self._base_dir:
            raise UnsafeCamsPathError("Path must refer to a file, not the storage root directory.")
        return candidate

    def _normalize_relative_posix(self, target_path: Path) -> str:
        return target_path.relative_to(self._base_dir).as_posix()

    def write_bytes_atomic(
        self,
        relative_path: str | Path,
        data: bytes,
        *,
        overwrite: bool = False,
    ) -> StoredFileInfo:
        """Atomically persist raw bytes to a file inside CAMS storage."""
        target = self.resolve_safe_path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not overwrite:
            raise CamsFileExistsError(
                f"Refusing to overwrite immutable CAMS file: {self._normalize_relative_posix(target)}"
            )

        tmp_path: Path | None = None
        try:
            fd, raw_tmp = tempfile.mkstemp(
                prefix=".cams_tmp_",
                suffix=".part",
                dir=str(target.parent),
            )
            tmp_path = Path(raw_tmp)
            digest = hashlib.sha256()
            with os.fdopen(fd, "wb") as tmp_fh:
                tmp_fh.write(data)
                digest.update(data)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())

            file_bytes = tmp_path.stat().st_size
            if file_bytes != len(data):
                raise CamsStorageError(
                    f"Short write detected: expected {len(data)} bytes, wrote {file_bytes} bytes."
                )

            os.replace(tmp_path, target)
            tmp_path = None
            return StoredFileInfo(
                relative_path=self._normalize_relative_posix(target),
                file_bytes=file_bytes,
                file_sha256=digest.hexdigest(),
            )
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def store_file_atomic(
        self,
        source_path: Path | str,
        relative_path: str | Path,
        *,
        overwrite: bool = False,
    ) -> StoredFileInfo:
        """Stream-copy an existing raw NetCDF file atomically without modifying its bytes."""
        src = Path(source_path)
        if not src.exists() or not src.is_file():
            raise CamsIntegrityError(f"Source file does not exist or is not a regular file: {src}")

        target = self.resolve_safe_path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not overwrite:
            raise CamsFileExistsError(
                f"Refusing to overwrite immutable CAMS file: {self._normalize_relative_posix(target)}"
            )

        tmp_path: Path | None = None
        try:
            fd, raw_tmp = tempfile.mkstemp(
                prefix=".cams_tmp_",
                suffix=".part",
                dir=str(target.parent),
            )
            tmp_path = Path(raw_tmp)
            digest = hashlib.sha256()
            bytes_written = 0
            with src.open("rb") as src_fh, os.fdopen(fd, "wb") as tmp_fh:
                for chunk in iter(lambda: src_fh.read(_CHUNK_SIZE), b""):
                    tmp_fh.write(chunk)
                    digest.update(chunk)
                    bytes_written += len(chunk)
                tmp_fh.flush()
                os.fsync(tmp_fh.fileno())

            expected_src_bytes = src.stat().st_size
            if bytes_written != expected_src_bytes:
                raise CamsStorageError(
                    f"Incomplete copy: expected {expected_src_bytes} bytes, wrote {bytes_written} bytes."
                )

            os.replace(tmp_path, target)
            tmp_path = None
            return StoredFileInfo(
                relative_path=self._normalize_relative_posix(target),
                file_bytes=bytes_written,
                file_sha256=digest.hexdigest(),
            )
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def get_file_metadata(self, relative_path: str | Path) -> StoredFileInfo:
        """Return size and SHA-256 metadata for an existing stored file."""
        target = self.resolve_safe_path(relative_path)
        if not target.exists():
            raise CamsIntegrityError(f"Stored CAMS file is missing: {relative_path!r}")
        if not target.is_file():
            raise CamsIntegrityError(f"Stored CAMS path is not a regular file: {relative_path!r}")
        return StoredFileInfo(
            relative_path=self._normalize_relative_posix(target),
            file_bytes=target.stat().st_size,
            file_sha256=compute_sha256(target),
        )

    def verify_file(
        self,
        relative_path: str | Path,
        *,
        expected_sha256: str,
        expected_bytes: int | None = None,
    ) -> StoredFileInfo:
        """Verify that a stored file exists and matches its recorded size and SHA-256."""
        info = self.get_file_metadata(relative_path)
        if expected_bytes is not None and info.file_bytes != expected_bytes:
            raise CamsIntegrityError(
                f"File size mismatch for {info.relative_path}: "
                f"expected {expected_bytes} bytes, found {info.file_bytes} bytes."
            )
        if info.file_sha256.lower() != expected_sha256.strip().lower():
            raise CamsIntegrityError(
                f"SHA-256 mismatch for {info.relative_path}: "
                f"expected {expected_sha256}, found {info.file_sha256}."
            )
        return info
