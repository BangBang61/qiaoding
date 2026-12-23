"""CLI: batch query receptor scales from a JSON sample file."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from .models import ReceptorQuery
from .service import ReceptorScaleService


def load_queries(path: Path) -> list[ReceptorQuery]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("items") or data.get("receptors") or []
    if not isinstance(data, list):
        raise ValueError("输入文件必须是数组")
    return [ReceptorQuery(**{k: item.get(k) for k in
                             ("name", "kind", "county", "town", "current_value", "query")
                             if item.get(k) is not None})
            for item in data]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="受体规模检索（DeepSeek Search API）")
    parser.add_argument("--input", required=True, help="输入 JSON 样本文件")
    parser.add_argument("--output", required=True, help="输出 JSON 文件")
    parser.add_argument("--csv", help="可选：同时输出 CSV")
    parser.add_argument("--refresh", action="store_true", help="忽略缓存重新搜索/抽取")
    parser.add_argument("--cache-dir", help="覆盖缓存目录")
    parser.add_argument("--limit", type=int, help="只处理前 N 条")
    args = parser.parse_args(argv)

    queries = load_queries(Path(args.input))
    if args.limit:
        queries = queries[: args.limit]
    service = ReceptorScaleService.from_env()
    if args.cache_dir:
        from .cache import SearchCache
        service.cache = SearchCache(args.cache_dir)
    results = service.batch(queries, refresh=args.refresh)

    payload = [item.to_dict() for item in results]
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.csv:
        fields = ["name", "kind", "current_value", "found", "value", "unit", "metric",
                  "year", "confidence", "diff_pct", "source_url", "reason"]
        with Path(args.csv).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(payload)

    found = sum(1 for item in results if item.found)
    print(f"done: {found}/{len(results)} found")
    for item in results:
        print(f"{item.name} | found={item.found} | value={item.value} | "
              f"conf={item.confidence} | diff={item.diff_pct}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
