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

## Where the add-on gets it

Since 0.9.52 the add-on downloads the pack as **one release asset** (`EGY_PACK_URL`,
`EGY_PACK_SIZE` and `EGY_ARCHIVE_SHA` in `globalPlugins/hakawatiVoices.py`), and the
download resumes if it is interrupted. The asset is attached to the v0.9.51 release and
keeps the same bytes and sha256.

Until 0.9.51 the pack was fetched as three Google Drive parts. One of those parts was
removed from Drive, so 0.9.51 cannot install the voice any more; use 0.9.52 or later.

## Verifying the pack

```bash
sha256sum alhakawati-egyptian-pack.tar.gz
# f57490de359642a7d429470d345f239c70bc4a9d2916d59b83a2c9b380f04044
```
