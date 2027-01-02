// 表情・モーション・タッチ反応の定義。数値はすべて rig.js の DEFAULTS のパラメータ。

/** 表情: 書いていないものは静止時の値。 */
export const EXPRESSIONS = {
  normal: { label: "ふつう", p: {} },
  soft: { label: "ほほえみ", p: { eyeL: 0.93, eyeR: 0.93, lidLow: 0.7, lidTilt: -0.45, browLY: 0.45, browRY: 0.45, browLA: 3, browRA: 3, mouthForm: 1.35, mouthW: 1.08, cheek: 0.38, ear: 0.15, browAlpha: 0.5 } },
  smile: { label: "にっこり", p: { eyeL: 0, eyeR: 0, smileL: 1, smileR: 1, browLY: 0.5, browRY: 0.5, mouthOpen: 0.72, mouthForm: 1.1, mouthW: 1.08, mouthJoy: 1, cheek: 0.5, hatch: 0.2, ear: 0.4, browAlpha: 0.55 } },
  sparkle: { label: "きらきら", p: { eyeL: 1.12, eyeR: 1.12, eyeBig: 0.7, iris: 1.05, star: 1, browLY: 0.9, browRY: 0.9, browLA: 4, browRA: 4, mouthOpen: 0.6, mouthForm: 0.6, mouthOh: 1, cheek: 0.45, ear: 0.8, browAlpha: 0.6 } },
  surprise: { label: "驚き", p: { eyeL: 1.25, eyeR: 1.25, eyeBig: 1, iris: 0.86, browLY: 1.5, browRY: 1.5, mouthOpen: 0.62, mouthO: 1, mouthForm: 0, shrug: 0.4, ear: 1, browAlpha: 0.75 } },
  shy: { label: "照れ", p: { eyeL: 0.8, eyeR: 0.8, lidLow: 0.35, lidTilt: -0.7, eyeX: -0.45, eyeY: 0.35, browLA: 9, browRA: 9, browLY: 0.1, browRY: 0.1, mouthForm: 0.35, mouthWave: 0.85, mouthW: 0.8, cheek: 1, hatch: 0.85, flush: 0.7, shrug: 0.45, headZ: -3, headY: -4, ear: -0.4, browAlpha: 0.75 } },
  pout: { label: "むすっ", p: { eyeL: 0.76, eyeR: 0.76, lidTilt: 0.6, browLA: -11, browRA: -11, browLY: -0.55, browRY: -0.55, browIn: 0.5, mouthForm: -0.95, mouthW: 0.62, cheek: 0.3, ear: -0.3, browAlpha: 0.85 } },
  smirk: { label: "にやり", p: { eyeL: 0.72, eyeR: 0.8, lidLow: 0.5, lidTilt: 0.2, eyeX: 0.25, browLY: -0.25, browRY: 0.9, browLA: -4, browRA: -3, mouthForm: 1.3, mouthW: 0.98, mouthSkew: 1, mouthX: 2, cheek: 0.22, headZ: 4, headX: -4, ear: 0.25, browAlpha: 0.8 } },
  think: { label: "考え中", p: { eyeL: 1, eyeR: 1, lidTilt: -0.35, eyeX: 0.75, eyeY: -0.95, browLY: 0.1, browRY: 0.9, browLA: -5, browRA: 4, browIn: 0.3, mouthForm: -0.35, mouthW: 0.58, mouthX: 5, headZ: 5, headY: 3, headX: 4, ear: -0.15, browAlpha: 0.8 } },
  wink: { label: "ウインク", p: { eyeL: 0, smileL: 1, eyeR: 1.02, browLY: -0.2, browRY: 0.6, mouthOpen: 0.66, mouthForm: 1.15, mouthW: 1.02, mouthJoy: 1, cheek: 0.42, hatch: 0.2, headZ: 4, ear: 0.4, browAlpha: 0.6 } },
  sad: { label: "しょんぼり", p: { eyeL: 0.8, eyeR: 0.8, lidTilt: -1.15, lidLow: 0.15, eyeY: 0.45, browLA: 14, browRA: 14, browLY: -0.1, browRY: -0.1, browIn: 0.3, mouthForm: -0.75, mouthW: 0.72, headY: -7, shrug: 0.1, ear: -1, browAlpha: 0.85 } },
  panic: { label: "あせり", p: { eyeL: 1.08, eyeR: 1.08, eyeBig: 0.35, iris: 0.84, lidTilt: -0.55, eyeX: -0.35, browLA: 15, browRA: 15, browLY: 0.7, browRY: 0.7, browIn: 0.35, mouthOpen: 0.5, mouthForm: -0.7, mouthO: 0.25, mouthW: 0.95, cheek: 0.3, shrug: 0.45, headX: 2, ear: -0.5, browAlpha: 0.85 } },
};

