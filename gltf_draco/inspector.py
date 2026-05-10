"""
inspector.py
============
Non-destructive inspection of GLB/GLTF files.
"""

from __future__ import annotations
from pathlib import Path
from typing import Union

from pygltflib import GLTF2


def info(path: Union[str, Path]) -> dict:
    """
    Return metadata about a GLB/GLTF file without modifying it.

    Parameters
    ----------
    path : str | Path

    Returns
    -------
    dict
        {
          size_kb        : float,
          meshes         : int,
          primitives     : int,
          has_draco      : bool,
          textures       : int,
          animations     : int,
          materials      : int,
          extensions_used: list[str],
        }
    """
    path = Path(path)
    gltf = GLTF2().load(str(path))

    total_primitives = sum(
        len(m.primitives or []) for m in (gltf.meshes or [])
    )
    draco_primitives = sum(
        1
        for m in (gltf.meshes or [])
        for p in (m.primitives or [])
        if (p.extensions or {}).get("KHR_draco_mesh_compression")
    )

    return {
        "size_kb": round(path.stat().st_size / 1024, 1),
        "meshes": len(gltf.meshes or []),
        "primitives": total_primitives,
        "has_draco": draco_primitives > 0,
        "draco_primitives": draco_primitives,
        "textures": len(gltf.textures or []),
        "animations": len(gltf.animations or []),
        "materials": len(gltf.materials or []),
        "extensions_used": list(gltf.extensionsUsed or []),
    }
