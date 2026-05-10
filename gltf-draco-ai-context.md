# gltf-draco — AI Development Context

# =====================================

# Feed this entire file to your AI assistant as context before asking it

# to work on this package. It contains architecture, decisions, known issues,

# limitations, and next steps so the AI has complete situational awareness.

-----

## 1. WHAT THIS PACKAGE IS

`gltf-draco` is a Python package that compresses and decompresses `.glb` / `.gltf`
3D model files using Google’s Draco mesh compression algorithm.

**The gap it fills:**

- `pygltflib` can parse GLB/GLTF files but cannot encode/decode Draco data
- `DracoPy` can encode/decode Draco mesh data but knows nothing about GLB files
- No existing Python package bridges the two into a working pipeline
- The JS ecosystem has `gltf-pipeline` (CesiumGS) but that requires Node.js
- This package is a pure Python build-time tool — compress once, deploy smaller

**Primary use case:**
Run as a CLI or Python script before deploying 3D assets to the web. Compressed
files are loaded by Three.js (or any GLTF-compliant renderer) which handles
runtime decompression via a WASM decoder — no Python involved at runtime.

-----

## 2. PACKAGE STRUCTURE

```
gltf-draco/
├── gltf_draco/
│   ├── __init__.py        # Public API: compress(), decompress(), info()
│   ├── compressor.py      # Core pipeline — the hard part
│   ├── inspector.py       # info() — read-only, no DracoPy needed
│   └── cli.py             # CLI: compress / decompress / info / batch
├── tests/
│   └── test_compress.py   # Unit tests with synthetic GLB builder
├── pyproject.toml
└── README.md
```

-----

## 3. DEPENDENCIES

|Package  |Role                                      |Optional?         |
|---------|------------------------------------------|------------------|
|pygltflib|Parse/write GLB GLTF JSON + binary buffers|No                |
|numpy    |Array manipulation for mesh data          |No                |
|DracoPy  |Python bindings for Google Draco encoder  |Yes (extra: draco)|

Install:

```bash
pip install gltf-draco            # inspect only
pip install 'gltf-draco[draco]'   # with compression
```

DracoPy version: 1.4+
pygltflib version: 1.16+
Python: 3.8+

-----

## 4. PUBLIC API

```python
import gltf_draco

# ── info() ──────────────────────────────────────────────────────────────────
# Returns metadata without modifying the file. Does NOT require DracoPy.
result = gltf_draco.info("model.glb")
# Returns dict:
# {
#   "size_kb": float,
#   "meshes": int,
#   "primitives": int,
#   "has_draco": bool,
#   "draco_primitives": int,
#   "textures": int,
#   "animations": int,
#   "materials": int,
#   "extensions_used": list[str],
# }

# ── compress() ──────────────────────────────────────────────────────────────
stats = gltf_draco.compress(
    "model.glb",
    "model.compressed.glb",
    compression_level=7,        # int 0–10, default 7
    position_quantization=14,   # int bits, default 14 (lossless for most models)
    normal_quantization=10,     # int bits, default 10
    texcoord_quantization=12,   # int bits, default 12
)
# Returns dict:
# {
#   "input_kb": float,
#   "output_kb": float,
#   "reduction_pct": float,
#   "meshes": int,
#   "primitives_compressed": int,
# }

# ── decompress() ────────────────────────────────────────────────────────────
stats = gltf_draco.decompress("model.compressed.glb", "model.out.glb")
# Returns dict:
# {
#   "input_kb": float,
#   "output_kb": float,
#   "primitives_decompressed": int,
# }
```

-----

## 5. CLI

```bash
gltf-draco info model.glb
gltf-draco info model.glb --json

gltf-draco compress model.glb
gltf-draco compress model.glb -o out.glb --level 9
gltf-draco compress model.glb --pos-quant 11 --norm-quant 8 --tex-quant 10

gltf-draco decompress model.compressed.glb
gltf-draco decompress model.compressed.glb -o restored.glb

gltf-draco batch ./models/
gltf-draco batch ./models/ -o ./compressed/ --level 8
```