/** 表情 (反応の表情も含む) に添える演出。 */
export const FACE_FX = { sparkle: "sparkle", surprise: "surprise", pout: "anger", glare: "anger", panic: "sweat", flustered: "sweat" };

/**
 * モーション: tracks は [秒, 加算値] の列。滑らかに補間して待機の動きに足す。
 * face: その間だけ使う表情 [開始秒, 終了秒, 名前]。
 */
export const MOTIONS = {
  nod: {
    label: "うなずく", len: 1.7, face: [[0.1, 1.5, "nodface"]],
    tracks: {
      headY: [[0, 0], [0.14, 4], [0.38, -19], [0.62, 3], [0.86, -14], [1.12, 1.5], [1.4, 0]],
      headTY: [[0, 0], [0.14, -3], [0.38, 13], [0.62, -2], [0.86, 9], [1.12, 0]],
      bow: [[0, 0], [0.42, 0.09], [0.66, 0], [0.9, 0.06], [1.2, 0]],
    },
    blink: [0.3],
  },
  shake: {
    label: "いやいや", len: 2.1, face: [[0.05, 1.8, "nope"]],
    tracks: {
      headX: [[0, 0], [0.18, 17], [0.48, -19], [0.78, 17], [1.08, -15], [1.38, 9], [1.7, 0]],
      headZ: [[0, 0], [0.18, 2.5], [0.48, -3], [0.78, 2.5], [1.08, -2], [1.4, 0]],
      yaw: [[0, 0], [0.24, 3], [0.54, -4], [0.84, 3], [1.14, -3], [1.6, 0]],
      headY: [[0, 0], [0.3, -4], [1.4, -4], [1.8, 0]],
    },
  },
  bow: {
    label: "お辞儀", len: 3.0, face: [[0, 0.7, "normal"], [0.55, 2.1, "bowface"], [2.1, 2.9, "smileSoft"]],
    tracks: {
      bow: [[0, 0], [0.18, -0.06], [0.85, 1.12], [1.55, 1.15], [2.3, -0.03], [2.7, 0]],
      headY: [[0, 0], [0.2, 3], [0.8, -27], [1.55, -28], [2.25, 3], [2.7, 0]],
      armL: [[0, 0], [0.85, -5], [1.55, -5], [2.4, 0]],
      armR: [[0, 0], [0.85, -5], [1.55, -5], [2.4, 0]],
      hip: [[0, 0], [0.85, -4], [1.6, -4], [2.4, 0]],
    },
    still: true,
  },
  wave: {
    label: "手をふる", len: 3.4, face: [[0.15, 3.0, "waveface"]],
    tracks: {
      raise: [[0, 0], [0.5, 1], [2.75, 1], [3.25, 0]],
      wave: [[0.45, 0], [0.7, 13], [0.98, -11], [1.26, 13], [1.54, -11], [1.82, 13], [2.1, -11], [2.38, 9], [2.7, 0]],
      waveHand: [[0.45, 0], [0.76, 12], [1.04, -10], [1.32, 12], [1.6, -10], [1.88, 12], [2.16, -10], [2.44, 7], [2.75, 0]],
      headZ: [[0, 0], [0.6, 5], [2.6, 5], [3.2, 0]],
      lean: [[0, 0], [0.6, -1.6], [2.6, -1.6], [3.2, 0]],
      hip: [[0, 0], [0.6, 12], [2.6, 12], [3.2, 0]],
      armL: [[0, 0], [0.6, 3], [2.6, 3], [3.2, 0]],
      // 切り替わる瞬間に合わせて、下ろした腕も持ち上げる
      armR: [[0, 0], [0.24, 22], [0.32, 24], [2.95, 24], [3.05, 18], [3.35, 0]],
      foreR: [[0, 0], [0.26, 62], [0.34, 66], [2.92, 66], [3.02, 48], [3.35, 0]],
    },
  },
  joy: {
    label: "よろこぶ", len: 2.7, face: [[0.05, 2.5, "smile"]],
    tracks: {
      squat: [[0, 0], [0.16, 0.8], [0.34, -0.1], [0.62, 0.05], [0.74, 0.75], [0.92, -0.1], [1.2, 0.05], [1.32, 0.8], [1.6, 0]],
      y: [[0.18, 0], [0.42, -120], [0.68, 0], [0.76, 0], [1.0, -105], [1.26, 0], [1.4, 0]],
      armL: [[0, 0], [0.16, -4], [0.42, 26], [0.7, 9], [1.0, 27], [1.3, 10], [1.8, 12], [2.4, 0]],
      armR: [[0, 0], [0.16, -4], [0.42, 26], [0.7, 9], [1.0, 27], [1.3, 10], [1.8, 12], [2.4, 0]],
      foreL: [[0, 0], [0.42, 20], [0.7, 6], [1.0, 22], [1.3, 8], [2.3, 0]],
      foreR: [[0, 0], [0.42, 20], [0.7, 6], [1.0, 22], [1.3, 8], [2.3, 0]],
      headY: [[0, 0], [0.16, -8], [0.42, 9], [0.7, -5], [1.0, 9], [1.3, -5], [1.7, 3], [2.4, 0]],
      headZ: [[0, 0], [1.35, 0], [1.6, 6], [1.95, -5], [2.3, 0]],
      shrug: [[0, 0], [0.4, 0.5], [2, 0.3], [2.5, 0]],
      ear: [[0, 0], [0.4, 0.8], [0.7, -0.3], [1, 0.8], [1.3, -0.3], [1.6, 0.6], [2.4, 0]],
    },
    petals: [0.42, 1.0],
  },
  surprise: {
    label: "びっくり", len: 2.2, face: [[0, 1.35, "surprise"], [1.35, 2.0, "relief"]],
    tracks: {
      y: [[0, 0], [0.05, 0], [0.17, -58], [0.32, 0]],
      squat: [[0, 0], [0.05, 0.3], [0.17, -0.2], [0.36, 0.45], [0.6, 0]],
      headY: [[0, 0], [0.14, 11], [0.5, 6], [1.2, 5], [1.6, -5], [2, 0]],
      headTY: [[0, 0], [0.14, -10], [0.5, -4], [1.4, 0]],
      bow: [[0, 0], [0.16, -0.16], [1.2, -0.09], [1.6, 0.04], [2, 0]],
      armL: [[0, 0], [0.17, 17], [0.5, 11], [1.3, 9], [1.8, 0]],
      armR: [[0, 0], [0.17, 17], [0.5, 11], [1.3, 9], [1.8, 0]],
      foreL: [[0, 0], [0.19, 24], [0.5, 15], [1.3, 12], [1.9, 0]],
      foreR: [[0, 0], [0.19, 24], [0.5, 15], [1.3, 12], [1.9, 0]],
      shrug: [[0, 0], [0.16, 1], [1.2, 0.6], [1.6, -0.2], [2, 0]],
      scale: [[0, 0], [0.18, -0.018], [1.3, -0.012], [1.9, 0]],
    },
  },
  dance: {
    label: "ゆらゆらダンス", len: 8, face: [[0.1, 3.3, "waveface"], [3.3, 6.5, "smile"], [6.5, 7.8, "smileSoft"]],
    // 1.6 秒でひと揺れ。腰 → 上体 → 頭 → 腕の順に少しずつ遅れて付いていく
    fn(e) {
      const p = (e * Math.PI * 2) / 1.6, ramp = (v) => v * v * (3 - 2 * v);
      const w = ramp(Math.min(1, Math.max(0, e / 0.8))) * ramp(Math.min(1, Math.max(0, (8 - e) / 1.1)));
      const s = (d) => Math.sin(p - d) * w, up = 0.5 - 0.5 * Math.cos(2 * p);
      return {
        hip: 44 * s(0), lean: -4.6 * s(0.25), yaw: 6 * s(0.3), headZ: 9 * s(0.75), headX: 7 * s(0.5), headY: (3 - 5 * up) * w,
        squat: 0.34 * (1 - up) * w, y: -10 * up * w, shrug: 0.18 * up * w, ear: 0.45 * s(1.2),
        armL: 13 * w + 11 * s(0.9), armR: 13 * w - 11 * s(0.9), foreL: 18 * w + 17 * s(1.4), foreR: 18 * w - 17 * s(1.4),
        handL: 9 * s(2), handR: -9 * s(2),
      };
    },
    petals: [0.8, 3.4, 5.6],
  },
  talk: {
    label: "おしゃべり", len: 4.2, face: [[0, 4, "talkface"]],
    tracks: {
      headZ: [[0, 0], [0.7, 4], [1.6, -3], [2.6, 4], [3.6, 0]],
      headY: [[0, 0], [0.4, -4], [0.8, 2], [1.5, -4], [2.0, 2], [2.8, -5], [3.3, 2], [3.9, 0]],
      headX: [[0, 0], [0.9, 6], [2.0, -6], [3.0, 4], [3.9, 0]],
      armL: [[0, 0], [0.8, 6], [1.8, 1], [2.8, 7], [3.9, 0]],
      armR: [[0, 0], [0.8, 3], [1.8, 7], [2.8, 2], [3.9, 0]],
      foreR: [[0, 0], [1.7, 12], [2.6, 3], [3.6, 0]],
      foreL: [[0, 0], [0.9, 10], [1.8, 2], [2.8, 11], [3.8, 0]],
    },
    talk: [0.25, 3.7],
  },
  think: {
    label: "うーん", len: 3.0, face: [[0.1, 2.0, "thinkface"], [2.0, 2.9, "smileSoft"]],
    tracks: {
      headZ: [[0, 0], [0.5, 9], [1.9, 9], [2.3, 0]],
      headY: [[0, 0], [0.5, 5], [1.9, 5], [2.15, -6], [2.5, 0]],
      headX: [[0, 0], [0.5, -7], [1.2, -9], [1.9, -7], [2.3, 0]],
      lean: [[0, 0], [0.6, 1.6], [1.9, 1.6], [2.5, 0]],
      hip: [[0, 0], [0.6, -10], [1.9, -10], [2.5, 0]],
    },
  },
};

