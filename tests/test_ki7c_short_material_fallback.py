"""P0: W1 清洗材料返回空 items 时，仅以 raw 材料作一次受控恢复。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from bonsai_office.model import runtime
from bonsai_office.model import schema


class FakeItem:
    id = "pptx-01"
    artifact_type = "pptx"
    constraints = {}
    intent = "演示文稿"


def _candidate_output():
    return schema.loads_model_output(
        '''{"items":[{"checklist_item_id":"pptx-01","kind":"pptx","title":"T","blocks":[{"type":"slide","slide_kind":"content","title":"页标题","paragraph":"正文内容"}]}]}'''
    )


def _result(output, *, retries=1, wall=2.0):
    return SimpleNamespace(
        output=output,
        attempts=["empty items"] if not output.items else [],
        retry_count=retries,
        wall_seconds=wall,
    )


def test_empty_after_stripping_retries_with_raw_material(monkeypatch):
    monkeypatch.setenv("BONSAI_MATERIAL_STRIP", "1")
    monkeypatch.setattr(runtime, "read_material_texts", lambda _path: {"source.txt": "raw source"})
    from bonsai_office import materials_clean

    monkeypatch.setattr(materials_clean, "strip_for_prompt", lambda text: "cleaned source")
    seen = []
    outputs = [schema.loads_model_output('{"items":[]}'), _candidate_output()]

    def fake_generate(_request, materials, _checklist, **kwargs):
        seen.append(dict(materials))
        return _result(outputs.pop(0), retries=1 if len(seen) == 1 else 0, wall=2.0)

    monkeypatch.setattr(runtime, "generate", fake_generate)
    content = runtime.item_to_content(item=FakeItem(), request="做PPT", kind="pptx")

    assert content["checklist_item_id"] == "pptx-01"
    assert seen == [{"source.txt": "cleaned source"}, {"source.txt": "raw source"}]


def test_no_raw_retry_when_cleaned_attempt_has_content(monkeypatch):
    monkeypatch.setenv("BONSAI_MATERIAL_STRIP", "1")
    monkeypatch.setattr(runtime, "read_material_texts", lambda _path: {"source.txt": "raw source"})
    from bonsai_office import materials_clean

    monkeypatch.setattr(materials_clean, "strip_for_prompt", lambda text: "cleaned source")
    seen = []

    def fake_generate(_request, materials, _checklist, **kwargs):
        seen.append(dict(materials))
        return _result(_candidate_output(), retries=0, wall=1.0)

    monkeypatch.setattr(runtime, "generate", fake_generate)
    runtime.item_to_content(item=FakeItem(), request="做PPT", kind="pptx")
    assert seen == [{"source.txt": "cleaned source"}]


def test_raw_fallback_empty_remains_explicit_failure(monkeypatch):
    monkeypatch.setenv("BONSAI_MATERIAL_STRIP", "1")
    monkeypatch.setattr(runtime, "read_material_texts", lambda _path: {"source.txt": "raw source"})
    from bonsai_office import materials_clean

    monkeypatch.setattr(materials_clean, "strip_for_prompt", lambda text: "cleaned source")
    seen = []

    def fake_generate(_request, materials, _checklist, **kwargs):
        seen.append(dict(materials))
        return _result(schema.loads_model_output('{"items":[]}'))

    monkeypatch.setattr(runtime, "generate", fake_generate)
    with pytest.raises(runtime.ModelOutputInvalid, match="空的 items 列表"):
        runtime.item_to_content(item=FakeItem(), request="做PPT", kind="pptx")
    assert seen == [{"source.txt": "cleaned source"}, {"source.txt": "raw source"}]
