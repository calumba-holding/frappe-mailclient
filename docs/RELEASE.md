# Publish a release

From a clean, passing `main`, preview the release notes, then create the release commit and annotated tag. Replace `patch` in both commands with `minor`, `major` or an explicit version such as `1.0.0-rc.1` as needed.

```sh
uv run python scripts/release.py bump patch --dry-run
uv run python scripts/release.py bump patch --commit-tag
git push origin main --follow-tags
```

To rebuild an existing tag, select **Actions → Release → Run workflow** on GitHub.

## macOS signing and notarization

For signed builds, set all six GitHub Actions secrets in the repository or the `production` environment. Leave all six unset for an unsigned build.

| Secret | Value |
|---|---|
| `APPLE_CERTIFICATE` | Base64-encoded Developer ID Application certificate and private key (.p12) |
| `APPLE_CERTIFICATE_PASSWORD` | Export password |
| `APPLE_SIGNING_IDENTITY` | Full identity beginning with `Developer ID Application:` |
| `APPLE_API_ISSUER` | App Store Connect issuer UUID |
| `APPLE_API_KEY` | App Store Connect key ID |
| `APPLE_API_PRIVATE_KEY` | Raw contents of the .p8 file |

Optional secrets include `KEYCHAIN_PASSWORD` for the temporary keychain and `TAURI_SIGNING_PRIVATE_KEY` with `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` for updater signing.

## Verify downloads

Download all release assets into an empty directory, then run these commands there.

```sh
shasum -a 256 -c SHA256SUMS.txt
gh attestation verify Frappe-Mail_*.dmg --repo calumba-holding/frappe-mailclient
```
