// What the maps of the plan have in common: Web Mercator, SVG and the background tiles.
const RAD = Math.PI / 180, SVG = 'http://www.w3.org/2000/svg';
export const JAPAN = [20, 122, 46, 154];  // south, west, north, east: where the tiles exist
export const xOf = (lon, z) => (lon + 180) / 360 * 256 * 2 ** z;
export const yOf = (lat, z) => { const s = Math.sin(lat * RAD); return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256 * 2 ** z; };
export const lonOf = (x, z) => x / 256 / 2 ** z * 360 - 180;
export const latOf = (y, z) => Math.atan(Math.sinh(Math.PI * (1 - 2 * y / 256 / 2 ** z))) / RAD;
export const km = (a, b) => 12742 * Math.asin(Math.sqrt(Math.min(1, Math.sin((b.lat - a.lat) * RAD / 2) ** 2 + Math.cos(a.lat * RAD) * Math.cos(b.lat * RAD) * Math.sin((b.lon - a.lon) * RAD / 2) ** 2)));

export function draw(tag, props, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

/* The background of a w by h map whose left upper corner is ox, oy at zoom z, which need not be whole.
   kept: a Map of the tiles made before, so that moving the map does not load them again. */
export function tiles(z, ox, oy, w, h, kept = new Map()) {
  const level = Math.round(z), size = 256 * 2 ** (z - level), out = [];
  for (let ty = Math.max(Math.floor(oy / size), Math.floor(yOf(JAPAN[2], level) / 256)); ty <= Math.min((oy + h) / size, yOf(JAPAN[0], level) / 256); ty++) {
    for (let tx = Math.max(Math.floor(ox / size), Math.floor(xOf(JAPAN[1], level) / 256)); tx <= Math.min((ox + w) / size, xOf(JAPAN[3], level) / 256); tx++) {
      const href = `/api/tile/${level}/${tx}/${ty}`, image = kept.get(href) || draw('image', {href});
      for (const [key, value] of Object.entries({x: tx * size - ox, y: ty * size - oy, width: size + 0.5, height: size + 0.5})) image.setAttribute(key, value);
      kept.set(href, image);
      out.push(image);
    }
  }
  return out;
}