/** モーションや反応の中だけで使う表情。 */
export const INNER = {
  nodface: { mouthForm: 1.15, mouthW: 1.02, browLY: 0.3, browRY: 0.3, cheek: 0.1, browAlpha: 0.5 },
  nope: { eyeL: 0.12, eyeR: 0.12, smileL: 0.1, smileR: 0.1, browLA: 12, browRA: 12, browLY: -0.3, browRY: -0.3, browIn: 0.6, mouthForm: -0.8, mouthW: 0.7, mouthWave: 0.35, ear: -0.4, browAlpha: 0.85 },
  bowface: { eyeL: 0, eyeR: 0, smileL: 0.12, smileR: 0.12, mouthForm: 0.8, mouthW: 0.9 },
  smileSoft: { eyeL: 1.02, eyeR: 1.02, lidLow: 0.25, mouthForm: 1.25, mouthW: 1.06, cheek: 0.25, browLY: 0.4, browRY: 0.4, browAlpha: 0.5 },
  waveface: { eyeL: 1.05, eyeR: 1.05, lidLow: 0.3, mouthOpen: 0.7, mouthForm: 1.15, mouthW: 1.05, mouthJoy: 1, cheek: 0.35, browLY: 0.7, browRY: 0.7, ear: 0.5, browAlpha: 0.6 },
  relief: { eyeL: 0.5, eyeR: 0.5, smileL: 0.4, smileR: 0.4, mouthForm: 0.6, mouthOpen: 0.14, mouthW: 0.7, cheek: 0.3, browLA: 9, browRA: 9, browAlpha: 0.7 },
  thinkface: { eyeL: 0.86, eyeR: 0.86, eyeX: -0.7, eyeY: -0.7, browLY: 0.9, browRY: -0.4, browLA: 4, browRA: -6, mouthForm: -0.35, mouthW: 0.6, mouthX: -4, browAlpha: 0.8 },
  talkface: { lidLow: 0.15, mouthForm: 0.95, mouthJoy: 1, browLY: 0.4, browRY: 0.4, cheek: 0.15, browAlpha: 0.55 },

  // タッチ反応
  patted: { eyeL: 0, eyeR: 0, smileL: 1, smileR: 1, mouthForm: 1.3, mouthW: 0.95, cheek: 0.8, flush: 0.2, browLY: 0.2, browRY: 0.2, browLA: 5, browRA: 5, ear: 0.3, browAlpha: 0.55 },
  startled: { eyeL: 1.2, eyeR: 1.2, eyeBig: 0.7, iris: 0.9, browLY: 1.2, browRY: 1.2, mouthOpen: 0.32, mouthO: 0.9, mouthForm: 0, cheek: 0.35, ear: 0.8, browAlpha: 0.75 },
  flustered: { eyeL: 0.98, eyeR: 0.98, lidTilt: -0.7, browLA: 13, browRA: 13, browLY: 0.4, browRY: 0.4, browIn: 0.35, mouthOpen: 0.26, mouthForm: -0.3, mouthW: 0.72, mouthWave: 0.5, cheek: 1, hatch: 1, flush: 1, ear: -0.5, browAlpha: 0.85 },
  shyaway: { eyeL: 0.72, eyeR: 0.72, lidLow: 0.35, lidTilt: -0.8, browLA: 11, browRA: 11, mouthForm: 0.1, mouthWave: 1, mouthW: 0.76, cheek: 1, hatch: 1, flush: 0.9, ear: -0.7, browAlpha: 0.8 },
  glare: { eyeL: 0.62, eyeR: 0.62, lidTilt: 0.85, browLA: -13, browRA: -13, browLY: -0.6, browRY: -0.6, browIn: 0.6, mouthForm: -1.05, mouthW: 0.6, cheek: 0.85, hatch: 0.6, flush: 0.5, ear: -0.5, browAlpha: 0.9 },
  ticklish: { eyeL: 0, eyeR: 0, smileL: 1, smileR: 1, browLA: 10, browRA: 10, mouthOpen: 0.5, mouthForm: 0.8, mouthW: 0.92, mouthJoy: 1, cheek: 0.8, hatch: 0.4, flush: 0.3, ear: -0.8, browAlpha: 0.75 },
  nosy: { eyeL: 0, eyeR: 0, browLA: 9, browRA: 9, browIn: 0.6, browLY: -0.3, browRY: -0.3, mouthForm: -0.3, mouthWave: 0.7, mouthW: 0.6, cheek: 0.7, hatch: 0.4, ear: -0.4, browAlpha: 0.85 },
};

