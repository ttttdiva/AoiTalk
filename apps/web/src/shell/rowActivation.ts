/** A same-row drag still produces a click. Leave keyboard and AT activation intact. */
export function rowActivation() {
  let start: {x:number; y:number} | undefined;
  return {
    down(event:PointerEvent) {
      start = {x:event.clientX, y:event.clientY};
    },
    activate(event:MouseEvent) {
      const origin = start;
      start = undefined;
      return !event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey &&
        (!event.detail || !origin || Math.hypot(event.clientX-origin.x,event.clientY-origin.y)<6);
    },
  };
}
