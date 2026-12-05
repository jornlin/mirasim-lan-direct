# Compatibility

## Tested against

| App build | Platform | Result |
|---|---|---|
| 0.0.871 | macOS (arm64) | patched; renderer payload 0.0.873 patched and integrity re-hashed |
| 0.0.850 | macOS (arm64) | patched; hybrid gateway helper rewrite verified |
| 0.0.828 | macOS (arm64) | patched; direct/hybrid and member hybrid (g2 host verifier) verified |
| 0.0.827 | macOS (arm64) | patched, direct LAN verified |
| 0.0.824 | macOS host | pair/CSP/transport verified |
| 0.0.824 | Windows | not yet verified on a real Windows machine |

Member mode additionally uses the host verifier in
`scripts/host-g2-auth.py`. It is shape-based on the host's `Flo` enrollment
branch; a host app update replaces it, so re-apply after updating. Existing
`via=known` member devices keep working until then, but new enrollments fail.

The client patcher is shape-based, so minor builds should keep working. The two
shapes it relies on are:

1. the cloud-target function:
   `const <v>=<p>.gatewayUrl??"";return{mode:"remote",host:""`
2. the renderer CSP's `connect-src` / `img-src` / `media-src` / `object-src` /
   `frame-src` directives in the renderer `index.html`.

If either disappears, `mld patch` fails before writing anything. The old patch
or the relay keeps working.

## Renderer payloads (0.0.87x+)

Since build 0.0.87x the shell does not render from `app.asar`. It downloads a
payload into `~/.mirasim/app/<version>/` and loads `renderer/index.html` from
there; `~/.mirasim/app/state.json` (`good` / `pending`) selects the payload.
Patching only `app.asar` therefore has no visible effect.

`mld patch` patches both: `app.asar` (kept as the no-payload fallback) and
every installed payload that lacks the current marker. Each rewritten payload
file is re-hashed and re-sized in `renderer/integrity.json`, because the shell
verifies that manifest (`installVerify`) and the updater can repair a payload
it considers damaged. The pristine payload files are backed up before the
first patch, so `--force` can rebuild and `mld restore` can put them back.

The autopatch agent re-patches a newly downloaded payload on its next run
(at most `intervalSeconds` later), then restarts the app so the new renderer
loads.

## Finding a new shape

After an app update that breaks patching, search the installed archive:

```sh
python3 - <<'PY'
import sys
sys.path.insert(0, "src")
from mld import asar
a = asar.load("/Applications/Mirasim.app/Contents/Resources/app.asar")
for p, d in a.contents.items():
    if p.endswith(".js") and b"gatewayUrl??" in d:
        i = d.find(b"gatewayUrl??")
        print(p, d[max(0, i - 120):i + 160].decode("utf-8", "replace"))
PY
```

Open an issue with the app version and the printed snippet (redact any tokens).

## Platform notes

- macOS: the app remains vendor-signed at the Mach-O level; only the resource
  seal is invalid. `spctl` still accepts it. TCC permissions are tied to the
  executable signature and are unaffected.
- Windows: Authenticode signs the executable, not `app.asar`; no re-signing is
  needed.
- Linux: the desktop app ships as AppImage/deb. Point `--app` at the install
  root containing `resources/app.asar`. Automatic re-patching is not generated
  by `mld agent install` on Linux; use the systemd user timer in
  `scripts/linux/`.