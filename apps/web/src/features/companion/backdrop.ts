type Sky = 'day' | 'evening' | 'night'
type Weather = 'clear' | 'rain' | 'snow'
type Scene = 'window' | 'sea' | 'night' | 'plain'
type Paint = string | CanvasGradient
const sunX = 957

// A stationary plate for the cached, 1600 × 900 layer behind the actors.
// Keep the drawing in world coordinates; the camera is applied by the stage.
class Landscape {
  constructor(readonly c: CanvasRenderingContext2D, readonly light: Sky, readonly weather: Weather) {}

  private seed = 42
  private rand() {
    this.seed = (Math.imul(1664525, this.seed) + 1013904223) >>> 0
    return this.seed / 4294967296
  }
  private tone(day: string, evening: string, night: string) {
    return this.light === 'day' ? day : this.light === 'evening' ? evening : night
  }
  private fade(x: number, y: number, endX: number, endY: number, ...palette: string[]) {
    const gradient = this.c.createLinearGradient(x, y, endX, endY)
    palette.forEach((color, i) => gradient.addColorStop(i / (palette.length - 1), color))
    return gradient
  }
  private skyFade(y: number, h: number, ...palette: string[]) {
    return this.fade(0, y, 0, y + h, ...palette)
  }
  private rect(x: number, y: number, w: number, h: number, fill: Paint) {
    this.c.fillStyle = fill
    this.c.fillRect(x, y, w, h)
  }
  private glow(x: number, y: number, radius: number, color: string) {
    const light = this.c.createRadialGradient(x, y, 0, x, y, radius)
    light.addColorStop(0, color)
    light.addColorStop(1, color.slice(0, 7) + '00')
    this.rect(x - radius, y - radius, radius * 2, radius * 2, light)
  }
  private ellipse(x: number, y: number, w: number, h: number, fill: Paint, angle = 0) {
    this.c.beginPath()
    this.c.ellipse(x, y, w, h, angle, 0, Math.PI * 2)
    this.c.fillStyle = fill
    this.c.fill()
  }
  private path(d: string, fill: Paint) {
    this.c.fillStyle = fill
    this.c.fill(new Path2D(d))
  }
  private sky(horizon: number) {
    const c = this.c
    const clear = this.weather === 'clear'
    const sun = this.light === 'evening'
    this.rect(0, 0, 1600, horizon, this.skyFade(0, horizon,
      this.tone('#63b4e4', '#5d658e', '#171d48'),
      this.tone('#aadff2', '#db90a1', '#364989'),
      this.tone('#fff8e7', '#ffda8d', '#db99b0')))
    if (this.light === 'night' && clear) {
      for (let i = 0; i < 170; i++) {
        const r = .2 + this.rand() ** 3 * 1.5
        this.ellipse(this.rand() * 1600, this.rand() * horizon * .84, r, r, '#fffcecbb')
      }
    }
    if (clear) {
      const y = horizon * (sun ? .65 : .35)
      this.glow(sunX, y, sun ? 230 : 154, sun ? '#ffdc8af3' : '#fff4cb98')
      this.ellipse(sunX, y, sun ? 35 : 22, sun ? 35 : 22, '#fffce9')
    }
    // Layered bright rims and cool shadow under each cloud bank.
    for (let i = 0; i < 18; i++) {
      const x = this.rand() * 1750 - 100
      const y = (this.rand() * .64 + .19) * horizon
      const height = 10 + this.rand() ** 2 * 53
      const fill = this.skyFade(y - height, height,
        this.tone('#ffffff', '#ffd6a5', '#8295c5'),
        this.tone('#ffffff', '#f2b2b0', '#6b7eba'),
        this.tone('#e0f1fa', '#ac83a2', '#53558f'))
      c.save()
      c.beginPath()
      c.moveTo(x, y)
      c.bezierCurveTo(x + 32, y - 2, x + 50, y - height * .65, x + 92, y - height * .44)
      c.bezierCurveTo(x + 100, y - height * 1.1, x + 171, y - height * 1.3, x + 190, y - height * .39)
      c.quadraticCurveTo(x + 211, y - height * .56, x + 222, y - 5)
      c.lineTo(x + 290, y)
      c.quadraticCurveTo(x + 186, y + 3, x, y)
      c.fillStyle = fill
      c.globalAlpha *= this.light === 'night' ? .22 : .65
      c.fill()
      this.rect(x - 14, y + 5, 120, 1.5, fill)
      c.restore()
    }
    if (!clear) {
      this.rect(0, 0, 1600, horizon, this.weather === 'rain'
        ? this.skyFade(0, horizon, '#495575bd', '#a2acbbb5')
        : this.skyFade(0, horizon, '#b6c0de9c', '#eef7ffd0'))
    }
  }
  private city(y: number) {
    // Night adds stars to the sky but must never reshuffle the buildings.
    this.seed = 127
    const night = this.light === 'night'
    for (let layer = 0; layer < 3; layer++) {
      const size = 1 + layer * .46
      const color = [
        this.tone('#b2cdda', '#c08a9b', '#766197'),
        this.tone('#97b4ca', '#9b7391', '#414d80'),
        this.tone('#7697b4', '#6e5d83', '#242f5b'),
      ][layer]!
      for (let x = -20; x < 1600;) {
        const h = 24 + this.rand() ** 3 * 92 + (2 - layer) * 24
        const w = (12 + this.rand() * 29) * size
        this.rect(x, y - h, w, h, color)
        this.rect(x, y - h, w * .27, h, '#2e285024')
        this.rect(x, y - h, w, 2, this.weather === 'snow' ? '#f8fcff' : '#faead454')
        if (this.rand() > .6) this.rect(x + w * .32, y - h - 7, w * .42, 7, color)
        if (h > 105) {
          this.rect(x + w * .58, y - h - 21, 1.6, 21, color)
          if (night) this.ellipse(x + w * .58, y - h - 21, 1.6, 1.6, '#ff7183')
        }
        for (let row = 9; row < h; row += 7 * size) {
          for (let col = 3; col < w - 5; col += 6 * size) {
            const on = this.rand() > (night ? .52 : .86)
            this.rect(x + col, y - row, size * 2.7, size * 2, on
              ? this.tone('#f1f9ff83', '#ffdaa8', '#ffebb2')
              : '#3e416525')
          }
        }
        x += w + this.rand() * 5
      }
    }
    this.rect(0, y - 90, 1600, 90, this.skyFade(y - 90, 90, '#ffefe200', this.tone('#ffefdf63', '#dc9c9870', '#9870ab40')))
  }
  /** What is seen through the window of the painted room. */
  window() {
    this.sky(452)
    this.city(452)
    this.rect(0, 452, 1600, 448, this.tone('#8fb0bd', '#7b5f7c', '#262d55'))
    this.rect(0, 0, 1600, 900, this.tone('#fcf9ff38', '#ffded922', '#9568d61c'))
  }
  outdoor(sea: boolean) {
    const y = sea ? 416 : 477
    this.sky(y)
    if (sea) {
      this.path('M0 323Q189 343 272 392Q328 370 500 418H0Z M1112 419Q1257 389 1330 392Q1434 343 1600 314V419Z',
        this.tone('#7faebc', '#ad7e92', '#423e75'))
    } else {
      this.city(y)
    }
    this.rect(0, y, 1600, 900-y, this.skyFade(y, 900-y, this.tone('#528fb6', '#c87983', '#3f4d79'),
      this.tone('#73d8dd', '#cd9590', '#262858'), this.tone('#dcfff2', '#ffe1b2', '#161a37')))
    for (let i = 0; i < 950; i++) {
      const x = this.rand() * 1600
      const depth = this.rand() ** 2
      const sparkle = Math.abs(x - sunX) < (1 + depth) * this.rand() * 170
      this.ellipse(x, y + depth * 420, (3 + depth * 50) * this.rand(), .5 + depth * 1.7,
        sparkle ? '#fff2c9b5' : i % 2 ? '#fffafa44' : '#24346931')
    }
    if (sea) {
      this.path('M353 475L397 398L397 475Z M405 427L428 475L405 475Z', '#fff5e4')
      this.path('M351 480H434L421 491H362Z', '#916277')
      this.path('M0 578 Q360 649 870 594 T1600 574 V900H0Z', this.skyFade(574, 326,
        this.tone('#edddbc', '#ffbd9c', '#756790'), this.tone('#e8bd92', '#c27978', '#433959')))
      this.path('M0 561 Q360 632 870 577 T1600 557V581 Q1284 534 870 601 T0 585Z', '#fffaffae')
    } else {
      const iron = this.tone('#36577a', '#503956', '#191e3a')
      this.rect(0, 624, 1600, 276, this.skyFade(624, 270, iron, '#171d36'))
      for (let x = 0; x < 1600; x += 65) this.rect(x, 505, 6, 120, iron)
      this.rect(0, 504, 1600, 12, iron)
      this.rect(0, 504, 1600, 2, '#ffb286')
      for (const x of [280, 1320]) {
        this.rect(x - 9, 210, 18, 454, iron)
        this.rect(x - 20, 579, 40, 86, iron)
        this.path(`M${x-43} 159L${x} 121L${x+43} 159L${x+26} 223H${x-26}Z`, iron)
        this.rect(x - 22, 164, 44, 50, '#ffedc9')
        this.glow(x, 181, 169, '#ffb778a8')
        this.glow(x, 665, 280, '#ffb76d43')
      }
    }
    if (this.weather !== 'clear') this.rect(0, 0, 1600, 900, '#7795b633')
  }
}

export function backdrop(c: CanvasRenderingContext2D, scene: Scene, light: Sky, weather: Weather) {
  c.save()
  if (scene === 'plain') {
    c.fillStyle = light === 'night' ? '#2d304a' : light === 'evening' ? '#f2d9ce' : '#f5efeb'
    c.fillRect(0, 0, 1600, 900)
  } else {
    const landscape = new Landscape(c, light, weather)
    if (scene === 'window') landscape.window()
    else landscape.outdoor(scene === 'sea')
  }
  c.restore()
}
