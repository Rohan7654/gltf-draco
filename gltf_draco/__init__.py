"""
gltf-draco
==========
Compress and decompress GLB/GLTF files with Draco mesh compression.

Quick start::

    import gltf_draco

    # Compress a GLB file
    stats = gltf_draco.compress("model.glb", "model.compressed.glb")
    print(stats)
    # {'input_kb': 4200, 'output_kb': 310, 'reduction_pct': 92.6, 'meshes': 3}

    # Decompress
    gltf_draco.decompress("model.compressed.glb", "model.out.glb")

    # Inspect a file
    info = gltf_draco.info("model.glb")
    print(info)
    # {'size_kb': 4200, 'meshes': 3, 'primitives': 5, 'has_draco': False, 'textures': 2}
"""

from gltf_draco.compressor import compress, decompress
from gltf_draco.inspector import info

__all__ = ["compress", "decompress", "info"]
__version__ = "0.1.0"
