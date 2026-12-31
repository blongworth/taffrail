# Vendored map assets

Served at `/vendor/` so the map needs no CDN; with a local `basemap.pmtiles`
(see README "Offline basemap") it works with no internet at all.

| Path | Source | Version | License |
|------|--------|---------|---------|
| `maplibre-gl.mjs`, `maplibre-gl-worker.mjs`, `maplibre-gl.css` | npm `maplibre-gl`, `dist/` | 6.23.1 | BSD-3-Clause |
| `pmtiles.js` | npm `pmtiles`, `dist/pmtiles.js` | 4.5.0 | BSD-3-Clause (`licenses/pmtiles-LICENSE.txt`) |
| `protomaps-basemaps.js` | npm `@protomaps/basemaps`, `dist/basemaps.js` | 5.7.2 | BSD-3-Clause (`licenses/protomaps-basemaps-LICENSE.md`) |
| `sprites/light*`, `sprites/dark*` | github `protomaps/basemaps-assets` `sprites/v4/` | main, 2026-11-22 (dark: 2026-12-24) | MIT, derived from [tangrams/icons](https://github.com/tangrams/icons/blob/master/LICENSE.md) |
| `fonts/<fontstack>/<range>.pbf` | github `protomaps/basemaps-assets` `fonts/` | main, 2026-11-22 | SIL OFL 1.1 (`licenses/noto-sans-OFL.txt`) |

Source-map comments were stripped from the JS bundles (the maps aren't vendored).
MapLibre is ES modules only since v6: `index.html` imports `maplibre-gl.mjs`, which
loads `maplibre-gl-worker.mjs` from the same directory, so update them together.

Only the glyph ranges a Latin-script map needs are vendored: 0-255 (Latin-1,
incl. `°`), 256-511 (Latin Extended), 8192-8447 (punctuation such as `–` and
`’`). Labels in other scripts render without those glyphs. To add a range,
copy `fonts/<fontstack>/<range>.pbf` from basemaps-assets.

Basemap tile data (not vendored; built per deployment) is © OpenStreetMap
contributors (ODbL) and Natural Earth; see `licenses/protomaps-data-LICENSE.md`.
