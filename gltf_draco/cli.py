"""
cli.py
======
Command-line interface for gltf-draco.

Usage
-----
  gltf-draco compress model.glb
  gltf-draco compress model.glb -o compressed.glb --level 9
  gltf-draco decompress model.compressed.glb -o model.out.glb
  gltf-draco info model.glb
  gltf-draco batch ./models/ -o ./compressed/
"""

from __future__ import annotations

import argparse
import sys
import json
from pathlib import Path

from gltf_draco import compress, decompress, info


def _cmd_compress(args):
    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.with_stem(input_path.stem + ".compressed")

    print(f"Compressing {input_path} ...")
    stats = compress(
        input_path,
        output_path,
        compression_level=args.level,
        position_quantization=args.pos_quant,
        normal_quantization=args.norm_quant,
        texcoord_quantization=args.tex_quant,
    )
    print(
        f"  {stats['input_kb']} KB  →  {stats['output_kb']} KB  "
        f"({stats['reduction_pct']}% reduction)\n"
        f"  Meshes: {stats['meshes']}  |  Primitives compressed: {stats['primitives_compressed']}\n"
        f"  Saved to: {output_path}"
    )


def _cmd_decompress(args):
    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.with_stem(input_path.stem + ".decompressed")

    print(f"Decompressing {input_path} ...")
    stats = decompress(input_path, output_path)
    print(
        f"  {stats['input_kb']} KB  →  {stats['output_kb']} KB\n"
        f"  Primitives decompressed: {stats['primitives_decompressed']}\n"
        f"  Saved to: {output_path}"
    )


def _cmd_info(args):
    result = info(args.input)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        pad = 26
        print(f"\n  File: {args.input}")
        print(f"  {'Size':.<{pad}} {result['size_kb']} KB")
        print(f"  {'Meshes':.<{pad}} {result['meshes']}")
        print(f"  {'Primitives':.<{pad}} {result['primitives']}")
        print(f"  {'Draco compressed':.<{pad}} {'✓' if result['has_draco'] else '✗'}")
        print(f"  {'Draco primitives':.<{pad}} {result['draco_primitives']}")
        print(f"  {'Textures':.<{pad}} {result['textures']}")
        print(f"  {'Animations':.<{pad}} {result['animations']}")
        print(f"  {'Materials':.<{pad}} {result['materials']}")
        if result["extensions_used"]:
            print(f"  {'Extensions':.<{pad}} {', '.join(result['extensions_used'])}")
        print()


def _cmd_batch(args):
    input_dir = Path(args.input)
    output_dir = Path(args.output) if args.output else input_dir.parent / (input_dir.name + "_compressed")
    output_dir.mkdir(parents=True, exist_ok=True)

    files = list(input_dir.glob("*.glb")) + list(input_dir.glob("*.gltf"))
    if not files:
        print(f"No .glb or .gltf files found in {input_dir}")
        return

    total_in = total_out = 0
    print(f"Batch compressing {len(files)} files → {output_dir}\n")
    for f in files:
        out = output_dir / f.name
        try:
            stats = compress(f, out, compression_level=args.level)
            total_in += stats["input_kb"]
            total_out += stats["output_kb"]
            print(f"  ✓ {f.name:<40} {stats['input_kb']:>8} KB → {stats['output_kb']:>8} KB  ({stats['reduction_pct']}%)")
        except Exception as e:
            print(f"  ✗ {f.name:<40} FAILED: {e}")

    reduction = (1 - total_out / total_in) * 100 if total_in else 0
    print(f"\n  Total: {total_in:.1f} KB → {total_out:.1f} KB ({reduction:.1f}% reduction)")


def main():
    parser = argparse.ArgumentParser(
        prog="gltf-draco",
        description="Compress and decompress GLB/GLTF files with Draco mesh compression",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # compress
    p_compress = sub.add_parser("compress", help="Compress a GLB/GLTF file with Draco")
    p_compress.add_argument("input", help="Input .glb or .gltf file")
    p_compress.add_argument("-o", "--output", help="Output .glb file (default: <input>.compressed.glb)")
    p_compress.add_argument("--level", type=int, default=7, metavar="0-10", help="Compression level (default: 7)")
    p_compress.add_argument("--pos-quant", type=int, default=14, help="Position quantization bits (default: 14)")
    p_compress.add_argument("--norm-quant", type=int, default=10, help="Normal quantization bits (default: 10)")
    p_compress.add_argument("--tex-quant", type=int, default=12, help="Texcoord quantization bits (default: 12)")
    p_compress.set_defaults(func=_cmd_compress)

    # decompress
    p_decompress = sub.add_parser("decompress", help="Decompress a Draco-compressed GLB")
    p_decompress.add_argument("input", help="Input compressed .glb file")
    p_decompress.add_argument("-o", "--output", help="Output .glb file")
    p_decompress.set_defaults(func=_cmd_decompress)

    # info
    p_info = sub.add_parser("info", help="Inspect a GLB/GLTF file")
    p_info.add_argument("input", help="Input .glb or .gltf file")
    p_info.add_argument("--json", action="store_true", help="Output as JSON")
    p_info.set_defaults(func=_cmd_info)

    # batch
    p_batch = sub.add_parser("batch", help="Compress all GLB/GLTF files in a directory")
    p_batch.add_argument("input", help="Input directory")
    p_batch.add_argument("-o", "--output", help="Output directory (default: <input>_compressed/)")
    p_batch.add_argument("--level", type=int, default=7, help="Compression level (default: 7)")
    p_batch.set_defaults(func=_cmd_batch)

    args = parser.parse_args()
    try:
        args.func(args)
    except ImportError as e:
        print(f"\nError: {e}", file=sys.stderr)
        sys.exit(1)
    except FileNotFoundError as e:
        print(f"\nFile not found: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"\nError: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
