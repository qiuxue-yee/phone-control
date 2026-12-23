# GoodNotes (iPadOS, Chinese UI) — what works, what bites

Learned on GoodNotes with iPadOS 27.2, library in **list** view. Names below are the exact
accessibility names `phone screen` shows.

## 读名字（给 Claude 和程序）

### Reading the library
- Rows are `文稿 NAME` (notebook) and `文件夹 NAME` (folder). The prefix is optional in `tap` / `select`.
- The level you are on is the element marked `[标题]`: `文稿` = top level, otherwise the folder name.
- **Grid view** (the library is in grid view since 12-20): `tap 文件夹 NAME` hits the name label under the
  icon, and that opens the item's menu card (rename field, 移动, 导出, 移到废纸篓) instead of the folder
  (seen 12-20 16:23). Close it by tapping empty space; open a folder by tapping its icon (`shot` + `tap X Y`).
- `phone screen` walks the whole list and **scrolls it to the end**. Rows near the top may then be off screen;
  `tap NAME` scrolls them back in, so this is only a problem for coordinate taps (don't use those here).
- Row ids are reused while a list scrolls: always act by name, never by index from an old `screen`.

### Menus (新增, 分设选项) — seen on iPadOS 27.2.1, 2026-12-17
- These menus stay open only when opened with the service's own touch (HID). Opened with the Pinky driver's tap
  they close by themselves after 2–3 s and their items do not respond.
- **Any accessibility read closes them.** So a menu item is found only in the picture (whole-screen OCR) and
  tapped by touch; `ui.menu_pick` and `ui steps menu:OPENER>ITEM@PAGE` do exactly that.
- After an inspector walk (`axloc` / old `screen`) menus in the same service stop responding until `phone stop`.
  The `zone` commands therefore list folders by the screen-reader scroll read.
- `新增` is drawn as `+新建`; `分设选项…` is an icon (checked by the page title as anchor).

### Select mode
- Enter: `tap "分设选项：排序、显示模式、选择"` → `wait-name 选取项目` → `tap 选取项目` → `wait-name 全选`.
- With every item of the folder selected `全选` reads **`全不选`**: still select mode.
- On iPad landscape the select-mode toolbar (导出 / 复制 / 移动 / 废纸篓) is at the **top**, under the title bar.
- Pick: `select 测试1 测试2 测试3`. It taps each name once, then checks `已选择` in a fresh read and taps again
  only what is certainly still unselected (it never toggles a selected item off).
- Leave: `tap 完成` (the ✓ top right). **Leave at once if a wrong item got selected.** Nothing happens to
  items until you press a toolbar button.
- Toolbar in select mode: 导出 / 复制 / 移动 / 废纸篓. 废纸篓 is blocked (delete) without `--confirm`.
- The `已选择` state in a fresh read can lag a few seconds; `phone state NAME` also looks at the picture
  (`ticked: true` = the blue tick is drawn) and is the one to trust.
- The `v` at the right end of each row opens a menu (复制, 移动, 转换为白板, 在新窗口中打开, 导出, 分享链接给协作者,
  添加锁, 移到废纸篓). It is not an accessibility element: reaching it needs a fresh `shot` + coordinate tap,
  and the tool refuses a coordinate tap when the screen moved since that `shot`. Prefer select mode.

### Moving
The dialog (seen 2026-12-17) is an **outline**: a `搜索` field (focused, keyboard up), then text rows
`Documents`, the top level, and under each expanded folder its items. A folder row with content has an expand
button at its right end; an empty folder has none. The items being moved are not listed. Tapping a row picks it
(a picked sub-folder reads `selected`; a picked `_测试` does not) and expands it. The bottom button reads `移动`
(disabled) until a place other than the source is picked, then `移动到“PLACE”`. `folder plus` (top right) opens
`新建文件夹` (field `未命名`, buttons `取消` icon / `完成`), which creates the folder in the picked place and
does not move anything. The outline fills in a moment after the dialog opens: wait for the row.

Older notes:
1. In select mode, select the items, `tap 移动` → dialog `选择位置` opens.
2. `tap FOLDER` (`Documents` = the top level). The tool handles the dialog's quirk: the focused row slides under
   the sticky search bar; `tap` pulls the list down and taps the row where its name is read.
3. Check the bottom button now reads `移动到“FOLDER”` (`wait-name 移动到“FOLDER”`), then tap exactly that.
4. **If the button reads `附加到…`** a notebook was picked instead of a folder: that MERGES notebooks.
   It is blocked as dangerous; `tap 取消` and start over.
- Inside a folder, back to the top level: `tap 文稿 --nth 1` (the breadcrumb).
- The dialog is a sheet: **a downward swipe at its top closes it**. Don't `scroll up` inside it.

### New notebook, trash
- `新增` menu → `笔记本` (by touch, see Menus) → sheet `新建笔记本` with field `无标题的笔记本` (editable; after the
  tap the keyboard is up but the field never reads `focused`), `取消` (icon) and `完成`. Type by keys only into the
  empty field (the driver's Command-A clear is never sent). `完成` opens the notebook in pen mode.
- Leave the editor with `Home` (icon, top left; its box lies inside the first tab's box). Tabs read
  `标签页 NAME`; the current notebook's tab is `selected`.
- Trash in select mode → alert: title `移到废纸篓`, message `此文稿将被移到废纸篓中`, buttons `取消` (not legible to
  OCR) and `废纸篓`. Anything about deleting for good → cancel.

### Drawing on the page
- Fingers do nothing on the page with the laser pointer chosen: `drag` and `live swipe` give no laser, no ink and no
  scrolling (12-22). Circles have to be drawn with the Apple Pencil.
- A copied notebook is backed up to Google Drive about 2 minutes later; a leading `_` is dropped from the file name.

### Things to avoid
- `新建` (AX name `新增`, top right, no green outline is drawn for it) → `文件夹` opens a **paid subscription
  offer**. To make a folder for free: in the move dialog use the `folder plus` button.
- A new notebook opens in **pen mode**: any tap on the page draws. Leave with the Home icon top left; never tap
  the canvas. If something got drawn: the undo arrow at the top.
- In the new-notebook sheet, wait for the sheet to stop moving before tapping (a tap during the animation hit
  the cover switch). The name field is `无标题的笔记本`.
- Never send `clear` / `cmd+a` unless a text field is surely focused: in the library cmd+a selects **every**
  item (select mode). Recover with `tap 完成`.
- OCR reads `_` as `一` and a folder icon as `到`; the tool allows for both.
- If `screen` keeps timing out in GoodNotes (seen after the service was killed mid-read): `phone open 设置`,
  then `phone open Goodnotes` again.

### 结果核对和撤销

按来源、目标和同名数量核对移动。旧版 undo 依赖推断，只覆盖部分路径。不要自动撤销。见[使用说明](../使用说明.md)。

## 看图要点（给 DeepSeek）

iPad landscape, Chinese UI; positions are screen fractions. Learned 2026-12-20.

- Where you are: the top level shows a big title `文稿` top left; inside a folder its name is centred in the top
  bar, with a `<` arrow top left to go back up.
- The library may be in **grid view** (blue folder icons and page thumbnails, name and a small `v` under each) or
  list view (rows, `v` and a star at the right end). Grid: **tap the icon to open; tapping the name or `v` opens
  the item's menu card** (top line = rename field, then 移动 / 导出 / 移到废纸篓). Close a card by tapping empty
  space. **Long-press does nothing** in the library (12-20 speed test: 9 long-presses, no menu): don't use it.
- `分设选项` (sort / view / select) is the icon right of blue `+新建`, left of a cloud icon, about x 0.92,
  y 0.14–0.20: three lines in list view, **four squares in grid view**. Its menu starts with `选取项目`. The first row holds only search, bell and avatar: don't look for it there.
  Once that second row was not drawn even with the list at its top, and the spot was a folder row's `v`.
- Select mode: `分设选项` → `选取项目`. Nothing is selected yet: tap the item (grid: its icon) to tick it (blue
  tick). Toolbar (全选 / 导出 / 复制 / 移动 / 废纸篓) at the top; 废纸篓 about x 0.66, y 0.17 does nothing until
  something is ticked. Leave with `完成` (top right).
- Several items: in select mode use `select NAME NAME ..` (ticks each by name and checks it; works for items
  scrolled away). Ticking by picture across a scroll loses track: **a second tap on a ticked item unticks it.**
- Rename a folder: the row's `v` (left of the star) opens a card whose **top line is the current name with a round
  x**: that line is the editable field. There is no separate 重命名 item. Tap it, clear with the x, type, confirm.
- New notebook: `+新建` → `笔记本` → sheet `新建笔记本` with field `无标题的笔记本`; wait for the sheet to stop
  moving, tap the field, type, `完成`. It opens the notebook in **pen mode**: never tap the page (it draws); leave
  with the Home icon top left. Something drawn → the undo arrow at the top.
- New folder: **never** `+新建` → `文件夹` (paid subscription offer). Instead select an item → `移动` → in the move
  dialog pick the place, then the `folder plus` icon top right → name it → `完成`; then pick the new folder and tap
  the bottom button `移动到“NAME”`.
- Move dialog: a sheet with a search field and an outline of folders. The bottom button must read
  `移动到“FOLDER”` before you tap it. **`附加到…` means a notebook was picked: that merges notebooks; cancel.**
  A downward swipe at the sheet's top closes it.
- Trash: select → toolbar `废纸篓` → alert `移到废纸篓` → `废纸篓`. Anything about deleting for good → cancel.
- In the library, never send cmd+a / clear: it selects every item. Recover with `完成`.
- For scale (12-20): a move into an existing folder 11–26 turns; seven items into a folder 42; a rename 4–8.
- Done = the PC check reads the folder's names: end the card **inside the folder** the check names and say
  done. Don't open a folder to confirm a move: the check does that (12-20: 9 turns lost going in and out).
