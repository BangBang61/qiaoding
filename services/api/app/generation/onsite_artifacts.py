"""Version-bound stage artifacts and assembled export bundles."""
import hashlib
import re
import os
import tempfile
from pathlib import Path
from typing import Literal
from pydantic import Field
from app.generation.onsite_contract import StrictModel, OnsiteResponse
from app.generation.onsite_content import public_response
from app.storage import atomic_json


def sha(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


BLOCK = re.compile(r'<!-- onsite:(onsite-[0-9]{3}):start -->\n(.*?)\n<!-- onsite:\1:end -->', re.S)


def blocks(markdown):
    matches = list(BLOCK.finditer(markdown))
    ids = [m[1] for m in matches]
    if len(ids) != len(set(ids)) or markdown.count('<!-- onsite:') != 2 * len(matches):
        raise ValueError('onsite_invalid_bounds')
    return matches


class OnsiteArtifact(StrictModel):
    schema_version: Literal['onsite-artifact-v1']
    display_version: Literal['onsite-display-v1']
    stage_file: str
    frozen_version: str | None
    response: OnsiteResponse
    display_response: OnsiteResponse
    markdown_sha256: str
    block_sha256: dict[str, str]


class OnsiteBundle(StrictModel):
    schema_version: Literal['onsite-bundle-v1']
    document_sha256: str
    artifacts: list[OnsiteArtifact] = Field(max_length=50)


def write_onsite_artifact(path: Path, response: OnsiteResponse, markdown: str, *, stage_file: str, frozen_version: str | None) -> None:
    artifact = OnsiteArtifact(schema_version='onsite-artifact-v1', display_version='onsite-display-v1',
        stage_file=stage_file, frozen_version=frozen_version, response=response, display_response=public_response(response),
        markdown_sha256=sha(markdown), block_sha256={m[1]: sha(m[0]) for m in blocks(markdown)})
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    os.close(fd)
    try:
        atomic_json(Path(temporary), artifact.model_dump())
        # Publish the complete file exclusively, so concurrent same-version
        # writers can never overwrite another attempt's artifact.
        os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def assemble_onsite_bundle(files: list[Path], markdown: str) -> dict | None:
    artifacts = []
    for file in files:
        stage_text = file.read_text(encoding='utf-8')
        artifact_path = file.parent / 'onsite' / (file.name + '.json')
        if '<!-- onsite:' not in stage_text and not artifact_path.is_file(): continue
        artifact = load_artifact(artifact_path)
        if artifact.stage_file != file.name or artifact.markdown_sha256 != sha(stage_text):
            raise ValueError('onsite_artifact_stale')
        artifacts.append(artifact)
    if not artifacts: return None
    bundle = OnsiteBundle(schema_version='onsite-bundle-v1', document_sha256=sha(markdown), artifacts=artifacts)
    validate_bundle(markdown, bundle.model_dump())
    return bundle.model_dump()


def load_artifact(path):
    import json
    try: return OnsiteArtifact.model_validate(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError): raise ValueError('onsite_artifact_invalid') from None


def validate_bundle(markdown, bundle):
    try: data = OnsiteBundle.model_validate(bundle)
    except (ValueError, TypeError): raise ValueError('onsite_artifact_invalid') from None
    if data.document_sha256 != sha(markdown): raise ValueError('onsite_artifact_stale')
    expected, cards = {}, {}
    for artifact in data.artifacts:
        if artifact.display_response != public_response(artifact.response): raise ValueError('onsite_artifact_invalid')
        local = {c.scenario_id: c for c in artifact.display_response.cards}
        if set(local) != set(artifact.block_sha256) or set(local) & set(cards): raise ValueError('onsite_artifact_invalid')
        cards.update(local)
        expected.update(artifact.block_sha256)
    actual = {m[1]: sha(m[0]) for m in blocks(markdown)}
    if set(actual) != set(expected): raise ValueError('onsite_artifact_invalid')
    if actual != expected: raise ValueError('onsite_artifact_stale')
    # Verify the structured display projects to exactly the bound public block.
    from app.generation.onsite_content import to_public_markdown
    for artifact in data.artifacts:
        projected = {m[1]: sha(m[0]) for m in blocks(to_public_markdown(artifact.response))}
        if projected != artifact.block_sha256: raise ValueError('onsite_artifact_invalid')
    return cards
