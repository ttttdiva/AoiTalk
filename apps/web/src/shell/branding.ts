type Branding = {title: string; icon: string};
type Config = { origins?:string; title?:string; icon?:string };
function parseOrigin(raw:string) {
  try {
    const url = new URL(raw);
    if (!['https:','http:'].includes(url.protocol) || url.username || url.password ||
        url.search || url.hash || url.pathname !== '/') return null;
    url.hostname = url.hostname.replace(/\.$/, '');
    return url.origin;
  } catch { return null; }
}

/** Browser-only presentation. This lookup never selects an API, user or role. */
export function browserBrand(origin:string,config:Config): Branding | undefined {
  const current = parseOrigin(origin);
  if (!current || !config.origins?.split(',').some(value => parseOrigin(value.trim()) === current)) return;
  const title = config.title?.trim() || '';
  const icon = config.icon?.trim() || '';
  if (!title && !icon) return;
  let path = '';
  if (icon) {
    try {
      const url = new URL(icon,current);
      if (url.origin === current && !url.username && !url.password && !url.hash && !url.pathname.startsWith('/api/')) {
        path = url.pathname + url.search;
      }
    } catch { /* Keep the bundled icon if the deployment value is invalid. */ }
  }
  return {title, icon:path};
}

// The mark on the tab: how many posts wait unread, shown before the title and as a dot on the icon.
let shownPage = '', waiting = 0, plainIcon = '';
function markIcon() {
  const link = document.head.querySelector<HTMLLinkElement>('link[rel~="icon"]');
  if (!link) return;
  if (!waiting) { if (plainIcon) link.setAttribute('href', plainIcon); plainIcon = ''; return; }
  if (plainIcon) return;
  const source = plainIcon = link.getAttribute('href') ?? '';
  const image = new Image();
  image.onload = () => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 64;
    const pen = canvas.getContext('2d');
    if (!pen || plainIcon !== source) return;
    pen.drawImage(image, 0, 0, 64, 64);
    pen.beginPath();
    pen.arc(47, 17, 17, 0, Math.PI * 2);
    pen.fillStyle = '#e5484d';
    pen.fill();
    try { link.setAttribute('href', canvas.toDataURL('image/png')); } catch { /* The title still tells. */ }
  };
  image.src = source;
}

export function updateBrand(page = shownPage, unread = waiting) {
  shownPage = page;
  waiting = unread;
  const brand = browserBrand(location.origin, {
    origins: import.meta.env.VITE_AOITALK_BROWSER_BRANDING_ORIGINS,
    title: import.meta.env.VITE_AOITALK_BROWSER_TITLE,
    icon: import.meta.env.VITE_AOITALK_BROWSER_ICON,
  });
  document.title = (unread ? '(' + unread + ') ' : '') + (brand?.title || (page && page !== 'AoiTalk' ? page + ' · AoiTalk' : 'AoiTalk'));
  if (brand?.icon && !plainIcon) {
    const icon = document.head.querySelector<HTMLLinkElement>('link[rel~="icon"]') || document.createElement('link');
    icon.removeAttribute('type');
    icon.rel = 'icon';
    if (icon.getAttribute('href') !== brand.icon) icon.setAttribute('href',brand.icon);
    if (!icon.isConnected) document.head.appendChild(icon);
  }
  markIcon();
}
