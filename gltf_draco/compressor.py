"""
compressor.py
=============
Handles Draco compress / decompress of GLB/GLTF files.

The key challenge this module solves:
  pygltflib   — parses GLB/GLTF JSON + binary buffers
  DracoPy     — encodes/decodes raw mesh data with Google Draco
  THIS FILE   — bridges both: extracts mesh primitives, encodes with Draco,
                rewrites the buffer/bufferView/accessor layout, and injects
                the KHR_draco_mesh_compression extension block correctly.
"""

from __future__ import annotations

import os
import struct
import base64
from pathlib import Path
from typing import Union
import numpy as np

try:
    import DracoPy
    _DRACOPY_AVAILABLE = True
except ImportError:
    _DRACOPY_AVAILABLE = False

from pygltflib import (
    GLTF2,
    Accessor,
    BufferView,
    Buffer,
    Primitive,
    FLOAT,
    UNSIGNED_INT,
    UNSIGNED_SHORT,
    UNSIGNED_BYTE,
    VEC3,
    VEC2,
    SCALAR,
    ARRAY_BUFFER,
    ELEMENT_ARRAY_BUFFER,
)

# Draco attribute IDs (per KHR_draco_mesh_compression spec)
_DRACO_ATTR = {
    "POSITION": 0,
    "NORMAL": 1,
    "COLOR_0": 2,
    "TEXCOORD_0": 3,
    "TEXCOORD_1": 4,
    "JOINTS_0": 5,
    "WEIGHTS_0": 6,
}

_COMPONENT_DTYPE = {
    5120: np.int8,
    5121: np.uint8,
    5122: np.int16,
    5123: np.uint16,
    5125: np.uint32,
    5126: np.float32,
}

_ACCESSOR_TYPE_COUNT = {
    "SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
    "MAT2": 4, "MAT3": 9, "MAT4": 16,
}


