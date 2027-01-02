// Classic script in an opaque, network-restricted frame. Never insert SVG in the app DOM.
window.mermaid?.initialize({ startOnLoad: false });
window.addEventListener('message', async event => {
  if (event.source !== window.parent || !event.ports[0]) return;
  const port = event.ports[0];
  try {
    const { text, dark } = event.data;
    window.mermaid.initialize({
      startOnLoad: false, securityLevel: 'strict', suppressErrorRendering: true,
      htmlLabels: false, maxEdges: 400, theme: dark ? 'dark' : 'default',
      fontFamily: 'system-ui, "Yu Gothic UI", Meiryo, sans-serif',
    });
    const { svg } = await window.mermaid.render('diagram', text);
    port.postMessage(svg);
  } catch {
    port.postMessage(null);
  }
}, { once: true });
