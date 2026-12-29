- The compile cache of `ux_channel_ux_dom` (`inject_uids_cached`, `batch_inject`, `CompileCache`) keeps only
  uids. The tree, its texts and its attribute values are always those of the call. **Breaking:**
  `CompileCache.get` and `put` are gone, `inject` does both (#440).
