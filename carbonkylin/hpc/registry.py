"""Versioned software and site policy. Registration belongs to the host."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path


def fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def trusted_file(root: Path, relative: str) -> Path:
    """Require a regular file and disallow symlink redirection at every level."""
    if not isinstance(relative, str) or not re.fullmatch(r"[a-zA-Z0-9_./-]+", relative):
        raise ValueError("invalid artifact name")
    if relative.startswith("/") or any(p in ("", ".", "..") for p in relative.split("/")):
        raise ValueError("artifact must be relative to the approved root")
    path = root.resolve() / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError("missing or redirected file")
    return path


@dataclass(frozen=True)
class Software:
    name: str
    version: str
    image: str
    sha256: str
    executable: str
    outputs: tuple
    max_cpus: int = 8
    max_minutes: int = 120

    @property
    def key(self) -> str:
        return f"{self.name}@{self.version}"

    def describe(self) -> dict:
        return {"key": self.key, "sha256": self.sha256, "outputs": list(self.outputs),
                "max_cpus": self.max_cpus, "max_minutes": self.max_minutes}


class Registry:
    """Load approved executable/image pairs. Never accept a shell command."""

    def __init__(self, images: Path):
        self.images = Path(images).resolve()
        self._entries = {}

    @classmethod
    def load(cls, images: Path, manifest: Path):
        registry = cls(images)
        for row in json.loads(Path(manifest).read_text(encoding="utf-8")):
            registry.register(Software(**{**row, "outputs": tuple(row["outputs"])}))
        return registry

    def register(self, software: Software) -> None:
        for field in (software.name, software.version):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", field):
                raise ValueError("invalid software key")
        if not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*",
                            software.executable):
            raise ValueError("an absolute container executable is required")
        if not software.image.endswith(".sif") or not re.fullmatch(r"[0-9a-f]{64}", software.sha256):
            raise ValueError("pinned SIF required")
        if (type(software.outputs) is not tuple or not software.outputs
                or len(set(software.outputs)) != len(software.outputs)
                or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", x)
                       for x in software.outputs)):
            raise ValueError("an explicit output allowlist is required")
        if (type(software.max_cpus) is not int or not 1 <= software.max_cpus <= 4096
                or type(software.max_minutes) is not int or not 1 <= software.max_minutes <= 10080):
            raise ValueError("invalid site resource caps")
        if software.key in self._entries and self._entries[software.key] != software:
            raise ValueError("software version already pinned")
        self._verify(software)
        self._entries[software.key] = software

    def _verify(self, software: Software) -> Path:
        path = trusted_file(self.images, software.image)
        if fingerprint(path) != software.sha256:
            raise ValueError("image digest differs from registry")
        return path

    def list(self):
        return [self._entries[key].describe() for key in sorted(self._entries)]

    def resolve(self, key: str):
        if key not in self._entries:
            raise ValueError("software version not registered")
        entry = self._entries[key]
        return entry, self._verify(entry)

    def save(self, path: Path):
        rows = [asdict(self._entries[k]) for k in sorted(self._entries)]
        with Path(path).open("x", encoding="utf-8") as out:
            json.dump(rows, out, indent=2, sort_keys=True)
