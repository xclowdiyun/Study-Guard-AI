"""Local CLI wrapper around RapidOCR for Study-Guard-AI PC mode."""

import argparse
import os
import sys

from rapidocr_onnxruntime import RapidOCR


def main():
    parser = argparse.ArgumentParser(description="Run local RapidOCR on an image.")
    parser.add_argument("--path", required=True, help="Path to input image")
    parser.add_argument("--output", default="", help="Path to output text file")
    args = parser.parse_args()

    if not os.path.exists(args.path):
        print(f"Input file not found: {args.path}", file=sys.stderr)
        sys.exit(1)

    engine = RapidOCR()
    result, _ = engine(args.path)
    lines = [item[1].strip() for item in (result or []) if len(item) >= 2 and str(item[1]).strip()]
    text = "\n".join(lines)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
