"""门禁必须判「读者看到的东西」：槽位替换后的内容对象。

## 缺陷现场（真实 e2e）

pptx 产物里的表格（`>=n1` 已被修成 `{num:n1}` 后）替换成

```text
营业收入（万元） | 2860万元 | 3120万元 | 3475万元 | 9455.00
```

产物**是对的**，但 `arithmetic` 判据说「有合计列但自证行不足」——
因为门禁拿到的是**替换前**的内容对象，格子里还是 `{num:n1}`，
一列数都取不到 ⇒ 只能 fail-closed 成 `not_checked`。

⇒ 门禁与读者看到的必须是同一份内容。这里在调门禁**之前**做一次替换
（`render_*` 内部已经替换过一次产物；再替换一次是幂等的：无槽位时原样返回）。
"""

from __future__ import annotations

from typing import Any


def content_for_gates(content: Any, number_table: Any) -> Any:
    """把内容对象替换成「产物里的样子」，供门禁使用；判不了就返回原对象。

    纪律：**只读**变换，不改产物字节；任何异常都退回原对象
    （门禁照旧 fail-closed，不会因为这里出错而放宽）。
    """
    if content is None or not number_table:
        return content
    try:
        from bonsai_office.artifacts.content import DeckContent, DocContent, TableContent
    except Exception:  # pragma: no cover
        return content
    try:
        if isinstance(content, DeckContent):
            from bonsai_office.artifacts.pptx_writer import substitute_deck_slots

            return substitute_deck_slots(content, number_table)
        if isinstance(content, DocContent):
            from bonsai_office.artifacts.docx_writer import substitute_doc_slots

            return substitute_doc_slots(content, number_table)
        if isinstance(content, TableContent):
            from bonsai_office.artifacts.xlsx_writer import substitute_table_slots

            return substitute_table_slots(content, number_table)
    except Exception:  # noqa: BLE001 —— 替换失败不是门禁失败，产物已写过一次
        return content
    return content
