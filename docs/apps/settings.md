# 设置 (Settings) — links first

## 读名字（给 Claude 和程序）

Open a page directly instead of tapping through menus. After `phone url ...` wait about 1 second, then
`phone screen`.

| Page | Link |
|---|---|
| 显示与亮度 (自动锁定 is listed there with its value) | `prefs:root=DISPLAY` |
| 自动锁定 (the list of choices) | `prefs:root=DISPLAY&path=AUTOLOCK` |
| 通用 | `prefs:root=General` |
| 关于本机 (name, version, storage) | `prefs:root=General&path=About` |
| Safari 设置 | `prefs:root=SAFARI` |
| 无线局域网 | `prefs:root=WIFI` |
| 蓝牙 | `prefs:root=Bluetooth` |
| 电池 | `prefs:root=BATTERY_USAGE` |

Example: `phone url "prefs:root=DISPLAY"` → `phone screen` → the row `自动锁定、永不  [按钮]` carries the value.
On a choice page (`prefs:root=DISPLAY&path=AUTOLOCK`) the current choice is marked `[已选择]`.
All links above were opened and checked on iPadOS 27.2.

### Reading switches
- A switch shows in `screen` as `NAME [开关, 1]` (on) or `[开关, 0]` (off). `phone state NAME` reads it fresh.
- To change one, the tool taps the switch at the right end of the row, not the row centre. **Changing settings
  needs the user's yes** (account, security, passcode, network settings: always ask).

### Quirks
- Results of the Settings search field are not in the accessibility tree: use links or `phone look` (OCR).
- The left column (the list of pages) and the right pane are both in `screen`; names can repeat, use
  `--after` or `--nth`.

### Switches
- A switch row reads `NAME  [0/1, 按钮, 开关]`. On iPhone (iOS 27.2) `tap NAME` hit the label and did **not**
  flip the switch. What worked: `phone shot` → tap the switch at the right end of that row (x ≈ 0.85) → confirm
  with `phone screen` that the state changed from 0 to 1.
- Safari automation (for `phone web`): `prefs:root=SAFARI&path=ADVANCED` does not open 高级 directly; open
  `prefs:root=SAFARI`, `tap 高级`, then turn on `网页检查器` and `远程自动化`.

## 看图要点（给 DeepSeek）

- Prefer `url prefs:root=...` (table above) to tapping through menus; wait about 1 s after it.
- iPad: page list on the left, the page on the right. Both can hold the same words: tap in the right pane.
- A switch: tap the round knob at the right end of the row (x about 0.85 on iPhone), not the label; then look
  whether it changed colour (green = on).
- Results of the search field are only in the picture.
- Account, security, passcode, network settings: never change them.
