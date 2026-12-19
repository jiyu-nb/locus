"""Locus single-step RLVR Gym environment backed by production planners, writers, and gates."""

from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from bonsai_office.agent import deck, llm, planner_chart, planner_doc, planner_flow, planner_gen, planner_xlsx, router
from bonsai_office.artifacts import pptx_design

VAL_V2_PATH = Path(os.environ.get("LOCUS_VAL_PATH", "data/val_v2.jsonl"))
RAW_MATERIALS_DIR = Path(os.environ.get("LOCUS_RAW_MATERIALS_DIR", "data/raw_materials"))


class _PromptCaptured(BaseException):
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        super().__init__("captured")
        self.messages = messages


def _strip_think(text: str) -> str:
    s = str(text or "")
    if "</think>" in s:
        s = s.split("</think>", 1)[1]
    return re.sub(r"<\|im_end\|>.*$", "", s, flags=re.S).strip()


def _extract_material_text(row: dict[str, Any]) -> str:
    mats = row.get("materials")
    if isinstance(mats, list) and mats:
        parts = [str(m["text"]).strip() for m in mats if isinstance(m, dict) and m.get("text")]
        if parts:
            return "\n\n".join(parts)
    elif isinstance(mats, dict) and mats.get("text"):
        return str(mats["text"]).strip()
    return str(row.get("material") or "").strip()


def holdout_task_ids(seed: int = 42) -> set[str]:
    """Replicate exact stratified 40-task holdout split so RLVR never touches holdout items."""
    rng = random.Random(seed)
    by_type: dict[str, list[str]] = collections.defaultdict(list)
    with VAL_V2_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            k = str(r.get("artifact_type") or "")
            if k in ("pptx", "docx", "xlsx", "chart") and _extract_material_text(r):
                by_type[k].append(f"valv2::{r.get('id')}")
    quotas = {"chart": 12, "docx": 12, "pptx": 12, "xlsx": 4}
    held: set[str] = set()
    for k, ids in sorted(by_type.items()):
        uniq = sorted(set(ids))
        rng.shuffle(uniq)
        held.update(uniq[:min(quotas.get(k, 0), len(uniq))])
    return held


