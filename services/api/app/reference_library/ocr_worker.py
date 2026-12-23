"""Isolated, bounded local OCR process; models ship in the RapidOCR wheel."""
import json
import sys
from pathlib import Path


def main():
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR(intra_op_num_threads=4, inter_op_num_threads=2)
    result, _ = engine(sys.argv[1])
    rows = [{'text': row[1], 'confidence': float(row[2]), 'box': row[0]}
            for row in result or []]
    Path(sys.argv[2]).write_text(json.dumps(rows, ensure_ascii=False), encoding='utf8')


if __name__ == '__main__':
    main()
