"""Stage one syntax-cache implementation alongside the original replay and checker."""

import argparse
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
PROTOTYPE = HERE.parent


def prepare(variant: str, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    for path in PROTOTYPE.glob("*.ptalk"):
        shutil.copyfile(path, output / path.name)
    if variant == "original":
        return
    shutil.copyfile(HERE / "reader.ptalk", output / "reader.ptalk")
    if variant == "inline":
        shutil.copyfile(HERE / "inline.ptalk", output / "pages.ptalk")
        return
    if variant == "elements":
        for name in ["pages.ptalk", "cached_pages.ptalk", "checks.ptalk"]:
            shutil.copyfile(HERE / name, output / name)
        return
    for path in (HERE / variant).glob("*.ptalk"):
        shutil.copyfile(path, output / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=["original", "inline", "elements", "bulk", "coverage"])
    parser.add_argument("output", type=Path, help="A fresh source directory")
    options = parser.parse_args()
    prepare(options.variant, options.output)