/**
 * 触れる場所。at: 静止時の座標, r: 半径 [x, y], on: どの変形に付いて動くか。
 * 上から順に当たりを調べる。
 */
export const ZONES = [
  { id: "hornL", label: "角", on: "head", z: 0, at: [800, 130], r: [66, 120] },
  { id: "hornR", label: "角", on: "head", z: 0, at: [1186, 130], r: [66, 120] },
  { id: "nose", label: "鼻", on: "head", z: 0.75, at: [994, 515], r: [26, 24] },
  { id: "mouth", label: "口もと", on: "head", z: 0.72, at: [994, 568], r: [46, 24] },
  { id: "cheekL", label: "ほっぺ", on: "head", z: 0.6, at: [892, 536], r: [58, 48] },
  { id: "cheekR", label: "ほっぺ", on: "head", z: 0.6, at: [1096, 532], r: [58, 48] },
  { id: "earL", label: "跳ねっ毛", on: "head", z: -0.3, at: [672, 330], r: [96, 76] },
  { id: "earR", label: "跳ねっ毛", on: "head", z: -0.3, at: [1314, 330], r: [96, 76] },
  { id: "head", label: "頭", on: "head", z: 0.6, at: [993, 270], r: [235, 175] },
  { id: "face", label: "顔", on: "head", z: 0.7, at: [993, 480], r: [150, 130] },
  { id: "hair", label: "髪", on: "head", z: 0, at: [993, 470], r: [410, 215] },
  { id: "handR", label: "手", on: "armR", at: [1622, 1610], r: [80, 130] },
  { id: "handL", label: "手", on: "armL", at: [364, 1610], r: [80, 130] },
  { id: "shoulderL", label: "肩", on: "body", at: [800, 810], r: [66, 110] },
  { id: "shoulderR", label: "肩", on: "body", at: [1186, 810], r: [66, 110] },
  { id: "body", label: "からだ", on: "body", at: [993, 880], r: [185, 210] },
  { id: "body", label: "おなか", on: "body", at: [993, 1130], r: [215, 150] },
  { id: "skirt", label: "スカート", on: "body", at: [993, 1500], r: [385, 270] },
  { id: "sleeveL", label: "袖", on: "armL", at: [600, 1200], r: [170, 330] },
  { id: "sleeveR", label: "袖", on: "armR", at: [1386, 1200], r: [170, 330] },
  { id: "leg", label: "あし", on: "body", at: [820, 2260], r: [125, 560] },
  { id: "leg", label: "あし", on: "body", at: [1168, 2260], r: [125, 560] },
  { id: "shoe", label: "くつ", on: "body", at: [800, 2900], r: [130, 230] },
  { id: "shoe", label: "くつ", on: "body", at: [1168, 2900], r: [130, 230] },
];

