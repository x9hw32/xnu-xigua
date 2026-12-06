"""The HakiOS kernel checkout OpenCore takes its parts from: the built loader and kernel, a known port's UEFI, the
board tool, the RAM disk's tools. Nothing is ever written into it."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

PLACES = ('hakios-xnu-kernel', 'xnu-kernel-sm7325', 'xnu-kernel-qcom', 'hakios')    # beside OpenCore's folder, or
                                                                                 # in the home folder
BESIDE = Path(__file__).resolve().parents[2]


def find(given: Path | None) -> Path | None:
    """A HakiOS kernel checkout: the one given (and only it), else one in the usual places."""
    candidates = [given] if given else [where / name for where in (BESIDE, Path.home()) for name in PLACES]
    found = [c for c in candidates if (c / 'arch/arm64/boot').is_dir()]
    # (one with its loader built first, the most recently built of them: a fresh clone beside a working one is not the
    # one to take, nor an old checkout beside the one being worked on)
    def built(c: Path) -> float:
        loader = c / 'arch/arm64/boot/loader.efi'
        return loader.stat().st_mtime if loader.is_file() else 0.0
    found.sort(key=lambda c: (built(c) == 0.0, -built(c)))
    return found[0].resolve() if found else None


def parts(hakios: Path | None, name: str) -> dict[str, Path]:
    """What the checkout has for the phone NAME: the built loader and kernel, and the phone's own device tree
    (firmware/NAME/uefi/device-tree.dtb, the stock boot image's, where a port keeps it)."""
    if hakios is None:
        return {}
    xnu = hakios.parent / 'xnu-12377-hakios/BUILD/obj/mach.development.bcm2837'
    found = {'loader': hakios / 'arch/arm64/boot/loader.efi', 'kernel': xnu}
    found['device-tree.dtb'] = hakios / 'firmware' / name / 'uefi' / 'device-tree.dtb'
    return {k: v for k, v in found.items() if v.is_file()}


def first(*candidates: str) -> str | None:
    for candidate in candidates:
        found = shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
        if found:
            return found
    return None


def python312() -> str | None:
    """HakiOS's tools need Python 3.12 or newer (OpenCore itself runs on 3.9)."""
    for name in ('python3.14', 'python3.13', 'python3.12', '/opt/homebrew/bin/python3.12', 'python3'):
        found = first(name)
        if found and subprocess.run([found, '-c', 'import sys; sys.exit(sys.version_info < (3, 12))']).returncode == 0:
            return found
    return None


def newer_bash() -> str | None:
    """A bash of version 4 or newer (macOS's own is 3.2, with which HakiOS's QEMU script fails), or None."""
    for candidate in ('/opt/homebrew/bin/bash', '/usr/local/bin/bash', shutil.which('bash')):
        if candidate and Path(candidate).is_file():
            try:
                done = subprocess.run([candidate, '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True, text=True,
                                      timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if done.stdout.strip().isdigit() and int(done.stdout.strip()) >= 4:
                return candidate
    return None
