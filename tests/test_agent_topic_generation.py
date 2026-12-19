from bonsai_office.agent import llm, planner_flow, router

def test_explicit_topic_does_not_require_clarification(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"action":"clarify","kind":"pptx","question":"讲什么？"}')
    result = router.route("给我做一个ppt，讲爱情的", [], [], [])
    assert result["action"] == "generate"
    assert result["kind"] == "pptx"

def test_short_answer_resumes_pending_presentation(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"action":"clarify","question":"还有什么要求？"}')
    history = [
        {"role": "user", "text": "给我做一个ppt"},
        {"role": "assistant", "text": "讲什么主题？"},
        {"role": "user", "text": "爱情的科学"},
    ]
    result = router.route("爱情的科学", history, [], [])
    assert result["action"] == "generate"
    assert result["kind"] == "pptx"
    assert "爱情的科学" in result["brief"]

def test_no_attachment_creates_labeled_draft(monkeypatch):
    calls = []
    class Store:
        def get(self, sid):
            return {"files": []}
    class Runtime:
        store = Store()
        def _material_context(self, *args, **kwargs):
            return "", []
        def _add_block(self, sid, mid, block):
            calls.append(block["text"])
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "爱情涉及情绪、依恋与互动。")
    monkeypatch.setattr(planner_flow, "_pptx", lambda *a, **k: calls.append((a[4], k["generated_material"])))
    planner_flow.do_plan_generate(Runtime(), "s", "m", "爱情的科学",
                                  {"kind": "pptx", "brief": "做爱情的科学 PPT"}, [])
    assert any("本地模型生成" in x for x in calls if isinstance(x, str))
    assert calls[-1] == ("爱情涉及情绪、依恋与互动。", True)
