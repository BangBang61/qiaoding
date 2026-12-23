# -*- coding: utf-8 -*-
"""生成过程实时监视：尾随运行目录下的 stage-times.jsonl，打印阶段进度、耗时与 token 用量。

生成过程会在 <DATA_DIR>/plans/<run_id>/ 下实时写入：
  - stage-times.jsonl：run_start / stage_start / stage_finish / run_end 事件
  - usage-summary.json：WeKnora 写作调用与其它模型调用的聚合 token 统计
  - manifest.json：整篇结束时最后写入

用法（在 backend 目录下，与生成并行另开一个进程）：
    python record_stage_times.py                  # 自动找最新进行中的运行并跟随
    python record_stage_times.py --run-id <id>    # 指定运行
    python record_stage_times.py --data-dir data --interval 2
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
STAGE_FILE_RE = re.compile(r"^阶段(\d{2})_")


def _env_data_dir() -> str:
    try:
        for line in (BACKEND / '.env').read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line.startswith('DATA_DIR='):
                value = line.split('=', 1)[1].strip()
                if value and not value.lower().startswith(('d:', 'c:')):
                    return value
    except OSError:
        pass
    return 'data'


def newest_run(plans_dir: Path, after: float | None = None) -> Path | None:
    """优先返回最新「进行中」（尚无 manifest.json）的运行目录。"""
    if not plans_dir.is_dir():
        return None
    dirs = [p for p in plans_dir.iterdir() if p.is_dir()]
    if after is not None:
        dirs = [p for p in dirs if p.stat().st_mtime >= after]
    if not dirs:
        return None
    active = [p for p in dirs if not (p / 'manifest.json').is_file()]
    pool = active or dirs
    return max(pool, key=lambda p: p.stat().st_mtime)


def _fmt_duration(value) -> str:
    if not isinstance(value, (int, float)):
        return '-'
    if value >= 60:
        return f'{value / 60:.1f}min'
    return f'{value:.1f}s'


def _fmt_tokens(usage) -> str:
    if not isinstance(usage, dict):
        return 'tokens=unavailable'
    prompt = usage.get('prompt_tokens')
    completion = usage.get('completion_tokens')
    total = usage.get('total_tokens')
    if total is None and isinstance(prompt, int) and isinstance(completion, int):
        total = prompt + completion
    return f'tokens={prompt if prompt is not None else "-"}/{completion if completion is not None else "-"}/{total if total is not None else "-"}（入/出/合计）'


def _stage_label(event: dict) -> str:
    direction = event.get('direction') or ''
    base = f"阶段{int(event.get('stage') or 0):02d}"
    if direction:
        base += f"·{direction}"
    return base


def _print_event(event: dict) -> None:
    kind = event.get('event')
    if kind == 'run_start':
        print(f"[监控] 运行开始 run={event.get('run_id')} 类型={event.get('document_type')} "
              f"计划阶段数={event.get('planned_stages')} 企业={event.get('company_name') or '-'}",
              flush=True)
    elif kind == 'run_stage' or kind == 'stage_start':
        print(f"[监控] ▶ {_stage_label(event)} {event.get('name') or ''} 开始 "
              f"({event.get('started_at', '')})", flush=True)
    elif kind == 'stage_finish':
        mark = '✔' if event.get('status') == 'draft' else '✘'
        parts = [f"[监控] {mark} {_stage_label(event)} {event.get('name') or ''} "
                 f"{'完成' if event.get('status') == 'draft' else '失败'}",
                 f"耗时={_fmt_duration(event.get('duration_s'))}",
                 _fmt_tokens(event.get('usage'))]
        if event.get('model_id'):
            parts.append(f"模型={event.get('model_id')}")
        if event.get('error'):
            parts.append(f"错误={event.get('error')}")
        print(' | '.join(parts), flush=True)
    elif kind == 'run_end':
        print(f"[监控] 运行结束 status={event.get('status')} 总耗时={_fmt_duration(event.get('duration_s'))} "
              f"失败阶段={event.get('failed_stage_count', 0)} "
              f"总tokens={event.get('total_tokens', '-')}", flush=True)


def _read_complete_lines(path: Path, start_line: int):
    """读取 stage-times.jsonl 中新增的完整行，返回 (events, next_line_index)。"""
    try:
        raw = path.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return [], start_line
    parts = raw.split('\n')
    complete = parts[:-1]
    events = []
    for line in complete[start_line:]:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
    return events, len(complete)


def _print_summary(finishes: list[dict], run_dir: Path) -> None:
    if finishes:
        print("\n阶段耗时与用量汇总：", flush=True)
        print(f"{'阶段':<10}{'名称':<28}{'状态':<7}{'耗时(s)':>10}{'入/出/合计 tokens':>26}  模型", flush=True)
        for event in finishes:
            usage = event.get('usage') if isinstance(event.get('usage'), dict) else {}
            prompt = usage.get('prompt_tokens', '-')
            completion = usage.get('completion_tokens', '-')
            total = usage.get('total_tokens', '-')
            if total == '-' and isinstance(prompt, int) and isinstance(completion, int):
                total = prompt + completion
            print(f"{_stage_label(event):<10}{(event.get('name') or '')[:26]:<28}"
                  f"{'完成' if event.get('status') == 'draft' else '失败':<7}"
                  f"{(event.get('duration_s') or 0):>10.1f}"
                  f"{f'{prompt}/{completion}/{total}':>26}  {event.get('model_id') or '-'}",
                  flush=True)
    summary_path = run_dir / 'usage-summary.json'
    if summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            summary = {}
        if summary:
            weknora = summary.get('weknora') or {}
            other = summary.get('other_model_calls') or {}
            total = summary.get('total') or {}
            print("\n用量统计（usage-summary.json）：", flush=True)
            print(f"  WeKnora 写作调用：{weknora.get('calls', 0)} 次，tokens "
                  f"{weknora.get('prompt_tokens', 0)}/{weknora.get('completion_tokens', 0)}/"
                  f"{weknora.get('total_tokens', 0)}（入/出/合计）"
                  + (f"，不可用阶段={weknora.get('usage_unavailable_stages')}"
                     if weknora.get('usage_unavailable_stages') else ''), flush=True)
            print(f"  其它模型调用：{other.get('calls', 0)} 次（可用 {other.get('usage_reported_calls', 0)}），"
                  f"tokens {other.get('input_tokens', 0)}/{other.get('output_tokens', 0)}/"
                  f"{other.get('total_tokens', 0)}", flush=True)
            print(f"  合计 tokens：入 {total.get('prompt_tokens', 0)} / 出 {total.get('completion_tokens', 0)}"
                  f" / 合计 {total.get('total_tokens', 0)}", flush=True)
            if summary.get('cost_note'):
                print(f"  说明：{summary['cost_note']}", flush=True)


def _fallback_follow(run_dir: Path, interval: float, grace: int) -> int:
    """旧运行没有 stage-times.jsonl 时，按阶段文件 mtime 粗粒度显示完成。"""
    seen: set[str] = set()
    last_end = run_dir.stat().st_mtime
    quiet = 0
    print(f"[监控] {run_dir.name} 无 stage-times.jsonl，退回阶段文件监视", flush=True)
    while True:
        stages_dir = run_dir / 'stages'
        files = sorted(stages_dir.glob('阶段*.md'), key=lambda p: p.stat().st_mtime) if stages_dir.is_dir() else []
        for path in files:
            if path.name in seen:
                continue
            seen.add(path.name)
            end = path.stat().st_mtime
            print(f"[监控] ✔ {path.name} 完成 耗时≈{end - last_end:.1f}s", flush=True)
            last_end = end
            quiet = 0
        if (run_dir / 'manifest.json').is_file():
            quiet += 1
            if quiet >= grace:
                return 0
        time.sleep(interval)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='监视生成过程的阶段耗时与 token 用量')
    parser.add_argument('--data-dir', default=None, help='企业任务所在数据目录；默认读 .env 的 DATA_DIR')
    parser.add_argument('--run-id', default=None, help='指定运行 ID；缺省自动找最新进行中的运行')
    parser.add_argument('--interval', type=float, default=2.0)
    parser.add_argument('--grace', type=int, default=5, help='manifest 出现后连续 N 轮无新事件即退出')
    parser.add_argument('--wait', type=float, default=1200.0, help='等待进行中运行出现的秒数上限')
    parser.add_argument('--after', type=float, default=None, help='只认 mtime 不早于该 Unix 时间戳的运行目录')
    args = parser.parse_args()

    data_dir = Path(args.data_dir or _env_data_dir())
    plans_dir = (data_dir / 'plans').resolve()
    if not plans_dir.is_dir():
        print(f"[监控] 无 plans 目录：{plans_dir}", file=sys.stderr)
        return 2

    if args.run_id:
        run_dir = plans_dir / args.run_id
        if not run_dir.is_dir():
            print(f"[监控] 运行目录不存在：{run_dir}", file=sys.stderr)
            return 2
    else:
        run_dir = None
        deadline = time.time() + args.wait
        while time.time() < deadline:
            run_dir = newest_run(plans_dir, args.after)
            if run_dir is not None and ((run_dir / 'stage-times.jsonl').is_file()
                                        or not (run_dir / 'manifest.json').is_file()):
                break
            run_dir = None
            time.sleep(args.interval)
        if run_dir is None:
            print(f"[监控] 等待 {args.wait}s 后仍无进行中或新生成的运行目录", file=sys.stderr)
            return 2

    events_path = run_dir / 'stage-times.jsonl'
    print(f"[监控] 运行目录：{run_dir.name}", flush=True)
    if not events_path.is_file() and run_dir.is_dir() and not (run_dir / 'manifest.json').is_file():
        # 新运行可能尚未写出首个事件，短暂等待；若始终没有则走旧文件监视。
        for _ in range(max(1, int(5 / max(args.interval, 0.2)))):
            if events_path.is_file() or (run_dir / 'manifest.json').is_file():
                break
            time.sleep(args.interval)
        if not events_path.is_file():
            return _fallback_follow(run_dir, args.interval, args.grace)
    if not events_path.is_file():
        print(f"[监控] 该运行没有 stage-times.jsonl（旧版本运行），且已结束", file=sys.stderr)
        return 2

    line_index = 0
    finishes: list[dict] = []
    quiet = 0
    run_ended = False
    while True:
        if run_dir.is_dir():
            events, line_index = _read_complete_lines(events_path, line_index)
        else:
            events = []
        if events:
            quiet = 0
            for event in events:
                _print_event(event)
                if event.get('event') == 'stage_finish':
                    finishes.append(event)
                elif event.get('event') == 'run_end':
                    run_ended = True
        manifest_exists = (run_dir / 'manifest.json').is_file()
        if manifest_exists or run_ended:
            quiet += 1
            if quiet >= args.grace:
                break
        time.sleep(args.interval)
    # 结束时再读一次剩余事件，避免 manifest 与事件写在同一轮。
    events, line_index = _read_complete_lines(events_path, line_index)
    for event in events:
        _print_event(event)
        if event.get('event') == 'stage_finish':
            finishes.append(event)
    _print_summary(finishes, run_dir)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
