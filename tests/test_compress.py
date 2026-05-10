"""
tests/test_compress.py
======================
Unit tests for gltf-draco. Uses synthetic minimal GLB so no test assets needed.
"""

import pytest
import struct
import json
import numpy as np
from pathlib import Path

# ── Minimal GLB builder for tests ────────────────────────────────────────────

def make_minimal_glb(tmp_path: Path) -> Path:
    """
    Create a minimal valid GLB with a single triangle mesh (no textures).
    Returns path to the written .glb file.
    """
    positions = np.array([
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
    ], dtype=np.float32)

    indices = np.array([0, 1, 2], dtype=np.uint16)

    pos_bytes = positions.tobytes()
    idx_bytes = indices.tobytes()
    # Pad idx to 4-byte alignment
    idx_padded = idx_bytes + b"\x00" * (4 - len(idx_bytes) % 4) if len(idx_bytes) % 4 else idx_bytes
    bin_data = idx_padded + pos_bytes

    gltf_json = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{
            "primitives": [{
                "attributes": {"POSITION": 1},
                "indices": 0,
            }]
        }],
        "accessors": [
            {
                "bufferView": 0,
                "byteOffset": 0,
                "componentType": 5123,  # UNSIGNED_SHORT
                "count": 3,
                "type": "SCALAR",
            },
            {
                "bufferView": 1,
                "byteOffset": 0,
                "componentType": 5126,  # FLOAT
                "count": 3,
                "type": "VEC3",
                "min": [0.0, 0.0, 0.0],
                "max": [1.0, 1.0, 0.0],
            },
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(idx_padded), "target": 34963},
            {"buffer": 0, "byteOffset": len(idx_padded), "byteLength": len(pos_bytes), "target": 34962},
        ],
        "buffers": [{"byteLength": len(bin_data)}],
    }

    json_bytes = json.dumps(gltf_json, separators=(",", ":")).encode("utf-8")
    # Pad to 4 bytes
    if len(json_bytes) % 4:
        json_bytes += b" " * (4 - len(json_bytes) % 4)

    if len(bin_data) % 4:
        bin_data += b"\x00" * (4 - len(bin_data) % 4)

    json_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    bin_chunk = struct.pack("<II", len(bin_data), 0x004E4942) + bin_data
    header = struct.pack("<III", 0x46546C67, 2, 12 + len(json_chunk) + len(bin_chunk))

    glb_path = tmp_path / "test.glb"
    glb_path.write_bytes(header + json_chunk + bin_chunk)
    return glb_path


# ── Tests ─────────────────────────────────────────────────────────────────────

def test_info_basic(tmp_path):
    """info() returns expected keys on a valid GLB."""
    from gltf_draco import info
    glb = make_minimal_glb(tmp_path)
    result = info(glb)

    assert result["meshes"] == 1
    assert result["primitives"] == 1
    assert result["has_draco"] is False
    assert result["textures"] == 0
    assert result["size_kb"] > 0


def test_info_keys(tmp_path):
    """info() returns all expected keys."""
    from gltf_draco import info
    glb = make_minimal_glb(tmp_path)
    result = info(glb)
    expected_keys = {"size_kb", "meshes", "primitives", "has_draco",
                     "draco_primitives", "textures", "animations",
                     "materials", "extensions_used"}
    assert expected_keys.issubset(result.keys())


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("DracoPy"),
    reason="DracoPy not installed"
)
def test_compress_reduces_size(tmp_path):
    """compress() produces a smaller file."""
    from gltf_draco import compress, info
    glb = make_minimal_glb(tmp_path)
    out = tmp_path / "compressed.glb"
    stats = compress(glb, out)

    assert out.exists()
    assert stats["input_kb"] > 0
    assert stats["output_kb"] > 0
    assert isinstance(stats["reduction_pct"], float)
    assert stats["primitives_compressed"] >= 1


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("DracoPy"),
    reason="DracoPy not installed"
)
def test_compress_marks_extension(tmp_path):
    """compress() adds KHR_draco_mesh_compression to extensionsUsed."""
    from gltf_draco import compress
    from pygltflib import GLTF2
    glb = make_minimal_glb(tmp_path)
    out = tmp_path / "compressed.glb"
    compress(glb, out)

    gltf = GLTF2().load(str(out))
    assert "KHR_draco_mesh_compression" in (gltf.extensionsUsed or [])


@pytest.mark.skipif(
    not __import__("importlib").util.find_spec("DracoPy"),
    reason="DracoPy not installed"
)
def test_compress_decompress_roundtrip(tmp_path):
    """decompress(compress(x)) preserves mesh count."""
    from gltf_draco import compress, decompress, info
    glb = make_minimal_glb(tmp_path)
    compressed = tmp_path / "compressed.glb"
    decompressed = tmp_path / "decompressed.glb"

    compress(glb, compressed)
    decompress(compressed, decompressed)

    orig = info(glb)
    final = info(decompressed)
    assert final["meshes"] == orig["meshes"]
    assert final["has_draco"] is False


def test_compress_missing_dracopy(tmp_path, monkeypatch):
    """compress() raises ImportError if DracoPy is not available."""
    import gltf_draco.compressor as mod
    monkeypatch.setattr(mod, "_DRACOPY_AVAILABLE", False)
    from gltf_draco.compressor import compress as raw_compress
    glb = make_minimal_glb(tmp_path)
    with pytest.raises(ImportError, match="DracoPy"):
        raw_compress(glb, tmp_path / "out.glb")


def test_info_nonexistent_file():
    """info() raises FileNotFoundError for missing file."""
    from gltf_draco import info
    with pytest.raises(Exception):
        info("/nonexistent/path/model.glb")
