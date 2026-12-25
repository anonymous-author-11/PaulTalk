"""Run the syntax benchmark or its exhaustive check on the recorded source trees."""

import argparse
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def inputs(archive: ZipFile, folder: Path, verify: bool) -> list[str]:
    args = []
    for name in archive.read("modules").decode().splitlines():
        if not all(part.isidentifier() for part in name.split(".")):
            raise ValueError(name)
        source = folder / (name + ".ptalk")
        source.write_bytes(archive.read(name + ".source"))
        if verify:
            args.append(str(source))
            continue
        queries = folder / (name + ".queries")
        queries.write_bytes(archive.read(name + ".queries"))
        args.extend([name, str(source), str(queries)])
    return args


def replay(image: Path, verify: bool) -> None:
    env = {**os.environ, "PATH": str(ROOT / "executables") + os.pathsep + os.environ["PATH"]}
    with TemporaryDirectory() as folder, ZipFile(HERE / "workload.zip") as archive:
        subprocess.run([image.resolve(), *inputs(archive, Path(folder), verify)], env=env, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--verify", action="store_true", help="Run an executable built from verify.ptalk")
    options = parser.parse_args()
    replay(options.image, options.verify)
