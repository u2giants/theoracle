"""Copy and verify document objects before switching the storage backend."""

from dataclasses import dataclass
from hashlib import sha256
from mimetypes import guess_type

from brain.storage import StorageClient, StorageError


@dataclass(frozen=True)
class VerifiedObject:
    key: str
    sha256: str
    size: int
    copied: bool


@dataclass(frozen=True)
class MigrationManifest:
    objects: tuple[VerifiedObject, ...]

    @property
    def copied(self) -> int:
        return sum(entry.copied for entry in self.objects)

    @property
    def skipped(self) -> int:
        return len(self.objects) - self.copied


def migrate_storage(
    source: StorageClient, destination: StorageClient, prefix: str
) -> MigrationManifest:
    """Verify destination bytes for each source key, leaving the source intact."""
    objects: list[VerifiedObject] = []
    for key in sorted(set(source.list(prefix))):
        if not key.startswith(prefix):
            raise StorageError("Source returned an object outside the migration prefix")
        data = source.download(key)
        digest = sha256(data).hexdigest()
        try:
            identical = sha256(destination.download(key)).hexdigest() == digest
        except StorageError as exc:
            if exc.status != 404:
                raise
            identical = False
        if not identical:
            content_type = guess_type(key)[0] or "application/octet-stream"
            destination.upload(key, data, content_type)
            if sha256(destination.download(key)).hexdigest() != digest:
                raise StorageError(f"SHA-256 verification failed for {key}")
        objects.append(VerifiedObject(key, digest, len(data), copied=not identical))
    return MigrationManifest(tuple(objects))
