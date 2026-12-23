# 快捷指令 (Shortcuts, iOS / iPadOS 27, Chinese UI)

## 读名字（给 Claude 和程序）

- Names are trusted here (`TRUSTED_AX`): `tap NAME`, `screen` work in the editor.
- `phone type` pastes through the clipboard: it **overwrites** a list you put there for the shortcut. Put the
  list back right before running.
- The shortcut 「加入待删除」(12-20): 获取剪贴板 → 按新行拆 → 重复每一项｛按 | 拆 → 第一项 → 最后一项 →
  查找照片（名称是 第一项，拍摄日期在 最后一项，全部满足，不限数）｝→ 把「重复结果」保存到相簿.

## 看图要点（给 DeepSeek）

- Putting an action inside 「重复」 by dragging failed again and again. Instead: long-press the action →
  `拷贝`, then on the action below where it should go → `贴到上方`; delete the stray copy.
- `|` typed with the Chinese keyboard is full-width and splits nothing: paste a half-width `|`.
- A date in 查找照片 is written `2023年6月22日`; `2023-06-22` is not understood.
- 照片 has no 添加到相簿 action, only `保存到“照片”`; it **copies** a photo already in that album, so never run the
  same list into the same album twice.
- Deleting an action inside 快捷指令 is fine when the card allows it (`allow.app`); deleting photos never is.
