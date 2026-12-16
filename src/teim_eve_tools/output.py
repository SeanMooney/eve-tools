from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


@contextmanager
def atomic_text_writer(path: Path, *, before_publish=None):
    """Replace the named output only after its complete text has been written."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            yield stream
            stream.close()
            if before_publish is not None:
                before_publish()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
