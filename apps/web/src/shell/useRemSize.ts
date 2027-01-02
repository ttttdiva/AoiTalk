import { createSignal, onSettled } from 'solid-js';

// Virtual scroll offsets are in CSS pixels. Observe a rem directly so changing
// the browser's default font also updates lists whose viewport stays the same.
export function useRemSize() {
  const [size, setSize] = createSignal(16);
  onSettled(() => {
    const ruler = document.createElement('span');
    ruler.style.cssText = 'position:fixed;visibility:hidden;pointer-events:none;width:1rem;height:0';
    document.body.append(ruler);
    const measure = () => {
      const width = ruler.getBoundingClientRect().width;
      if (width) setSize(width);
    };
    measure();
    const observer = window.ResizeObserver && new ResizeObserver(measure);
    observer?.observe(ruler);
    return () => {
      observer?.disconnect();
      ruler.remove();
    };
  });
  return size;
}
