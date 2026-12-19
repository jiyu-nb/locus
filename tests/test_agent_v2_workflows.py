import hashlib
import threading
import time
from pathlib import Path

from pptx import Presentation

from bonsai_office.agent import flows_chat, flows_revise, llm, planner_chart, planner_flow, planner_gen, planner_xlsx, router
from bonsai_office.agent.events import EventBus
from bonsai_office.agent.runtime import AgentRuntime
from bonsai_office.agent.store import SessionStore


def test_event_bus_does_not_spin_on_other_session():
    bus = EventBus()
    bus.publish("s-other", "message", text="hello")
    t0 = time.monotonic()
    events = bus.since("s-mine", 0, timeout=0.25)
    elapsed = time.monotonic() - t0
    assert events == []
    assert elapsed >= 0.20


def test_streaming_chat_cancellation(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]

    started = threading.Event()
    def slow_stream(messages, **kwargs):
        cancel_evt = kwargs.get("cancel_event")
        yield "第一段回答。"
        started.set()
        for _ in range(50):
            if cancel_evt is not None and cancel_evt.is_set():
                raise llm.LLMCancelled("stopped")
            time.sleep(0.02)
        yield "不该出现的结尾。"

    monkeypatch.setattr(router, "route", lambda *_: {"action": "chat"})
    monkeypatch.setattr(llm, "stream_chat", slow_stream)

    runtime.start_turn(sid, "解释一下现金流", [])
    assert started.wait(3)
    assert runtime.cancel(sid) is True
    runtime._jobs[sid]["thread"].join(3)

    msgs = store.get(sid)["messages"]
    assert msgs[-1]["role"] == "assistant"
    assert msgs[-1]["status"] == "stopped"
    assert "第一段回答" in msgs[-1]["text"]
    assert "已停止生成" in msgs[-1]["text"]
    assert "不该出现" not in msgs[-1]["text"]


def test_cancel_queued_message_and_regenerate(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]

    started = threading.Event()
    release = threading.Event()
    count = 0

    def fake_chat(rt, s, m, text, decision):
        nonlocal count
        count += 1
        if count == 1:
            started.set()
            assert release.wait(3)
        rt._add_block(s, m, {"type": "text", "text": f"reply #{count}: {text}"})

    monkeypatch.setattr(router, "route", lambda *_: {"action": "chat"})
    monkeypatch.setattr(flows_chat, "do_chat", fake_chat)

    runtime.start_turn(sid, "hello", [])
    assert started.wait(3)
    q = runtime.start_turn(sid, "queued-one", [])
    assert q["queued"] is True
    assert runtime.cancel_queued(sid, q["message_id"]) is True
    release.set()
    runtime._jobs[sid]["thread"].join(3)

    msgs = store.get(sid)["messages"]
    assert [m["text"] for m in msgs] == ["hello", "reply #1: hello"]

    runtime.regenerate(sid)
    runtime._jobs[sid]["thread"].join(3)
    msgs2 = store.get(sid)["messages"]
    assert [m["text"] for m in msgs2] == ["hello", "reply #2: hello"]


def test_router_distinguishes_xlsx_and_chart_for_2b(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"action":"chat"}')
    r1 = router.route("把材料里的预算数字整理成 Excel 表格", [], [{"status": "ok", "name": "a.txt", "kind": "文本", "chars": 200}], [])
    assert r1["action"] == "generate"
    assert r1["kind"] == "xlsx"

    r2 = router.route("把各季度收入画一张柱状图", [], [{"status": "ok", "name": "a.txt", "kind": "文本", "chars": 200}], [])
    assert r2["action"] == "generate"
    assert r2["kind"] == "chart"

    r3 = router.route("做个 Excel", [], [], [])
    assert r3["action"] == "clarify"


