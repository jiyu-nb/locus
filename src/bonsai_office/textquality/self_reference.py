"""把「自指元话语」判定抽到**中立模块**，供门禁与生成侧共用。

## 为什么不能放 gates 或 model 任一侧

* 放 `gates/instruction_echo.py` ⇒ 生成侧（`artifacts/content.py`）import 门禁层，
  违反宪法 6.2 分层（产物层不得依赖门禁层）。
* 放 `model/` ⇒ `gates/` 可以 import `model/`（已有先例：`arithmetic.py` import
  `model.total_row`），但「自指判定」的语义属于**文本质量判据**，不是模型契约。
* ⇒ 放 `bonsai_office/textquality/`（新的一层，谁都可以依赖，它谁都不依赖）。

## 生成侧为什么要用它

反例（实测，`/data/selfref-arm/final199`）：idx 72 的某个短节靠补写补够了字数，
但补写内容被新门禁判 `instruction_echo` fail ⇒ 补写层回滚 ⇒ 该节回到 85 字 ⇒
`content_amount` fail ⇒ deliverable 从 True 掉到 False。
**门禁判得对**（产物里确实有元话语），错的是补写层**生成了会被判 fail 的内容**。
⇒ 生成侧必须在**写进去之前**用同一判据剔除，才能既清掉元话语又不损失可交付。
"""
import re

__all__ = [
    "DELETEABLE_NAMES",
    "DELETEABLE_PATTERNS",
    "SELF_REFERENCE_PATTERNS",
    "find_self_reference",
    "looks_like_self_reference",
    "rewrite_report_subject",
    "split_sentences",
]

#: 四类自指元话语。每条都用**可枚举字面串**（SPEC 007 AC-17.4 禁数值代理）。
#:
#: ⚠️ 与 `gates/instruction_echo.py` 曾各存一份，已合并到本模块（单一事实源）。
#: 收/不收的取舍与反向校准记录见 `gates/instruction_echo.py` 判据 5 的 docstring。
SELF_REFERENCE_PATTERNS: tuple[tuple[str, str], ...] = (
    # ① 正文出现材料文件名/路径（工作目录内部细节，读者不该看到）
    #    只收 .txt/.md/.csv：.pdf/.docx 在真实公文里是合法附件标识。
    ("self_ref_material_file",
     r"[Mm]aterials?[/\\]|(?<![A-Za-z0-9_.\-])[A-Za-z0-9_\-]{1,40}\.(?:txt|md|csv)\b"),
    # ② 交代数据作业过程
    #    ★负向断言避开「材料」= 材料科学/材料成本（实测误伤：
    #      「该数据来源于材料测试结果，试样在 300℃ 下保温」是正常技术叙述）。
    ("self_ref_workflow",
     r"(?:各项|所有|全部)?数据(?:均)?(?:直接)?(?:来源|取自|引自)于?材料"
     r"(?!测试|试验|性能|科学|研究|工程|学|试样|成本|费用|采购|供应)"
     r"|确保溯源|溯源准确|来源准确无误|(?:数据|内容)(?:均|都)?(?:可|能)溯源"),
    # ③ 材料没写就「推断」（等于编）
    ("self_ref_missing_then_infer",
     r"材料(?:中)?(?:未|没有)[^。；\n]{0,14}(?:展开|提供|说明|提及|给出|列出)"
     r"[^。；\n]{0,24}(?:可以?|可据此|据此)?(?:推断|推测|预计|假定)"),
    # ④ 把写作指令写进正文
    ("self_ref_writing_instruction",
     r"本节(?:正文|内容)(?:需|应|要|必须)"
     r"|(?:需|应)严格依据材料原文"
     r"|按照?(?:上述|以下)要求撰写"),
    # ⑤ 报告自指：**以「本报告」为主语交代出处**。
    #    `本报告的数据取自《中国区域金融运行报告（2023）》`
    #    ★与 ①–④ 的区别：①–④ 说的是「我是怎么写的」（作业过程 / 文件名 /
    #    写作指令 / 无材料就推断）；⑤ 说的是「这份报告的数据从哪来」。
    #    ⑤ 的宾语**常常是公开出版物的规范出处**（公文里就该这么写），
    #    所以它**不在可删集里** —— 处置是**摘主语**（见
    #    `rewrite_report_subject`）：`本报告的数据取自《X》` → `数据取自《X》`。
    #    出处与统计口径一字不动，只去掉「本报告」这个自指主语。
    ("self_ref_report_subject",
     r"本报告(?:的)?(?:全部|所有|主要)?(?:数据|内容|信息)"
     r"(?:全部|均|主要)?(?:来源|取自|引自)"),
)

