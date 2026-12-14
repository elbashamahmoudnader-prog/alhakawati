# Publishing to the NVDA Add-on Store — the steps, in order

Everything here was checked against the NV Access sources on 2026-12-14:
the submission guide (`nvaccess/addon-datastore`, `docs/submitters/submissionGuide.md`)
and `transform/nvdaAPIVersions.json`.

## Before anything else: two manifest facts

- `lastTestedNVDAVersion = 2026.2.0` — the store checks this against
  `nvdaAPIVersions.json`. `2026.3.0` is listed there with `"experimental": true`, and a
  manifest that names an experimental version **must** be submitted to the `beta` or `dev`
  channel. `2026.2.0` is `false`, so the stable channel accepts it.
- `minimumNVDAVersion = 2024.2.0` — also a valid, non-experimental entry.
- `url` is deliberately absent from the manifest. Fill it once the repository has a public
  address, then bump the version: a delivered version is never edited in place.

## 1. Create the repository

1. Create an empty repository on GitHub, public, no README (this archive brings one).
2. Unzip this archive and push it:

```bash
cd alhakawati-repo
git init
git add .
git commit -m "alhakawati 0.9.54: Egyptian Arabic voice for NVDA"
git branch -M main
git remote add origin https://github.com/<account>/alhakawati.git
git push -u origin main
```

`dist/` is in `.gitignore`, so the built add-on is not committed — it belongs to a
release. The file is included in this archive only so the first release has it ready.

## 2. Create the release

1. On GitHub: **Releases → Draft a new release**.
2. Tag: `v0.9.54`. Title: `0.9.54`.
3. Upload **two** assets:
   - `alhakawati-0.9.54.nvda-addon` (122,572 bytes,
     sha256 `d8223680d87696913b1af0ab3d8e8774304f0f4b827ee4a1a94af5d99f149ad2`)
   - the voice pack `alhakawati-egyptian-pack.tar.gz` (68,244,851 bytes,
     sha256 `f57490de359642a7d429470d345f239c70bc4a9d2916d59b83a2c9b380f04044`) —
     one file is fine, GitHub allows up to 2 GiB per release asset.
4. Publish the release.
5. Check the direct link works in a browser (it must download the file, not open a page):

```
https://github.com/<account>/alhakawati/releases/download/v0.9.54/alhakawati-0.9.54.nvda-addon
```

## 3. Submit to the Add-on Store

1. Open the registration form:
   <https://github.com/nvaccess/addon-datastore/issues/new?template=registerAddon.yml>
2. Fill it in:
   - **Add-on name**: `alhakawati` (must match the manifest `name` exactly; it is unique —
     checked against all 657 add-ons in the store, nothing similar).
   - **Download URL**: the `https://…/releases/download/v0.9.54/alhakawati-0.9.54.nvda-addon`
     link from step 2. It must start with `https://` and end with `.nvda-addon`.
   - **Channel**: `stable`.
   - **Source repository**: the GitHub repository address.
   - **SHA256**: `d8223680d87696913b1af0ab3d8e8774304f0f4b827ee4a1a94af5d99f149ad2`
3. Submit. This opens an issue and generates a pull request.
4. **First submission of this add-on needs manual approval** by NV Access to be added to the
   approved-submitters list for the id `alhakawati`. The guide says it can take up to two
   weeks. Later versions of the same add-on do not need approval again.
5. Automated checks run on the pull request: manifest loads, name/version formats, both NVDA
   versions exist in `nvdaAPIVersions.json`, every URL is https, the download URL really
   serves the `.nvda-addon`, and VirusTotal scans the file. If a check fails, the failure is
   commented on the pull request — fix it and resubmit the form.
6. If everything passes, the pull request is merged automatically and the add-on appears in
   the store shortly after.

## 4. After it is listed

- Fill `url` in `manifest.ini` with the repository address and ship it with the next
  version (0.9.55 or later), not by editing 0.9.54.
- Every later version repeats step 2 and step 3 (new tag, new asset, new submission) with a
  new sha256.

## Things worth knowing

- The store only distributes the `.nvda-addon`. The 68 MB voice pack is downloaded by the
  add-on itself on first run, so the release asset for the pack is for the project's own
  hosting — see `PACK.md`. Since 0.9.52 the add-on pulls the pack from one release asset (see
  `PACK.md`). 0.9.51 fetched it from three Google Drive parts, and one of them was
  removed, so 0.9.51 cannot install the voice.
- The store does not audit the code. It enforces the sha256 (so a release is immutable) and
  scans with VirusTotal.
- NV Access expects add-ons to follow the NVDA code of conduct.