def test_planner_xlsx_and_revision(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]
    f = store.add_file(sid, "budget.txt", "研发预算120万元，实际支出138万元，市场预算80万元，实际支出76万元。".encode("utf-8"))
    store.update_file(sid, f["id"], status="ok", kind="文本", chars=36, locator="段")
    mid = runtime._begin_turn(sid, store.get(sid), {"id": "m-u1", "role": "user", "text": "做成Excel", "files": [f], "status": "done"})

    monkeypatch.setattr(
        llm, "chat",
        lambda *a, **k: '{"title":"预算执行表","sheets":[{"name":"预算对比","header":["部门","批准预算(万元)","实际支出(万元)"],"rows":[["研发","120","138"],["市场","80","76"]]}]}',
    )
    planner_flow.do_plan_generate(runtime, sid, mid, "把数字做成Excel表格", {"kind": "xlsx", "brief": "预算执行表"}, [f["id"]])
    arts = store.get(sid)["artifacts"]
    assert len(arts) == 1
    v1 = arts[0]
    assert v1["kind"] == "xlsx"
    assert v1["quality_mode"] == "grounded"
    assert v1["stats"]["rows"] == 2
    assert isinstance(v1["checks"], list) and len(v1["checks"]) >= 10
    v1_sha = v1["sha256"]

    monkeypatch.setattr(
        llm, "chat",
        lambda *a, **k: '{"title":"预算执行表","sheets":[{"name":"预算对比","header":["部门","批准预算(万元)","实际支出(万元)","差额"],"rows":[["研发","120","138","18"],["市场","80","76","-4"]]}]}',
    )
    mid2 = runtime._begin_turn(sid, store.get(sid), {"id": "m-u2", "role": "user", "text": "加一列差额", "files": [], "status": "done"})
    flows_revise.do_revise(runtime, sid, mid2, "加一列差额", {"kind": "xlsx", "target": ""})
    arts2 = store.get(sid)["artifacts"]
    assert len(arts2) == 2
    assert arts2[1]["parent"] == v1["id"]
    assert arts2[1]["version"] == 2
    assert hashlib.sha256(store.artifact_path(sid, v1["id"]).read_bytes()).hexdigest() == v1_sha


def test_planner_chart_and_revision(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]
    f = store.add_file(sid, "sales.txt", "Q1营收100万，Q2营收125万，Q3营收140万，Q4营收160万。".encode("utf-8"))
    store.update_file(sid, f["id"], status="ok", kind="文本", chars=30, locator="段")
    mid = runtime._begin_turn(sid, store.get(sid), {"id": "m-u1", "role": "user", "text": "画柱状图", "files": [f], "status": "done"})

    monkeypatch.setattr(
        llm, "chat",
        lambda *a, **k: '{"chart_type":"bar","title":"季度营收","categories":["Q1","Q2","Q3","Q4"],"series":[{"name":"营收(万元)","values":[100,125,140,160]}]}',
    )
    planner_flow.do_plan_generate(runtime, sid, mid, "画一张季度营收柱状图", {"kind": "chart", "brief": "季度营收柱状图"}, [f["id"]])
    arts = store.get(sid)["artifacts"]
    assert len(arts) == 1
    v1 = arts[0]
    assert v1["kind"] == "chart"
    assert "<svg" in store.artifact_path(sid, v1["id"]).read_text(encoding="utf-8")

    monkeypatch.setattr(
        llm, "chat",
        lambda *a, **k: '{"chart_type":"line","title":"季度营收趋势","categories":["Q1","Q2","Q3","Q4"],"series":[{"name":"营收(万元)","values":[100,125,140,160]}]}',
    )
    mid2 = runtime._begin_turn(sid, store.get(sid), {"id": "m-u2", "role": "user", "text": "改成折线图", "files": [], "status": "done"})
    flows_revise.do_revise(runtime, sid, mid2, "改成折线图", {"kind": "chart", "target": ""})
    arts2 = store.get(sid)["artifacts"]
    assert len(arts2) == 2
    assert arts2[1]["stats"]["chart_type"] == "line"
    assert arts2[1]["parent"] == v1["id"]


