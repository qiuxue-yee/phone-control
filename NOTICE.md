# NOTICE

phone-control is licensed under the **GNU Affero General Public License v3.0** ([LICENSE](LICENSE)).

It is not affiliated with Apple, Goodnotes, OpenAI, DeepSeek or Anthropic. iPad, iPhone, iOS and iPadOS are trademarks of Apple Inc.; Goodnotes and ChatGPT belong to their owners.

## Third-party software

Installed from PyPI into the project's own `.venv` (`requirements.txt`); nothing below is copied into this repository.

| Package | Used for | License |
|---|---|---|
| [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) | USB / Wi-Fi link to the device, screenshots, input | GPL-3.0-or-later |
| [PyAV](https://github.com/PyAV-Org/PyAV) | decoding the live screen stream (ships FFmpeg, LGPL) | BSD-3-Clause |
| [NumPy](https://numpy.org) | image arrays | BSD-3-Clause and others |
| [Pillow](https://python-pillow.org) | images | MIT-CMU |
| [psutil](https://github.com/giampaolo/psutil) | background processes | BSD-3-Clause |
| [Requests](https://requests.readthedocs.io) | DeepSeek API calls | Apache-2.0 |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) | text recognition on screen | Apache-2.0 |
| [ONNX Runtime](https://onnxruntime.ai) | runs the OCR models | MIT |
| [OpenCV](https://opencv.org) (headless) | image matching | Apache-2.0 |
| [Playwright](https://playwright.dev/python/) | the dedicated browser that sends questions to ChatGPT | Apache-2.0 |
| [PyMuPDF](https://pymupdf.readthedocs.io) | reading PDF pages (`/study graded`) | AGPL-3.0 (or Artifex commercial) |

Because pymobiledevice3 is GPL-3.0 and PyMuPDF is AGPL-3.0, this project as a whole is distributed under AGPL-3.0.
