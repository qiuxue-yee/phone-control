"""The phone service: one device object (`Phone`) behind `phone ...` commands, split by what it does.

    connect   tunnel, mount, shared live stream, locked input, status      (PhoneBase)
    eyes      settle, picture, OCR text, grid screenshot                   (EyesMixin)
    touch     tap by name / position / text, gestures, buttons, wake        (TouchMixin)
    keys      keyboard and clipboard                                        (KeysMixin)
    apps      apps, links, Shortcuts, Safari, device data                   (AppsMixin)
    commands  one command -> Phone; the request handler; `phone serve`
    client    devices, starting / stopping / talking to the service, printing

`phone_control.Device` is the synchronous view of the same stream for other Python programs; inside the service
it is `Phone.live` (same stream, same input lock).
"""
from __future__ import annotations

from .apps import AppsMixin
from .connect import FrameSource, LockedIndigo, PhoneBase  # noqa: F401
from .eyes import EyesMixin
from .keys import KeysMixin
from .touch import TouchMixin


class Phone(PhoneBase, EyesMixin, TouchMixin, KeysMixin, AppsMixin):
    """Everything the AI can do on one device. Use inside `async with Phone() as p:`."""
