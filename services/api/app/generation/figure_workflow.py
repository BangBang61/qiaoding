"""Attach figure artifacts after writing, using the same chapter evidence snapshot."""
import json
from pathlib import Path

from app.storage import atomic_json


def build_figure_context(chapter, fact_view, facts: str, chapter_text: str) -> str:
    if chapter is not None:
        context = {'mode': 'frozen', 'stage_key': chapter.get('stage_key'),
                   'frozen_version': chapter['frozen_version'],
                   'requirements': chapter['requirements'], 'matches': chapter['matches'],
                   'fact_view': json.loads(chapter['fact_view']['text'])}
    else:
        context = {'mode': 'legacy_pending', 'fact_view': fact_view, 'text': facts}
    context['chapter_draft'] = chapter_text
    context['chapter_review_status'] = 'pending'
    return json.dumps(context, ensure_ascii=False, separators=(',', ':'))


def generate_run_figures(text, files, contexts, *, root, settings, frozen_version=None,
                         kind_map=None, data_dir=None, task_id=None):
    """Figure failure is isolated from chapter status and evidence readiness."""
    from app.figures.contracts import find_placeholders, has_figure_placeholder
    index = {'version': 1, 'figures': []}
    if not settings.figures_enabled or not has_figure_placeholder(text) or not files:
        return index
    directory = Path(root) / 'figures'
    try:
        from app.figures.service import plan_figures, render_index
        from app.model_config import create_figure_model
        # 平面图落点底图：先尝试从企业资料（厂区平面布置来源图）或运行目录暂存到 figures/planpoint/。
        try:
            from app.figures.planpoint.integration import prepare_base_image
            prepare_base_image(directory, data_dir=data_dir, task_id=task_id)
        except Exception:
            pass
        chapter_contexts = {path.name: build_figure_context(*contexts[path.name]) for path in files}
        # Pair occurrences, rather than local ids: duplicate captions receive a
        # suffix in the assembled document and must retain their own chapter.
        per_occurrence = [chapter_contexts[path.name] for path in files
                          for _ in find_placeholders(path.read_text(encoding='utf-8'))]
        placeholders = find_placeholders(text)
        if len(per_occurrence) != len(placeholders):
            raise ValueError('figure_chapter_mapping_mismatch')
        fact_contexts = {placeholder.figure_id: context
                         for placeholder, context in zip(placeholders, per_occurrence)}
        model = create_figure_model()
        index = plan_figures(text, out_dir=directory, model=model,
            knowledge_base_ids=(), max_calls=settings.figures_max_calls,
            fact_contexts=fact_contexts, frozen_version=frozen_version,
            kind_map=kind_map)
        return render_index(index, directory)
    except Exception as exc:
        # Provider exceptions can contain credentials. Store the type only.
        index['error'] = type(exc).__name__
        try:
            atomic_json(directory / 'index.json', index)
        except OSError:
            pass
        return index


def attach_task_sources(text, index, *, data_dir, task_id, root,
                        company_name=None):
    """Source images do not require the optional model figure-generation switch."""
    from app.figures.bindings import load_bindings
    from app.figures.contracts import FigureRecord, find_placeholders
    from app.figures.source_catalog import attach_source_figures
    if not index.get('figures'):
        index['figures'] = [FigureRecord(figure_id=p.figure_id, title=p.title,
            kind='source', status='placeholder', placeholder=p.placeholder,
            caption=p.caption, caption_number=p.caption_number).to_dict()
            for p in find_placeholders(text)]
    bindings = load_bindings(
        Path(data_dir) / 'enterprise-facts' / str(task_id) / 'figure-bindings.json')
    return attach_source_figures(index, data_dir, task_id, Path(root) / 'figures',
                                 bindings=bindings, company_name=company_name)