-----

## 6. CORE ARCHITECTURE — compressor.py

This is the most complex file. Understanding its internal flow is critical before
modifying it.

### compress() — Three-Pass Algorithm

**Pass 1: Categorise bufferViews**
Scans all mesh primitives to identify which bufferViews contain mesh geometry
(vertex/index data). Everything else (textures, skin matrices, morph targets,
etc.) is classified as non-mesh. Non-mesh bufferViews are copied unchanged into
the new buffer with their offsets recalculated.

```
old bufferViews → split into:
  mesh_bv_indices     → will be replaced by Draco blobs
  non_mesh_bv_indices → copied verbatim, offsets recalculated
```

**Pass 2: Remap non-mesh accessors**
Accessors that reference non-mesh bufferViews are rebuilt with updated
bufferView indices (old → new). Mesh accessors are NOT processed here —
they’ll be replaced by stub accessors in Pass 3.

**Pass 3: Compress each primitive**
For each mesh primitive, calls `_compress_primitive()` which:

1. Extracts positions array via `_accessor_to_numpy()`
1. Extracts face indices (or generates implicit indices if none)
1. Calls `DracoPy.encode()` to get compressed bytes
1. Appends Draco bytes as a new bufferView (no `target` field — spec requirement)
1. Creates **stub accessors** — accessors with correct count/type but NO bufferView
1. Injects `KHR_draco_mesh_compression` extension block into the primitive

If encoding fails for any primitive, `_copy_primitive_uncompressed()` is called
as a fallback — the primitive is preserved unchanged.

### The Stub Accessor Pattern (CRITICAL — often misunderstood)

The GLTF spec requires that when a primitive uses Draco compression, its
accessors must still exist in the accessors array BUT must NOT have a
`bufferView` field. They are “stubs” — metadata only.

```json
// Correct stub accessor (no bufferView):
{
  "componentType": 5126,
  "count": 1024,
  "type": "VEC3",
  "min": [0.0, 0.0, 0.0],
  "max": [1.0, 1.0, 0.0]
}

// Correct KHR_draco_mesh_compression extension on the primitive:
{
  "extensions": {
    "KHR_draco_mesh_compression": {
      "bufferView": 4,
      "attributes": {
        "POSITION": 0,
        "NORMAL": 1
      }
    }
  }
}
```

The `attributes` dict in the extension maps GLTF attribute names to Draco
attribute IDs. These IDs are assigned by DracoPy during encoding and must
match what the Draco decoder will produce at runtime.

### Buffer Layout After Compression

```
[ non-mesh data (textures, skin, etc.) | draco_blob_0 | pad | draco_blob_1 | pad | ... ]
```

All chunks are 4-byte aligned. The GLB binary blob must be 4-byte aligned in
total (required by GLB spec).

### _accessor_to_numpy()

Handles the full complexity of GLTF accessor reading:

- byteOffset on both the bufferView and the accessor
- byteStride (interleaved vertex buffers — a common export format from Blender)
- All componentType variants mapped to numpy dtypes
- All accessor type counts (SCALAR=1, VEC2=2, VEC3=3, VEC4=4, MAT2=4, etc.)

-----

## 7. KNOWN LIMITATIONS AND BUGS

### CRITICAL: DracoPy attribute support

DracoPy 1.4’s `encode()` function signature only reliably handles:

- `points` (positions as flat list of floats)
- `faces` (indices as flat list of ints)
- Quantization kwargs are accepted but their effect depends on build

**Normals, UVs, and other vertex attributes are NOT currently passed to
DracoPy.** The `_compress_primitive()` function only encodes positions + faces.
This means:

