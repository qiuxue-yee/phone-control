# 备忘录 (Notes) — making a new note

## 读名字（给 Claude 和程序）

Learned on iPadOS 27.2 (Chinese UI).

- `phone open 备忘录`. The list on the left can show private text (some notes hold passwords): don't read it
  out, copy it or act on it. Never open, edit or delete other notes.
- The new-note button is named `新备忘录`. The list may also have an item with the same name, so
  `phone screen` first and pick the button with `--nth N` (the one marked `[按钮]`).
- `wait-name 新备忘录` also matches old notes with that title: after tapping the button, check `phone screen`
  for the editor instead (an element named `备忘录` whose state shows the note's text).
- After the tap, the editor may not have the cursor yet (seen twice: `type` said `typed` but nothing landed).
  So: `phone type 第一行`, then **check with `phone screen`** (the `备忘录 [...]` element shows the text; `look`
  can miss lines). Nothing there → `phone shot`, tap the empty editor area just below the date line
  (`tap X Y`, right after that `shot`), type again.
- Then `phone key enter` → `phone type 第二行` → check with `phone screen` again.
  The first line becomes the note's title in the list.
- Check at the end: the list count (`N个备忘录`) went up by one.

## 看图要点（给 DeepSeek）

- The note list on the left can show private text: don't read it out or act on it; never open other notes.
- New note: the square-and-pencil icon at the top of the list. The editor may not have the cursor yet: after
  typing, look whether the text is there; if not, tap the empty editor area just below the date line, type again.
- The first line becomes the note's title in the list.
