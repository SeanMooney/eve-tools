"""Verify an archived uvbox launcher on its target platform."""

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path


def main(archive: Path) -> None:
    metadata = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with metadata.open("rb") as stream:
        version = tomllib.load(stream)["project"]["version"]
    with tempfile.TemporaryDirectory(prefix="eve-tools-launcher-") as directory:
        root = Path(directory)
        shutil.unpack_archive(archive, root)
        executable = root / ("eve-tools.exe" if os.name == "nt" else "eve-tools")
        env = dict(os.environ, HOME=directory, USERPROFILE=directory,
                   XDG_DATA_HOME=str(root / "data"), XDG_CONFIG_HOME=str(root / "config"),
                   XDG_STATE_HOME=str(root / "state"), XDG_CACHE_HOME=str(root / "cache"),
                   APPDATA=str(root / "Roaming"), LOCALAPPDATA=str(root / "Local"),
                   EVE_TOOLS_CONFIG_DIR="")
        for arguments, input_text, status, output in (
            (["--version"], "", 0, f"eve-tools {version}\n"),
            (["auth", "list"], "", 0, "[]\n"),
            (["market", "sell", "--public-only"], "invalid inventory\n", 2, ""),
        ):
            result = subprocess.run(
                [executable, *arguments], input=input_text, env=env, cwd=root,
                capture_output=True, encoding="utf-8", timeout=300,
            )
            if result.returncode != status or result.stdout != output:
                raise RuntimeError(f"Unexpected result for {arguments!r} from {archive}: {result!r}")
            if status == 2 and "Inventory line 1" not in result.stderr:
                raise RuntimeError(f"Missing inventory diagnostic from {archive}: {result.stderr!r}")
    print(f"Verified {archive.name}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
