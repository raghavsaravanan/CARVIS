// Line icons, drawn here to match Figma's (24-unit grid, 1.6 stroke, round caps and joins, no fill). They are built
// with createElementNS from the path data below, never parsed from markup, so the page's strict policy holds.
// Every icon is decorative (aria-hidden): the text beside it carries the meaning.

const SVG = "http://www.w3.org/2000/svg";

/** Each icon is a list of shapes: a string is a path's `d`; an object is `{circle: [cx, cy, r]}` or `{rect: [...]}`. */
export const ICONS = Object.freeze({
  overview: ["M4 13a8 8 0 0 1 16 0", "M12 13l4-4", { circle: [12, 13, 1.4] }, "M4 18h16"],
  jobs: ["M14.7 6.3a4 4 0 0 0-5.4 5.2L4 16.8V20h3.2l5.3-5.3a4 4 0 0 0 5.2-5.4l-2.6 2.6-2.4-.5-.5-2.4z"],
  team: [{ circle: [9, 8, 3.2] }, "M3 19.5c.6-3.3 3-5.2 6-5.2s5.4 1.9 6 5.2", "M15.5 5a3 3 0 0 1 0 6", "M17.5 14.6c2 .6 3.2 2.3 3.5 4.9"],
  integrations: ["M9 3v4", "M15 3v4", "M6 7h12v3a6 6 0 0 1-12 0z", "M12 16v5"],
  settings: [{ circle: [12, 12, 3] },
    "M19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-2.7 1.1V21a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-2.7-1.1l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1A1.6 1.6 0 0 0 3.6 14H3a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.1-2.7l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1A1.6 1.6 0 0 0 10 3.6V3a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 2.7 1.1l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0 1.1 2.7h.4a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5 1.3z"],
  arrowRight: ["M5 12h14", "M13 6l6 6-6 6"],
  arrowLeft: ["M19 12H5", "M11 6l-6 6 6 6"],
  chevronRight: ["M9 6l6 6-6 6"],
  check: ["M5 12.5l4.5 4.5L19 7.5"],
  checkCircle: [{ circle: [12, 12, 9] }, "M8 12.3l2.7 2.7L16 9.7"],
  alert: [{ circle: [12, 12, 9] }, "M12 7.5v5.5", "M12 16.4v.1"],
  copy: [{ rect: [8.5, 8.5, 12, 12, 2.5] }, "M15.5 8.5V6A2.5 2.5 0 0 0 13 3.5H6A2.5 2.5 0 0 0 3.5 6v7A2.5 2.5 0 0 0 6 15.5h2.5"],
  phone: [{ rect: [6.5, 2.5, 11, 19, 2.8] }, "M10.5 18.5h3"],
  mail: [{ rect: [3, 5, 18, 14, 2.5] }, "M3.5 6.5L12 13l8.5-6.5"],
  car: ["M5 16.5V12l1.8-4.6A2 2 0 0 1 8.7 6h6.6a2 2 0 0 1 1.9 1.4L19 12v4.5", "M3.5 12h17v4.5h-17z",
    { circle: [7.5, 16.5, 1.8] }, { circle: [16.5, 16.5, 1.8] }],
  user: [{ circle: [12, 8, 3.5] }, "M5 20c.8-3.6 3.5-5.6 7-5.6s6.2 2 7 5.6"],
  signOut: ["M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3", "M10 16l-4-4 4-4", "M6 12h10"],
  shop: ["M4 9.5L5.5 4h13L20 9.5", "M4 9.5a2.7 2.7 0 0 0 5.3 0 2.7 2.7 0 0 0 5.4 0 2.7 2.7 0 0 0 5.3 0", "M5.5 12v8h13v-8", "M10 20v-4.5h4V20"],
  wifiOff: ["M3 3l18 18", "M8.5 16.4a5 5 0 0 1 7 0", "M5 12.9a10 10 0 0 1 5.2-2.7", "M19 12.9a10 10 0 0 0-2.4-1.7",
    "M2 9.3a15 15 0 0 1 4.3-2.6", "M22 9.3A15 15 0 0 0 11 5.1", "M12 20h.01"],
  lock: [{ rect: [5, 10.5, 14, 10, 2.5] }, "M8 10.5V7.5a4 4 0 0 1 8 0v3"],
  refresh: ["M20 11a8 8 0 0 0-14.3-4.3L4 8.5", "M4 4v4.5h4.5", "M4 13a8 8 0 0 0 14.3 4.3L20 15.5", "M20 20v-4.5h-4.5"],
  eye: ["M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z", { circle: [12, 12, 3] }],
  plus: ["M12 5v14", "M5 12h14"],
  x: ["M6 6l12 12", "M18 6L6 18"],
  clock: [{ circle: [12, 12, 9] }, "M12 7.5V12l3 2"],
  play: [{ circle: [12, 12, 9] }, "M10.2 8.8l5 3.2-5 3.2z"],
  flag: ["M5 21V4", "M5 4h11l-2 4 2 4H5"],
  mic: [{ rect: [9, 3, 6, 11, 3] }, "M5.5 11a6.5 6.5 0 0 0 13 0", "M12 17.5V21"],
  link: ["M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1 1", "M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"],
  database: ["M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z", "M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6", "M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"],
  book: ["M5 4.5A1.5 1.5 0 0 1 6.5 3H19v15H6.5A1.5 1.5 0 0 0 5 19.5z", "M5 19.5A1.5 1.5 0 0 0 6.5 21H19"],
  spark: ["M12 3v4", "M12 17v4", "M3 12h4", "M17 12h4", "M6 6l2.5 2.5", "M15.5 15.5L18 18", "M18 6l-2.5 2.5", "M8.5 15.5L6 18"],
  note: ["M5 4.5h14a2 2 0 0 1 2 2v8.5a2 2 0 0 1-2 2h-7.5L7 20.5V17H5a2 2 0 0 1-2-2V6.5a2 2 0 0 1 2-2z", "M7.5 9h9", "M7.5 12.5h6"],
  server: [{ rect: [3.5, 4, 17, 7, 2] }, { rect: [3.5, 13, 17, 7, 2] }, "M7.5 7.5h.01", "M7.5 16.5h.01", "M11.5 7.5h5", "M11.5 16.5h5"],
  scan: ["M4 8V6a2 2 0 0 1 2-2h2", "M16 4h2a2 2 0 0 1 2 2v2", "M20 16v2a2 2 0 0 1-2 2h-2", "M8 20H6a2 2 0 0 1-2-2v-2", "M7.5 12h9"],
  inbox: ["M3 13l2.6-7.2A2 2 0 0 1 7.5 4.5h9a2 2 0 0 1 1.9 1.3L21 13", "M3 13v5a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5h-5.5a3.5 3.5 0 0 1-7 0z"],
});

/** An icon as an <svg> element; `size` in CSS pixels. Unknown names draw nothing (an empty, hidden svg). */
export function icon(name, { size = 18, className = "icon" } = {}) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.6");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", className);
  for (const shape of ICONS[name] ?? []) {
    let node;
    if (typeof shape === "string") {
      node = document.createElementNS(SVG, "path");
      node.setAttribute("d", shape);
    } else if (shape.circle) {
      node = document.createElementNS(SVG, "circle");
      const [cx, cy, r] = shape.circle;
      node.setAttribute("cx", cx); node.setAttribute("cy", cy); node.setAttribute("r", r);
    } else if (shape.rect) {
      node = document.createElementNS(SVG, "rect");
      const [x, y, w, hgt, rx] = shape.rect;
      node.setAttribute("x", x); node.setAttribute("y", y); node.setAttribute("width", w); node.setAttribute("height", hgt);
      node.setAttribute("rx", rx);
    }
    if (node) svg.append(node);
  }
  return svg;
}
