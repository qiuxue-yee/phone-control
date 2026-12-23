"""Local OCR provider and single screenshot entry. No screen data leaves the machine."""

def reader():
    """The shared RapidOCR engine (phone_control.ocr): one OCR for phone and study."""
    from phone_control.ocr import engine

    return engine()


def screenshot(image):
    from capture import bright_core, red, rings, small_mark
    from context_pack import assemble
    from notebook import Notebook

    scale = max(1, (image.width + 1599) // 1600)
    thumbnail = image.reduce(scale) if scale > 1 else image
    mask = red(thumbnail)
    boxes = [
        tuple(x * scale for x in b)
        for b in rings(mask, bright_core(thumbnail, mask))
        if small_mark(b, thumbnail.size)
    ]
    if len(boxes) != 1:
        raise ValueError("请提供只有一个清晰激光笔小圈的截图")
    text, pics, _ = assemble(Notebook(), image, boxes[0])
    return text, pics