def test_topic_draft_deck_honors_page_count_without_repeats(tmp_path, monkeypatch):
    store = SessionStore(tmp_path)
    runtime = AgentRuntime(store, EventBus(), repo_root=tmp_path, python="")
    sid = store.create()["id"]
    mid = runtime._begin_turn(sid, store.get(sid), {"id": "m-u1", "role": "user", "text": "做一份6页项目管理复盘PPT", "files": [], "status": "done"})

    call_idx = 0
    def fake_chat(messages, **kwargs):
        nonlocal call_idx
        call_idx += 1
        sys_msg = messages[0]["content"]
        if "策划师" in sys_msg:
            return '{"title":"项目复盘方法论","subtitle":"复盘流程与改进闭环","slides":[{"heading":"目标回顾","focus":"对齐原定目标"},{"heading":"关键成果","focus":"梳理交付亮点"},{"heading":"问题剖析","focus":"定位瓶颈原因"},{"heading":"改进措施","focus":"制定纠正机制"},{"heading":"行动计划","focus":"明确后续分工"}]}'
        if "撰稿人" in sys_msg and "bullets" in sys_msg:
            per_slide = {
                2: ("目标回顾", [
                    "项目初期确立了按期上线与核心模块零阻塞的双重业务验收基线，各团队据此拆解里程碑。",
                    "产品、研发与测试三方在立项会统一了需求冻结窗口，有效约束了中期范围蔓延问题。",
                    "针对外部接口联动风险提前设定联调准入清单，保证主干分支集成节奏平稳受控。",
                    "阶段评审机制覆盖需求、设计、提测三大关口，使整体方向始终与业务诉求保持对齐。",
                ]),
                3: ("关键成果", [
                    "核心交易链路完成全量重构并通过高并发压测，页面首屏响应体感明显改善且运行稳定。",
                    "自动化构建与回归流水线覆盖主流程场景，发版前人工走查耗时较前期显著缩减。",
                    "跨部门协同建立每日站会同步看板，关键问题平均响应与闭环效率大幅提升。",
                    "上线后用户高频操作路径报错率保持极低水平，业务侧对本次交付质量给予正向反馈。",
                ]),
                4: ("问题剖析", [
                    "需求评审初期部分边界条件未充分穷举，导致研发中段出现两次接口字段返工调整。",
                    "外部供应商沙箱环境开放滞后，使联调窗口被压缩并集中挤占了后期测试缓冲时间。",
                    "多团队并行修改公共配置仓库时缺少变更锁机制，曾短暂引发构建配置冲突。",
                    "文档更新与代码提交未做到同步联动，部分交接说明延后补齐增加了沟通成本。",
                ]),
                5: ("改进措施", [
                    "推行需求冻结前双人交叉走查清单，重点核验异常分支、权限边界与存量数据兼容性。",
                    "将外部依赖环境联调前置至开发启动前完成握手验证，不再占用末期集成缓冲期。",
                    "对公共配置与发布脚本引入变更审批与自动校验提示，杜绝手工覆盖引起的环境漂移。",
                    "建立代码合并即同步更新使用手册的发布准入门槛，保障知识资产随版本沉淀。",
                ]),
                6: ("行动计划", [
                    "下周由项目经理牵头组织全员复盘宣贯会，把本次沉淀的四项改进动作写入团队规范。",
                    "两周内完成公共配置校验脚本改造并在测试环境试运行，由运维与架构组联合验收。",
                    "下一迭代启动前提前锁定第三方沙箱联调档期，明确双方接口人及应急联络通道。",
                    "月底结合新迭代数据评估返工率与联调耗时变化，持续优化团队交付节奏与协作效率。",
                ]),
            }
            import json as _json
            h, b = per_slide.get(call_idx, (f"主题{call_idx}", ["补充说明第一条。"]))
            return _json.dumps({"heading": h, "bullets": b}, ensure_ascii=False)
        return "项目复盘需要对齐目标、分析偏差、沉淀机制并落实行动计划。"

    monkeypatch.setattr(llm, "chat", fake_chat)
    planner_flow.do_plan_generate(runtime, sid, mid, "做一份6页项目管理复盘PPT",
                                  {"kind": "pptx", "pages": 6, "brief": "做一份6页项目管理复盘PPT"}, [])
    arts = store.get(sid)["artifacts"]
    assert len(arts) == 1
    art = arts[0]
    assert art["actual_pages"] == 6
    assert art["quality_mode"] == "draft"
    assert art["quality_status"] == "draft"
    prs = Presentation(str(store.artifact_path(sid, art["id"])))
    assert len(prs.slides) == 6


