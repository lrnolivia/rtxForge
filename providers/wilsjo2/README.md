# Wilsjo2 OptiScaler NR candidate

The official standard v0.10.3.3 package is pinned by the upstream release SHA-256 and source commit in `providers/lock.json`. Source and GPL-3.0 license: https://github.com/wilsjo2/OptiScaler-DLSSNR-PreSR-Multipass/tree/aec18be1302b45eff6f9de33b04af5935b50c2f8 . The app downloads the original upstream archive only for the selected recipe; it does not redistribute the package or the separate NVIDIA NR model. The archive carries the upstream kernel/weight sets; their independent redistribution rights are not asserted.

The standard package does not include the optional RTX 40 MFG build. Universal MFG remains a separate component; the exact v3 plugin ABI has been checked at source and the combined recipe is experimental. The Skynizz panel protocol is not a Wilsjo2 API. Do not assert live control support or runtime performance until tested with the actual provider.

Archive validation normalizes separators only in this pinned adapter, refuses unsafe paths and unadvertised native NVIDIA runtime binaries, excludes setup scripts, and leaves large files on disk during the reviewed plan.

## Experimental combined recipe

The pinned source at aec18be1302b45eff6f9de33b04af5935b50c2f8 declares OptiScaler plugin API v3. The `OptiPluginApi` C structure is token-identical to the Universal MFG 1.8.2 header at 1f02ce2b23b32855deae0174b1b5995e3531b483 (ignoring comments and whitespace). Header SHA-256: Wilsjo2 e6bad1c8e135ad08a9b01f29a6015268e53e8a62f6f38dc325543c662a76c2a5; Universal 686584d23fab15a93434b465cf8d0767e4807f9ede71bba7a6bf4c1100f5b331. The host calls `OptiPluginInit` and implements RegisterProvider/RegisterTab. This is source compatibility, **not** a runtime or performance claim. Use the exact Universal 1.8.2 ASI component, DLSSG input and output, no NVIDIA FG replacement, no second proxy. Source: https://github.com/dashdogy/MFG-Unlocker/blob/1f02ce2b23b32855deae0174b1b5995e3531b483/docs/optiscaler.md. The E-Day XeSS input opt-out follows the upstream reporter workaround at https://github.com/wilsjo2/OptiScaler-DLSSNR-PreSR-Multipass/issues/159.
