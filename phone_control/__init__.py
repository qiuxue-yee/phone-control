"""phone_control: live screen frames and control of a USB iPad / iPhone for Python programs on Windows.

    from phone_control import Device, RegionSample

    def process(sample: RegionSample):
        print(sample.seq, sample.image.size)

    with Device.connect(read_only=True) as ipad:
        with ipad.watch_region((100, 100, 400, 300)) as changes:
            for sample in changes:
                process(sample)

No model and no key are needed. See docs/使用说明.md (section 9) for control, change detection and vision.
"""
# Loaded on first use (PEP 562): `phone ...` imports phone_control.service.client on every command and must not
# pay for asyncio and the stream decoder (~0.3 s) when it only talks to the running service.
_WHERE = {"StreamError": "_server", "Action": "device", "Cancelled": "device", "ControlError": "device",
          "Device": "device", "ReadOnlyError": "device", "StaleFrame": "device", "Frame": "frame",
          "diff_score": "frame", "FrameTimeout": "stream", "RegionError": "watch", "RegionSample": "watch",
          "RegionWatch": "watch"}


def __getattr__(name):
    if name in _WHERE:
        import importlib
        value = getattr(importlib.import_module(f".{_WHERE[name]}", __name__), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["Device", "Frame", "Action", "FrameTimeout", "StreamError", "StaleFrame", "ControlError",
           "ReadOnlyError", "Cancelled", "RegionSample", "RegionWatch", "RegionError", "diff_score"]
__version__ = "0.4.0"
