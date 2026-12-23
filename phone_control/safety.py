"""Words that mean "this tap may delete, pay, send or uninstall": such a tap is held back until the user said yes.
Shared by the package's CLI (`live tap` danger check) and the phone service (phone.py)."""
from __future__ import annotations

from typing import Optional

# 附加到 = GoodNotes "append to": merges one notebook into another.
DANGER_WORDS = ["删除", "移除", "抹掉", "清除", "清空", "卸载", "购买", "支付", "付款", "订阅", "发送", "发布", "转账",
                "附加到", "退出登录", "还原", "重置", "废纸篓", "垃圾桶",
                "Delete", "Remove", "Erase", "Uninstall", "Buy", "Purchase", "Pay", "Subscribe", "Send", "Post",
                "Sign Out", "Log Out", "Reset", "Append to", "Trash"]


def is_dangerous(text: str) -> Optional[str]:
    low = text.lower()
    for w in DANGER_WORDS:
        if w.lower() in low:
            return w
    return None
