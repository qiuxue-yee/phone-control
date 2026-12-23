# 照片 (Photos, iOS / iPadOS 27, Chinese UI)

## 读名字（给 Claude 和程序）

- Names are **not** where things are drawn in 照片 (not in `TRUSTED_AX`): don't tap by name, use the picture.
- Counts and albums are read on the PC from the device's Photos.sqlite (`verify photos` / `album`), read-only.
  `python -m phone_control.verify photos SERIAL [ALBUM]` gives totals by month.
- Lists of photos for a shortcut: the original file name (ZORIGINALFILENAME) without its extension plus the day
  written `2023年6月22日`; the shown name can differ from the original one. The day is the capture moment in the
  phone's own time zone (daylight saving included), not the zone the photo was taken in: the shortcut compares days
  there. A small script on the PC can write such a list (`clipboard.txt`, PC zone = phone zone).
- Deleting asks twice: 「删除 / 从相簿移除」 (no number), then 「删除N个项目」. A card with `allow.count` may tap the
  first one once; the second must show the card's number, else the job stops before the last tap.

## 看图要点（给 DeepSeek）

Learned 2026-12-20 (iPhone and iPad).

- More than about 60 photos: don't tick them one by one. Put them into an album (a shortcut does that), open the
  album, `选择` → `全选`.
- Ticking one by one (only when the card says so), iPhone grid of 5: columns at x 0.1, 0.3, 0.5, 0.7, 0.9; rows about
  0.092 apart. Tap a whole row (5 taps) in one turn, then read the count. A ticked photo has a blue circle with a
  white check at its bottom right; no circle = not ticked.
- When the next row is under the bottom buttons (y > 0.86), scroll half a screen. Then the next one to tap is the
  leftmost photo of the first row without blue circles: tap that row at once. No zoom, no working out of numbers:
  the count after the taps shows whether they were right, and a wrong one is undone by tapping it again.
- The selected count reads at the bottom: `显示所选内容 (N)` / `已选择 N 项`. That N is what the card checks.
- Deleting (only when the card allows it with a count): the trash icon → first alert `删除 / 从相簿移除` has no
  number; the second reads `删除N个项目`. Tap only when N equals the card's count.
- `最近删除` is never touched.
- The top edge: a tap near the Dynamic Island / status bar can open another app; stay below y 0.06.
- The app switcher can show a 照片 card while you are elsewhere: check which app is really in front.
- Drag-select works (finger down, drag across and down; the list scrolls while the finger rests near its edge),
  but stopping at the right photo is hard; prefer an album + 全选.
