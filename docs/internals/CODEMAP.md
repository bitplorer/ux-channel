# Code map: `codemap/`

> **Diátaxis:** explanation · **Layer:** ux-channel
> Map: [../INDEX.md](../INDEX.md). Where truth lives, by package and stratum: [implementation-map.md](implementation-map.md).

[`codemap/`](codemap/index.json) is generated from the Python source: `index.json` for the
whole, and one small file per module (`modules/`) and per script (`assets/`). CI fails when
it is stale. Rust is not in it.

| Question | Where |
|----------|-------|
| Which module owns what? | `index.json` → `domain.owns`; one line per module in `modules/<module>.json` → `doc` |
| What is public? | `index.json` → `public_api`; `modules/<module>.json` → `public`, `symbols` with signatures. What is frozen: [PUBLIC_API_FREEZE.md](../../PUBLIC_API_FREEZE.md) |
| Who imports whom? | `modules/<module>.json` → `imports_internal`, `imported_by`; per package `index.json` → `layer_graph` |
| Where does an HTTP or WebSocket route enter? | `index.json` → `entry_points.routes`. The FastAPI routes stand without the mount path |
| Where does a browser file enter? | `assets/<file>.json` → `referenced_by`: the modules that name it |
| Which names of cek-runtime and ux-dom do we use? | [domain.toml](domain.toml) → `depends_on` |

## The one command

```bash
python scripts/codemap.py --write-changed
```

Run it when you change code and commit the result with the code. It needs Python only.
CI runs `python scripts/codemap.py --check`.

**A merge conflict in `docs/internals/codemap/`:** do not merge by hand. Resolve all other
files first, take either side of this folder, then run the command:

```bash
git checkout --ours docs/internals/codemap
python scripts/codemap.py --write-changed
git add docs/internals/codemap
```

## What is written by hand

| File | Content |
|------|---------|
| [domain.toml](domain.toml) | What ux-channel owns, what it does not, and each name it uses of our other libraries. A new one fails `--check` until it stands there |
| `[tool.codemap]` in [python/pyproject.toml](../../python/pyproject.toml) | The packages, and one layer per package |

[`scripts/codemap.py`](../../scripts/codemap.py) is the file of ux-dom, byte for byte. Change it
there. All fields and options: ux-dom's
[CODEMAP.md](https://github.com/bitplorer/ux-dom/blob/main/docs/internals/CODEMAP.md).