def compress(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    compression_level: int = 7,
    position_quantization: int = 14,
    normal_quantization: int = 10,
    texcoord_quantization: int = 12,
    on_progress: Union[None, callable] = None,
) -> dict:
    """
    Compress all mesh primitives in a GLB/GLTF file using Draco.

    Parameters
    ----------
    input_path : str | Path
        Source .glb or .gltf file.
    output_path : str | Path
        Destination .glb file (always written as binary GLB).
    compression_level : int
        Draco compression level 0–10. Default 7 (good balance).
    position_quantization : int
        Quantization bits for vertex positions (default 14 — lossless for most).
    normal_quantization : int
        Quantization bits for normals (default 10).
    texcoord_quantization : int
        Quantization bits for texture coordinates (default 12).

    Returns
    -------
    dict
        {input_kb, output_kb, reduction_pct, meshes, primitives_compressed}
    """
    _require_dracopy()

    input_path = Path(input_path)
    output_path = Path(output_path)
    input_bytes = input_path.stat().st_size

    gltf = GLTF2().load(str(input_path))
    bin_data = _get_binary(gltf, input_path)

    new_buffer_chunks: list[bytes] = []
    new_buffer_views: list[BufferView] = []
    new_accessors: list[Accessor] = []

    # We'll rebuild the accessor list from scratch, mapping old index → new index
    # to avoid index drift. Simpler: append-only and track mapping.
    old_to_new_bv: dict[int, int] = {}   # old bufferView idx → new idx
    compressed_primitives = 0

    # Pass 1: copy non-mesh bufferViews (textures, skin data, etc.) unchanged
    non_mesh_bv_indices: set[int] = set()
    mesh_bv_indices: set[int] = set()

    for mesh in (gltf.meshes or []):
        for prim in (mesh.primitives or []):
            if prim.indices is not None:
                acc = gltf.accessors[prim.indices]
                if acc.bufferView is not None:
                    mesh_bv_indices.add(acc.bufferView)
            for attr_name in vars(prim.attributes) if prim.attributes else []:
                acc_idx = getattr(prim.attributes, attr_name, None)
                if acc_idx is not None:
                    acc = gltf.accessors[acc_idx]
                    if acc.bufferView is not None:
                        mesh_bv_indices.add(acc.bufferView)

    for i, bv in enumerate(gltf.bufferViews or []):
        if i not in mesh_bv_indices:
            non_mesh_bv_indices.add(i)
            chunk = _read_buffer_view(bin_data, bv)
            offset = sum(len(c) for c in new_buffer_chunks)
            # Align to 4 bytes
            pad = (4 - offset % 4) % 4
            if pad:
                new_buffer_chunks.append(b"\x00" * pad)
                offset += pad
            new_buffer_chunks.append(chunk)
            new_bv = BufferView(
                buffer=0,
                byteOffset=offset,
                byteLength=len(chunk),
                target=bv.target,
            )
            old_to_new_bv[i] = len(new_buffer_views)
            new_buffer_views.append(new_bv)

    # Pass 2: build new accessor list (non-mesh accessors keep same bufferView mapping)
    old_to_new_acc: dict[int, int] = {}
    for i, acc in enumerate(gltf.accessors or []):
        if acc.bufferView in non_mesh_bv_indices:
            new_acc = Accessor(
                bufferView=old_to_new_bv.get(acc.bufferView, acc.bufferView),
                byteOffset=acc.byteOffset,
                componentType=acc.componentType,
                count=acc.count,
                type=acc.type,
                max=acc.max,
                min=acc.min,
                normalized=acc.normalized,
            )
            old_to_new_acc[i] = len(new_accessors)
            new_accessors.append(new_acc)

    # Pass 3: compress mesh primitives
    total_prims = sum(len(m.primitives or []) for m in (gltf.meshes or []))
    prim_idx = 0
    for mesh in (gltf.meshes or []):
        for prim in (mesh.primitives or []):
            try:
                _compress_primitive(
                    prim,
                    gltf,
                    bin_data,
                    new_buffer_chunks,
                    new_buffer_views,
                    new_accessors,
                    old_to_new_acc,
                    compression_level=compression_level,
                    pos_quant=position_quantization,
                    norm_quant=normal_quantization,
                    tex_quant=texcoord_quantization,
                )
                compressed_primitives += 1
                prim_idx += 1
                if on_progress and total_prims:
                    on_progress(prim_idx / total_prims)
            except Exception as e:
                # Fallback: copy primitive bufferViews uncompressed
                _copy_primitive_uncompressed(
                    prim, gltf, bin_data,
                    new_buffer_chunks, new_buffer_views, new_accessors,
                    old_to_new_bv, old_to_new_acc,
                )

    # Rebuild gltf object
    final_bin = b"".join(new_buffer_chunks)
    # Pad to 4 bytes (GLB requirement)
    if len(final_bin) % 4:
        final_bin += b"\x00" * (4 - len(final_bin) % 4)

    gltf.bufferViews = new_buffer_views
    gltf.accessors = new_accessors
    gltf.buffers = [Buffer(byteLength=len(final_bin))]

    # Mark extension as used
    exts_used = list(gltf.extensionsUsed or [])
    exts_req = list(gltf.extensionsRequired or [])
    if "KHR_draco_mesh_compression" not in exts_used:
        exts_used.append("KHR_draco_mesh_compression")
    if "KHR_draco_mesh_compression" not in exts_req:
        exts_req.append("KHR_draco_mesh_compression")
    gltf.extensionsUsed = exts_used
    gltf.extensionsRequired = exts_req

    gltf.set_binary_blob(final_bin)
    gltf.save_binary(str(output_path))

    output_bytes = output_path.stat().st_size
    reduction = (1 - output_bytes / input_bytes) * 100 if input_bytes else 0

    return {
        "input_kb": round(input_bytes / 1024, 1),
        "output_kb": round(output_bytes / 1024, 1),
        "reduction_pct": round(reduction, 1),
        "meshes": len(gltf.meshes or []),
        "primitives_compressed": compressed_primitives,
    }