- Normals will be in the decompressed output but uncompressed in the Draco blob
- UV coordinates are similarly uncompressed
- The `draco_attributes` dict currently only maps `{"POSITION": 0}`
- A full implementation needs to extract normals/UVs and pass them to Draco,
  then map all attribute IDs correctly in the extension block

This is the #1 thing to fix. The correct approach is to use `smtk_draco` as
the compression backend instead of (or alongside) DracoPy, as it has full
attribute support per the GLTF extension spec.

### MEDIUM: decompress() only restores POSITION

The `decompress()` function uses `mesh_obj.points` and `mesh_obj.faces` from
DracoPy — it only reconstructs positions and indices. Normals/UVs that were
in the original compressed Draco blob would be lost. This is acceptable for
current scope (since we don’t compress them either) but needs fixing alongside
the encoding side.

### MEDIUM: External .bin buffer files not supported for .gltf input

`_get_binary()` handles:

- GLB binary blob ✓
- data: URI base64 embedded buffers ✓
- External .bin files referenced by URI ✗ (returns empty bytes)

If someone passes a `.gltf` + external `.bin` pair, the binary read will fail
silently. Need to add: if `buf.uri` is a plain filename (no `data:` prefix),
resolve it relative to the input file path and read from disk.

### LOW: No progress callback for large files

The compress() function processes everything synchronously with no progress
reporting. For large files (50+ MB) this feels unresponsive. A `progress_callback`
parameter (called with 0.0–1.0 float) would improve usability.

### LOW: Accessor min/max not recalculated after quantization

Stub accessors copy min/max from the original accessor. After Draco quantization,
the actual decoded values may differ slightly. The GLTF spec says min/max should
be the actual values post-decode. This is technically a spec violation at high
quantization levels (but functionally harmless for rendering).

### LOW: No validation that output is loadable by Three.js

No post-compression validation step. Would be useful to have a dry-run or
validate mode that checks the output GLTF JSON is well-formed without actually
writing the file.

-----

## 8. WHAT NEEDS TO BE BUILT NEXT (PRIORITY ORDER)

### P0: Full attribute compression (normals, UVs, colors)

Switch compression backend to `smtk_draco` or update DracoPy usage to pass
all vertex attributes. Update `_compress_primitive()` to:

1. Extract NORMAL, TEXCOORD_0, TEXCOORD_1, COLOR_0 arrays
1. Pass to Draco encoder as generic attributes
1. Get back attribute IDs from the encoder
1. Map all of them in the `KHR_draco_mesh_compression.attributes` dict
1. Create stub accessors for each attribute
1. Update decompress() to restore all attributes from the Draco blob

### P1: External .bin file support

In `_get_binary()`, add:

```python
# Handle external .bin file
if buf.uri and not buf.uri.startswith("data:"):
    bin_file = input_path.parent / buf.uri
    return bin_file.read_bytes()
```

### P1: `optimize()` convenience function

A single function that chains: compress + optional texture optimization.

```python
gltf_draco.optimize("model.glb", "model.optimized.glb",
    draco=True,
    draco_level=7,
    # Future: ktx2=True  # texture compression
)
```

### P2: smtk_draco backend support

Add a `backend` parameter to compress():

```python
gltf_draco.compress("model.glb", "out.glb", backend="smtk_draco")
gltf_draco.compress("model.glb", "out.glb", backend="dracopy")  # default
```

smtk_draco gives full attribute support but requires a C build step.

### P2: KTX2 / Basis texture compression

Add `texture_compress()` and integrate into `optimize()`. Use `pillow` +
`basisu` CLI or the `ktx` Python bindings. Would compress embedded PNG/JPEG
textures in the GLB to KTX2 format using the `KHR_texture_basisu` extension.
This is often a bigger win than Draco for texture-heavy models.

### P2: EXT_meshopt_compression support

Alternative to Draco. Uses `meshoptimizer` library. Better for morph targets
and skinning data. Some renderers prefer it. Would need a separate
`compress_meshopt()` function or a `method` parameter.

