// The one motion system, shared with the CSS tokens in styles/base.css.
// Overlays (menus, popovers, pickers, dialogs, drawers, notices) fade in and move a few pixels;
// interactive states (hover, focus, selection, press, disclosure) transition with quick timing;
// content reveals settle smoothly when prefers-reduced-motion is not reduced.
export const motion = {
  /** Exits, press feedback and disclosure arrows. */
  quick: 100,
  /** Anything that appears over the page. */
  enter: 150,
  /** Panels that come in from a screen edge. */
  slide: 200,
} as const;
export const ease = {
  enter: 'cubic-bezier(.2,.8,.2,1)',
  exit: 'cubic-bezier(.4,0,1,1)',
} as const;
/** How far an overlay travels: menus drop from their anchor, dialogs and notices rise. */
export const rise = 4;

export const reducedMotion = () =>
  Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);

/** The exit of an anchored menu or popover. */
export const menuExit: [Keyframe[], KeyframeAnimationOptions] = [
  [{opacity:1,translate:'none'},{opacity:0,translate:`0 ${-rise}px`}],
  {duration:motion.quick,easing:ease.exit,fill:'forwards'},
];
/** The exit of a dialog or notice. */
export const riseExit: [Keyframe[], KeyframeAnimationOptions] = [
  [{opacity:1,translate:'none'},{opacity:0,translate:`0 ${rise}px`}],
  {duration:motion.quick,easing:ease.exit,fill:'forwards'},
];
