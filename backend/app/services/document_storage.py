"""Private local storage for uploaded learning documents."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from uuid import UUID, uuid4


class LocalPrivateDocumentStorage:
    def __init__(self, root: Path):
        self.root = root.expanduser().resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)

    def store(self, user_id: str, source: BinaryIO) -> str:
        owner = str(UUID(user_id))
        key = f"{owner}/{uuid4().hex}.upload"
        target = self._resolve(key)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.parent.chmod(0o700)

        temp_path: Path | None = None
        try:
            with NamedTemporaryFile(dir=target.parent, prefix=".upload-", delete=False) as temp:
                temp_path = Path(temp.name)
                os.chmod(temp_path, 0o600)
                while block := source.read(1024 * 1024):
                    temp.write(block)
            os.replace(temp_path, target)
            os.chmod(target, 0o600)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        return key

    def open(self, storage_key: str) -> BinaryIO:
        return self._resolve(storage_key).open("rb")

    def delete(self, storage_key: str) -> None:
        path = self._resolve(storage_key)
        path.unlink(missing_ok=True)
        parent = path.parent
        if parent != self.root and parent.exists():
            try:
                parent.rmdir()
            except OSError:
                pass

    def _resolve(self, storage_key: str) -> Path:
        relative = PurePosixPath(storage_key)
        if (
            relative.is_absolute()
            or not relative.parts
            or any(part in {"", ".", ".."} for part in relative.parts)
        ):
            raise ValueError("Invalid private document storage key")
        candidate = (self.root / Path(*relative.parts)).resolve()
        if candidate == self.root or self.root not in candidate.parents:
            raise ValueError("Invalid private document storage key")
        return candidate
