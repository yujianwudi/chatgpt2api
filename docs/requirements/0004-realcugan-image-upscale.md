# 0004: Real-CUGAN image enlargement

Status: pending-verification

- Owner: Image enlargement service
- Created: 2026-12-03
- Updated: 2026-12-03
- Related ADRs: 0001, 0002, 0003

## Problem and user outcome

The interpolation engines resize Image Assets without reconstructing raster
detail. Offer the locally evaluated Real-CUGAN models-se 2× conservative and
mild denoising profiles in the existing settings. An explicit request size
selects the delivery canvas and the fit setting determines whether to pad or crop.

## Scope and ownership

| Concern | Owner | Interface |
| --- | --- | --- |
| Engine choice | SettingsManagementService | Existing `image_upscale_engine` setting and field options |
| Image processing | Image enlargement service | Existing `upscale_image_if_needed` bytes and diagnostics |
| User-facing diagnostics | Call Record projection | Existing image enlargement field |
| Application lifecycle and publication of Image Assets | Image Task and ImageStorageService | Existing entry points |

The operator supplies the native executable and matching model files. The
renderer uses temporary input and output files and shares the existing request
deadline and image limits. The existing settings revision and storage handle
engine selection. This extension uses existing lifecycle and persistence
owners, so an ADR is unnecessary.

## Acceptance criteria and verification

- Either Real-CUGAN profile persists through the current settings interface
  and is shown with its model multiplier in the console.
- Mild denoising loads its own weights and runs in the 2× inference pass. If
  those weights are unavailable, the Call Record identifies the fallback.
- Successful processing returns the requested canvas with the existing
  PNG/JPEG/WebP, transparency, EXIF orientation and fit behavior.
- One Real-CUGAN worker runs per application process. Busy or unavailable AI
  processing can use the available interpolation workers within the same
  deadline. If the budget runs out the original image is delivered.
- Call Records identify the actual engine and fallback reason. Existing public
  response filtering continues to cover the diagnostic.
- Verify via settings contract, existing image regressions, a native-model
  smoke test and the console build. Record any platform checks still pending.

## Verification state

The isolated Python suite passed 180 tests and 21 subtests. The PostgreSQL
maintenance case requires a dedicated database. Native smoke tests covered CPU
inference for both profiles on Windows and WSL. The conservative profile also
delivered a 2160 × 4560 PNG on the local GPU. The console production build passed.
Edge verified both choices and saved and reloaded mild denoising in isolated
SQLite at 1440 × 1000 and 390 × 844.
The target container and operator acceptance remain to be verified.

Select Sharp or Pillow in the existing setting to roll back the engine choice.
See the [backend map](../maps/backend-map.md) and the
[deployment guide](../deployment.md) for runtime details.