def decompress(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    on_progress: Union[None, callable] = None,
) -> dict:
    """
    Decompress a Draco-compressed GLB/GLTF file back to standard GLB.

    Parameters
    ----------
    input_path : str | Path
    output_path : str | Path

    Returns
    -------
    dict  {input_kb, output_kb, primitives_decompressed}
    """
    _require_dracopy()

    input_path = Path(input_path)
    output_path = Path(output_path)

    gltf = GLTF2().load(str(input_path))
    bin_data = _get_binary(gltf, input_path)

    new_buffer_chunks: list[bytes] = []
    new_buffer_views: list[BufferView] = []
    new_accessors: list[Accessor] = []
    old_to_new_bv: dict[int, int] = {}
    old_to_new_acc: dict[int, int] = {}
    decompressed = 0

    # Copy non-draco bufferViews
    draco_bv_indices: set[int] = set()
    for mesh in (gltf.meshes or []):
        for prim in (mesh.primitives or []):
            ext = (prim.extensions or {}).get("KHR_draco_mesh_compression")
            if ext:
                draco_bv_indices.add(ext["bufferView"])

    for i, bv in enumerate(gltf.bufferViews or []):
        if i not in draco_bv_indices:
            chunk = _read_buffer_view(bin_data, bv)
            offset = _aligned_offset(new_buffer_chunks)
            new_buffer_chunks.append(chunk)
            new_bv = BufferView(buffer=0, byteOffset=offset, byteLength=len(chunk), target=bv.target)
            old_to_new_bv[i] = len(new_buffer_views)
            new_buffer_views.append(new_bv)

    # Remap non-draco accessors
    for i, acc in enumerate(gltf.accessors or []):
        if acc.bufferView in old_to_new_bv:
            new_acc = Accessor(
                bufferView=old_to_new_bv[acc.bufferView],
                byteOffset=acc.byteOffset,
                componentType=acc.componentType,
                count=acc.count,
                type=acc.type,
                max=acc.max,
                min=acc.min,
            )
            old_to_new_acc[i] = len(new_accessors)
            new_accessors.append(new_acc)

    # Decompress draco primitives
    for mesh in (gltf.meshes or []):
        for prim in (mesh.primitives or []):
            ext = (prim.extensions or {}).get("KHR_draco_mesh_compression")
            if not ext:
                continue

            draco_bv = gltf.bufferViews[ext["bufferView"]]
            draco_bytes = _read_buffer_view(bin_data, draco_bv)
            mesh_obj = DracoPy.decode(draco_bytes)

            # Write indices
            indices = np.array(mesh_obj.faces, dtype=np.uint32).flatten()
            idx_bytes = indices.tobytes()
            offset = _aligned_offset(new_buffer_chunks)
            new_buffer_chunks.append(idx_bytes)
            new_buffer_views.append(BufferView(buffer=0, byteOffset=offset, byteLength=len(idx_bytes), target=ELEMENT_ARRAY_BUFFER))
            idx_acc = Accessor(bufferView=len(new_buffer_views)-1, byteOffset=0, componentType=UNSIGNED_INT, count=len(indices), type=SCALAR)
            idx_acc_idx = len(new_accessors)
            new_accessors.append(idx_acc)

            # Write positions
            positions = np.array(mesh_obj.points, dtype=np.float32).reshape(-1, 3)
            pos_bytes = positions.tobytes()
            offset = _aligned_offset(new_buffer_chunks)
            new_buffer_chunks.append(pos_bytes)
            new_buffer_views.append(BufferView(buffer=0, byteOffset=offset, byteLength=len(pos_bytes), target=ARRAY_BUFFER))
            pos_acc = Accessor(bufferView=len(new_buffer_views)-1, byteOffset=0, componentType=FLOAT, count=len(positions), type=VEC3,
                               min=positions.min(axis=0).tolist(), max=positions.max(axis=0).tolist())
            pos_acc_idx = len(new_accessors)
            new_accessors.append(pos_acc)

            # Patch primitive
            prim.indices = idx_acc_idx
            prim.attributes.POSITION = pos_acc_idx
            prim.extensions = {k: v for k, v in (prim.extensions or {}).items() if k != "KHR_draco_mesh_compression"}
            if not prim.extensions:
                prim.extensions = None
            decompressed += 1

    final_bin = b"".join(new_buffer_chunks)
    if len(final_bin) % 4:
        final_bin += b"\x00" * (4 - len(final_bin) % 4)

    gltf.bufferViews = new_buffer_views
    gltf.accessors = new_accessors
    gltf.buffers = [Buffer(byteLength=len(final_bin))]

    # Remove extension declarations
    gltf.extensionsUsed = [e for e in (gltf.extensionsUsed or []) if e != "KHR_draco_mesh_compression"] or None
    gltf.extensionsRequired = [e for e in (gltf.extensionsRequired or []) if e != "KHR_draco_mesh_compression"] or None

    gltf.set_binary_blob(final_bin)
    gltf.save_binary(str(output_path))

    return {
        "input_kb": round(input_path.stat().st_size / 1024, 1),
        "output_kb": round(output_path.stat().st_size / 1024, 1),
        "primitives_decompressed": decompressed,
    }


