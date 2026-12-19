import pytest
from bonsai_office.posttrain.env import LocusEnv, VAL_V2_PATH

_HAS_VAL_V2 = VAL_V2_PATH.is_file()

import json
from bonsai_office.posttrain.env import LocusEnv, holdout_task_ids


@pytest.mark.skipif(not _HAS_VAL_V2, reason="requires local val_v2.jsonl dataset")
def test_env_prompt_and_reward_all_five_kinds():
    env = LocusEnv()
    tasks = env.build_train_tasks(seed=42, max_per_kind=3)
    held = holdout_task_ids(42)
    assert tasks
    assert not ({t["task_id"] for t in tasks} & held)

    by_kind = {}
    for t in tasks:
        by_kind.setdefault(t["kind"], t)
    assert set(by_kind.keys()) == {"chart", "docx", "pptx", "router", "xlsx"}

    # 1) Broken JSON gives 0.0 reward cleanly
    for k, t in by_kind.items():
        msgs = env.build_prompt(t)
        assert len(msgs) >= 2 and msgs[0]["role"] == "system"
        rew_bad, info_bad = env.score_completion(t, "not valid json")
        assert rew_bad == 0.0
        assert info_bad["format_ok"] is False

    # 2) Router exact match -> 1.0
    rt = by_kind["router"]
    exp = rt["expected"]
    r_ok = json.dumps({"action": exp["action"], "kind": exp["kind"], "pages": exp["pages"], "target": "", "brief": "ok", "question": "", "use_files": False, "reason": "test"})
    rew_r, info_r = env.score_completion(rt, r_ok)
    assert rew_r == 1.0 and info_r["all_gates_ok"] is True

    # 3) Chart synthetic valid -> exec_ok=True
    ct = by_kind["chart"]
    c_ok = json.dumps({"chart_type": "bar", "title": "指标对比", "categories": ["一季度", "二季度", "三季度"], "series": [{"name": "数值", "values": [10, 20, 30]}]}, ensure_ascii=False)
    rew_c, info_c = env.score_completion(ct, c_ok)
    assert info_c["format_ok"] is True and info_c["exec_ok"] is True and rew_c > 0.3

    # 4) XLSX synthetic valid -> exec_ok=True
    xt = by_kind["xlsx"]
    x_ok = json.dumps({"title": "统计表", "sheets": [{"name": "明细", "header": ["项目", "数值"], "rows": [["一季度", "10"], ["二季度", "20"]]}]}, ensure_ascii=False)
    rew_x, info_x = env.score_completion(xt, x_ok)
    assert info_x["format_ok"] is True and info_x["exec_ok"] is True and rew_x > 0.3

    # 5) PPTX & DOCX synthetic valid -> exec_ok=True
    pt = by_kind["pptx"]
    p_ok = json.dumps({"title": "汇报演示", "subtitle": "专题分析", "pages": [{"heading": "概况分析", "use": ["S1", "S2", "S3"], "close": False}, {"heading": "核心总结", "use": ["S4", "S5", "S6"], "close": True}]}, ensure_ascii=False)
    rew_p, info_p = env.score_completion(pt, p_ok)
    assert info_p["format_ok"] is True and info_p["exec_ok"] is True and rew_p > 0.3

    dt = by_kind["docx"]
    d_ok = json.dumps({"title": "专题报告", "sections": [{"heading": "核心情况", "summary": "梳理核心要点。", "use": ["S1", "S2", "S3"]}, {"heading": "推进建议", "summary": "给出后续举措。", "use": ["S4", "S5", "S6"]}]}, ensure_ascii=False)
    rew_d, info_d = env.score_completion(dt, d_ok)
    assert info_d["format_ok"] is True and info_d["exec_ok"] is True and rew_d > 0.3