### P3: Progress callback

```python
gltf_draco.compress("model.glb", "out.glb",
    on_progress=lambda pct: print(f"{pct:.0%}"))
```

### P3: Validation mode

```python
result = gltf_draco.validate("model.compressed.glb")
# {"valid": True, "warnings": [], "draco_primitives": 5}
```

### P3: Python 3.12+ type hints cleanup

Replace `Union[str, Path]` with `str | Path` throughout once Python 3.9
minimum is set.

-----

## 9. GLTF / DRACO SPEC KNOWLEDGE

### GLTF binary buffer layout

A GLB file is:

```
[12-byte header][JSON chunk][BIN chunk]

Header: magic(4) version(4) length(4)
JSON chunk: chunkLength(4) chunkType=0x4E4F534A(4) chunkData(N)
BIN chunk:  chunkLength(4) chunkType=0x004E4942(4) chunkData(N)
```

All chunk lengths must be 4-byte aligned. JSON chunk padded with spaces (0x20),
BIN chunk padded with zeros (0x00).

### GLTF accessor → binary data

```
accessor.bufferView → bufferView index
bufferView.byteOffset + accessor.byteOffset → start of data in BIN chunk
bufferView.byteStride → if set, data is interleaved (stride between elements)
accessor.componentType → dtype (5126=float32, 5123=uint16, 5125=uint32, ...)
accessor.type → element shape (SCALAR, VEC2, VEC3, VEC4, MAT2, MAT3, MAT4)
accessor.count → number of elements
```

### KHR_draco_mesh_compression spec

Full spec: https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Khronos/KHR_draco_mesh_compression

Key rules:

1. The extension is added to `primitive.extensions`
1. It contains: `{"bufferView": N, "attributes": {"POSITION": 0, "NORMAL": 1, ...}}`
1. The `bufferView` must NOT have a `target` field (unlike regular geometry bufferViews)
1. The primitive’s accessors must have NO `bufferView` field (they’re stubs)
1. The `attributes` dict maps GLTF attribute semantic names to Draco attribute IDs
1. The Draco attribute IDs are determined at encode time — the encoder assigns them
1. `extensionsUsed` AND `extensionsRequired` must both list `"KHR_draco_mesh_compression"`

### Draco attribute IDs (conventional, not mandated by spec)

```
POSITION  → 0
NORMAL    → 1
COLOR_0   → 2
TEXCOORD_0 → 3
TEXCOORD_1 → 4
JOINTS_0  → 5
WEIGHTS_0 → 6
```

These are conventional. The actual IDs returned by DracoPy/smtk_draco at
encode time are what must go in the extension attributes dict.

### DracoPy API (current)

```python
import DracoPy

# Encode
compressed_bytes = DracoPy.encode(
    points=[x,y,z, x,y,z, ...],   # flat list, float
    faces=[i,j,k, i,j,k, ...],    # flat list, int
    pos_quantization_bits=14,
    normal_quantization_bits=10,
    tex_coord_quantization_bits=12,
    compression_level=7,           # 0-10
)

# Decode
mesh = DracoPy.decode(compressed_bytes)
mesh.points  # flat array of floats → reshape(-1, 3) for positions
mesh.faces   # flat array of ints → reshape(-1, 3) for triangles
```

### smtk_draco API (preferred alternative backend)

```python
from smtk_draco import Encoder, Decoder

enc = Encoder()
enc.set_attribute_quantization(0, 14)  # position, 14 bits
enc.set_attribute_quantization(1, 10)  # normal, 10 bits
compressed = enc.encode_mesh(positions, normals, uvs, indices)

dec = Decoder()
result = dec.decode_mesh(compressed)
# result.positions, result.normals, result.uvs, result.indices
```

smtk_draco is better for full attribute support but requires a compiled wheel.
Available on PyPI: `pip install smtk-draco`

-----

## 10. TEST ARCHITECTURE