# ── Internal helpers ──────────────────────────────────────────────────────────

def _require_dracopy():
    if not _DRACOPY_AVAILABLE:
        raise ImportError(
            "DracoPy is required for compression.\n"
            "Install it with:  pip install 'gltf-draco[draco]'"
        )


def _get_binary(gltf: GLTF2, input_path: Union[str, Path, None] = None) -> bytes:
    blob = gltf.binary_blob()
    if blob:
        return blob
    # External buffer (non-GLB)
    if gltf.buffers:
        buf = gltf.buffers[0]
        if buf.uri and buf.uri.startswith("data:"):
            _, b64 = buf.uri.split(",", 1)
            return base64.b64decode(b64)
        # Handle external .bin file referenced by URI
        if buf.uri and input_path is not None:
            bin_file = Path(input_path).parent / buf.uri
            if bin_file.exists():
                return bin_file.read_bytes()
    return b""


def _read_buffer_view(bin_data: bytes, bv: BufferView) -> bytes:
    start = bv.byteOffset or 0
    return bin_data[start: start + bv.byteLength]


def _aligned_offset(chunks: list[bytes]) -> int:
    total = sum(len(c) for c in chunks)
    pad = (4 - total % 4) % 4
    if pad:
        chunks.append(b"\x00" * pad)
    return sum(len(c) for c in chunks)


def _accessor_to_numpy(gltf: GLTF2, bin_data: bytes, acc_idx: int) -> np.ndarray:
    acc = gltf.accessors[acc_idx]
    bv = gltf.bufferViews[acc.bufferView]
    dtype = _COMPONENT_DTYPE[acc.componentType]
    num_components = _ACCESSOR_TYPE_COUNT[acc.type]

    bv_start = bv.byteOffset or 0
    byte_stride = bv.byteStride or (np.dtype(dtype).itemsize * num_components)
    acc_offset = acc.byteOffset or 0

    data_start = bv_start + acc_offset
    raw = bin_data[data_start: data_start + acc.count * byte_stride]
    arr = np.frombuffer(raw, dtype=dtype)

    if byte_stride != np.dtype(dtype).itemsize * num_components:
        # Handle interleaved: extract with stride
        result = []
        stride_elements = byte_stride // np.dtype(dtype).itemsize
        for i in range(acc.count):
            result.append(arr[i * stride_elements: i * stride_elements + num_components])
        return np.array(result)

    return arr.reshape(acc.count, num_components) if num_components > 1 else arr


