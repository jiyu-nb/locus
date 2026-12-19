import threading

from pptx import Presentation
from pptx.util import Inches

from bonsai_office.agent import flows_chat, flows_revise, router
from bonsai_office.agent.events import EventBus
from bonsai_office.agent.runtime import AgentRuntime
from bonsai_office.agent.store import SessionStore
from bonsai_office.agent.web import recover_running


def test_active_chat_queues_followups_with_attachments_in_order(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]
    attachment = store.add_file(sid, "evidence.txt", b"synthetic")
    started = threading.Event()
    release = threading.Event()
    processed = []

    def answer(rt, sid, mid, text, decision):
        if text == "first":
            started.set()
            assert release.wait(3)
        processed.append((text, rt._history(rt.store.get(sid))))
        rt._add_block(sid, mid, {"type": "text", "text": "reply " + text})

    monkeypatch.setattr(router, "route", lambda *_: {"action": "chat"})
    monkeypatch.setattr(flows_chat, "do_chat", answer)
    response = runtime.start_turn(sid, "first", [])
    assert response["queued"] is False
    assert started.wait(3)
    worker = runtime._jobs[sid]["thread"]
    try:
        assert runtime.start_turn(sid, "second", [attachment["id"]])["queued"] is True
        assert runtime.start_turn(sid, "third", [])["queued"] is True
    finally:
        release.set()
    worker.join(3)
    assert not worker.is_alive()
    assert [text for text, _ in processed] == ["first", "second", "third"]
    assert [item["text"] for item in processed[0][1]] == ["first"]
    assert [item["text"] for item in processed[1][1]] == ["first", "reply first", "second"]
    messages = store.get(sid)["messages"]
    assert [m["text"] for m in messages] == ["first", "reply first", "second", "reply second", "third", "reply third"]
    assert messages[2]["files"][0]["id"] == attachment["id"]


def test_restart_keeps_queued_text_as_unsent(tmp_path):
    store = SessionStore(tmp_path)
    session = store.create()
    session["messages"].append({"id": "m-deadbeef", "role": "user", "text": "keep this", "status": "queued"})
    store.save(session)
    assert recover_running(store) == 1
    recovered = store.get(session["id"])["messages"][0]
    assert recovered["status"] == "unsent"
    assert recovered["text"] == "keep this"


def test_revision_preserves_original_page_requirement_and_body(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]
    initial = tmp_path / "original.pptx"
    prs = Presentation()
    for index in range(3):
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = f"旧标题{index+1}"
        slide.shapes.add_textbox(Inches(1), Inches(2), Inches(7), Inches(2)).text = "预算数字 120 万元"
    prs.save(str(initial))
    base = store.add_artifact(sid, source_path=initial, name="original.pptx", kind="pptx",
                              version=1, quality={"deliverable": False})
    store.update_artifact(sid, base["id"], constraints={"page_count": {"mode": "exact", "value": 4}}, actual_pages=3)
    session = store.get(sid)
    session["messages"] = [
        {"id": "m-original-user", "role": "user", "text": "做成 4 页 PPT", "status": "done"},
        {"id": "m-original-answer", "role": "assistant", "status": "done", "blocks": [{"artifact_id": base["id"]}]},
        {"id": "m-revise", "role": "assistant", "status": "running", "blocks": []},
    ]
    store.save(session)

    def only_count(path, kind, request, constraints, **kwargs):
        from bonsai_office.gates import count_semantics
        check = count_semantics.check(artifact_path=str(path), kind=kind, constraints=constraints)
        return {"ok": check["status"] == "pass", "failed": [check["name"]] if check["status"] == "fail" else []}

    monkeypatch.setattr(flows_revise, "_check", only_count)
    def no_model(*args, **kwargs):
        raise AssertionError("a literal title edit must not call the model")
    monkeypatch.setattr(flows_revise.llm, "chat", no_model)
    flows_revise.do_revise(runtime, sid, "m-revise", "只改第 2 页，把标题改成“行动计划”，保留其他页和上一版。",
                          {"kind": "pptx", "target": ""})
    original, edited = store.get(sid)["artifacts"]
    assert edited["parent"] == original["id"]
    assert edited["actual_pages"] == 3
    assert edited["constraints"]["page_count"]["value"] == 4
    assert edited["deliverable"] is False
    assert "count_semantics" in edited["gate_fails"]
    edited_deck = Presentation(str(store.artifact_path(sid, edited["id"])))
    assert [slide.shapes.title.text for slide in edited_deck.slides] == ["旧标题1", "行动计划", "旧标题3"]
    assert all(slide.shapes[1].text == "预算数字 120 万元" for slide in edited_deck.slides)