def test_pptx_and_docx_table_and_total_gates(tmp_path, monkeypatch):
    import json as _json
    import zipfile
    from bonsai_office.agent import deck, planner_doc, planner_gen
    from bonsai_office.gates.report import check_artifact

    material = (
        "华东区域2026年Q3实现营业收入120万元，同比增长15%，签约核心客户18家。\n"
        "华南区域2026年Q3实现营业收入98万元，同比增长12%，签约核心客户14家。\n"
        "华北区域2026年Q3实现营业收入86万元，同比增长9%，签约核心客户11家。\n"
        "整体经营效率持续提升，第三季度合计回款260万元，应收账款周转天数缩短至42天。\n"
        "为进一步巩固区域增长优势，第四季度将重点推进大客户续约与渠道下沉策略。\n"
        "同时加强交付阶段里程碑管控与风险预警复盘，保障全年预算目标顺利达成。\n"
    )
    (tmp_path / "materials").mkdir()
    (tmp_path / "materials" / "材料.txt").write_text(material, encoding="utf-8")

    def fake_chat(messages, **kwargs):
        sys_msg = messages[0]["content"]
        if "编排一份 PPT" in sys_msg:
            return _json.dumps({
                "title": "区域经营表现分析",
                "subtitle": "2026年第三季度复盘",
                "pages": [
                    {"heading": "区域营收概况", "use": ["S1", "S2", "S3"], "close": False},
                    {"heading": "回款与运行效率", "use": ["S4", "S5", "S6"], "close": False},
                    {"heading": "季度核心结论", "use": ["S1", "S4", "S6"], "close": True},
                ],
            }, ensure_ascii=False)
        if "正式报告的目录" in sys_msg:
            return _json.dumps({
                "title": "区域经营情况报告",
                "sections": [
                    {"heading": "区域营收概况", "summary": "三大区域第三季度营收均保持增长。", "use": ["S1", "S2", "S3"]},
                    {"heading": "回款与保障举措", "summary": "季度回款达260万元，运营效率提升。", "use": ["S4", "S5", "S6"]},
                ],
            }, ensure_ascii=False)
        if "结构化数据整理助手" in sys_msg:
            return _json.dumps({
                "title": "区域经营汇总表",
                "sheets": [{
                    "name": "区域对比",
                    "header": ["区域", "Q3营收(万元)", "同比增速", "核心客户数"],
                    "rows": [
                        ["华东区域", "120", "15%", "18"],
                        ["华南区域", "98", "12%", "14"],
                        ["华北区域", "86", "9%", "11"],
                    ],
                }],
            }, ensure_ascii=False)
        return "{}"

    monkeypatch.setattr(llm, "chat", fake_chat)

    # 1) PPTX with table + total request
    req_pptx = "请基于材料做一份4页汇报PPT，该有的表格要有，最后一页加一页合计。"
    p_res = planner_gen.plan(material, req_pptx, 3)
    deck_plan = planner_gen.to_deck_plan(p_res)
    assert deck_plan["slides"][-1]["heading"] == "核心数据汇总"
    pptx_dest = tmp_path / "out.pptx"
    deck.build_deck(deck_plan, pptx_dest)
    with zipfile.ZipFile(pptx_dest) as zf:
        slide_xmls = "".join(zf.read(n).decode("utf-8", "ignore") for n in zf.namelist() if n.startswith("ppt/slides/slide"))
        assert "<a:tbl" in slide_xmls
    chk_pptx = check_artifact(str(pptx_dest), kind="pptx", request=req_pptx, materials_dir=str(tmp_path / "materials"))
    by_name_p = {r["name"]: r["status"] for r in chk_pptx}
    assert by_name_p["real_table"] == "pass"
    assert by_name_p["total_section_summary"] == "pass"
    assert by_name_p["content_amount"] == "pass"

    # 2) DOCX with table + total request
    req_docx = "请写一份书面报告，2节以上，该有的表格要有，最后一节合计。"
    d_res = planner_doc.plan_doc(material, req_docx, 2)
    assert d_res["sections"][-1]["heading"] == "核心数据汇总"
    docx_dest = tmp_path / "out.docx"
    planner_doc.build_doc(d_res, docx_dest)
    with zipfile.ZipFile(docx_dest) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8", "ignore")
        assert "<w:tbl" in doc_xml
    chk_docx = check_artifact(str(docx_dest), kind="docx", request=req_docx, materials_dir=str(tmp_path / "materials"))
    by_name_d = {r["name"]: r["status"] for r in chk_docx}
    assert by_name_d["real_table"] == "pass"
    assert by_name_d["total_section_summary"] == "pass"


def test_quality_hygiene_helpers_and_wrapped_bullet_no_orphan_dots(tmp_path):
    import zipfile
    from bonsai_office.agent import deck, planner_gen

    # 1) _smart_clip never splits inside digits/years
    clipped = planner_gen._smart_clip("关于广州市白云区 2025 年预算执行情况和 2026 年预算草案的报告", 28)
    assert " 2" not in clipped[-3:] and "20" != clipped[-2:]

    # 2) sentences() filters webpage breadcrumbs and short-token nav dumps
    dirty = (
        "北京 天津 上海 重庆 河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽。\n"
        "当前位置： 首页 > 财政税收 > 预决算报告\n"
        "2026年一季度全市一般公共预算收入完成1420亿元，同比增长4.8%。\n"
    )
    sents = planner_gen.sentences(dirty)
    joined = "\n".join(text for _, text in sents)
    assert "天津" not in joined and "当前位置" not in joined
    assert "1420亿元" in joined

    # 3) BAD_BODY_HEADINGS sanitized in to_deck_plan + wrapped bullet puts a:buChar only on line 0
    dp = planner_gen.to_deck_plan({
        "title": "预算分析",
        "subtitle": "汇报",
        "sents": [("S1", "一二三四五六七八九十" * 6), ("S2", "甲乙丙丁戊己庚辛壬癸" * 6)],
        "pages": [{"heading": "封面", "ids": ["S1", "S2"], "close": False}],
    })
    assert dp["slides"][0]["heading"] != "封面"
    out = tmp_path / "wrap.pptx"
    deck.build_deck(dp, out)
    with zipfile.ZipFile(out) as zf:
        s2_xml = zf.read("ppt/slides/slide2.xml").decode("utf-8")
    # 2 bullets wrapped across >=4 lines should still have exactly 2 <a:buChar elements (not 1 per wrapped line)
    assert s2_xml.count("a:buChar") == 2
