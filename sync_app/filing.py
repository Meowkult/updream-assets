"""Portable mapping. Preserve relative folders without assuming a particular project."""

from pathlib import Path

from file_bridge import MIRROR, NEW, leaf, norm, proper_dir


def folder_for(rel):
    parts = list(Path(rel).parts[:-1])
    if parts and norm(parts[0]) == norm(MIRROR):
        parts = parts[1:]
    return proper_dir("/".join(parts) if parts else NEW)


def name_for(rel):
    return leaf(Path(rel).name)


def unoccupied(path, name, taken):
    leaf(name)
    proper_dir(path)
    n = 1
    out = name
    while (norm(path), norm(out)) in taken:
        n += 1
        out = leaf(f"{Path(name).stem}-{n:02}{Path(name).suffix}")
    taken.add((norm(path), norm(out)))
    return out
