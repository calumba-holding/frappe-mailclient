# Release Cycle & CI/CD

`frappe-mailclient` ships two synchronized artifacts from one monorepo version:

1. **Frappe v16 Web App** (`mailclient/` + `frontend/`), deployed automatically to production on pushes to `main` via `.github/workflows/ci.yml` → `.github/workflows/deploy.yml`.
2. **Native macOS Desktop App** (`clients/desktop/`, Tauri v2) + standalone MCP CLI (`clients/desktop/bin/frappe-mail-mcp.mjs`), built and published on every release via `.github/workflows/release.yml`.

## Versioning Rules

- Strict **Semantic Versioning** (`X.Y.Z` for stable releases, `X.Y.Z-rc.1` / `X.Y.Z-beta.1` for pre-releases).
- One single version is kept in lockstep across all manifests and enforced by CI (`uv run python scripts/release.py --check`):
  - `mailclient/__init__.py`
  - `package.json`
  - `frontend/package.json`
  - `clients/desktop/package.json`
  - `clients/desktop/src-tauri/Cargo.toml` (+ `Cargo.lock`)
  - `clients/desktop/src-tauri/tauri.conf.json`

## Standard Release Flow (Recommended)

1. Ensure `main` is green (`make check` + `pnpm test:e2e`).
2. Bump the version, update `CHANGELOG.md`, commit, and create an annotated tag in one command:
   ```bash
   # Patch (0.1.0 -> 0.1.1), Minor (0.1.0 -> 0.2.0), Major (0.1.0 -> 1.0.0), or explicit RC:
   make release-patch
   # or:
   uv run python scripts/release.py bump 0.2.0-rc.1 --commit-tag
   ```
   Use `--dry-run` first to preview the generated `CHANGELOG.md` entry without writing files.
3. Push the release commit and tag:
   ```bash
   git push origin main --follow-tags
   ```

### What Happens Automatically in CI

Pushing a `v*.*.*` tag (or publishing a GitHub Release directly in the GitHub UI, or triggering **Actions → Release → Run workflow**) runs `.github/workflows/release.yml`:

1. **`verify` (`ubuntu-latest`):** Validates SemVer tag == manifest version, runs all ADR guards, contract check, 7 TLA+ specs + drift lock, `ruff`, `mypy`, `pytest`, mutation proof, `vue-tsc`, `oxlint`, `knip`, `vitest`, and `pnpm build`.
2. **`build-macos` (`macos-15` matrix):** Builds signed/unsigned release `.dmg` + `.app.tar.gz` bundles for both **Apple Silicon (`arm64`)** and **Intel (`x64`)** Macs with `MACOSX_DEPLOYMENT_TARGET=12.0` and runs all Rust tests.
3. **`publish-release` (`ubuntu-latest`):** Bundles `frappe-mail-mcp-<version>.mjs`, computes `SHA256SUMS.txt`, creates GitHub **SLSA Build Provenance Attestations** (`actions/attest-build-provenance`), and creates/updates the GitHub Release (automatically marking `-rc`/`-beta` tags as Pre-release).

## Enabling Apple Developer ID Signing & Notarization (Zero Workflow Changes)

Out of the box, releases build cleanly with ad-hoc signing. To enable full macOS Gatekeeper signing & Apple notarization, add these Repository Secrets in GitHub (`Settings → Secrets and variables → Actions`):

| Secret | Description |
|---|---|
| `APPLE_CERTIFICATE` | Base64-encoded `.p12` Developer ID Application certificate (`base64 -i cert.p12 \| pbcopy`) |
| `APPLE_CERTIFICATE_PASSWORD` | Password used when exporting the `.p12` certificate |
| `APPLE_SIGNING_IDENTITY` | Signing identity string, e.g. `Developer ID Application: Your Company (TEAMID)` |
| `APPLE_ID` | Apple ID email for notarization (or use App Store Connect API key below) |
| `APPLE_PASSWORD` | App-specific password for notarization |
| `APPLE_TEAM_ID` | 10-character Apple Developer Team ID |

Alternatively, App Store Connect API key secrets (`APPLE_API_KEY`, `APPLE_API_ISSUER`, `APPLE_API_KEY_ID`) are also wired directly into `build-macos`.

## Verifying Downloaded Release Artifacts

```bash
shasum -a 256 -c SHA256SUMS.txt
gh attestation verify Frappe-Mail_0.2.0_macos-arm64.dmg --repo pasogott/frappe-mailclient
```