Tests use a `make_minimal_glb()` helper that builds a valid GLB in memory
(one triangle, positions + indices, no textures) using raw struct packing —
no dependency on any 3D asset files.

Tests are marked `@pytest.mark.skipif(not DracoPy available)` for compression
tests so the test suite runs in environments without DracoPy installed (for CI
where only the inspect functionality is tested).

To add new tests: copy the `make_minimal_glb()` pattern and extend the GLB
with whatever data you need (normals, UVs, textures as base64 data URIs, etc.).

-----

## 11. RELEASE CHECKLIST (for PyPI publish)

1. Update version in `pyproject.toml` and `gltf_draco/__init__.py`
1. Run `pytest` — all tests pass
1. Test on a real GLB from TripoSR or InstantMesh output
1. Verify output loads in Three.js with DRACOLoader
1. `python -m build` → creates `dist/`
1. `twine check dist/*` → no errors
1. `twine upload --repository testpypi dist/*` → test upload
1. `pip install --index-url https://test.pypi.org/simple/ gltf-draco[draco]` → smoke test
1. `twine upload dist/*` → production PyPI

-----

## 12. FULL SOURCE FILES

### gltf_draco/**init**.py

```python
from gltf_draco.compressor import compress, decompress
from gltf_draco.inspector import info

__all__ = ["compress", "decompress", "info"]
__version__ = "0.1.0"
```

### gltf_draco/inspector.py

```python
from __future__ import annotations
from pathlib import Path
from typing import Union
from pygltflib import GLTF2

def info(path: Union[str, Path]) -> dict:
    path = Path(path)
    gltf = GLTF2().load(str(path))
    total_primitives = sum(len(m.primitives or []) for m in (gltf.meshes or []))
    draco_primitives = sum(
        1 for m in (gltf.meshes or [])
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
```

### pyproject.toml (key fields)

```toml
[project]
name = "gltf-draco"
version = "0.1.0"
requires-python = ">=3.8"
dependencies = ["pygltflib>=1.16", "numpy>=1.21"]

[project.optional-dependencies]
draco = ["DracoPy>=1.4"]
dev = ["pytest>=7", "pytest-cov", "black", "ruff"]

[project.scripts]
gltf-draco = "gltf_draco.cli:main"
```

-----

## 13. EXAMPLE: FULL PIPELINE IN A DJANGO/FASTAPI BACKEND

```python
# views.py / router.py
import gltf_draco
from pathlib import Path
import tempfile

def upload_model(file):
    with tempfile.TemporaryDirectory() as tmp:
        original = Path(tmp) / "original.glb"
        compressed = Path(tmp) / "compressed.glb"

        original.write_bytes(file.read())

        # Check if already compressed
        meta = gltf_draco.info(original)
        if not meta["has_draco"]:
            stats = gltf_draco.compress(original, compressed)
            print(f"Compressed {stats['reduction_pct']}%")
            final = compressed.read_bytes()
        else:
            final = original.read_bytes()

        # Upload final to S3/CDN
        upload_to_storage(final, "model.glb")
```

-----

## 14. EXAMPLE: CI/CD ASSET PIPELINE

```bash
#!/bin/bash
# compress_assets.sh — run in CI before deploy

pip install 'gltf-draco[draco]'
gltf-draco batch ./public/models/ -o ./public/models-compressed/

# Check compression worked
python -c "
import gltf_draco, sys
for f in __import__('pathlib').Path('./public/models-compressed/').glob('*.glb'):
    info = gltf_draco.info(f)
    if not info['has_draco'] and info['meshes'] > 0:
        print(f'WARNING: {f.name} not compressed')
        sys.exit(1)
print('All models verified compressed')
"
```

-----

*Context generated for gltf-draco v0.1.0*
*Primary dependencies: pygltflib 1.16+, DracoPy 1.4+, numpy 1.21+*
*Python: 3.8+*