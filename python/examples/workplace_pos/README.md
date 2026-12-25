# Workplace POS (prod-shaped)

| Feature | |
|---------|--|
| Caps | `require_cap=True` |
| CSRF | `require_channel_header=True` |
| Membership | `issue_mesh_membership` (RTC + workplace tickets) |
| Surfaces | `wp.control` · `wp.dispatch` · scanner event |
| Money | `Quantity.from_store` |
| Audit | `GET /api/audit` |
| Redis | set `REDIS_URL` |
| Login | none: a demo. With `UX_CHANNEL_ENV=production` every button and `/api` route answers 401 until you add yours |

```bash
PYTHONPATH=src uvicorn examples.workplace_pos.app:app --port 8080
```

Docs: [THREE_SURFACES.md](../../docs/workplace/THREE_SURFACES.md) · [FREEZE_0.1.md](../../docs/start/FREEZE_0.1.md)
