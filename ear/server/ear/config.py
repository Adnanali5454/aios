"""Loads server/config/ear.yaml. Paths expand ~."""
from __future__ import annotations
import functools, os
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = Path(os.environ.get("EAR_CONFIG", ROOT / "config" / "ear.yaml"))


@functools.lru_cache(maxsize=None)
def cfg() -> dict:
    with open(CONFIG_FILE, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def path(key: str) -> Path:
    return Path(os.path.expanduser(cfg()["paths"][key]))


def cp(*parts: str) -> Path:
    """Path inside Capture-Private."""
    return path("capture_private").joinpath(*parts)


def vault_ok() -> bool:
    """F6: the Vault drive and the encrypted Capture-Private volume must both be mounted.
    Checks real mount state, not just a directory that could silently exist on the internal disk."""
    vm = path("vault_mount")
    cpriv = path("capture_private").resolve()
    return (os.path.ismount(vm) and path("vault_marker").exists()
            and os.path.ismount(cpriv) and (cpriv / "db").is_dir())


def whisper_model(name_key: str = "model") -> Path:
    return path("whisper_models") / cfg()["whisper"][name_key]


def _secure_tempdir():
    """Decoded audio (wav for whisper, channel splits, diarization clips) must never land on the unencrypted internal
    disk: route every tempfile into the encrypted Capture-Private volume. Falls back to the system default only when
    the volume is not mounted (then the server/worker refuse to process anyway)."""
    import tempfile
    try:
        cpriv = path("capture_private").resolve()
        if os.path.ismount(cpriv):
            d = cpriv / "tmp"
            d.mkdir(mode=0o700, exist_ok=True)
            tempfile.tempdir = str(d)
            os.environ["TMPDIR"] = str(d)          # child processes (ffmpeg, whisper, diarize) too
    except Exception:
        pass


_secure_tempdir()
