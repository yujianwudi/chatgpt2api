# 0004: Real-CUGAN image enlargement

Status: pending-verification

- Owner: Image enlargement service
- Created: 2026-12-03
- Updated: 2026-12-03
- Related ADRs: 0001, 0002, 0003

## Problem and user outcome

The interpolation engines resize Image Assets without reconstructing raster
detail. Offer the five locally evaluated Real-CUGAN models-se 2× profiles in
the existing settings, without replacing the operator's selected engine. An
explicit request size selects the delivery canvas; the fit setting determines
whether to pad or crop.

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

- Each Real-CUGAN profile persists through the current settings interface
  and is shown with its model multiplier in the console.
- Each profile loads its matching weights for the 2× inference pass. If those
  weights are unavailable, the Call Record identifies the fallback.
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

The five-profile change passed 204 isolated Python tests and 21 subtests,
including native CPU inference, output formats, orientation, transparency, and
fallback. The PostgreSQL maintenance case requires a dedicated database. The
console production build passed. Edge verified the five choices and saved and
reloaded level 2 in isolated SQLite at 1440 × 1000 and 390 × 844. Operator
acceptance remains separate from these automated checks.

Select Sharp or Pillow in the existing setting to roll back the engine choice.
See the [backend map](../maps/backend-map.md) and the
[deployment guide](../deployment.md) for runtime details.
