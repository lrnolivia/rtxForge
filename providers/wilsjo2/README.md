# Wilsjo2 OptiScaler NR candidate

The official standard v0.10.3.3 package is pinned by the upstream release SHA-256 and source commit in `providers/lock.json`. Source and GPL-3.0 license: https://github.com/wilsjo2/OptiScaler-DLSSNR-PreSR-Multipass/tree/aec18be1302b45eff6f9de33b04af5935b50c2f8 . The app downloads the original upstream archive only for the selected recipe; it does not redistribute the package or the separate NVIDIA NR model. The archive carries the upstream kernel/weight sets; their independent redistribution rights are not asserted.

The standard package does not include the optional RTX 40 MFG build. Universal MFG remains a separate component; compatibility must be confirmed before enabling the combined route. The Skynizz panel protocol is not a Wilsjo2 API. Do not assert live control support or runtime performance until tested with the actual provider.

Archive validation normalizes separators only in this pinned adapter, refuses unsafe paths and unadvertised native NVIDIA runtime binaries, excludes setup scripts, and leaves large files on disk during the reviewed plan.
