# Publishers Configuration

`session-share` reads local settings from `~/.orca/session-share.json` (kept at this path for backwards compatibility; never stored inside the skill folder) and keeps share history in `~/.orca/session-share-ledger.json`.

## Supported Publishers

### 1. `ssh-static` (recommended for self-hosted VPS)

Packages the rendered bundle (`index.html`, `assets/`, `visuals/`) as a tar stream over SSH into `<remoteDir>/<slug>/` with atomic swap.

```json
{
  "defaultPublisher": "ssh-static",
  "defaultMode": "clean",
  "publishers": {
    "ssh-static": {
      "host": "<server-ip-or-ssh-host>",
      "user": "<deploy-user>",
      "port": 22,
      "identityFile": "~/.ssh/<private-key>",
      "remoteDir": "/srv/orcashare",
      "baseUrl": "https://share.example.com"
    }
  }
}
```

### 2. `local-preview` (zero-config local bundle)

Writes bundles under `~/.orca/session-share-previews/<slug>/` and returns a `file:///` URL. Used by default when no remote publisher is configured.

### 3. `orca-artifacts` (for official Orca Cloud accounts)

Publishes `index.html` using `orca artifacts share` (requires official Orca Cloud login and Artifact sharing enabled).
Limitations enforced by Orca CLI:
- Maximum `800 KiB` for `index.html`.
- Only `index.html` is uploaded; external `./assets/` images and `./visuals/` iframes are not uploaded by `orca artifacts share`.

### 4. `http-upload` (Cloudflare Worker / R2 or custom HTTP endpoint)

Uploads every file in the bundle via `PUT <uploadUrl>/<slug>/<relPath>` and deletes via `DELETE <uploadUrl>/<slug>/`, reading the Bearer token from `tokenEnvVar` (default: `ORCA_SHARE_UPLOAD_TOKEN`).

```json
{
  "defaultPublisher": "http-upload",
  "defaultMode": "clean",
  "publishers": {
    "http-upload": {
      "uploadUrl": "https://share-upload.example.com/api/shares",
      "baseUrl": "https://share.example.com",
      "tokenEnvVar": "ORCA_SHARE_UPLOAD_TOKEN"
    }
  }
}
```

## Paired Remote Sources (`remoteSources`)

If you view a paired remote machine's Orca session from your local Orca UI, configure `remoteSources` in `~/.orca/session-share.json` keyed by `runtime:<id>` (matching `executionHostId` in `profile-state.db`). When a session ID is absent locally, `preview` and `publish` automatically resolve the paired host and stream a sanitized bundle over SSH without installing the skill remotely (or pass `--source <name|runtime:id>` explicitly to `list` / `preview` / `publish`):

```json
{
  "remoteSources": {
    "runtime:<environment-id>": {
      "name": "Remote Mac",
      "sshHost": "<remote-ip-or-host>",
      "sshUser": "<remote-user>",
      "sshPort": 22,
      "identityFile": "~/.ssh/<private-key>",
      "python": "python3",
      "userDataDir": "~/Library/Application Support/orca"
    }
  }
}
```

## Homepage Configuration (`homepage`)

Configure an optional `homepage` section in `~/.orca/session-share.json` for `preview-home` and `publish-home`. `publish-home` requires a publisher with atomic `_site/` directory swap support (`ssh-static` or `local-preview`); `http-upload` and `orca-artifacts` are rejected before writing any files. Both `preview-home --out <dir>` and `publish-home` deploy `index.html`, `styles.css`, `app.js`, and subsetted `assets/` into `<root>/_site/`, isolated from sibling `/<slug>/` share directories.

Unlisted shares are never exposed automatically. Only slugs explicitly listed in `featuredSlugs` (and still `active` in `~/.orca/session-share-ledger.json`) or entries in `featuredItems` appear under the homepage demo section:

```json
{
  "homepage": {
    "defaultStyle": "mira",
    "siteTitle": "Session Share",
    "repoUrl": "https://github.com/BAIMOoo/skills",
    "featuredSlugs": [
      "ExampleSlug1234",
      {
        "slug": "ExampleSlug5678",
        "title": "Optional Custom Title",
        "summary": "Optional one-line summary for visitors."
      }
    ],
    "featuredItems": [
      {
        "title": "Manual Featured Demo",
        "url": "/ExampleSlug9012/",
        "summary": "Optional summary text.",
        "meta": "T3 Code · 纯净阅读 · 6 轮对话"
      }
    ]
  }
}
```

- Missing or `revoked` entries in `featuredSlugs` are skipped with a warning (pass `--strict` to fail instead).
- Because the homepage is static, revoking a featured share removes `/<slug>/` immediately, while the deployed homepage keeps its previously rendered card until you run `publish-home` again.
- `featuredItems` URLs must use `https://` / `http://` with a valid hostname or root-relative `/...` paths; unsafe schemes (`javascript:`, `vbscript:`, `data:`, `file:`) and protocol-relative `//...` URLs are rejected.
