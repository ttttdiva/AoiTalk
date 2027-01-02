// 素材にない目の絵: 目標画像から切り出した笑い目のまつげと「きらきら」の瞳。

/** テクスチャ内の配置 (モデル座標の大きさ)。x, y はモデル上の置き場所。star は虹彩パーツと同じ枠。 */
export const CELLS = {
  joyL: { x: 826, y: 436, w: 136, h: 68, u: 0, v: 0 },
  joyR: { x: 1024, y: 436, w: 136, h: 68, u: 140, v: 0 },
  starL: { x: 871, y: 434, w: 70, h: 77, u: 280, v: 0 },
  starR: { x: 1047, y: 427, w: 72, h: 77, u: 354, v: 0 },
};
export const SHEET = [428, 80];

/** 4 つの角をもつ星。 */
export function star4(c, x, y, r, pinch = 0.16) {
  c.beginPath();
  c.moveTo(x, y - r);
  for (let i = 1; i <= 4; i++) {
    const a = (i * Math.PI) / 2, m = a - Math.PI / 4;
    c.quadraticCurveTo(x + Math.sin(m) * r * pinch, y - Math.cos(m) * r * pinch, x + Math.sin(a) * r, y - Math.cos(a) * r);
  }
  c.closePath();
}

/**
 * smile: model/smile.webp (tools/build_smile.py が joyL, joyR の順に 4 倍で並べた絵)
 * sparkle: model/sparkle.webp (tools/build_sparkle.py が starL, starR の順に 6 倍で並べた絵)
 */
export function drawEyeArt(smile, sparkle, scale = 4) {
  const cv = document.createElement("canvas");
  cv.width = SHEET[0] * scale;
  cv.height = SHEET[1] * scale;
  const c = cv.getContext("2d");
  c.imageSmoothingQuality = "high";
  const strip = (img, names, k) => {
    let x = 0;
    for (const n of names) {
      const { u, v, w, h } = CELLS[n];
      c.drawImage(img, x * k, 0, w * k, h * k, u * scale, v * scale, w * scale, h * scale);
      x += w;
    }
  };
  strip(smile, ["joyL", "joyR"], 4);
  strip(sparkle, ["starL", "starR"], 6);
  return cv;
}
