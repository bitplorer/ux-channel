<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# File-based regions (opt-in shell)

**Core unchanged:** Intent door, `@ch.on`, hand-mounted `Region`, bridges.

**Opt-in:** discover a package of Region modules.

```python
ChannelConfig.development(secret="...", regions="app.regions")
```

A `Channel` loads the package: `Channel.boot(app, config=...)`, or `Channel(registry)` next to a
`mount_channel`. An app without one does not start.

```bash
uxchannel region add pay/desk --recipe payment
uxchannel region list
```

```python
ag.tools_for(region="pay.desk", role="cashier")
ch.inspect("pay.desk", role="cashier")  # dev; prod off by default
```

Principles: one door · path defaults uid · freeze `uid =` when public · `ax=False` for pure UI.
