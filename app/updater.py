"""CraftCAD integrated updater (GitHub Releases, Windows-first)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from PySide6.QtCore import QObject, QThread, Signal

APP_VERSION = "3.5.4"
REPOSITORY = "maksimbogomolov121-hash/CraftCAD"
MANIFEST_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/latest.json"
USER_DATA_NAMES = {"settings.json", "projects", "user_data", "userdata", "backups"}


def _version_tuple(value: str):
    parts = []
    for item in str(value).strip().split("."):
        digits = "".join(ch for ch in item if ch.isdigit())
        parts.append(int(digits or 0))
    return tuple((parts + [0, 0, 0, 0])[:4])


class UpdateWorker(QObject):
    finished = Signal(dict)
    failed = Signal(str)
    progress = Signal(int)

    def __init__(self, mode="check", update_info=None):
        super().__init__()
        self.mode = mode
        self.update_info = update_info or {}

    def run(self):
        try:
            if self.mode == "check":
                req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": "CraftCAD-Updater"})
                with urllib.request.urlopen(req, timeout=12) as response:
                    manifest = json.loads(response.read().decode("utf-8"))
                version = str(manifest.get("version", "")).strip()
                url = str(manifest.get("download_url", "")).strip()
                checksum = str(manifest.get("sha256", "")).strip().lower()
                if not version or not url.startswith("https://"):
                    raise ValueError("Файл latest.json заполнен неверно: нужны version и HTTPS download_url.")
                if checksum and (len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum)):
                    raise ValueError("В latest.json указан некорректный SHA-256.")
                manifest["version"] = version
                manifest["is_update"] = _version_tuple(version) > _version_tuple(APP_VERSION)
                self.finished.emit(manifest)
            elif self.mode == "download":
                self._download_and_stage()
        except Exception as exc:
            self.failed.emit(str(exc))

    def _download_and_stage(self):
        info = self.update_info
        url = str(info.get("download_url", ""))
        if not url.startswith("https://"):
            raise ValueError("Ссылка на обновление должна использовать HTTPS.")
        temp_root = Path(tempfile.mkdtemp(prefix="CraftCAD_update_"))
        archive = temp_root / "update.zip"
        req = urllib.request.Request(url, headers={"User-Agent": "CraftCAD-Updater"})
        digest = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=30) as response, archive.open("wb") as out:
            total = int(response.headers.get("Content-Length", 0) or 0)
            done = 0
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if total:
                    self.progress.emit(min(90, int(done * 90 / total)))
        expected = str(info.get("sha256", "")).lower().strip()
        if expected and digest.hexdigest() != expected:
            raise ValueError("Проверка SHA-256 не пройдена. Обновление отклонено.")

        extracted = temp_root / "package"
        extracted.mkdir()
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                name = member.filename.replace("\\", "/")
                pure = PurePosixPath(name)
                if pure.is_absolute() or ".." in pure.parts:
                    raise ValueError("Архив содержит небезопасный путь. Обновление отменено.")
                if member.is_dir():
                    continue
                zf.extract(member, extracted)
        payload = extracted / "app"
        if not payload.is_dir():
            raise ValueError("Неверная структура архива: ожидается папка app/ с файлами CraftCAD.")
        if getattr(sys, "frozen", False):
            expected_exe = Path(sys.executable).name
            if not (payload / expected_exe).is_file():
                raise ValueError(
                    "Этот пакет содержит исходники Python, а запущена EXE-сборка CraftCAD. "
                    "Для обновления EXE нужна сборка с исполняемым файлом "
                    f"{expected_exe} внутри папки app/."
                )
        elif not (payload / "main.py").is_file():
            raise ValueError("В архиве не найден app/main.py.")
        self.progress.emit(95)
        self._create_installer(temp_root, payload)
        self.finished.emit({"staged": True, "temp_root": str(temp_root)})

    def _create_installer(self, temp_root: Path, payload: Path):
        if os.name != "nt":
            raise RuntimeError("Автоматическая установка обновления пока поддерживается в Windows. Архив уже загружен.")
        app_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        pid = os.getpid()
        if getattr(sys, "frozen", False):
            launch = f' start "" "{Path(sys.executable).resolve()}"'
        else:
            launch = f' start "" "{sys.executable}" "{app_dir / "main.py"}"'
        script = temp_root / "apply_update.cmd"
        # Copy only application payload. Existing settings and user-created projects are preserved.
        script.write_text(
            "@echo off\r\nsetlocal\r\n"
            f'set "APP={app_dir}"\r\nset "SRC={payload}"\r\n'
            f":waitapp\r\ntasklist /FI \"PID eq {pid}\" | find \"{pid}\" >nul\r\n"
            "if not errorlevel 1 (timeout /t 1 /nobreak >nul & goto waitapp)\r\n"
            "robocopy \"%SRC%\" \"%APP%\" /E /R:2 /W:1 /XF settings.json /XD projects user_data userdata backups >nul\r\n"
            "if errorlevel 8 (echo Update copy failed. & pause & exit /b 1)\r\n"
            f"{launch}\r\n"
            "(goto) 2>nul & del \"%~f0\"\r\n",
            encoding="utf-8",
        )
        subprocess.Popen(["cmd.exe", "/c", "start", "", str(script)], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
