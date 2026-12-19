"""共享内容模型（T034）—— 模型输出与各产物写入器之间的**唯一中间层**。

## 为什么需要这一层

三条链路都要消费同一份内容，但需求各不相同：

| 消费者 | 需要什么 |
|---|---|
| `model/schema.py` | 契约校验（严格对应 `contracts/model-output.schema.json`） |
| `artifacts/*_writer.py` | 可直接落盘的结构（页/段/表/图） |
| `gates/*.py` | 归一化的文本视图（见 `gates/placeholder.normalize_slides`） |

若三者各自解析一遍模型输出，就会出现「写入器认一种形状、门禁认另一种」的漂移 ——
旧项目的 PPT 质量事故里正有这类问题（门禁读到的是空结构，于是"通过"了）。

**因此本模块冻结边界**：模型输出 → 本模块的 dataclass → 各消费者。
写入器与门禁**都不再直接碰模型原始输出**。

## 两个硬约束

1. **fail-closed（宪法 6.5）**：任何结构不可识别的地方都返回 `None` 或抛异常，
   **绝不猜测、绝不静默丢弃**。上层据此记 `not_checked`（= 未通过）。
2. **不修补内容**：模型输出里的方括号占位符（`[您的姓名]`）**原样保留**，
   由门禁拦截。写入器若自作主张删掉，会掩盖模型缺陷（违反宪法「不得静默修补」）。

## 与契约的对应关系

`contracts/model-output.schema.json` 的 `Block` 有 6 种（heading / paragraph /
bullets / table / chart / slide）。本模块把它们归一化成**两种文档视图**：

- `DocContent`  —— docx 用：标题 + 块序列
- `DeckContent` —— pptx 用：标题 + 页序列

`SlideContent.to_view()` 产出的 dict **就是 `normalize_slides()` 接受的形状**，
这是本模块最重要的对外保证，由 `tests/test_content_model.py` 锁住。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from bonsai_office.artifacts.aggregation import (
    AggregationDerivation,
    derive_aggregation,
    # 数字解析器与门禁**同一个**（aggregation 从 model.total_row 转出）——
    # 自己再写一个正则就会与门禁口径漂移（R-402 同族）。
    parse_number,
)
from bonsai_office.config import MIN_CHART_DATA_POINTS

# ---------------------------------------------------------------------------
# 图表
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeriesContent:
    """一组同名的数据系列。"""

    name: str
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("图表系列名不得为空")
        if len(self.values) < MIN_CHART_DATA_POINTS:
            raise ValueError(
                f"图表系列「{self.name}」只有 {len(self.values)} 个数据点，"
                f"少于契约要求的 {MIN_CHART_DATA_POINTS} 个（spec C-1 / FR-016）"
            )


@dataclass(frozen=True)
class ChartContent:
    """图表内容。**只描述数据，不描述画法** —— 画法由 `artifacts/chart.py` 决定。"""

    chart_type: str          # bar / line / pie
    series: tuple[SeriesContent, ...]
    title: str = ""
    categories: tuple[str, ...] = ()

    VALID_TYPES: frozenset[str] = frozenset({"bar", "line", "pie"})

    def __post_init__(self) -> None:
        if self.chart_type not in self.VALID_TYPES:
            raise ValueError(
                f"未知图表类型 {self.chart_type!r}，契约只允许 {sorted(self.VALID_TYPES)}"
            )
        if not self.series:
            raise ValueError("图表至少需要 1 个数据系列")
        if self.categories:
            widths = {len(s.values) for s in self.series}
            if len(self.categories) not in widths:
                raise ValueError(
                    f"类别数 {len(self.categories)} 与数据点数 {sorted(widths)} 不一致，"
                    "会让图表轴与数据错位"
                )

    @property
    def point_count(self) -> int:
        return min(len(s.values) for s in self.series)


# ---------------------------------------------------------------------------
# 表格
# ---------------------------------------------------------------------------


#: 合计口径的合法取值（**照抄契约 `TotalRowSpec.aggregation` 的 enum**）。
#: ⚠️ 不得在此新增取值 —— 两处登记表必须逐名一致（R-50 / R-95）。
#: ⚠️ 也不得用它做"按表头关键词猜口径"的依据（R-91 的 O4：那是加特例名单，不是判据）。
_AGGREGATION_KINDS = frozenset({"sum", "arithmetic", "weighted", "na"})


@dataclass(frozen=True)
class TotalRowSpecContent:
    """「合计列 ← 哪几列相加」的显式声明（契约 `TotalRowSpec` 的镜像）。

    ## 为什么需要承载它（task-34 / R-50）

    契约 `TableBlock.properties` 含 `total_row_spec`、`model/schema.py` 有该字段，
    **但本模块此前没有** ⇒ `_table_from()` 读了它却**静默丢弃**（不报错、不留痕）。
    后果：该字段在真实链路上**恒为 `None`** —— 用 Lead 的话说，
    **"R-38 至少是个死常量，这个是整条管线从没通过电"**。

    ## ★为什么是 plain dataclass 而不是 `import model.schema.TotalRowSpec`

    实测（task-34 设计报告 §1）：
    ```
    $ grep -rn "bonsai_office.model" src/bonsai_office/artifacts/*.py
    （无输出）★ artifacts 层【零处】依赖 model 层
    ```
    **import 契约模型会新开一条 `artifacts → model` 的层间依赖**（宪法 6.2 要求依赖单向），
    且本模块的既有形态全是 plain dataclass 镜像契约（`TableContent`/`ChartContent`/…）。

    **⚠️ 这个选择的代价（R-50，必须写明）**：新建类型使登记表从 2 处变 3 处 ——
    **这正是 R-50 的病灶形态**。故必须配**机械一致性断言**：
    `tests/test_content_total_row_spec.py` 断言**三处字段名集合相等**，
    **且走一遍「契约 → model/schema → content」的取值链**，
    并有负对照（从契约删一个属性 ⇒ 断言变红）。
    **⇒ 没有那条断言，这次"接通"只是把问题从"没接通"换成"三处会漂移"。**

    ## ⚠️ 字段语义（照抄契约，勿自行推断）

    - `addends` 是**同行横向**相加的列下标 —— 判据是
      `row[total_column_index] == sum(row[a] for a in addends)`。
    - `total_row_index` **可选**（纵向合计行下标）。纵向判定需要**独立来源**，
      故契约不做必填，本镜像也不做。
    - `unit` **可选**：合计列的单位（如「亩」「吨」「万元」），
      **留空表示与表头一致**（契约原文）。

    ## ★★一次真实的自捕获（值得记下来）

    我第一版只写了 3 个字段（漏了 `unit`）—— **是本文件配套的
    `test_three_registries_agree_on_field_names` 当场把它抓了出来**：
    ```
    AssertionError: content.py 与契约不一致：
      content=['addends','total_column_index','total_row_index']
      契约   =['addends','total_column_index','total_row_index','unit']
    ```
    **⇒ 那条断言的设立理由正是"防止三处登记表漂移"，而它第一次运行就抓到了
    我自己制造的漂移。** 这印证了 Lead 的判据：**机械一致性断言的价值不在"通过时"，
    而在"它抓到了人手会漏的东西"。**

    ## ★★`aggregation` 的精确语义（R-93 —— 后来者必读，否则会实现成第三个数）

    开发者裁定 **C-3.4**：比率类列（亩产、单价、人均）的合计口径 = **加权平均**，
    且该口径必须由本字段**显式声明**（不得由宿主/门禁按表头关键词猜 —— R-91 的 O4）。

    ```
    sum        求和        （面积、产量…）
    arithmetic 算术平均    ⚠️ 当前无实测用例，为评分类列预留
    weighted   比值的合计  ★见下
    na         不可合计    （该列不应有合计行）
    ```

    **`weighted` 的精确算法**：
    ```
    total[total_column_index]
        == Σ(row[numerator_column_index] for row in 数据行)
         / Σ(row[denominator_column_index] for row in 数据行)
    ⇒ ★两个下标都是【横向求和】，即「比值的合计」
    ```

    **⚠️⚠️ 它不是「对已舍入的比率做加权平均」** —— 两者在**真实数据上不等价**：
    ```
    真实材料（eval-agr6_021-docx-048，Lead 复核过）：
      面积=[1200,980,1500,760]  亩产=[620.5,598.0,645.2,610.8]  产量=[744.6,586.0,967.8,464.2] 吨
      ① Σ产量/Σ面积        = 2762600/4440 = 622.207207   ← ★C-3.4 认定值（本字段的算法）
      ② Σ(亩产×面积)/Σ面积 =                 622.218018   ← ★第三个数（错的那个）
      ⇒ 差 0.010811
    ```
    **差异根因**：**比率列被四舍五入过**（`598.0×980 = 586040`，而材料写 `586.0 吨`）
    ⇒ `Σ(亩产ᵢ×面积ᵢ) ≠ Σ产量ᵢ`。

    **⇒ 若实现成 ②，判据会以「正确的姿态」给出【错误的期望值】**（R-54 家族：
    状态对、值错），而且**它看起来更"加权平均"**。

    **★缺省语义（Lead 裁定，按维度拆分）**：
    - 本字段**缺省 ⇒ 门禁落 `not_checked` + 「口径未声明」**，**不得默认成 `sum`**。
      （旧的「缺省 = sum」表述**已被取代** —— 因为对**比率列**默认 sum 会算出错的期望值。）
    - **但横向维度（`addends`）在缺省时【仍然判】** —— 它是模型**自己声明的**语义
      （"合计 = 这几列相加"），与口径无关 ⇒ 保住既有防线，不削弱。
      （宿主只做确定性校正：整列取不到数值的列会被剔除并留痕，见
      `_correct_total_row_spec_addends`；声明本身仍属模型，不由宿主代填。）
    - **显式 `weighted` 时，横向判据【不再适用】**（比率列不该相加）⇒
      横向检查必须**跳过并说明**，不得用 sum 的期望值去判比率列（那是误杀，R-55）。
    """

    total_column_index: int
    addends: tuple[int, ...]
    total_row_index: int | None = None
    unit: str | None = None
    #: 合计口径（契约 `aggregation`，**可选**）。取值见上方 docstring。
    aggregation: str | None = None
    #: **仅 `aggregation == "weighted"` 时有意义**：分子列下标（横向求和）。
    numerator_column_index: int | None = None
    #: **仅 `aggregation == "weighted"` 时有意义**：分母列下标（横向求和）。
    denominator_column_index: int | None = None

    def __post_init__(self) -> None:
        # fail-closed（宪法 6.5）：畸形声明必须拒绝，不得静默降级为"没声明"。
        # ⚠️ 消息必须写明**哪个字段、什么值、为什么** —— 否则"拒交"会变成
        # "用户不知道为什么被拒"（R-71：人类读的是消息，不是 hit 列表）。
        if not isinstance(self.total_column_index, int) or isinstance(
            self.total_column_index, bool
        ):
            raise ValueError(
                f"total_row_spec.total_column_index 必须是整数（列下标，0 起），"
                f"实际是 {type(self.total_column_index).__name__}："
                f"{self.total_column_index!r}"
            )
        if self.total_column_index < 0:
            raise ValueError(
                f"total_row_spec.total_column_index 不得为负（列下标 0 起），"
                f"实际是 {self.total_column_index}"
            )
        if not self.addends:
            raise ValueError(
                "total_row_spec.addends 不得为空（契约 minItems=1）—— "
                "空列表会让「合计 = 哪几列之和」退化成无法判定"
            )
        for index, column in enumerate(self.addends):
            if not isinstance(column, int) or isinstance(column, bool):
                raise ValueError(
                    f"total_row_spec.addends[{index}] 必须是整数（列下标，0 起），"
                    f"实际是 {type(column).__name__}：{column!r}"
                )
            if column < 0:
                raise ValueError(
                    f"total_row_spec.addends[{index}] 不得为负（列下标 0 起），"
                    f"实际是 {column}"
                )
        if self.total_row_index is not None:
            if not isinstance(self.total_row_index, int) or isinstance(
                self.total_row_index, bool
            ):
                raise ValueError(
                    f"total_row_spec.total_row_index 必须是整数或省略，"
                    f"实际是 {type(self.total_row_index).__name__}：{self.total_row_index!r}"
                )
            if self.total_row_index < 0:
                raise ValueError(
                    f"total_row_spec.total_row_index 不得为负（行下标 0 起），"
                    f"实际是 {self.total_row_index}"
                )
        if self.unit is not None and not isinstance(self.unit, str):
            raise ValueError(
                f"total_row_spec.unit 必须是字符串或省略（合计列单位，留空表示与表头一致），"
                f"实际是 {type(self.unit).__name__}：{self.unit!r}"
            )
        # ---- C-3.4 / R-93：合计口径（task-44） ----
        # 契约 enum 是 ['sum','arithmetic','weighted','na']。此处**照抄**它，
        # 不新增取值 —— 两处登记表必须逐名一致（R-50/R-95）。
        if self.aggregation is not None:
            if self.aggregation not in _AGGREGATION_KINDS:
                raise ValueError(
                    f"total_row_spec.aggregation 必须是 "
                    f"{sorted(_AGGREGATION_KINDS)} 之一或省略，"
                    f"实际是 {self.aggregation!r}"
                )
        for field_name in ("numerator_column_index", "denominator_column_index"):
            value = getattr(self, field_name)
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(
                    f"total_row_spec.{field_name} 必须是整数或省略（列下标 0 起），"
                    f"实际是 {type(value).__name__}：{value!r}"
                )
            if value < 0:
                raise ValueError(
                    f"total_row_spec.{field_name} 不得为负（列下标 0 起），实际是 {value}"
                )
        # ★fail-closed（宪法 6.5 / R-71）：声明了 weighted 却缺分子或分母 ⇒ 拒绝。
        #   ⚠️ **不得静默降级为"没声明"** —— 那会让门禁把"声明不完整"误读成
        #   "模型没声明口径"，而这两件事的处置完全不同（前者是模型错，后者是判不了）。
        #   ⚠️ 消息必须写明**缺哪个字段**（R-71：人类读的是消息，不是 hit 列表）。
        if self.aggregation == "weighted":
            missing = [
                name
                for name in ("numerator_column_index", "denominator_column_index")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(
                    f"total_row_spec.aggregation = \"weighted\" 时必须同时给出"
                    f"分子列与分母列下标（R-93：合计 = Σ分子列 / Σ分母列），"
                    f"实际缺少 {missing}"
                )


@dataclass(frozen=True)
class TableContent:
    """表格内容。

    `rows` 允许比 `header` 短（模型偶尔漏列），但**长于 header 的行必须拒绝** ——
    多出来的单元格会让写入器与门禁看到不同的列数，属结构不可识别。
    """

    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    caption: str = ""
    #: 「合计列 ← 哪几列相加」的显式声明（契约 `TableBlock.total_row_spec`，**可选**）。
    #:
    #: ## ★它【不进任何文本视图】（这是"不给值时产物逐字节相同"的机制）
    #:
    #: 它是**判据声明**，不是**用户要读的内容** ⇒ 刻意**不**参与
    #: `body_fields()` / `grid_fields()` / `caption_fields()` / `prose_fields()`，
    #: 也**不**参与 `SlideContent.to_view()`。故：
    #: - 不给值 ⇒ 与改动前**逐字节相同**（R-55 防过度收紧）
    #: - 给值   ⇒ **产物同样逐字节相同**（该字段不该被渲染），
    #:   **但结构层可区分**（`tc.total_row_spec is not None`，R-41）
    #:
    #: **⚠️ 两层要求不冲突**：R-41 要的是**结构可区分**，R-55 要的是**产物不变**。
    #: 后来者若见"产物相同"就以为"字段没被承载"，那是把两层混为一谈了。
    total_row_spec: TotalRowSpecContent | None = None

    #: ★★**宿主侧口径推导的留痕**（C-3.4 / task-55）。
    #:
    #: ## 为什么必须有这个字段（"留痕"不是可选项）
    #:
    #: 宿主现在会**推导并填入** `total_row_spec.aggregation`（开发者裁定：
    #: 模型不声明它，由宿主填）。而推导可能**覆盖模型自己写的声明** ——
    #: **静默覆盖是禁止的**（否则"模型填错了口径"这件事在产物里查无痕迹）。
    #: ⇒ 把"宿主做了什么、为什么"记在这里，使覆盖**结构上可查**（R-41）。
    #:
    #: ## ⚠️ 它不是契约字段，**也不进任何文本视图**
    #:
    #: 与 `total_row_spec` 同理：它是**审计信息**，不是用户要读的内容 ⇒
    #: 刻意**不**参与 `body_fields()` / `grid_fields()` / `caption_fields()` /
    #: `prose_fields()`，也**不**参与 `to_view()`。
    #: **⇒ 给不给这个值，产物逐字节相同**（R-55：不因审计信息收紧交付判据）。
    #:
    #: ## ⚠️ 已知边界（如实登记，不掩盖）
    #:
    #: `gates/report.py::_tables_payload()` 只搬 `header`/`rows`/`total_row_spec`
    #: ⇒ **本字段到不了门禁**（门禁层看不见它）。
    #: ⇒ 若将来要让它进**质量报告**，需要在 `gates/report.py` 加搬运 —— **那超出本任务写范围**
    #: （`gates/` 不可动）⇒ 在此登记为后续项。
    aggregation_derivation: str | None = None

    def __post_init__(self) -> None:
        if not self.header:
            raise ValueError("表格必须有表头")
        for index, row in enumerate(self.rows, start=1):
            if len(row) > len(self.header):
                raise ValueError(
                    f"表格第 {index} 行有 {len(row)} 个单元格，超过表头 {len(self.header)} 列"
                )

    @property
    def width(self) -> int:
        return len(self.header)

    def cells(self) -> tuple[tuple[str, ...], ...]:
        """**单元格级**的表格内容：`(表头行, 数据行...)`，每行是列的元组。

        **这是写入器应当消费的接口** —— 由 `pptx-smith` 反解 `grid_fields()` 时
        发现的真实缺陷而来：`grid_fields()` 用 `" | "` 连接单元格，而**单元格内容本身
        可以含 `" | "`**，于是反解会静默改坏列数。实测：

            TableContent(header=('a | b', 'c'), rows=(('1','2'),))
              grid_fields()[0] == 'a | b | c'
              'a | b | c'.split(' | ')  →  3 格
              table.width               →  2 列     ← 静默不一致

        `grid_fields()` 仍是**给门禁阅读的文本视图**（它要的就是「用户会读到的文本」），
        **不得**用来还原结构；结构一律取 `cells()` 或 `header`/`rows` 本体。

        **⚠️ 两条必须同时记住的分工**（各自都有实测踩坑记录，改动前务必读懂）：

        1. **`cells()` 不得用于「口径比对」** —— 它把短行**补齐**到 `width`，
           而 `grid_fields()` 连接的是**原始行**，两者在短行上必然不等：
               header=('a','b','c'), rows=(('1',),('4','5','6'))
                 grid_fields()              →  ('a | b | c', '1',        '4 | 5 | 6')
                 cells()                    →  (('a','b','c'), ('1','',''), ('4','5','6'))
                 ' | '.join(cells()[1])     →  '1 |  | '   ≠  '1'
           若拿 `cells()` 做口径比对，**短行表格会误报「口径漂移」而写不出产物**。
           （`pptx-smith` 实测发现并加测试 `test_grid_guard_uses_raw_rows_not_padded_cells` 钉住。）
           → **口径比对用原始 `header`/`rows`**；**结构来源用 `cells()`**。
        2. **`cells()` 的补齐是刻意的** —— 模型漏列时写入器仍须画出完整网格，
           否则会出现静默的结构缺陷（少画格子）。
           测试 `test_short_table_rows_are_padded_to_full_width` 断言实际计数（3 行 / 9 格）。
        """
        width = self.width

        def pad(row: tuple[str, ...]) -> tuple[str, ...]:
            return tuple(row) + ("",) * (width - len(row))

        return (tuple(self.header),) + tuple(pad(row) for row in self.rows)


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------


#: 页型。与契约 `SlideBlock.slide_kind` 的枚举一致。
SLIDE_KINDS: frozenset[str] = frozenset(
    {"cover", "section", "content", "table", "chart", "closing"}
)


@dataclass(frozen=True)
class SlideContent:
    """一个页面。"""

    slide_kind: str
    title: str
    bullets: tuple[str, ...] = ()
    paragraph: str = ""
    table: TableContent | None = None
    chart: ChartContent | None = None
    speaker_notes: str = ""

    def __post_init__(self) -> None:
        if self.slide_kind not in SLIDE_KINDS:
            raise ValueError(
                f"未知页型 {self.slide_kind!r}，契约只允许 {sorted(SLIDE_KINDS)}"
            )
        if not self.title.strip():
            raise ValueError("页面标题不得为空（契约要求 SlideBlock.title 最小长度 1）")

    # -- 文本视图 ----------------------------------------------------------

    def body_fields(self) -> tuple[str, ...]:
        """正文文本字段（**不含标题**）。

        表格按「一行一个字段」展开，单元格用 ` | ` 连接 —— 这样门禁
        （`content_amount` 的段数/字数、`placeholder` 的逐字段定位）看到的
        就是用户实际会读到的文本，而不是一个被压扁的字符串。
        """
        fields: list[str] = []

        if self.paragraph.strip():
            fields.append(self.paragraph)

        fields.extend(b for b in self.bullets if b.strip())

        if self.table is not None:
            fields.append(" | ".join(self.table.header))
            for row in self.table.rows:
                fields.append(" | ".join(row))
            if self.table.caption.strip():
                fields.append(self.table.caption)

        if self.chart is not None:
            if self.chart.title.strip():
                fields.append(self.chart.title)
            for series in self.chart.series:
                # 系列名 + 数值都要进文本视图：数值溯源门禁要能看到它们。
                points = ", ".join(_format_number(v) for v in series.values)
                fields.append(f"{series.name}：{points}")

        return tuple(f for f in fields if f.strip())

    def prose_fields(self) -> tuple[str, ...]:
        """**散文**正文（段落与要点），不含图形说明。

        与 `caption_fields()` 合起来恰好等于 `body_fields()` —— 这个恒等式有测试锁定。

        存在的理由（由 `pptx-smith` 提出的真实漂移风险）：
        表格/图表页的**引导正文必须画在图形上方、说明画在下方**，而
        `body_fields()` 把它们揉成一个扁平列表。若写入器各自去猜哪些是散文，
        就会出现「content.py 一份语义、写入器又一份」的副本漂移 ——
        这正是本项目要避免的缺陷类型（同一规则多处实现终将不一致）。
        """
        fields: list[str] = []
        if self.paragraph.strip():
            fields.append(self.paragraph)
        fields.extend(b for b in self.bullets if b.strip())
        if self.chart is not None and self.chart.title.strip():
            fields.append(self.chart.title)
        return tuple(fields)

    def caption_fields(self) -> tuple[str, ...]:
        """**图形说明**（表注、图表系列说明），不含散文。

        写入器应把 `prose_fields()` 画在图形上方、`caption_fields()` 画在下方。
        """
        fields: list[str] = []
        if self.table is not None:
            # 表头与数据行是**表格内容**（画在表格对象里），不是说明文字；
            # 只有 caption 才是「图形说明」，故此处不含它们。
            if self.table.caption.strip():
                fields.append(self.table.caption)
        if self.chart is not None:
            for series in self.chart.series:
                points = ", ".join(_format_number(v) for v in series.values)
                fields.append(f"{series.name}：{points}")
        return tuple(fields)

    def grid_fields(self) -> tuple[str, ...]:
        """**表格网格内容**（表头与数据行）。

        它们会被画进真表格对象（`<a:tbl>`），既不是散文也不是说明文字 ——
        故单独一类，使三者之和恰等于 `body_fields()`（有测试锁定该恒等式）。
        """
        if self.table is None:
            return ()
        return (" | ".join(self.table.header),) + tuple(
            " | ".join(row) for row in self.table.rows
        )

    def to_view(self) -> dict[str, Any]:
        """转成 `gates.placeholder.normalize_slides()` 接受的形状。

        **这是本模块最重要的对外保证** —— 门禁读到的必须与写入器写下的同源。
        键名 `paragraphs` 取自该函数的识别列表。
        """
        return {
            "kind": self.slide_kind,
            "title": self.title,
            "paragraphs": list(self.body_fields()),
        }

    # -- 构造 --------------------------------------------------------------

    @classmethod
    def from_mapping(cls, item: Mapping[str, Any]) -> "SlideContent":
        """从契约形状的 mapping 构造。**结构不可识别时抛 ValueError，不猜测。**"""
        if "slide_kind" not in item:
            raise ValueError("页面缺少 slide_kind 字段")
        raw_title = item.get("title")
        if not isinstance(raw_title, str):
            raise ValueError("页面 title 必须是字符串")

        bullets: tuple[str, ...] = ()
        raw_bullets = item.get("bullets")
        if raw_bullets is not None:
            if not _is_str_sequence(raw_bullets):
                raise ValueError("页面 bullets 必须是字符串序列")
            bullets = tuple(raw_bullets)

        # ★R-198：`dict.get(k, default)` 的默认值**只在键缺失时**生效；
        # 键存在但值为 `null` 时返回的是 `None`，不是 `""`。
        # 实测（pptx 三档集体 0% 的真根因）：契约里 `paragraph` **不在 required** 中
        # （`cover`/`closing` 页本就不需要正文），模型于是输出 `"paragraph": null`
        # ⇒ 旧代码 `item.get("paragraph", "")` 拿到 `None` ⇒ 抛"必须是字符串" ⇒
        # **整份 deck 构建失败**。而 `null` 与"键缺失"在语义上都是"没有段落"。
        raw_paragraph = item.get("paragraph")
        if raw_paragraph is None:
            raw_paragraph = ""
        if not isinstance(raw_paragraph, str):
            raise ValueError("页面 paragraph 必须是字符串")

        table = None
        if item.get("table") is not None:
            table = _table_from(item["table"])

        chart = None
        if item.get("chart") is not None:
            chart = _chart_from(item["chart"])

        raw_notes = item.get("speaker_notes")
        if raw_notes is None:            # ★R-198：null 与缺失同义
            raw_notes = ""
        if not isinstance(raw_notes, str):
            raise ValueError("页面 speaker_notes 必须是字符串")

        return cls(
            slide_kind=item["slide_kind"],
            title=raw_title,
            bullets=bullets,
            paragraph=raw_paragraph,
            table=table,
            chart=chart,
            speaker_notes=raw_notes,
        )


# ---------------------------------------------------------------------------
# 文档与演示文稿
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DocContent:
    """docx 用：标题 + 顺序块序列。"""

    title: str
    blocks: tuple[SlideContent, ...] = ()

    def to_views(self) -> list[dict[str, Any]]:
        return [b.to_view() for b in self.blocks]


@dataclass(frozen=True)
class DeckContent:
    """pptx 用：标题 + 页序列。"""

    title: str
    slides: tuple[SlideContent, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.slides:
            raise ValueError("演示文稿至少需要 1 页")

    def to_views(self) -> list[dict[str, Any]]:
        """转成门禁输入。**门禁逐页判定的入口就是这个。**"""
        return [s.to_view() for s in self.slides]

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(s.slide_kind for s in self.slides)


# ---------------------------------------------------------------------------
# 工作簿（xlsx）—— task-37
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SheetContent:
    """xlsx 用：标题 + **工作表序列**（每张工作表 = 一个 `TableContent`）。

    ## ★★字段名为什么叫 `blocks`（**这是可达性问题，不是命名偏好**）

    `gates/report.py:_iter_tables()` 的遍历**只走三个硬编码的容器字段名**：
    ```python
    for attribute in ("table", "blocks", "slides"):
    ```
    **实测（task-37 设计报告 §1.3）**：
    ```
    sheets 字段 → 找到 0 张表  ★不可达（门禁看不到）
    blocks 字段 → 找到 1 张表  ✅ 可达
    ```
    **⇒ 若此字段叫 `sheets`，xlsx 的表对门禁【完全不可见】** ——
    `arithmetic`（FR-019）与 `real_table`（FR-016）会**静默不判**。
    **⚠️ 这比 task-33 的 `<desc>` 更隐蔽**：`<desc>` 至少产物里有痕迹，
    **这个是内存对象的字段名** —— 产物完全正常，门禁却什么都没查。

    **★选 `blocks` 的理由**：契约自己就把通用容器叫 `blocks`（`$defs.Item.blocks`），
    `DocContent` 也用它。**门禁那份字段名清单本身就是一张硬编码登记表** ——
    **顺着它走，而不是再造一张并指望别人记得同步**（R-50 家族）。

    **★并有行为守卫**（`tests/test_xlsx_writer.py`）：
    **对真实的 `SheetContent` 调用真实的 `report._iter_tables()`，断言它取到了表** ——
    **不是断言"字段名拼写是 blocks"**（R-50：有没有登记不是判据，门禁能不能真的看见才是）。

    ## ★契约里**没有** xlsx 专属块类型（实测）

    `$defs` 的全部 Block 只有 `Table/Bullets/Chart/Heading/Paragraph/Slide` ——
    **没有 `SheetBlock`**，而 `Item.kind` 的枚举**含 `xlsx`**。
    ⇒ xlsx 只能用现成的 `TableBlock`。
    **⇒ 所以本类不是契约的镜像，而是【派生形状】** ——
    **故 task-34 那条"三处登记表一致性断言"对它【不适用】，此处刻意不配**
    （配一条守不住东西的守卫，比没有守卫更糟 —— R-74 的教训）。
    """

    title: str
    blocks: tuple[TableContent, ...] = ()

    def __post_init__(self) -> None:
        if not self.blocks:
            raise ValueError(
                "工作簿至少需要 1 张工作表（否则会产出无内容的空壳文件）"
            )

    def to_views(self) -> list[dict[str, Any]]:
        """转成门禁输入 —— 与 `DocContent`/`DeckContent` **同一形态**。

        ⚠️ 这里刻意**不**输出 `total_row_spec`：它是**判据声明**，不是内容。
        门禁经由 `_iter_tables(content)` 从 `TableContent` 对象上取它（⑧a 负责搬）。
        """
        return [
            {
                "kind": "table",
                "title": self.title,
                "paragraphs": [" | ".join(t.header)]
                + [" | ".join(row) for row in t.rows],
            }
            for t in self.blocks
        ]


# ---------------------------------------------------------------------------
# 契约 Item → 内容 的分发
# ---------------------------------------------------------------------------


def slide_from_block(block: Mapping[str, Any]) -> SlideContent:
    """把契约里的 `SlideBlock` 转成 `SlideContent`。"""
    return SlideContent.from_mapping(block)


def deck_from_item(item: Mapping[str, Any]) -> DeckContent:
    """把一个契约 `Item`（kind=pptx）转成 `DeckContent`。

    `Item.blocks` 里每一项都应是 `SlideBlock`（`type == "slide"`）。
    出现其它类型说明模型没按契约输出 —— **显式报错，不静默跳过**。
    """
    if item.get("kind") != "pptx":
        raise ValueError(f"deck_from_item 只接受 kind=pptx，收到 {item.get('kind')!r}")

    blocks = item.get("blocks")
    if not isinstance(blocks, Sequence) or isinstance(blocks, (str, bytes)):
        raise ValueError("Item.blocks 必须是序列")

    slides: list[SlideContent] = []
    for index, block in enumerate(blocks, start=1):
        if not isinstance(block, Mapping):
            raise ValueError(f"第 {index} 个 block 不是对象")
        if block.get("type") != "slide":
            raise ValueError(
                f"pptx 条目的第 {index} 个 block 类型是 {block.get('type')!r}，"
                "应为 'slide'（契约规定 pptx 只由 SlideBlock 组成）"
            )
        slides.append(SlideContent.from_mapping(block))

    return DeckContent(title=str(item.get("title", "")), slides=tuple(slides))


def doc_from_item(item: Mapping[str, Any]) -> DocContent:
    """把一个契约 `Item`（kind=docx）转成 `DocContent`。

    docx 的块序列包含 heading/paragraph/bullets/table，统一折进 `SlideContent`
    以便与门禁共用一套视图（页型一律记 `content`）。这看起来略绕，但换来的是
    **一个门禁实现同时服务两种产物**，避免两套判定逻辑漂移。
    """
    if item.get("kind") != "docx":
        raise ValueError(f"doc_from_item 只接受 kind=docx，收到 {item.get('kind')!r}")

    blocks = item.get("blocks")
    if not isinstance(blocks, Sequence) or isinstance(blocks, (str, bytes)):
        raise ValueError("Item.blocks 必须是序列")

    sections: list[SlideContent] = []
    current: dict[str, Any] = {"title": "", "paragraphs": [], "bullets": [],
                               "table": None, "chart": None}

    def flush() -> None:
        # ⚠️ 守卫必须把 `table`/`chart` 一起判空 —— 它们也是**内容**。
        # 只看 title/paragraphs/bullets 会让"这一节只有表格/图表"的块被整节丢掉：
        # 实测 `blocks=[table, heading, paragraph]` 产出 `blocks=1`，**表格凭空消失**；
        # `blocks=[table]`（单独表格）更会被下面"没有任何可渲染内容"的兜底误拒。
        # 两者都是**契约合法输入**（pydantic 实测放行），只能由产物层拦住。
        if (not current["title"] and not any(current["paragraphs"])
                and not current["bullets"]
                and current["table"] is None and current["chart"] is None):
            return
        sections.append(SlideContent(
            slide_kind="content",
            title=current["title"] or "正文",
            paragraph="\n".join(p for p in current["paragraphs"] if p.strip()),
            bullets=tuple(b for b in current["bullets"] if b.strip()),
            table=current["table"],
            chart=current["chart"],
        ))

    for index, block in enumerate(blocks, start=1):
        if not isinstance(block, Mapping):
            raise ValueError(f"第 {index} 个 block 不是对象")
        btype = block.get("type")

        if btype == "heading":
            flush()
            current = {"title": str(block.get("text", "")), "paragraphs": [],
                       "bullets": [], "table": None, "chart": None}
        elif btype == "paragraph":
            text = block.get("text")
            if not isinstance(text, str):
                raise ValueError(f"第 {index} 个 paragraph 缺 text")
            current["paragraphs"].append(text)
        elif btype == "bullets":
            items = block.get("items")
            if not _is_str_sequence(items):
                raise ValueError(f"第 {index} 个 bullets 的 items 必须是字符串序列")
            current["bullets"].extend(items)
        elif btype == "table":
            # ⚠️ 同一节只有一个 table 槽位。第二次赋值会**静默覆盖**第一个表格，
            # 前一个表格的内容凭空消失（实测 `[heading, table, table]` 丢「a | b / 1 | 2」）。
            # 契约（pydantic/jsonschema）**放行**这种输入，只能由产物层响亮拒绝。
            if current["table"] is not None:
                raise ValueError(
                    f"docx 条目第 {index} 个 block 是第 2 个 table：同一节只能有一个表格，"
                    "第二个会静默覆盖第一个，内容凭空消失。请在两者之间加 heading 拆成两节。"
                )
            # table 与 chart 在同一节互斥：SlideContent 各只有一个槽位，
            # 且 body_fields 把表格固定渲染在图表之前（与输入顺序无关），
            # 故 `[H,table,chart]` 与 `[H,chart,table]` 产出**完全相同** → 顺序被静默销毁。
            # 契约的 D-1 互斥约束挂在 SlideBlock 上，对 docx 路径不生效。
            if current["chart"] is not None:
                raise ValueError(
                    f"docx 条目第 {index} 个 block 是 table，但同一节已有一个 chart："
                    "同一节不能同时放表格和图表（渲染顺序被固定为「表格在前」，输入顺序会被静默销毁）。"
                    "请拆成两节。"
                )
            current["table"] = _table_from(block)
        elif btype == "chart":
            if current["chart"] is not None:
                raise ValueError(
                    f"docx 条目第 {index} 个 block 是第 2 个 chart：同一节只能有一个图表，"
                    "第二个会静默覆盖第一个，内容凭空消失。请在两者之间加 heading 拆成两节。"
                )
            if current["table"] is not None:
                raise ValueError(
                    f"docx 条目第 {index} 个 block 是 chart，但同一节已有一个 table："
                    "同一节不能同时放表格和图表（渲染顺序被固定为「表格在前」，输入顺序会被静默销毁）。"
                    "请拆成两节。"
                )
            current["chart"] = _chart_from(block)
        elif btype == "slide":
            # docx 里出现 slide 块 = 模型串了产物类型，属契约违规。
            raise ValueError(f"docx 条目第 {index} 个 block 是 'slide'，与产物类型不符")
        else:
            raise ValueError(f"第 {index} 个 block 类型未知：{btype!r}")

    flush()
    if not sections:
        raise ValueError("docx 条目没有任何可渲染内容")

    # ⚠️ 已知边界（Lead 裁决：本层**不收紧**，故不在此处加守卫）：
    # `blocks=[{"type":"paragraph","text":"   "}]`（纯空白）会走到这里产出 **1 个空节**
    # —— `body_fields() == ()`，即"看似有节、实则空内容"。
    # **为什么不在这一层拦**：这是既有的空内容边界，且**门禁层已在管内容量**
    # （`gates/content_amount.py` + `config.MIN_CONTENT_CHARS`=120）。实测该产物交给门禁：
    # `content_amount` 判 **fail**（'1/1 页内容量不足（要求 ≥1 段且 ≥120 字…）'，
    # hits=['第1页（content）· 内容不足（0 段 0 字…）']）。
    # 产物层再拦一次会与门禁**职责重叠**，
    # 且"全空白是否算错"取决于 `MIN_CONTENT_CHARS` 的语义，不该由产物层单方面定义。
    # 若将来要收紧，改的是**门禁或契约**，不是这里。
    #
    # 另一处相关边界（已正确处置，无需改动）：`blocks=[]` 契约放行（`Item.blocks` 无
    # `minItems`，即 plan.md R-19 的空产物 fail-open），**产物层在上方响亮拒绝是对的**。
    return DocContent(title=str(item.get("title", "")), blocks=tuple(sections))


def chart_from_item(item: Mapping[str, Any]) -> ChartContent:
    """把一个契约 `Item`（kind=chart）转成 `ChartContent`（T024 §1a）。

    ## 为什么需要这个薄封装，而不是直接把 `_chart_from` 改名

    两者的**入参语义不同**，这一点必须说清，否则接线的人会以为可以互换：

    | 函数 | 收什么 |
    |---|---|
    | `deck_from_item` / `doc_from_item` | **整个契约 `Item`**（`{kind, title, blocks}`） |
    | `_chart_from` | **单个 chart block**（`{type:"chart", chart_type, series, ...}`） |

    `_chart_from` 是**解析器**（block → `ChartContent`），本函数是**适配器**（Item → `ChartContent`），
    二者是不同层次。契约 `Item` 的必备字段只有
    `checklist_item_id` / `kind` / `title` / `blocks` —— **顶层没有 `chart` 字段**，
    图表数据在 `blocks` 里那个 `type == "chart"` 的块内（实测确认）。
    故"去掉下划线"会把一个收 block 的函数挂到收 Item 的接线点上，必然报错。

    ## 空/多 chart 块都**响亮拒绝**（宪法 6.3/6.5，R-19 家族）

    `chart.render_svg()` 要的是**单一**图表数据。两种坏输入都必须显式报错：

    - **没有 chart 块** → 报错。⚠️ 这不是理论边界，而是**当前默认路径的常态**：
      实测同一请求，**无材料**时模型产出 `[heading, paragraph, slide]`（无 chart 块），
      **有材料**时才产出 `[heading, paragraph, chart]`。
      **根因在上游**：`model/prompt.py` 的 `SKELETON_PAYLOADS` 只登记了 `pptx`/`docx`，
      `skeleton_for("chart")` 会**静默回落**到 docx 形状的骨架（其 `kind` 字段字面写着 `"docx"`），
      模型于是照抄出 heading/slide。故错误信息里**带上实际块类型**，
      让调用方能直接看出"模型抄错了形状"，而不是只看到一句"没有 chart"。
    - **多个 chart 块** → 报错。渲染器只接受一个，多余者会被**静默丢弃**
      （与 `doc_from_item` 里"第 2 个 chart 会静默覆盖第 1 个"是同款守卫）。

    复用 `_chart_from` 做实际解析 —— **不重写一遍**，避免两份解析逻辑漂移。
    """
    if item.get("kind") != "chart":
        raise ValueError(f"chart_from_item 只接受 kind=chart，收到 {item.get('kind')!r}")

    blocks = item.get("blocks")
    if not isinstance(blocks, Sequence) or isinstance(blocks, (str, bytes)):
        raise ValueError("Item.blocks 必须是序列")

    charts = [
        block
        for block in blocks
        if isinstance(block, Mapping) and block.get("type") == "chart"
    ]
    if not charts:
        actual = [b.get("type") if isinstance(b, Mapping) else type(b).__name__ for b in blocks]
        raise ValueError(
            "chart 条目的 blocks 里没有 chart 块，实际块类型为 "
            f"{actual}：`chart.render_svg()` 需要单一图表数据，无数据可画。"
            "常见原因：`model/prompt.py` 的 `SKELETON_PAYLOADS` 未登记 `chart`，"
            "`skeleton_for('chart')` 回落到 docx 形状的骨架，模型据此处抄出了 heading/slide —— "
            "若属此因请补 chart 骨架，而不是放宽本守卫（放宽会产出空壳产物）。"
        )
    if len(charts) > 1:
        raise ValueError(
            f"chart 条目有 {len(charts)} 个 chart 块：`chart.render_svg()` 只接受单一图表，"
            "多余者会被静默丢弃（内容凭空消失）。请只给一个 chart 块。"
        )

    return _chart_from(charts[0])


def xlsx_from_item(item: Mapping[str, Any]) -> SheetContent:
    """把一个契约 `Item`（kind=xlsx）转成 `SheetContent`（task-37 / T053）。

    ## ★契约里没有 xlsx 专属块类型 ⇒ 只接受 `TableBlock`

    实测契约 `$defs` 的 Block 只有 `Table/Bullets/Chart/Heading/Paragraph/Slide`，
    没有 `SheetBlock`。xlsx 的本质就是表格 ⇒ **只有 `table` 块有合法映射**。

    **⇒ 其余块类型一律【响亮拒绝】**（宪法 6.3/6.5），**不静默丢弃**：
    ```
    heading / paragraph / bullets / chart / slide
    ```
    **⚠️ 为什么必须拒绝而不是忽略**：忽略 = "内容凭空消失"（R-19 家族）。
    实测 `doc_from_item` 曾因守卫只看 title/paragraphs/bullets，
    让"这一节只有表格"的块被**整节丢掉**（`blocks=1`，表格消失）。
    **⇒ 同一族的坑，xlsx 这边必须在入口挡住。**

    ## ★每个 `TableBlock` → 一张工作表

    复用 `_table_from()` 做解析（**不重写一遍**，避免两份解析逻辑漂移）——
    于是 `total_row_spec` 的承载（task-34）**自动继承**，无需额外接线。

    ## ★与 FR-019 的分工（**本函数不做任何运算**）

    本函数只**搬运**单元格文本，**不判定、不覆盖、不重算合计** ——
    判定归 `gates/arithmetic`（①核对侧，已接通且载重）。
    **理由见设计报告 §2.3**：写入器若把模型的错合计改对，
    门禁的横向判据就**永远看不到不符** ⇒ 从"防线"退化成"永远 pass 的装饰"
    （**R-65 的上游形态**，且**更难发现**：门禁每次都 pass，看不出它已经不会 fail 了）。
    **★并且静默覆盖是 FR-024 明文禁止的**（"不得静默降级、静默截断、静默回退"）。
    """
    if item.get("kind") != "xlsx":
        raise ValueError(f"xlsx_from_item 只接受 kind=xlsx，收到 {item.get('kind')!r}")

    blocks = item.get("blocks")
    if not isinstance(blocks, Sequence) or isinstance(blocks, (str, bytes)):
        raise ValueError("Item.blocks 必须是序列")

    tables: list[TableContent] = []
    for index, block in enumerate(blocks, start=1):
        if not isinstance(block, Mapping):
            raise ValueError(f"第 {index} 个 block 不是对象")
        btype = block.get("type")
        if btype != "table":
            raise ValueError(
                f"xlsx 条目的第 {index} 个块类型是 {btype!r}，但 xlsx 只接受 'table' 块："
                "契约里没有 xlsx 专属块类型（无 SheetBlock），只有 table 块有合法映射。"
                "⚠️ 忽略它会**静默丢掉内容**，故此处显式拒绝（宪法 6.3）。"
                "若模型产出的是 heading/paragraph/slide，说明它抄错了骨架 —— "
                "请修 `model/prompt.py` 的骨架，而不是放宽本守卫。"
            )
        tables.append(_table_from(block))

    if not tables:
        raise ValueError(
            "xlsx 条目的 blocks 里没有任何 table 块，无内容可写（拒绝产出空壳工作簿）"
        )

    title = item.get("title", "")
    if not isinstance(title, str):
        raise ValueError("Item.title 必须是字符串")

    return SheetContent(title=title, blocks=tuple(tables))


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _is_str_sequence(value: Any) -> bool:
    """判断是否为「字符串序列」。字符串本身不算（会被逐字符迭代）。"""
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes))
        and all(isinstance(x, str) for x in value)
    )


def _table_from(raw: Any) -> TableContent:
    if not isinstance(raw, Mapping):
        raise ValueError("table 必须是对象")
    header = raw.get("header")
    if not _is_str_sequence(header):
        raise ValueError("table.header 必须是字符串序列")
    rows_raw = raw.get("rows", [])
    if not isinstance(rows_raw, Sequence) or isinstance(rows_raw, (str, bytes)):
        raise ValueError("table.rows 必须是序列")
    rows: list[tuple[str, ...]] = []
    for index, row in enumerate(rows_raw, start=1):
        if not _is_str_sequence(row):
            raise ValueError(f"table 第 {index} 行必须是字符串序列")
        rows.append(tuple(row))
    # ★R-181：契约里 `caption` 是**可选**（`model-output.schema.json` 不要求，
    # `schema.TableBlock.caption: str | None = None` 允许显式 null）。
    # 产物层原先只接受 str，导致「契约合法 ⇒ 产物层拒收」的结构性矛盾
    # （实测：约束解码下 docx 契约 8/8 通过、构建 0/8，全卡在这条）。
    # 按"不填不违约"的契约原意，null 等价于缺省 ⇒ 归一为空串。
    caption = raw.get("caption")
    if caption is None:
        caption = ""
    elif not isinstance(caption, str):
        raise ValueError("table.caption 必须是字符串")
    spec = _total_row_spec_from(raw.get("total_row_spec"))
    spec, addend_note = _correct_total_row_spec_addends(
        spec, header=tuple(header), rows=tuple(rows)
    )
    spec, derivation_note = _enrich_aggregation(
        spec, header=tuple(header), rows=tuple(rows)
    )
    if addend_note:
        derivation_note = (
            f"{addend_note}；{derivation_note}" if derivation_note else addend_note
        )
    return TableContent(
        header=tuple(header),
        rows=tuple(rows),
        caption=caption,
        total_row_spec=spec,
        aggregation_derivation=derivation_note,
    )


def _total_row_spec_from(raw: Any) -> TotalRowSpecContent | None:
    """解析契约 `TableBlock.total_row_spec`（**可选**；缺省 ⇒ `None`）。

    ## ★本函数存在的唯一理由：**不得静默丢弃**（task-34 / 宪法 6.3）

    此前 `_table_from()` **根本不读**该键 —— 上游给了值，本层**读了不存、不报错、不留痕**。
    Lead 的定性：**"整条管线从没通过电，且丢弃是静默的。"**

    ## 形态约定（照抄契约 `$defs.TotalRowSpec`）

    ```
    {"total_column_index": 3, "addends": [1, 2], "total_row_index": null}
    ```

    - `total_row_spec` **缺省 / 为 `None`** ⇒ 返回 `None`（**老产物仍然合法**）
    - 是 mapping 但畸形 ⇒ **抛 `ValueError`**（fail-closed，宪法 6.5）
    - **不是** mapping ⇒ 抛 `ValueError`（结构不可识别，不猜测）
    """
    if raw is None:
        # 契约里该字段可选；不给 = 合法。**这不是"丢弃"，是"本来就没有"。**
        return None
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"table.total_row_spec 必须是对象（契约 `TotalRowSpec`），"
            f"实际是 {type(raw).__name__}：{raw!r}"
        )

    if "total_column_index" not in raw:
        raise ValueError(
            "table.total_row_spec 缺少必填字段 total_column_index"
            "（契约 required = ['total_column_index', 'addends']）"
        )
    if "addends" not in raw:
        raise ValueError(
            "table.total_row_spec 缺少必填字段 addends"
            "（契约 required = ['total_column_index', 'addends']）"
        )

    raw_addends = raw["addends"]
    if not isinstance(raw_addends, Sequence) or isinstance(raw_addends, (str, bytes)):
        raise ValueError(
            f"table.total_row_spec.addends 必须是整数序列，"
            f"实际是 {type(raw_addends).__name__}：{raw_addends!r}"
        )

    # 构造时校验（`TotalRowSpecContent.__post_init__` 负责逐项检查与消息）
    return TotalRowSpecContent(
        total_column_index=raw["total_column_index"],
        addends=tuple(raw_addends),
        total_row_index=raw.get("total_row_index"),
        unit=raw.get("unit"),
        # ---- C-3.4 / R-93：口径三字段（task-44）----
        # ★必须搬运 —— 不搬 = 静默丢弃，门禁永远看不到 aggregation（R-95/R-52）。
        aggregation=raw.get("aggregation"),
        numerator_column_index=raw.get("numerator_column_index"),
        denominator_column_index=raw.get("denominator_column_index"),
    )


_TOTAL_MARKERS = ("合计", "总计", "小计", "总和", "共计")

#: 明显不是“合计列”的文本表头（实测 102「单位」/197「说明」）。
_TEXTUAL_TOTAL_HEADERS = ("说明", "备注", "单位", "来源", "数据来源")

#: 单元格是否为“一个数值（可带单位）”，而不是一段以数字开头的叙述文本。
#: 这是给 addends 列做结构校正用的**比 parse_number 更严**的判据：
#: `parse_number("2026年“十一”7天…")` 会捞出 2026，但那显然不是可加的数值。
_NUMERIC_VALUE_RE = re.compile(
    r"^\s*(?:[<>=≥≤约≈~]+\s*)?-?\d[\d,]*(?:\.\d+)?\s*"
    r"(?:%|‰|％|个百分点|百分点|"
    r"(?:万|亿|千|百|十)?"
    r"(?:元|人|户|家|次|项|条|件|所|台|辆|吨|米|平方米|平方公里|公顷|亩|"
    r"天|年|月|日|岁|个|份|页|张|册|本|套|部|分钟|小时|公里|km|m|g|kg|t)|"
    r"万|亿|千|百|十)?"
    r"\s*$"
)


def _looks_like_numeric_value(text: object) -> bool:
    """整个单元格是否就是一个数值（可带常见单位），不是叙述文本。"""
    if text is None or isinstance(text, bool):
        return False
    if isinstance(text, (int, float)):
        return True
    return bool(_NUMERIC_VALUE_RE.match(str(text)))


def _table_has_total_structure(
    header: tuple[str, ...], rows: tuple[tuple[str, ...], ...], spec: TotalRowSpecContent
) -> bool:
    """表里是否真的存在可核的合计结构。

    只看**结构标记**，不猜语义：合计列的表头，或任一表体单元格里出现
    合计/总计/小计等词。没有标记的表即便模型给了 `total_row_spec`，
    也没有可核对象（同表内自证路径的「本判据不适用」口径）。

    ⚠️ `weighted` 是例外：它是**逐行的比值合计**（如亩产 = Σ产量/Σ面积），
    列名本来就不会写「合计」（实测 `_weighted_item`：亩产/产量/面积）。
    合计列若指向明显的文本列（说明/备注/单位/来源），则声明同样无可核对象。
    """
    if spec.aggregation == "weighted":
        return True
    total_column = int(spec.total_column_index)
    if 0 <= total_column < len(header):
        if any(marker in str(header[total_column]) for marker in _TOTAL_MARKERS):
            return True
    if any(
        any(marker in str(cell) for marker in _TOTAL_MARKERS)
        for row in rows
        for cell in row
    ):
        return True
    if 0 <= total_column < len(header):
        if any(word in str(header[total_column]) for word in _TEXTUAL_TOTAL_HEADERS):
            return False
    return True


def _correct_total_row_spec_addends(
    spec: TotalRowSpecContent | None,
    *,
    header: tuple[str, ...],
    rows: tuple[tuple[str, ...], ...],
) -> tuple[TotalRowSpecContent | None, str | None]:
    """★宿主对 `addends` 的**确定性校正**（KI-4，2026-10-31）。

    ## 修的是什么（不是"猜语义"，是"剔除不可能成立的声明"）

    实测（`/data/eval199-cuda3` 与 `accept-1031-ki3a` 同族产物）：模型会声明
    `total_row_spec = {total_column_index: 2, addends: [0, 1]}`，而**第 0 列是
    「片区」（纯文本）** ⇒ 每个数据行的加数都取不到数值 ⇒ 门禁一个候选行都凑不出，
    只能 `not_checked` —— "看见了错，却判不了"。

    文本列/空列**永远不可能是加数** —— 这不是语义判断，是定义性事实。
    故宿主把「整列都取不到数值」的下标剔除，并**逐条留痕**（写进产物的
    `aggregation_derivation`，不是只写日志）。

    ## 三条纪律

    1. **不代填**：只删不增 —— 宿主不猜"应该加哪几列"（那是模型的语义声明）；
    2. **整列不可加 ⇒ 丢弃整个声明**（2026-11-02 改）：若**所有**声明的列都
       取不到数值，说明这个声明**定义上不可能成立**（加数必须是数值列），
       ⇒ 丢弃 `total_row_spec`，并在 `aggregation_derivation` 里留痕。

       ⚠️ 旧决策是「保留原声明，让门禁报 `spec_suspect`」。实测代价：
       6 条产物零 fail 却因 `arithmetic = not_checked` 被拒交，而门禁自己的
       detail 明写「**声明与产物内容不符（非产物缺陷）**」——
       既然不是产物缺陷，就不该导致拒交（R-55）。
       证据没被抹掉：丢弃原因写进 `aggregation_derivation`，随产物落盘。
    3. **不隐藏**：说明并进 `aggregation_derivation`，产物打开就能看见。
    """
    if spec is None:
        return None, None

    # ★2026-11-04：先做**结构存在性**检查，再谈加数列是否可加。
    # 实测 91/107/102/197：模型在一张**根本没有合计行、表头也没有合计列**的
    # 表上声明了 `total_row_spec`；原校正只剔除「整列取不到数值」的 addends，
    # 但这些表的名称列以年份开头（"2026年…"），`parse_number` 会捞出年份，
    # 于是声明被保留，门禁只能 `not_checked` ⇒ 产物零 fail 却被拒交。
    # 这不是判据问题：没有合计结构时，声明定义上无可核对象。丢弃声明并留痕，
    # 门禁回到「表内自证」路径（无合计行 ⇒ 本判据不适用，非缺陷）。
    if not _table_has_total_structure(header, rows, spec):
        return None, (
            "宿主校正：表头与表体均无「合计/总计/小计」标记 ⇒ 该表没有可核的"
            "合计结构，**丢弃该 `total_row_spec`**；改走表内自证路径"
            "（无合计行则本判据不适用，非缺陷）"
        )

    addends = tuple(int(item) for item in spec.addends)
    if not addends or not rows:
        return spec, None

    width = max(len(row) for row in rows)
    if width <= 0:
        return spec, None

    # 合计行自身的数值不能证明"该列可加"，能排除就排除（拿不到下标就全表判）。
    total_row = spec.total_row_index
    data_rows = [
        row
        for index, row in enumerate(rows)
        if total_row is None or index != int(total_row)
    ] or list(rows)

    def _column_has_number(column: int) -> bool:
        return any(
            _looks_like_numeric_value(row[column])
            for row in data_rows
            if 0 <= column < len(row)
        )

    kept = tuple(column for column in addends if _column_has_number(column))
    dropped = tuple(column for column in addends if column not in kept)
    if not dropped:
        return spec, None

    def _name(column: int) -> str:
        return str(header[column]) if 0 <= column < len(header) else f"列{column}"

    if not kept:
        # ★全部加数列都取不到数值 ⇒ 声明**定义上不可能成立**（加数必须是数值列）
        # ⇒ 丢弃整个声明，退回表内自证路径。证据写进 derivation，不静默消失。
        return None, (
            f"宿主校正：声明的加数列 {list(addends)} **整列都取不到数值** ⇒ "
            "**丢弃该 `total_row_spec`**（加数必须是数值列，此声明定义上无法成立）；"
            "该表格改由表内自证路径判定（有合计行则逐列比对，无合计行则本判据不适用）"
        )

    corrected = replace(spec, addends=kept)
    note = (
        "★宿主校正 `addends`：剔除整列取不到数值的列 "
        + "、".join(f"{column}「{_name(column)}」" for column in dropped)
        + f"（保留 {list(kept)}）—— 文本/空列不可能是加数，属定义性事实，不改模型语义"
    )
    return corrected, note


def _enrich_aggregation(
    spec: TotalRowSpecContent | None,
    *,
    header: tuple[str, ...],
    rows: tuple[tuple[str, ...], ...],
) -> tuple[TotalRowSpecContent | None, str | None]:
    """★宿主侧**富化** `aggregation`（C-3.4 / task-55）。

    ## 为什么是宿主填（开发者裁定）

    实测：**真实模型输出里 `aggregation` 出现 0 次**（契约里它是可选的）。
    ⇒ 门禁的加权判据在真实产物上**永远不触发** —— 它「看见了错的 1.43，却因无口径声明而判不了」。
    ⇒ 裁定：**由宿主从表格的数字结构确定性推导并填入**，不问模型
    （与既有裁定 `r20_arch`「B：宿主组装骨架，模型只填文本」一致）。

    **口径是结构性属性，不是文本内容** ⇒ 宿主可以从结构算出它，且**必须**如此，
    因为模型填错口径比不填更危险（门禁用错误期望值判 ⇒ 可能**误杀**正确产物）。

    ## 返回

    `(富化后的 spec, 留痕说明)`。`spec is None` ⇒ 返回 `(None, None)`（没有声明，无事可做）。

    ## ★模型已声明时怎么办（"必须明确并论证"—— 任务书 §5）

    ```
    ① 模型没声明，结构推导得出  ⇒ 用推导值，留痕写明"宿主推导"
    ② 模型声明了，结构与之一致  ⇒ 保持模型值，留痕写明"一致"（不制造无谓变更）
    ③ 模型声明了，结构推导不出  ⇒ ★保持模型值，留痕写明"结构无法确认"
       （不得因为"我推不出来"就删掉模型的声明 —— 那会静默削弱一个可能是对的声明）
    ④ 模型声明了，结构推导出【不同的】值 ⇒ ★以结构为准 + 留痕写明冲突
       （裁定原文：「不一致时以结构推导为准并留痕」）
    ```

    ⚠️ **情形 ④ 为什么以结构为准**：结构推导要求**每一个数据行**都满足该关系
    （≥2 行），而模型只写一个字符串。前者是可验证的事实，后者是断言。
    **但覆盖【必须留痕】** —— 否则"模型口径填错了"这件事在产物里查无痕迹。
    """
    if spec is None:
        return None, None

    derivation: AggregationDerivation = derive_aggregation(
        header=header,
        rows=rows,
        total_column_index=spec.total_column_index,
        addends=spec.addends,
    )

    # ---- 情形 ①：模型没声明 ----
    if spec.aggregation is None:
        if not derivation.is_declared:
            # 推不出 ⇒ **保持未声明**（**不得默认成 sum**）。仍留痕，便于诊断。
            return spec, f"未声明口径；宿主推导未得出结论：{derivation.reason}"
        enriched = replace(
            spec,
            aggregation=derivation.aggregation,
            numerator_column_index=derivation.numerator_column_index,
            denominator_column_index=derivation.denominator_column_index,
        )
        return enriched, (
            f"★宿主推导填入 `aggregation = {derivation.aggregation!r}`"
            f"（模型未声明）。依据：{derivation.reason}"
        )

    # ---- 模型已声明：逐项比对 ----
    declared = (
        spec.aggregation,
        spec.numerator_column_index,
        spec.denominator_column_index,
    )
    derived = (
        derivation.aggregation,
        derivation.numerator_column_index,
        derivation.denominator_column_index,
    )

    if not derivation.is_declared:
        # 情形 ③：结构无法确认 ⇒ 保留模型的声明（不因"我推不出"而削弱它）
        return spec, (
            f"模型声明 `aggregation = {spec.aggregation!r}`，"
            f"但**宿主结构推导无法确认**（{derivation.reason}）"
            f" ⇒ **保留模型声明**（推导不出不等于声明错）"
        )

    if declared == derived:
        # 情形 ②：一致
        return spec, (
            f"模型声明与宿主结构推导**一致**（`aggregation = {spec.aggregation!r}`）"
            f" ⇒ 保持不变。依据：{derivation.reason}"
        )

    # 情形 ④：冲突 ⇒ 以结构为准 + 留痕
    enriched = replace(
        spec,
        aggregation=derivation.aggregation,
        numerator_column_index=derivation.numerator_column_index,
        denominator_column_index=derivation.denominator_column_index,
    )
    return enriched, (
        f"★★**口径冲突**：模型声明 "
        f"(aggregation={spec.aggregation!r}, num={spec.numerator_column_index}, "
        f"den={spec.denominator_column_index})，而宿主结构推导得出 "
        f"(aggregation={derivation.aggregation!r}, num={derivation.numerator_column_index}, "
        f"den={derivation.denominator_column_index})"
        f" ⇒ **以结构推导为准**（结构要求每个数据行都满足该关系，是可验证的事实）。"
        f"依据：{derivation.reason}"
    )


def _chart_from(raw: Any) -> ChartContent:
    if not isinstance(raw, Mapping):
        raise ValueError("chart 必须是对象")
    series_raw = raw.get("series")
    if not isinstance(series_raw, Sequence) or isinstance(series_raw, (str, bytes)):
        raise ValueError("chart.series 必须是序列")

    series: list[SeriesContent] = []
    for index, s in enumerate(series_raw, start=1):
        if not isinstance(s, Mapping):
            raise ValueError(f"chart 第 {index} 个 series 不是对象")
        name = s.get("name")
        if not isinstance(name, str):
            raise ValueError(f"chart 第 {index} 个 series 缺 name")
        values_raw = s.get("values")
        if not isinstance(values_raw, Sequence) or isinstance(values_raw, (str, bytes)):
            raise ValueError(f"chart series「{name}」的 values 必须是序列")
        values: list[float] = []
        for v in values_raw:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ValueError(f"chart series「{name}」含非数值：{v!r}")
            values.append(float(v))
        series.append(SeriesContent(name=name, values=tuple(values)))

    chart_type = raw.get("chart_type")
    if not isinstance(chart_type, str):
        raise ValueError("chart.chart_type 必须是字符串")

    # ★R-235：契约里 `title` / `categories` 都是**可选字段**
    #   （`ChartBlock.required` 只有 `type / chart_type / series`），
    #   所以模型完全可以不写，也可以显式写 `null`。
    #   而 `raw.get("title", "")` 的默认值**只在键缺失时生效** ——
    #   键存在且值为 `null` 时拿到的是 `None`，于是 `isinstance(title, str)`
    #   为假 ⇒ 抛 "chart.title 必须是字符串"。
    #
    #   实测后果（基座留出集 199 条）：**11 条 chart 样本**契约全过、
    #   产物却构建失败，占全部失败（79 条）的 14%。根因是**两层判据不一致**：
    #   契约层说"可选 / 可为 null"，内容层说"必须是字符串"。
    #
    #   ⇒ 正确修法是让内容层与契约层语义对齐：**缺失或 null 一律视为"未提供"**，
    #     仍然拒绝真正的类型错误（数字 / 对象 / 列表）。这**不是**静默降级 ——
    #     无标题、无类别的图表是合法产物；丢掉的是一个从未存在过的字段，不是内容。
    title = raw.get("title")
    if title is None:
        title = ""
    if not isinstance(title, str):
        raise ValueError("chart.title 必须是字符串")

    categories_raw = raw.get("categories")
    if categories_raw is None:
        categories_raw = []
    if not _is_str_sequence(categories_raw):
        raise ValueError("chart.categories 必须是字符串序列")

    return ChartContent(
        chart_type=chart_type,
        series=tuple(series),
        title=title,
        categories=tuple(categories_raw),
    )


def _format_number(value: float) -> str:
    """数值的文本形式。整数不带小数点（让门禁的算术校验看得更自然）。"""
    return str(int(value)) if float(value).is_integer() else f"{value:g}"