#: ★**可整句删除的**类别 = ①–④。
#:
#: ⑤ 故意不在里面：它的句子往往承载**规范出处**，删掉会把
#: 「数据来源与统计口径说明」这一节掏空（实测 idx 91 删后 96 个有效字符 ⇒
#: 跌破 `MIN_CONTENT_CHARS=120`）。⑤ 由 `rewrite_report_subject()` 改写主语。
DELETEABLE_NAMES: frozenset[str] = frozenset({
    "self_ref_material_file",
    "self_ref_workflow",
    "self_ref_missing_then_infer",
    "self_ref_writing_instruction",
})

DELETEABLE_PATTERNS: tuple[tuple[str, str], ...] = tuple(
    (name, pattern) for name, pattern in SELF_REFERENCE_PATTERNS
    if name in DELETEABLE_NAMES
)

#: ⑤ 的**改写**规则（只改主语，不删句子）。
#:
#: 为什么不删整句：⑤ 的宾语经常是公开出版物的规范出处，整句删会把
#: 「数据来源与统计口径说明」这一节掏空 —— 实测 idx 91 删后 96 个有效字符 ⇒
#: 跌破 `MIN_CONTENT_CHARS=120`（门禁判 fail 是对的，是"删"这个处置错了）。
_REPORT_SUBJECT_PATTERN = re.compile(
    r"本报告(?:的)?(?=(?:全部|所有|主要)?(?:数据|内容|信息)"
    r"(?:全部|均|主要)?(?:来源|取自|引自))"
)


def rewrite_report_subject(text: str) -> tuple[str, int]:
    """把「本报告的数据取自X」改写成「数据取自X」，返回 `(新文本, 改写处数)`。

    ## 只删「本报告」三个字，其余一字不动

    第一版把整句换成「数据来源于X」。那会**改掉原文的用词**：
    `本报告的数据来源为X`（原文已是「来源为」）会被换成「数据来源于为X」——
    改出了病句。⇒ 改为**只摘掉主语**「本报告(的)」，后面原样保留：

        本报告的数据取自《X》      → 数据取自《X》
        本报告数据全部来源于《X》  → 数据全部来源于《X》
        本报告的数据来源为X        → 数据来源为X

    这样对任何原句都成立（不依赖动词形态），且改动量最小（3–4 字）。

    ⚠️ 只做主语摘除，**不删句子** —— 见 ⑤ 的说明。
    **幂等**：摘掉后不再含「本报告」，再跑一次返回 0。
    """
    if not text or "本报告" not in text:
        return text, 0
    return _REPORT_SUBJECT_PATTERN.subn("", text)

_COMPILED = tuple((name, re.compile(pattern)) for name, pattern in SELF_REFERENCE_PATTERNS)
_DELETEABLE_COMPILED = tuple(
    (name, re.compile(pattern)) for name, pattern in DELETEABLE_PATTERNS)


def find_self_reference(fields) -> list[str]:
    """在若干文本字段里找自指元话语，返回命中原文（去重保序）。

    按**整字段** `re.search`，不逐句切分 —— 「材料中未详细展开，可以推断」
    被句号切开就漏判。
    """
    hits: list[str] = []
    for field in fields:
        if not field:
            continue
        for _name, pattern in _COMPILED:
            match = pattern.search(field)
            if match:
                hits.append(match.group(0).strip())
    return list(dict.fromkeys(hits))


def looks_like_self_reference(text: str) -> str:
    """返回命中的**可删**自指类型名（空串表示干净）。**逐行**判，供补写层整行剔除。

    ⚠️ **不包含 ⑤ `self_ref_report_subject`**：那一类是"改写主语"而不是"删整行"。
    补写层用它做整行剔除，若 ⑤ 也在里面，整行会被丢掉 —— 实测会跌破 120 字。
    """
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        for name, pattern in _DELETEABLE_COMPILED:
            if pattern.search(line):
                return name
    return ""




#: 句末标点（中英文）。只在这些字符处断句 —— 逗号断句会把「材料中未详细展开，
#: 但可以推断」拆开，那正是要整句判的形态。
_SENTENCE_END = "。！？；!?;\n"


def split_sentences(text: str) -> list[str]:
    """按句末标点切句，**保留标点**（拼回去与原文等长）。

    为什么不用 `re.split` 后丢掉标点：生成侧清洗必须做到
    「没命中的句子一个字都不动」，丢了标点就是改了没病的地方。
    """
    out: list[str] = []
    buf: list[str] = []
    for char in text or "":
        buf.append(char)
        if char in _SENTENCE_END:
            out.append("".join(buf))
            buf = []
    if buf:
        out.append("".join(buf))
    return [sentence for sentence in out if sentence]
