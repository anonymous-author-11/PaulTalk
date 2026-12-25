"""Assemble one walk with the original prototype's lookup and benchmark clients."""

import argparse
from pathlib import Path
import shutil

WALKS = Path(__file__).resolve().parent
PROTOTYPE = WALKS.parent
VARIANTS = "original per_search cursor_walk frames pending ranges recursive definitions value_frames".split()
VARIANTS += ["marked", "multimap", "records", "catalog"]


def prepare(variant: str, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    for path in PROTOTYPE.glob("*.ptalk"):
        shutil.copyfile(path, output / path.name)
    shutil.copyfile(WALKS / "measure.ptalk", output / "measure.ptalk")
    if variant == "original":
        return
    if variant == "catalog":
        shutil.copyfile(PROTOTYPE / "factoring/spellings.ptalk", output / "spellings.ptalk")
        return
    if variant in ["multimap", "records"]:
        source = "bindings" if variant == "multimap" else "records"
        shutil.copyfile(PROTOTYPE / "factoring" / (source + ".ptalk"), output / "bindings.ptalk")
        return
    if variant == "marked":
        shutil.copyfile(PROTOTYPE / "factoring/marks.ptalk", output / "marks.ptalk")
    walker = variant
    cursor = "cursor"
    if variant in ["frames", "pending"]:
        walker = "cursor_walk"
        cursor = variant
    source = (WALKS / (walker + ".ptalk")).read_text()
    if walker in ["per_search", "cursor_walk", "definitions"]:
        shutil.copyfile(WALKS / (cursor + ".ptalk"), output / "cursor.ptalk")
    if cursor != "cursor":
        source = source.replace("Buffer[i32].new(2 * (@size + 1))", "@size")
    lookup = output / "lookup.ptalk"
    _, name, rest = lookup.read_text().partition("class NameLookup")
    if not name:
        raise ValueError("The prototype no longer contains NameLookup")
    lookup.write_text(source.rstrip() + "\n\n" + name + rest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=VARIANTS)
    parser.add_argument("output", type=Path, help="A new directory for this variant")
    args = parser.parse_args()
    prepare(args.variant, args.output)
