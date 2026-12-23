"""Read immutable enterprise inputs without sharing report-specific requirements."""
import copy
import json
import shutil
from pathlib import Path
from uuid import UUID
from app.generation.contracts import PlanInputError

# 快照复用 run 关闭了事实补提取、外部联络与受体补查，这些产物只落在来源 run
# 目录而非 frozen-facts.json，复用冻结事实不会自动带上；复制它们以保留数据。
SNAPSHOT_ARTIFACTS = (
    'receptor-lookup.json',
    'external-contact-lookup.json',
    'external-contact-discovery.json',
    'external-contact-catalog.json',
    'historical-cases.json',
    'company-location.json',
)


def load_fact_snapshot(data_dir, run_id, task_id):
    run_id = str(UUID(str(run_id)))
    try:
        frozen = json.loads((data_dir / 'plans' / run_id / 'frozen-facts.json').read_text(encoding='utf-8'))
        pack = frozen['base_pack']
        if str(frozen['base_task_id']) != str(task_id) or str(pack['task_id']) != str(task_id):
            raise PlanInputError('冻结事实必须属于同一企业事实任务')
        pack = copy.deepcopy(pack)
        pack['snapshot_overlay'] = copy.deepcopy(frozen.get('overlay') or {})
        return pack
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise PlanInputError('冻结企业事实不可用，请选择准备完成的生成记录') from exc


def load_run_pack(root, fallback):
    path = root / 'frozen-facts.json'
    if not path.is_file():
        return fallback
    frozen = json.loads(path.read_text(encoding='utf-8'))
    return {**frozen['base_pack'], 'document_type': frozen.get('document_type', 'emergency_plan')}


def copy_snapshot_artifacts(data_dir, snapshot_run_id, root) -> list[str]:
    """把来源 run 的补充产物带到复用 run，避免快照复用后受体/联络数据丢失。

    ``facts_snapshot_run_id`` 会关闭事实补提取、外部联络与受体补查；这些产物的
    落盘位置是来源 run 目录而非 frozen-facts.json，因此只复用冻结事实不会带上它们。
    这里直接复制（幂等，不覆盖已存在文件），使新报告仍能引用同一份受体/联络数据，
    且不再触发丰图或联络查询。
    """
    source = Path(data_dir) / 'plans' / str(UUID(str(snapshot_run_id)))
    root = Path(root)
    copied = []
    for name in SNAPSHOT_ARTIFACTS:
        src = source / name
        dst = root / name
        if src.is_file() and not dst.exists():
            shutil.copyfile(src, dst)
            copied.append(name)
    return copied
