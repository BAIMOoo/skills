# Self-Hosting with SSH + Caddy

This guide sets up a zero-backend static hosting target on any Linux server running Caddy (v2.6+ or newer).

## 1. Prepare Static Root on the Server

Create a dedicated directory writable by your SSH deploy account and readable by the `caddy` service user:

```bash
sudo mkdir -p /srv/orcashare
sudo chown <deploy_user>:caddy /srv/orcashare
sudo chmod 0750 /srv/orcashare

printf 'User-agent: *\nDisallow: /\n' | sudo tee /srv/orcashare/robots.txt >/dev/null
sudo chown <deploy_user>:caddy /srv/orcashare/robots.txt
sudo chmod 0644 /srv/orcashare/robots.txt
```

Verify Caddy can read files under `/srv/orcashare`:

```bash
sudo -u caddy test -r /srv/orcashare/robots.txt && echo OK
```

## 2. Configure Caddy Site Block

Save a dedicated Caddy drop-in (e.g. `/etc/caddy/orcashare.caddy`) and import it from `/etc/caddy/Caddyfile`:

```caddyfile
share.example.com {
	encode zstd gzip

	@root path /
	handle @root {
		header X-Robots-Tag "noindex, nofollow, noarchive"
		respond "Not Found" 404
	}

	@robots path /robots.txt
	handle @robots {
		root * /srv/orcashare
		header Content-Type "text/plain; charset=utf-8"
		file_server
	}

	@visuals path_regexp ^/[A-Za-z0-9_-]{12,64}/visuals/[^/]+\.html$
	handle @visuals {
		root * /srv/orcashare
		header X-Robots-Tag "noindex, nofollow, noarchive"
		header X-Content-Type-Options "nosniff"
		header Referrer-Policy "no-referrer"
		header Content-Security-Policy "default-src 'none'; script-src 'unsafe-inline' https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com https://esm.sh; style-src 'unsafe-inline' https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com https://fonts.googleapis.com; font-src https://fonts.gstatic.com data:; img-src 'self' data: blob:; connect-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'"
		file_server
	}

	@share_slug path_regexp ^/[A-Za-z0-9_-]{12,64}(/.*)?$
	handle @share_slug {
		root * /srv/orcashare
		header X-Robots-Tag "noindex, nofollow, noarchive"
		header X-Content-Type-Options "nosniff"
		header Referrer-Policy "no-referrer"
		header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=()"
		header Content-Security-Policy "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: https:; frame-src 'self'; font-src 'self' data:; connect-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'"
		file_server
	}

	handle {
		header X-Robots-Tag "noindex, nofollow, noarchive"
		respond "Not Found" 404
	}
}
```

Validate and reload Caddy:

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Make sure DNS `A`/`AAAA` records for `share.example.com` point to the server so ACME can issue HTTPS certificates automatically.

## 3. Configure `~/.orca/session-share.json`

Use `init-config` (or write JSON directly):

```bash
python3 scripts/share_session.py init-config \
  --default-publisher ssh-static \
  --default-mode clean \
  --ssh-host <server-ip-or-host> \
  --ssh-user <deploy_user> \
  --ssh-port 22 \
  --ssh-key ~/.ssh/<key_file> \
  --ssh-remote-dir /srv/orcashare \
  --base-url https://share.example.com
```
