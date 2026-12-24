// The small mark of a sport (WP17, docs/sports/README.md#rules-for-every-sport), shown beside a session only when
// several sports are in use (web/views/sports-common.js sportMark). One 16 x 16 line drawing per sport, in the text's
// colour; a sport without one shows its name's first letter.

const svg = (body) => `<svg viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;

const GLYPHS = {
  // a runner: head, body, the two legs and the arms
  run: svg('<circle cx="10.3" cy="2.8" r="1.5" fill="currentColor" stroke="none"/><path d="M9 5.4 7 9.4l3 2.2-.8 3.4M7 9.4l-2 2.8-3 .2M9 5.4 5.8 6 4.4 8.2M9 5.4l1.6 3 2.9.1"/>'),
  // a dumbbell
  strength: svg('<path d="M5 8h6M4.2 4.2v7.6M11.8 4.2v7.6M1.6 6v4M14.4 6v4"/>'),
  bike: svg('<circle cx="3.6" cy="11" r="2.7"/><circle cx="12.4" cy="11" r="2.7"/><path d="m3.6 11 2.8-5h4.2l1.8 5M6.4 6l2 5h-4.8M9.4 3.8h1.8"/>'),
  swim: svg('<circle cx="11.2" cy="5" r="1.6" fill="currentColor" stroke="none"/><path d="m3 9 3.6-3.6 3 2.4M1.5 12q1.6-1.4 3.2 0t3.2 0 3.2 0 3.4 0"/>'),
};

/** The drawing of a sport's mark, or null. */
export const sportGlyph = (key) => GLYPHS[key] || null;
