# Vendored libraries

Pinned third-party files served by the app from `web/vendor/`. Nothing is loaded from a CDN at runtime ([architecture](../../docs/architecture.md#the-front-end)): each file was downloaded once, checked, and committed here. Update a library only on purpose, with a new folder name, a new entry below and the old folder removed.

| Library | Version | Files | Licence |
|---|---|---|---|
| FullCalendar Standard Bundle | 6.1.20 (exact) | `fullcalendar-6.1.20/index.global.min.js`, `fullcalendar-6.1.20/LICENSE.md` | MIT |

## FullCalendar 6.1.20

- **What:** the "standard" bundle (core + daygrid + timegrid + list + multimonth + interaction), as one self-contained script that defines the global `FullCalendar` and injects its own CSS. No premium plugins.
- **Source:** the official npm package [`fullcalendar@6.1.20`](https://www.npmjs.com/package/fullcalendar/v/6.1.20) (published Dec 23, 2025), downloaded through jsDelivr:
  - `https://cdn.jsdelivr.net/npm/fullcalendar@6.1.20/index.global.min.js`
  - `https://cdn.jsdelivr.net/npm/fullcalendar@6.1.20/LICENSE.md`
- **Checked (Oct 28, 2026):** the npm tarball `https://registry.npmjs.org/fullcalendar/-/fullcalendar-6.1.20.tgz` matches the registry's `dist.integrity` (sha512) and `dist.shasum`, and both files downloaded from jsDelivr are byte-identical to `package/index.global.min.js` and `package/LICENSE.md` inside it. The file starts with the banner `FullCalendar Standard Bundle v6.1.20`.
- **sha256:**
  - `index.global.min.js` (283 987 bytes): `b101204ba23e14478e957e284d58bba96fc7311021d0eeaf89fa5e65720c46c8`
  - `LICENSE.md` (1 066 bytes): `4c0b0dae26c99e3b11be70b990a703be4deb75e21884104582e0e217786d3209`
- **Licence:** MIT, Copyright (c) 2021 Adam Shaw (`fullcalendar-6.1.20/LICENSE.md`).
- **Why 6.1 and not 7:** FullCalendar 7 (June 2026) ships as ES modules that import `preact` and `@full-ui/headless-calendar` by bare name, which needs a bundler or an import map of several more vendored packages. The 6.1 line is still maintained (npm dist-tag `legacy`; 6.1.20 is a mature release, two later patch releases exist) and its standard bundle is a single file with no runtime dependency. Moving to 7 later only touches `web/views/calendar.js`.
- **Loaded by:** `web/views/calendar.js` (on demand, with `components/dom.js` `loadScript`). The only URLs inside the file are the SVG namespace `http://www.w3.org/2000/svg` and a documentation link in its banner comment; it makes no network request (checked by `tests/test_web_static.py` and the end-to-end test).
