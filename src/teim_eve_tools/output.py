from contextlib import closing, contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def atomic_text_writer(path: Path, *, before_publish=None):
    """Replace the named output only after its complete text has been written."""
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False)
    temporary = Path(stream.name)
    try:
        with closing(stream):
            yield stream
        if before_publish is not None:
            before_publish()
        try:
            os.replace(temporary, path)
        except PermissionError as exc:
            raise PermissionError(f"Could not replace {path}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