@pytest.mark.skipif(not _HAS_VAL_V2, reason="requires local val_v2.jsonl dataset")
def test_quality_rlvr_tasks_read_qa_and_topic_slide():
    import json as _json
    from bonsai_office.posttrain.env import LocusEnv

    env = LocusEnv()
    tasks = env.build_train_tasks(seed=42, max_per_kind=2, include_router=False, include_quality=True)
    by_k = {t["kind"]: t for t in tasks}
    assert "read_qa" in by_k and "topic_slide" in by_k

    # Verify read_qa differentiates dense cited numbers vs terse vague answers vs hallucinated numbers
    rq = {
        "task_id": "rq::unit",
        "kind": "read_qa",
        "num_paras": 3,
        "material": (
            "华东区Q3营收1840万元，同比增长14.5%。\n"
            "核心模组厂延迟12天，造成265万元订单顺延至10月。\n"
            "渠道费用上升28.4%至310万元，2份92万元协议未终审。"
        ),
        "tagged_material": (
            "[[第1段]] 华东区Q3营收1840万元，同比增长14.5%。\n"
            "[[第2段]] 核心模组厂延迟12天，造成265万元订单顺延至10月。\n"
            "[[第3段]] 渠道费用上升28.4%至310万元，2份92万元协议未终审。"
        ),
        "question": "找出核心3个风险并标出依据。",
    }
    good_ans = (
        "1. 华东区增长与订单确认风险：华东区Q3营收1840万元、同比增长14.5%，后续存在回款波动风险（依据：第1段）\n"
        "2. 供应链交付延迟：核心模组厂延迟12天导致265万元订单顺延至10月确认（依据：第2段）\n"
        "3. 费用与合同合规风险：渠道费用上升28.4%至310万元，且有2份92万元协议未走法务终审（依据：第3段）"
    )
    terse_ans = (
        "1. 回款压力存在（依据：第1段）\n"
        "2. 交货存在延迟（依据：第2段）\n"
        "3. 费用合规存在问题（依据：第3段）"
    )
    hallucinated_ans = (
        "1. 华东区营收9999万元暴跌50%（依据：第1段）\n"
        "2. 延迟88天损失777万元（依据：第2段）\n"
        "3. 违规协议高达555万元（依据：第3段）"
    )
    r_good, info_good = env.score_completion(rq, good_ans)
    r_terse, _ = env.score_completion(rq, terse_ans)
    r_hal, info_hal = env.score_completion(rq, hallucinated_ans)
    assert r_good >= 0.90 and info_good["all_gates_ok"] is True
    assert r_terse < 0.55
    assert r_hal < 0.55 and "hallucinated_number" in info_hal["failed_gates"]

    # Verify topic_slide rewards clean qualitative bullets and penalizes XXX placeholders / invented numbers
    ts = by_k["topic_slide"]
    assert len(env.build_prompt(ts)) == 2
    good_ts = _json.dumps({
        "heading": "区域扩张与协同举措",
        "bullets": [
            "针对华东区高潜力行业客户开展深度拜访，建立重点项目周度跟踪推进机制并明确责任人。",
            "打通线上营销线索与线下大客户团队的协同流程，缩短需求响应与方案交付整体周期。",
            "围绕老客户复购场景沉淀标准化成功案例，结合季度经营复盘会议持续优化客户服务策略。",
            "完善跨部门资源联动与交付风险预警机制，确保关键业务里程碑按期高质量完成验收。",
        ],
    }, ensure_ascii=False)
    ph_ts = _json.dumps({
        "heading": "业绩情况",
        "bullets": [
            "本季度销售总额实现突破达到XXX万元，同比增长XX%，团队总体协作效率明显提升。",
            "新客户签约量增长XX%，重点行业客户占比大幅度提升并形成较好标杆示范效应。",
            "项目推进过程中仍存在部分瓶颈问题需要逐步加以梳理解决以确保目标达成。",
            "下一步需要进一步细化部门责任并完善跟踪考核制度保证工作有序稳步落地。",
        ],
    }, ensure_ascii=False)
    fab_ts = _json.dumps({
        "heading": "业绩情况",
        "bullets": [
            "本季度销售总额达到1850万元，同比增长35.8%，整体业务实现快速扩张增长态势。",
            "新客户签约数量突破120家，重点客户贡献率提升至68.5%，区域渗透成效突出。",
            "项目交付按期率稳步提升至95%，团队响应效率较前期得到了全方位强化改进。",
            "建议下阶段继续加大区域资源投入并建立常态化数据复盘机制推进目标落地。",
        ],
    }, ensure_ascii=False)
    rts_good, its_good = env.score_completion(ts, good_ts)
    rts_ph, its_ph = env.score_completion(ts, ph_ts)
    rts_fab, its_fab = env.score_completion(ts, fab_ts)
    assert rts_good >= 0.90 and its_good["all_gates_ok"] is True
    assert rts_ph < 0.55 and "placeholder_text" in its_ph["failed_gates"]
    assert rts_fab < 0.85 and "fabricated_number" in its_fab["failed_gates"]


@pytest.mark.skipif(not _HAS_VAL_V2, reason="requires local val_v2.jsonl dataset")
def test_pptx_focus_ratio_zero_leakage_and_gated_diversity_bonus():
    env = LocusEnv()
    held = holdout_task_ids(42)
    tasks = env.build_train_tasks(
        seed=2026, include_router=False, artifact_target=140,
        include_quality=True, pptx_focus=True,
    )
    assert len(tasks) >= 160
    assert not ({t["task_id"] for t in tasks} & held), "Holdout leakage detected!"

    # Check both full pool and first 160-step window have 65-70% pptx + topic_slide
    for subset in (tasks, tasks[:160]):
        n_focus = sum(1 for t in subset if t["kind"] in ("pptx", "topic_slide"))
        ratio = n_focus / len(subset)
        assert 0.62 <= ratio <= 0.74, f"Expected ~65-70% pptx+topic_slide, got {ratio:.3f}"
        anchor_kinds = {t["kind"] for t in subset if t["kind"] not in ("pptx", "topic_slide")}
        assert {"docx", "chart", "xlsx"}.issubset(anchor_kinds)

    # Anti-reward-hacking: diversity bonus MUST be 0.0 whenever all_gates_ok is False
    rich_plan = {
        "title": "年度汇报",
        "theme": "editorial-forest",
        "template_id": "lo_midnightblue",
        "pages": [
            {"heading": "核心指标", "layout": "kpi_metrics", "use": ["S1", "S2"]},
            {"heading": "实施路线", "layout": "timeline", "use": ["S3", "S4"]},
            {"heading": "行动总结", "layout": "closing_summary", "use": ["S5"], "close": True},
        ],
    }
    assert env.pptx_diversity_bonus(rich_plan, all_gates_ok=False) == 0.0
    b_ok = env.pptx_diversity_bonus(rich_plan, all_gates_ok=True)
    assert 0.05 <= b_ok <= 0.08


def test_pptx_diversity_bonus_strictly_gated_without_dataset():
    sample_plan = {
        "theme": "editorial-forest",
        "pages": [
            {"heading": "概览", "layout": "kpi_metrics"},
            {"heading": "路线图", "layout": "timeline"},
            {"heading": "收尾", "layout": "closing_summary", "close": True},
        ],
    }
    assert LocusEnv.pptx_diversity_bonus(sample_plan, all_gates_ok=False) == 0.0
    bonus = LocusEnv.pptx_diversity_bonus(sample_plan, all_gates_ok=True)
    assert 0.0 < bonus <= 0.07