class LocusEnv:
    """Single-step RLVR environment computing deterministic gate rewards for Locus completions."""

    def __init__(self, *, max_material_chars: int = 3800) -> None:
        self.max_material_chars = max_material_chars
        self.holdout_ids = holdout_task_ids(42)

    def build_train_tasks(self, *, seed: int = 42, max_per_kind: int | None = None,
                          include_router: bool = True, artifact_target: int = 80,
                          include_quality: bool = False,
                          pptx_focus: bool = False) -> list[dict[str, Any]]:
        rng = random.Random(seed)
        buckets: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        seen_ids: set[str] = set()

        # 1) Non-holdout tasks from val_v2
        with VAL_V2_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                tid = f"valv2::{r.get('id')}"
                if tid in self.holdout_ids or tid in seen_ids:
                    continue
                k = str(r.get("artifact_type") or "")
                mat = _extract_material_text(r)
                if k not in ("pptx", "docx", "xlsx", "chart") or not mat:
                    continue
                seen_ids.add(tid)
                buckets[k].append({
                    "task_id": tid,
                    "kind": k,
                    "request": str(r.get("request") or ""),
                    "material": mat[:self.max_material_chars],
                    "pages": int((r.get("constraints") or {}).get("page_count", {}).get("value") or 0),
                })

        # 2) Diverse raw_materials to balance xlsx / pptx / docx / chart
        raw_files = sorted(RAW_MATERIALS_DIR.rglob("*.txt"))
        rng.shuffle(raw_files)
        prompts_by_kind = {
            "pptx": [
                ("请整理成 4 页汇报 PPT，事实和数字严格来自材料。", 4),
                ("做一份 5 页重点汇报 PPT，核心指标必须与原文一致。", 5),
                ("把这份材料编排成 4 页汇总 PPT，最后一页加一页汇总。", 4),
            ],
            "docx": [
                ("根据这份材料写一份 3 节书面情况报告，关键数字不要改写。", 3),
                ("整理成 4 节正式工作分析报告，结构清晰且忠于原文。", 4),
            ],
            "xlsx": [
                ("请提取最核心的一张结构化对比/汇总表格用于报告展示：把材料中的核心数字整理成对比表。", 0),
                ("把材料里的关键统计数字与分项指标整理成规范 Excel 表格。", 0),
                ("请提取最核心的一张结构化对比/汇总表格用于报告展示：提取关键数据对比表。", 0),
                ("提取材料内各区域或分项数据，制作结构清晰的多列 Excel 表。", 0),
            ],
            "chart": [
                ("提取材料里最有对比价值的一组数值，绘制清晰柱状图。", 0),
                ("从材料中提取趋势或占比数据，画一张折线图或饼图。", 0),
            ],
        }
        idx = 0
        for kind, target in (("pptx", artifact_target), ("xlsx", artifact_target), ("docx", artifact_target), ("chart", artifact_target)):
            attempts = 0
            while len(buckets[kind]) < target and attempts < len(raw_files):
                p = raw_files[idx % len(raw_files)]
                idx += 1
                attempts += 1
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    continue
                if len(text) < 700:
                    continue
                if kind in ("xlsx", "chart") and len(re.findall(r"\d+(?:\.\d+)?", text[:3000])) < 4:
                    continue
                rel = str(p.relative_to(RAW_MATERIALS_DIR)).replace("\\", "/")
                hid = hashlib.sha1(f"{kind}:{rel}".encode()).hexdigest()[:10]
                tid = f"raw::{kind}::{hid}"
                if tid in seen_ids:
                    continue
                seen_ids.add(tid)
                req, pg = prompts_by_kind[kind][len(buckets[kind]) % len(prompts_by_kind[kind])]
                buckets[kind].append({
                    "task_id": tid,
                    "kind": kind,
                    "request": req,
                    "material": text[:self.max_material_chars],
                    "pages": pg,
                })

        # 3) Router intents
        router_cases = [
            ("帮我做一份 6 页季度经营复盘 PPT", False, [], "generate", "pptx", 6),
            ("把这份合同整理成 Word 书面风险报告", True, [], "generate", "docx", 0),
            ("把材料里的各月营收数字做成一张 Excel 表格", True, [], "generate", "xlsx", 0),
            ("把三个季度的毛利率画成一张折线图", True, [], "generate", "chart", 0),
            ("通读这份招标文件，找出 3 个核心风险并标出依据位置", True, [], "read", "", 0),
            ("材料里的净利润和同比增速分别是多少？", True, [], "read", "", 0),
            ("只改第 3 页标题为「核心行动计划」，其余页不动", True, [{"name": "演示稿.pptx", "kind": "pptx", "version": 1}], "revise", "pptx", 0),
            ("把柱状图改成折线图并保留原数字", True, [{"name": "图表.svg", "kind": "chart", "version": 1}], "revise", "chart", 0),
            ("帮我做一份 PPT", False, [], "clarify", "pptx", 0),
            ("同比增长率怎么计算？", False, [], "chat", "", 0),
        ]
        if include_router:
            for rep in range(4):
                for c_i, (txt, has_f, arts, act, k, pg) in enumerate(router_cases):
                    files = [{"name": "材料.txt", "kind": "txt", "status": "ok", "chars": 2800}] if has_f else []
                    buckets["router"].append({
                        "task_id": f"router::{rep}_{c_i:02d}",
                        "kind": "router",
                        "text": txt if rep == 0 else (txt + "。"),
                        "files": files,
                        "artifacts": arts,
                        "expected": {"action": act, "kind": k, "pages": pg},
                    })

        if include_quality:
            # 4) Rich-density Material Reading QA (read_qa)
            rq_questions = [
                "通读材料，找出最核心的 3 个要点或风险，每条给出具体事实数字并标出对应依据位置。",
                "材料中涉及哪些关键数字、比例或时间节点？逐条核对列出并标出原文段落依据，不要编造。",
            ]
            for p in raw_files:
                if len(buckets["read_qa"]) >= 40:
                    break
                try:
                    raw_t = p.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    continue
                paras = [re.sub(r"\s+", " ", ln.strip()) for ln in raw_t.splitlines() if len(ln.strip()) >= 28]
                if len(paras) < 3:
                    continue
                kept_p: list[str] = []
                tot_c = 0
                for pp in paras[:6]:
                    if tot_c + len(pp) > 2800 and len(kept_p) >= 3:
                        break
                    kept_p.append(pp)
                    tot_c += len(pp)
                joined_p = "\n".join(kept_p)
                if len(re.findall(r"\d+(?:\.\d+)?", joined_p)) < 4:
                    continue
                tagged = "\n".join(f"[[第{i + 1}段]] {pp}" for i, pp in enumerate(kept_p))
                rel = str(p.relative_to(RAW_MATERIALS_DIR)).replace("\\", "/")
                hid = hashlib.sha1(f"rq:{rel}".encode()).hexdigest()[:10]
                q = rq_questions[len(buckets["read_qa"]) % len(rq_questions)]
                buckets["read_qa"].append({
                    "task_id": f"rq::{hid}",
                    "kind": "read_qa",
                    "material": joined_p,
                    "tagged_material": tagged,
                    "num_paras": len(kept_p),
                    "question": q,
                })

            # 5) Clean qualitative Topic Slide Drafting (topic_slide)
            topic_specs = [
                ("2026年Q3销售业绩复盘与Q4冲刺计划", "Q3关键进展与亮点", "梳理区域拓展、大客户签约与团队协作上的有效举措"),
                ("2026年Q3销售业绩复盘与Q4冲刺计划", "Q4冲刺策略与行动清单", "明确重点客户分层跟进、渠道协同及周度复盘机制"),
                ("制造业数字化车间MES项目立项方案", "现状痛点与改造定位", "阐述生产排程响应慢、质量追溯断点及总体建设目标"),
                ("制造业数字化车间MES项目立项方案", "分阶段推进与保障措施", "规划试点产线验证节奏、跨部门协同边界与运维培训"),
                ("B2B SaaS客户续约率提升专项方案", "客户流失核心动因剖析", "定位产品上手门槛、服务响应滞后与价值感知不足问题"),
                ("B2B SaaS客户续约率提升专项方案", "全生命周期跟进举措", "建立上线陪跑机制、健康度预警指标及续约前深度回访"),
                ("企业本地AI办公助手试点落地规划", "试点场景与价值边界", "聚焦文档起草、材料风险核对与表格整理等安全可控场景"),
                ("企业本地AI办公助手试点落地规划", "数据安全与合规管控", "强调内网本地推理不外传、权限隔离及人工复核把关"),
                ("新能源汽车核心部件供应链风控方案", "关键物料断供风险识别", "识别单一供应商依赖、交期波动与物流衔接薄弱环节"),
                ("新能源汽车核心部件供应链风控方案", "备货机制与应急协同", "建立双源替代清单、安全库存预警线及联合应急演练机制"),
                ("研发团队季度OKR与交付质量治理", "里程碑延期复盘分析", "定位需求冻结不严、外部联调滞后与回归测试不足问题"),
                ("研发团队季度OKR与交付质量治理", "质量门禁与常态化改进", "落实现行需求双人走查、自动化流水线与发布准入清单"),
                ("年度营销预算配置与渠道ROI优化", "高潜渠道筛选与分工", "区分品牌获客、大客户私域活动与线索转化的分工定位"),
                ("年度营销预算配置与渠道ROI优化", "动态核销与复盘机制", "建立月度转化归因追踪、低效预算及时调仓的闭环制度"),
                ("政企大客户投标知识库与合规管理", "投标审核常见错漏盘点", "梳理资质过期、技术偏离未响应与商务条款疏漏风险"),
                ("政企大客户投标知识库与合规管理", "标准化审核清单建设", "建立法务商务技术三方联审机制与历史标书模板资产库"),
                ("连锁零售门店运营效率提升计划", "门店排班与动线优化", "依据客流波峰调整人力配置，压缩结账与补货等待时长"),
                ("连锁零售门店运营效率提升计划", "库存周转与滞销清退", "推行畅销品自动补货提示、临期预警与跨店调拨协同"),
                ("企业差旅与日常行政费用精细管控", "超标与重复报销隐患", "定位事前审批流于形式、票据口径不统一及分散采购问题"),
                ("企业差旅与日常行政费用精细管控", "制度规范与月度通报", "明确差旅住宿分档标准、集中采购目录与异常费用预警"),
            ]
            for rep in range(2):
                for i, (t_title, heading, focus) in enumerate(topic_specs):
                    buckets["topic_slide"].append({
                        "task_id": f"ts::{rep}_{i:02d}",
                        "kind": "topic_slide",
                        "topic_title": t_title,
                        "heading": heading,
                        "focus": focus,
                        "index": (i % 5) + 1,
                    })

        # Interleave across kinds (proportional 65-70% pptx+topic_slide when pptx_focus=True)
        ordered: list[dict[str, Any]] = []
        for k in buckets:
            rng.shuffle(buckets[k])
            if max_per_kind is not None:
                buckets[k] = buckets[k][:max_per_kind]
        if pptx_focus:
            focus_pool = list(buckets.get("pptx", [])) + list(buckets.get("topic_slide", []))
            rng.shuffle(focus_pool)
            # Anchor pool (~32% of total): docx, chart, xlsx, read_qa (and router if enabled)
            anchor_target = max(4, int(round(len(focus_pool) * (0.32 / 0.68))))
            anchor_kinds = [k for k in ("docx", "chart", "xlsx", "read_qa", "router") if buckets.get(k)]
            anchor_pool: list[dict[str, Any]] = []
            if anchor_kinds:
                per_a = max(1, (anchor_target + len(anchor_kinds) - 1) // len(anchor_kinds))
                for ak in anchor_kinds:
                    anchor_pool.extend(buckets[ak][:per_a])
                rng.shuffle(anchor_pool)
                anchor_pool = anchor_pool[:anchor_target]
            # Interleave ~2 focus tasks per 1 anchor task so any prefix window keeps ~67% focus / ~33% anchor
            fi, ai = 0, 0
            while fi < len(focus_pool) or ai < len(anchor_pool):
                for _ in range(2):
                    if fi < len(focus_pool):
                        ordered.append(focus_pool[fi])
                        fi += 1
                if ai < len(anchor_pool):
                    ordered.append(anchor_pool[ai])
                    ai += 1
        else:
            kinds = sorted(buckets.keys())
            max_len = max((len(buckets[k]) for k in kinds), default=0)
            for i in range(max_len):
                for k in kinds:
                    if i < len(buckets[k]):
                        ordered.append(buckets[k][i])
        assert not ({t["task_id"] for t in ordered} & self.holdout_ids), "Holdout leakage!"
        return ordered

    def _run_with_mock(self, fn, responder) -> Any:
        orig = llm.chat
        llm.chat = responder
        try:
            return fn()
        finally:
            llm.chat = orig

    def build_prompt(self, task: dict[str, Any]) -> list[dict[str, str]]:
        """Capture exact production [system, user] messages via zero-cost intercept."""
        kind = task["kind"]

        def intercept(messages, **kwargs):
            raise _PromptCaptured(messages)

        try:
            self._run_with_mock(lambda: self._dispatch_planner(task, for_prompt=True), intercept)
        except _PromptCaptured as cap:
            return [{"role": str(m["role"]), "content": str(m["content"])} for m in cap.messages]
        raise RuntimeError(f"Task did not invoke llm.chat: {task['task_id']}")

    def _dispatch_planner(self, task: dict[str, Any], *, for_prompt: bool = False) -> Any:
        kind = task["kind"]
        if kind == "read_qa":
            return llm.chat([
                {"role": "system", "content": router.READ_SYSTEM},
                {"role": "user", "content": f"材料内容：\n{task['tagged_material']}\n\n问题：{task['question']}"},
            ])
        if kind == "topic_slide":
            slide_prompt = (
                f"整份PPT主题：{task['topic_title']}\n"
                f"当前第 {task['index']}/6 页：{task['heading']}\n"
                f"本页重点：{task['focus']}\n"
            )
            return llm.chat([
                {"role": "system", "content": planner_gen.SLIDE_DRAFT_SYSTEM},
                {"role": "user", "content": slide_prompt},
            ], temperature=0.45, max_tokens=550, json_object=True)
        if kind == "router":
            return router.route(task["text"], [], task["files"], task["artifacts"])
        mat = task["material"]
        req = task["request"]
        if kind == "pptx":
            supported = planner_gen.capacity(mat) + 1
            target = int(task.get("pages") or 4)
            body_pages = max(min(target, supported) - 1, 1)
            return planner_gen.plan(mat, req, body_pages)
        if kind == "docx":
            sec = int(task.get("pages") or max(2, min(5, planner_gen.content_chars(mat) // 160 or 2)))
            return planner_doc.plan_doc(mat, req, sec)
        if kind == "xlsx":
            return planner_xlsx.plan_xlsx(mat, req, generated_material=False)
        if kind == "chart":
            return planner_chart.plan_chart(mat, req, generated_material=False)
        raise ValueError(f"Unknown kind: {kind}")

    @staticmethod
    def _has_required_schema(kind: str, parsed: dict[str, Any]) -> bool:
        if kind == "pptx":
            return isinstance(parsed.get("pages"), list) and len(parsed["pages"]) > 0
        if kind == "docx":
            return isinstance(parsed.get("sections"), list) and len(parsed["sections"]) > 0
        if kind == "xlsx":
            return isinstance(parsed.get("sheets"), list) and len(parsed["sheets"]) > 0
        if kind == "chart":
            return isinstance(parsed.get("series"), list) and len(parsed["series"]) > 0
        if kind == "router":
            return parsed.get("action") in ("chat", "read", "generate", "revise", "clarify")
        return False

    @staticmethod
    def pptx_diversity_bonus(parsed: dict[str, Any], *, all_gates_ok: bool) -> float:
        """Anti-reward-hacking diversity bonus for PPTX plans (max +0.07, strictly 0.0 if any gate fails)."""
        if not all_gates_ok or not isinstance(parsed, dict):
            return 0.0
        reg = pptx_design.load_template_registry()
        legacy_themes = {"cobalt", "slate", "editorial", "obsidian"}
        new_layouts = {"timeline", "process_steps", "split_feature", "matrix_2x2", "hero_quote", "closing_summary"}

        th = str(parsed.get("theme") or "").strip().lower()
        tid = str(parsed.get("template_id") or "").strip().lower()
        bonus = 0.0
        if tid in reg or th in reg:
            bonus += 0.015
            if (tid in reg and tid not in legacy_themes) or (th in reg and th not in legacy_themes):
                bonus += 0.010

        pages = [pg for pg in (parsed.get("pages") or []) if isinstance(pg, dict)]
        layouts = [
            str(pg.get("layout") or "").strip().lower()
            for pg in pages
            if str(pg.get("layout") or "").strip().lower() in pptx_design.VISUAL_LAYOUTS
        ]
        if len(set(layouts)) >= 2:
            bonus += 0.015
        if len(layouts) >= 2 and all(layouts[i] != layouts[i - 1] for i in range(1, len(layouts))):
            bonus += 0.015

        # Semantic match / new layout adoption
        sem_hit = any(lo in new_layouts for lo in layouts)
        if not sem_hit and pages:
            last_lo = str(pages[-1].get("layout") or "").strip().lower()
            if pages[-1].get("close") and last_lo == "closing_summary":
                sem_hit = True
        if sem_hit:
            bonus += 0.015
        return round(min(0.07, bonus), 4)

    @staticmethod
    def _rep_penalty(texts: list[str]) -> float:
        joined = re.sub(r"\s+", "", "".join(t for t in texts if t))
        if len(joined) < 40:
            return 0.0
        grams = [joined[i:i + 6] for i in range(len(joined) - 5)]
        uniq = len(set(grams)) / max(len(grams), 1)
        dup = 1.0 - (len(set(texts)) / max(len(texts), 1))
        pen = max(0.0, (0.55 - uniq) * 0.4) + max(0.0, (dup - 0.15) * 0.3)
        return round(min(0.20, pen), 4)

    def _score_read_qa(self, task: dict[str, Any], clean: str) -> tuple[float, dict[str, Any]]:
        s = clean.strip()
        if len(s) < 50 or s.startswith("{") or s.startswith("```json") or "<think>" in s:
            return 0.0, {"format_ok": False, "exec_ok": False, "all_gates_ok": False, "gate_pass_rate": 0.0, "failed_gates": ["bad_format"]}

        # Check paragraph citations like 依据：第1段
        cites = [int(x) for x in re.findall(r"依据\s*[：:]\s*第\s*(\d+)\s*段", s)]
        n_paras = int(task.get("num_paras") or 6)
        valid_cites = [c for c in cites if 1 <= c <= n_paras]
        invalid_cites = [c for c in cites if not (1 <= c <= n_paras)]
        item_lines = [ln.strip() for ln in s.splitlines() if re.match(r"^(?:\d+[.)、]|[-*•])\s*\S", ln.strip())]

        cite_score = 0.0
        if len(valid_cites) >= 3 and len(item_lines) >= 3 and not invalid_cites:
            cite_score = 0.25
        elif len(valid_cites) >= 1 and not invalid_cites:
            cite_score = 0.12

        # Check grounded numbers vs hallucinated numbers
        cleaned_for_nums = re.sub(r"第\s*\d+\s*[段页表节条]", "", s)
        cleaned_for_nums = re.sub(r"(?m)^\s*\d+[.)、]", "", cleaned_for_nums)
        ans_nums = [n for n in re.findall(r"\d+(?:\.\d+)?", cleaned_for_nums) if n != "3"]
        mat_nums = set(re.findall(r"\d+(?:\.\d+)?", task["material"]))
        grounded = [n for n in ans_nums if n in task["material"] or n in mat_nums]
        hallucinated = [n for n in ans_nums if n not in task["material"] and n not in mat_nums]

        faith_score = 0.0
        if len(ans_nums) >= 3:
            faith_score = 0.35 * (len(grounded) / len(ans_nums))
        elif len(ans_nums) >= 1 and not hallucinated:
            faith_score = 0.20

        mean_item_len = sum(len(x) for x in item_lines) / max(len(item_lines), 1)
        density_score = 0.0
        if len(set(grounded)) >= 3 and mean_item_len >= 26 and 130 <= len(s) <= 950:
            density_score = 0.40
        elif len(set(grounded)) >= 1 and mean_item_len >= 18 and len(s) >= 90:
            density_score = 0.20

        rep_pen = self._rep_penalty(item_lines or [s])
        rew = cite_score + faith_score + density_score - rep_pen - 0.25 * len(hallucinated) - 0.15 * len(invalid_cites)
        rew = round(max(0.0, min(1.0, rew)), 4)
        all_ok = (cite_score == 0.25 and density_score == 0.40 and not hallucinated and len(ans_nums) >= 3)
        fails = []
        if not valid_cites or len(valid_cites) < 3:
            fails.append("missing_citation")
        if hallucinated:
            fails.append("hallucinated_number")
        if density_score < 0.40:
            fails.append("too_terse")
        return rew, {"format_ok": True, "exec_ok": True, "all_gates_ok": all_ok, "gate_pass_rate": 1.0 if all_ok else rew, "failed_gates": fails}

    def _score_topic_slide(self, task: dict[str, Any], parsed: dict[str, Any]) -> tuple[float, dict[str, Any]]:
        bullets = [str(b).strip() for b in (parsed.get("bullets") or []) if str(b).strip()]
        heading = str(parsed.get("heading") or "").strip()
        if not heading or not bullets:
            return 0.05, {"format_ok": False, "exec_ok": False, "all_gates_ok": False, "gate_pass_rate": 0.0, "failed_gates": ["missing_fields"]}

        joined = heading + " " + " ".join(bullets)
        bad_ph = [m for m in ("XXX", "XX%", "XX万元", "待填", "待补充", "待定", "暂无", "占位", "示例", "TBD", "...", "……") if m in joined]
        # Fabricated precision % or currency numbers not present in prompt
        prompt_nums = set(re.findall(r"\d+(?:\.\d+)?", f"{task['topic_title']} {task['heading']} {task['focus']}"))
        fab_nums = [m.group(0) for m in re.finditer(r"\d+(?:\.\d+)?\s*(?:%|个百分点|万亿元|亿元|万元|万)", joined) if re.sub(r"[^0-9.]", "", m.group(0)) not in prompt_nums]

        total_cc = planner_gen.content_chars("".join(bullets))
        struct_score = 0.35 if (len(bullets) == 4 and total_cc >= 145) else (0.18 if len(bullets) >= 3 and total_cc >= 115 else 0.05)
        ph_score = 0.25 if not bad_ph else -0.25
        num_score = 0.25 if not fab_nums else max(-0.15, 0.25 - 0.15 * len(fab_nums))
        rich_ok = all(24 <= planner_gen.content_chars(b) <= 85 for b in bullets) and len(set(bullets)) == len(bullets)
        rich_score = 0.15 if rich_ok else 0.05
        rep_pen = self._rep_penalty(bullets)

        rew = round(max(0.0, min(1.0, struct_score + ph_score + num_score + rich_score - rep_pen)), 4)
        all_ok = (len(bullets) == 4 and total_cc >= 145 and not bad_ph and not fab_nums and rich_ok and rep_pen < 0.05)
        fails = []
        if bad_ph:
            fails.append("placeholder_text")
        if fab_nums:
            fails.append("fabricated_number")
        if len(bullets) != 4 or total_cc < 145:
            fails.append("content_amount")
        return rew, {"format_ok": True, "exec_ok": True, "all_gates_ok": all_ok, "gate_pass_rate": 1.0 if all_ok else rew, "failed_gates": fails}

    def score_completion(self, task: dict[str, Any], raw_text: str) -> tuple[float, dict[str, Any]]:
        clean = _strip_think(raw_text)
        kind = task["kind"]
        if kind == "read_qa":
            return self._score_read_qa(task, clean)
        try:
            parsed = llm.extract_json(clean)
        except Exception:  # noqa: BLE001
            return 0.0, {"format_ok": False, "exec_ok": False, "all_gates_ok": False, "gate_pass_rate": 0.0, "failed_gates": []}
        if kind == "topic_slide":
            return self._score_topic_slide(task, parsed)

        schema_ok = self._has_required_schema(kind, parsed)
        if not schema_ok:
            return 0.05, {"format_ok": False, "exec_ok": False, "all_gates_ok": False, "gate_pass_rate": 0.0, "failed_gates": []}

        if kind == "router":
            exp = task["expected"]
            act_ok = parsed.get("action") == exp["action"]
            kind_ok = (not exp["kind"]) or (parsed.get("kind") == exp["kind"])
            try:
                pg = int(parsed.get("pages") or 0)
            except (TypeError, ValueError):
                pg = 0
            pg_ok = (not exp["pages"]) or (pg == exp["pages"])
            full_ok = act_ok and kind_ok and pg_ok
            rew = 1.0 if full_ok else (0.35 if act_ok else 0.10)
            return rew, {"format_ok": True, "exec_ok": True, "all_gates_ok": full_ok, "gate_pass_rate": 1.0 if full_ok else 0.0, "failed_gates": [] if full_ok else ["router_mismatch"]}

        calls = {"n": 0}

        def single_turn_chat(messages, **kwargs):
            calls["n"] += 1
            return clean if calls["n"] == 1 else "{}"

        workdir = Path(tempfile.mkdtemp(prefix="locus_rl_"))
        try:
            (workdir / "materials").mkdir(parents=True, exist_ok=True)
            (workdir / "materials" / "材料.txt").write_text(task["material"], encoding="utf-8")

            plan_obj = self._run_with_mock(lambda: self._dispatch_planner(task), single_turn_chat)
            exec_ok = False
            dest: Path | None = None
            content_obj = None
            texts: list[str] = []
            pages_constraint = 0

            if kind == "pptx" and isinstance(plan_obj, dict) and plan_obj.get("pages"):
                deck_plan = planner_gen.to_deck_plan(plan_obj)
                if deck_plan.get("slides"):
                    dest = workdir / "out.pptx"
                    info = deck.build_deck(deck_plan, dest)
                    exec_ok = dest.is_file() and dest.stat().st_size > 0
                    pages_constraint = int(task.get("pages") or 0)
                    texts = [str(s.get("heading") or "") + " ".join(s.get("bullets") or []) for s in deck_plan["slides"]]
            elif kind == "docx" and isinstance(plan_obj, dict) and plan_obj.get("sections"):
                dest = workdir / "out.docx"
                planner_doc.build_doc(plan_obj, dest)
                exec_ok = dest.is_file() and dest.stat().st_size > 0
                texts = [str(s.get("heading") or "") + " " + str(s.get("summary") or "") for s in plan_obj["sections"]]
            elif kind == "xlsx" and isinstance(plan_obj, dict) and plan_obj.get("sheets"):
                dest = workdir / "out.xlsx"
                info = planner_xlsx.build_xlsx(plan_obj, dest)
                content_obj = info.get("sheet_content")
                exec_ok = dest.is_file() and dest.stat().st_size > 0
                texts = [str(sh.get("name") or "") for sh in plan_obj["sheets"]]
            elif kind == "chart" and isinstance(plan_obj, dict) and plan_obj.get("series"):
                dest = workdir / "out.svg"
                info = planner_chart.build_chart(plan_obj, dest)
                content_obj = info.get("chart_content")
                exec_ok = dest.is_file() and dest.stat().st_size > 0
                texts = [str(plan_obj.get("title") or "")]

            if not exec_ok or dest is None:
                return 0.15, {"format_ok": True, "exec_ok": False, "all_gates_ok": False, "gate_pass_rate": 0.0, "failed_gates": ["build_empty"]}

            chk = planner_flow._check(dest, kind, task["request"], workdir, pages_constraint, content_obj=content_obj, use_materials=True)
            passed = int(chk.get("passed") or 0)
            failed = list(chk.get("failed") or [])
            gate_rate = passed / max(passed + len(failed), 1)
            all_ok = bool(chk.get("ok") is True)
            rep_pen = self._rep_penalty(texts)

            if kind == "pptx":
                design_bonus = self.pptx_diversity_bonus(parsed, all_gates_ok=all_ok)
                rew = 0.15 + 0.15 + 0.45 * gate_rate + 0.18 * float(all_ok) + design_bonus - rep_pen
            else:
                rew = 0.15 + 0.15 + 0.45 * gate_rate + 0.25 * float(all_ok) - rep_pen
            for g, pen in (
                ("provenance", 0.12),
                ("placeholder_text", 0.12),
                ("content_amount", 0.10),
                ("total_section_summary", 0.10),
                ("render_readback", 0.12),
                ("repeated_slide", 0.10),
                ("instruction_echo", 0.10),
                ("chart_data_points", 0.10),
            ):
                if g in failed:
                    rew -= pen
            rew = round(max(0.0, min(1.0, rew)), 4)
            return rew, {
                "format_ok": True,
                "exec_ok": True,
                "all_gates_ok": all_ok,
                "gate_pass_rate": round(gate_rate, 4),
                "failed_gates": failed,
            }
        except Exception as err:  # noqa: BLE001
            return 0.10, {"format_ok": True, "exec_ok": False, "all_gates_ok": False, "gate_pass_rate": 0.0, "failed_gates": [f"err:{type(err).__name__}"]}
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
