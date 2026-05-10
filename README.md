[![PyPI version](https://badge.fury.io/py/gltf-draco.svg)](https://badge.fury.io/py/gltf-draco)
[![Python versions](https://img.shields.io/pypi/pyversions/gltf-draco.svg)](https://pypi.org/project/gltf-draco/)

# gltf-draco

**The missing Python package for Draco GLB compression.**

Compress and decompress `.glb` / `.gltf` files using [Google's Draco](https://google.github.io/draco/) mesh compression — with a clean Python API and CLI. No Node.js required.

---

## Why this exists

The Python ecosystem had all the pieces:
- `pygltflib` — parses GLB/GLTF files
- `DracoPy` — Python bindings for Draco encoding

But no package bridged them into a usable pipeline that correctly writes the `KHR_draco_mesh_compression` GLTF extension. This package does exactly that.

---

## Install

```bash
# Core (inspect only)
pip install gltf-draco

# With Draco compression support
pip install 'gltf-draco[draco]'
```

---

## Python API

```python
import gltf_draco

# Inspect a file (no DracoPy needed)
info = gltf_draco.info("model.glb")
# {
#   'size_kb': 4200.0, 'meshes': 3, 'primitives': 5,
#   'has_draco': False, 'draco_primitives': 0,
#   'textures': 2, 'animations': 0, 'materials': 3,
#   'extensions_used': []
# }

# Compress
stats = gltf_draco.compress("model.glb", "model.compressed.glb")
# {'input_kb': 4200.0, 'output_kb': 310.4, 'reduction_pct': 92.6, 'meshes': 3, 'primitives_compressed': 5}

# Compress with custom settings
stats = gltf_draco.compress(
    "model.glb",
    "model.compressed.glb",
    compression_level=9,        # 0–10, default 7
    position_quantization=14,   # higher = more precision, default 14
    normal_quantization=10,     # default 10
    texcoord_quantization=12,   # default 12
)

# Decompress back to standard GLB
gltf_draco.decompress("model.compressed.glb", "model.out.glb")
```

---

## CLI

```bash
# Inspect
gltf-draco info model.glb
gltf-draco info model.glb --json

# Compress
gltf-draco compress model.glb
gltf-draco compress model.glb -o out.glb --level 9

# Decompress
gltf-draco decompress model.compressed.glb -o model.out.glb

# Batch compress a directory
gltf-draco batch ./models/ -o ./compressed/
```

---

## Does compression affect quality?

**No visible quality loss** at default settings. Draco compresses geometry (vertex positions, indices) — textures, materials, and animations are untouched.

The `position_quantization` parameter controls precision. At `14` bits (default), the difference is sub-millimeter and visually indistinguishable. Lowering it to `10–11` gives slightly more compression with negligible visual change for typical web models.

---

## Typical results

| Model type         | Original | Compressed | Reduction |
|--------------------|----------|------------|-----------|
| Simple object      | 500 KB   | 45 KB      | 91%       |
| Character mesh     | 4.2 MB   | 310 KB     | 93%       |
| Architectural scan | 18 MB    | 1.4 MB     | 92%       |

*Textures are the dominant remaining size — use KTX2 compression separately for those.*

---

## Limitations

- `DracoPy` currently compresses position + triangle data. Normals and UVs fall back gracefully if unsupported.
- Draco compresses **static geometry only** — morph targets and skinning data are not affected.
- Always keep your original `.glb` — compressed files may not be editable in tools like Blender.

---

## License

MIT