/**
 * 反応: steps は [継続秒, 表情, 姿勢]。姿勢の away は「触られた側から離れる」向き。
 * 同じ所を続けて触ると後ろの段へ進む。
 */
export const REACTIONS = {
  cheek: [
    { steps: [[0.35, "startled", { recoil: 0.35, away: 0.5 }], [1.9, "shyaway", { recoil: 0.3, away: 0.45, look: 1 }]] },
    { steps: [[0.2, "startled", { recoil: 0.5, away: 0.7 }], [2.3, "flustered", { recoil: 0.65, away: 0.8, look: 1 }]] },
    { steps: [[0.15, "startled", { recoil: 0.7, away: 1 }], [2.4, "glare", { recoil: 0.8, away: 1, look: 1 }]] },
  ],
  nose: [
    { steps: [[1.1, "nosy", { recoil: 0.45, push: 1 }], [1.0, "shyaway", { recoil: 0.25, look: 1 }]] },
    { steps: [[0.8, "nosy", { recoil: 0.7, push: 1 }], [1.8, "glare", { recoil: 0.6, look: 1 }]] },
  ],
  mouth: [{ steps: [[0.3, "startled", { recoil: 0.5, push: 0.6 }], [2.1, "flustered", { recoil: 0.6, away: 0.4, look: -1 }]] }],
  horn: [
    { steps: [[0.3, "startled", { recoil: 0.2, away: 0.6 }], [1.6, "ticklish", { recoil: 0.2, away: 0.7, shiver: 1 }]] },
    { steps: [[0.2, "startled", { recoil: 0.4, away: 0.9 }], [2.0, "flustered", { recoil: 0.5, away: 1, look: 1 }]] },
  ],
  ear: [{ steps: [[1.5, "ticklish", { recoil: 0.15, away: 0.6, shiver: 1 }]] }],
  head: [{ steps: [[1.8, "patted", { press: 1 }]] }],
  hair: [{ steps: [[0.3, "startled", { away: 0.2 }], [1.5, "smileSoft", { away: -0.3, look: 1 }]] }],
  hand: [
    { steps: [[0.25, "startled", { recoil: 0.15 }], [1.9, "waveface", { away: -0.5, look: 1, swing: 1 }]] },
    { steps: [[2.0, "shyaway", { away: -0.3, look: 1, swing: 0.6 }]] },
  ],
  shoulder: [{ steps: [[0.35, "startled", { recoil: 0.3, away: 0.6 }], [1.5, "smileSoft", { away: -0.4, look: 1 }]] }],
  sleeve: [{ steps: [[0.3, "startled", { away: 0.25 }], [1.5, "smileSoft", { look: 1 }]] }],
  body: [
    { steps: [[0.35, "startled", { recoil: 0.9, away: 0.5 }], [2.2, "flustered", { recoil: 1, away: 0.7, look: 1 }]] },
    { steps: [[0.2, "startled", { recoil: 1, away: 0.6 }], [2.6, "glare", { recoil: 1.15, away: 0.9, look: 1 }]] },
  ],
  shoe: [{ steps: [[1.6, "thinkface", { look: 1, down: 1 }]] }],
};
REACTIONS.leg = REACTIONS.skirt = REACTIONS.body;
