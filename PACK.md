# The voice pack (the 68 MB file)

The add-on is a thin shell: the speech engine itself is a separate archive that the
add-on downloads the first time the user picks the voice. It is **not** in this
repository and **not** inside the `.nvda-addon`.

| | |
|---|---|
| File name | `alhakawati-egyptian-pack.tar.gz` |
| Size | 68,244,851 bytes |
| sha256 | `f57490de359642a7d429470d345f239c70bc4a9d2916d59b83a2c9b380f04044` |
| Contents | `model.onnx` (27,285,164 B, tiny-voca-neural-egyptian-fp32), the arz front end, the eSpeak arz fork, numpy + onnxruntime for the add-on's own Python |

## Where it goes

**As one GitHub Release asset** on the same release as the `.nvda-addon`. GitHub allows
one file of up to 2 GiB per release asset, so 68 MB needs no splitting. (The 100 MB limit
people remember is for files committed *into* the repository tree — never commit this
file; upload it as a release asset.)

## What still has to change before the pack lives on GitHub

Version 0.9.51 still downloads the pack as **three Google Drive parts**, pinned by id,
size and sha256 (`EGY_PARTS` and `EGY_ARCHIVE_SHA` in `globalPlugins/hakawatiVoices.py`).
That works, but a Drive link is not a release asset: it can be rate limited and it does
not belong to the project.

Moving the pack to the release needs a small code change (one URL instead of three part
ids) and therefore a new version. The archive sha256 above does not change: the same
bytes can be uploaded to the release.

## Verifying the pack

```bash
sha256sum alhakawati-egyptian-pack.tar.gz
# f57490de359642a7d429470d345f239c70bc4a9d2916d59b83a2c9b380f04044
```