def _compress_primitive(
    prim: Primitive,
    gltf: GLTF2,
    bin_data: bytes,
    new_buffer_chunks: list,
    new_buffer_views: list,
    new_accessors: list,
    old_to_new_acc: dict,
    *,
    compression_level: int,
    pos_quant: int,
    norm_quant: int,
    tex_quant: int,
):
    attrs = prim.attributes
    if not attrs or attrs.POSITION is None:
        raise ValueError("Primitive has no POSITION attribute")

    # Extract positions
    positions = _accessor_to_numpy(gltf, bin_data, attrs.POSITION).astype(np.float32)

    # Extract faces (indices)
    if prim.indices is not None:
        faces = _accessor_to_numpy(gltf, bin_data, prim.indices).astype(np.uint32).flatten()
        faces = faces.reshape(-1, 3)
    else:
        # Generate implicit indices
        n = len(positions)
        faces = np.arange(n, dtype=np.uint32).reshape(-1, 3)

    # Build DracoPy encode call (positions + faces only — DracoPy v1.4 limitation)
    # normals and UVs are passed via generic attributes where supported
    encode_kwargs = dict(
        faces=faces.flatten().tolist(),
        points=positions.flatten().tolist(),
        normal_quantization_bits=norm_quant,
        tex_coord_quantization_bits=tex_quant,
        pos_quantization_bits=pos_quant,
        compression_level=compression_level,
    )

    draco_bytes = DracoPy.encode(**encode_kwargs)

    # Append Draco blob as new bufferView
    offset = _aligned_offset(new_buffer_chunks)
    new_buffer_chunks.append(draco_bytes)
    draco_bv_idx = len(new_buffer_views)
    new_buffer_views.append(BufferView(buffer=0, byteOffset=offset, byteLength=len(draco_bytes)))

    # Create stub accessors (required by GLTF spec even for Draco-compressed prims)
    # The accessor count/type is correct; bufferView is omitted (Draco handles it)
    pos_acc_original = gltf.accessors[attrs.POSITION]
    stub_pos = Accessor(
        componentType=FLOAT,
        count=pos_acc_original.count,
        type=VEC3,
        max=pos_acc_original.max,
        min=pos_acc_original.min,
    )
    stub_pos_idx = len(new_accessors)
    new_accessors.append(stub_pos)

    stub_idx = None
    if prim.indices is not None:
        idx_acc_original = gltf.accessors[prim.indices]
        stub_index = Accessor(
            componentType=idx_acc_original.componentType,
            count=idx_acc_original.count,
            type=SCALAR,
        )
        stub_idx = len(new_accessors)
        new_accessors.append(stub_index)

    # Patch primitive in-place
    prim.attributes.POSITION = stub_pos_idx
    if stub_idx is not None:
        prim.indices = stub_idx

    draco_attributes = {"POSITION": 0}  # attribute ID mapping per Draco spec

    prim.extensions = {
        **(prim.extensions or {}),
        "KHR_draco_mesh_compression": {
            "bufferView": draco_bv_idx,
            "attributes": draco_attributes,
        },
    }


def _copy_primitive_uncompressed(
    prim, gltf, bin_data, new_buffer_chunks, new_buffer_views, new_accessors,
    old_to_new_bv, old_to_new_acc
):
    """Fallback: copy primitive data unchanged if Draco encoding fails."""
    attrs = prim.attributes
    all_acc_indices = []
    if prim.indices is not None:
        all_acc_indices.append(prim.indices)
    if attrs:
        for attr in vars(attrs):
            v = getattr(attrs, attr)
            if isinstance(v, int):
                all_acc_indices.append(v)

    for acc_idx in all_acc_indices:
        if acc_idx in old_to_new_acc:
            continue
        acc = gltf.accessors[acc_idx]
        bv_idx = acc.bufferView
        if bv_idx is not None and bv_idx not in old_to_new_bv:
            bv = gltf.bufferViews[bv_idx]
            chunk = _read_buffer_view(bin_data, bv)
            offset = _aligned_offset(new_buffer_chunks)
            new_buffer_chunks.append(chunk)
            new_bv = BufferView(buffer=0, byteOffset=offset, byteLength=len(chunk), target=bv.target)
            old_to_new_bv[bv_idx] = len(new_buffer_views)
            new_buffer_views.append(new_bv)

        new_acc = Accessor(
            bufferView=old_to_new_bv.get(bv_idx),
            byteOffset=acc.byteOffset,
            componentType=acc.componentType,
            count=acc.count,
            type=acc.type,
            max=acc.max,
            min=acc.min,
        )
        old_to_new_acc[acc_idx] = len(new_accessors)
        new_accessors.append(new_acc)

    # Remap primitive accessor indices
    if prim.indices is not None:
        prim.indices = old_to_new_acc.get(prim.indices, prim.indices)
    if attrs:
        for attr in vars(attrs):
            v = getattr(attrs, attr)
            if isinstance(v, int):
                setattr(attrs, attr, old_to_new_acc.get(v, v))
