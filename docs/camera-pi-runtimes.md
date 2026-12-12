# Camera Pi: model runtimes

Checked 2026-12-11 on the camera Pi (Raspberry Pi OS Lite 64-bit, Debian 13, Python 3.13.5,
aarch64, numpy 2.2.4, Pillow 11.1.0). Nothing from this list is installed yet.

| Package | Result with `pip index versions` | Notes |
|---|---|---|
| `ai-edge-litert` | resolves, latest 2.4.1 (2.3.0 and later also available) | TFLite-format runtime from Google |
| `onnxruntime` | resolves, latest 1.32.0 | ONNX runtime |
| `tflite-runtime` | no matching distribution | no build for this Python; do not plan on it |

Either `ai-edge-litert` or `onnxruntime` can run an exported model on the Pi, so training can
export to TFLite or ONNX. The Python is externally managed: install into a venv created with
`--system-site-packages`, so the apt-provided picamera2, numpy and Pillow stay visible. Pin the
chosen version when it is installed.
