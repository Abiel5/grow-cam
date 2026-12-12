# Retired PC tools

The PC side of the grow cam is now [grow-cam-desktop](https://github.com/Abiel5/grow-cam-desktop). These Python
tools are no longer used or extended. They are kept for reference and possible reuse.

They still run and their tests still pass. They write the same `dataset.db` as the desktop app, so if one is
ever run, close the app and `growcam` first. Their sync checks for conflicts one record at a time, not all
before starting as the new one does.

`tools/make_golden.py` records these tools' answers to synthetic inputs; `grow-cam-desktop` tests against them.
