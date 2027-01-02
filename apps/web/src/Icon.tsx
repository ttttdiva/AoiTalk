import type { Kind } from './workspace';

const paths = {
  server: 'M5 3h14a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm0 11h14a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2ZM7 6.5h.1M7 17.5h.1',
  mic: 'M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4',
  volume: 'M3 9h4l5-4v14l-5-4H3zM16 9a5 5 0 0 1 0 6M19 5a10 10 0 0 1 0 14',
  headsetOff: 'M3 16v-4a9 9 0 0 1 2-5.7M8 4a9 9 0 0 1 13 8v4M3 13h4v7H5a2 2 0 0 1-2-2zM17 13h4v4M17 17v3h2M2 2l20 20',
  headset: 'M3 16v-4a9 9 0 0 1 18 0v4M3 13h4v7H5a2 2 0 0 1-2-2zM21 13h-4v7h2a2 2 0 0 0 2-2z',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  check: 'm5 12 4 4L19 6',
  chevron: 'm6 9 6 6 6-6',
  memories: 'M5 5a2 2 0 0 1 2-2h12v18H7a2 2 0 0 1-2-2zM5 17h14M9 3v14M13 7h3m-3 4h2',
  people: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14.2c2.2.7 3.5 2.7 3.5 5.8',
  conversations: 'M20.5 11.5c0 4.5-3.9 8-8.7 8a10 10 0 0 1-4-.8L3 20l1.4-4.4A7.6 7.6 0 0 1 3 11.5C3 7 6.9 3.5 11.8 3.5s8.7 3.5 8.7 8zM8 10h8M8 14h5',
  tasks: 'M20 12v6a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h10M8 11l4 4 9-10',
  projects: 'M3 6a2 2 0 0 1 2-2h5l2.5 3H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 11h18',
  docs: 'M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h4',
  calendar: 'M4 5h16v16H4zM4 10h16M8 3v4m8-4v4M8 14h1m3 0h1m3 0h1m-9 3h1m3 0h1',
  files: 'M3 19h18l-3-13H6zM4 14h5l1 2h4l1-2h5',
  agents: 'M15 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0zM4 21v-2a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v2m2-5 2-3-2-3',
  automation: 'M4 12a8 8 0 1 1 5 7M4 7v5h5m3-4v4l3 2',
  settings: 'M3 6h5m4 0h9M3 12h10m4 0h4M3 18h2m4 0h12M8 4h4v4H8zM13 10h4v4h-4zM5 16h4v4H5z',
  reports: 'M4 4v16h17M9 15v-4m5 4V5m5 10V8',
  apps: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  help: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0zM9.5 9a2.5 2.5 0 1 1 4 2l-1.5 1v1.5M12 17v.1',
  notifications: 'M6 10a6 6 0 0 1 12 0v3l2 4H4l2-4zM10 20a2.3 2.3 0 0 0 4 0M12 2v2',
  menu: 'M4 6h16M4 12h16M4 18h16',
  panel: 'M3 4h18v16H3zM9 4v16M6 8v.2m0 3v.2',
  personal: 'M20 8a8 8 0 1 0-8 12M18 13v8m-4-4h8M12 8a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM6 15q4-5 8 0',
  flag: 'M5 21V4c5-4 9 4 15 0v10c-6 4-10-4-15 0',
  tag: 'M3 3h9l10 10-9 9L3 12zM8 8h.01',
  trash: 'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
  time: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
  status: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  repeat: 'M3 11V8a2 2 0 0 1 2-2h15m-4-4 4 4-4 4M21 13v3a2 2 0 0 1-2 2H4m4-4-4 4 4 4',
  add: 'M12 4v16M4 12h16',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  external: 'M10 4H4v16h16v-6M13 4h7v7m0-7L10 14',
  expand: 'M15 4h5v5m0-5-6 6M9 20H4v-5m0 5 6-6',
  dateStart: 'M5 5v14M9 12h11m-4-4 4 4-4 4',
  dateEnd: 'M19 5v14M4 12h11m-4-4 4 4-4 4',
  remove: 'M3 6h18M7 6v15h10V6M10 6V3h4v3M10 10v7m4-7v7',
  jobs: 'M12 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM5 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM4 12l3-5m10 0 3 5m-10 7h4',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0zM15 15l6 6',
  filter: 'M4 6h16M7 12h10m-7 6h4',
  power: 'M12 2v10M6 5.3a9 9 0 1 0 12 0',
  reload: 'M20 10a8 8 0 1 0 0 5M20 4v6h-6',
  edit: 'M4 16 16 4a2.8 2.8 0 0 1 4 4L8 20l-5 1zM14 6l4 4M13 20h8',
  back: 'M10 5l-7 7 7 7M3 12h18',
  close: 'M6 6l12 12M6 18 18 6',
  theme: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zM12 3v18M15 8v8M18 10v4',
  logout: 'M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5M9 12h12m-5-5 5 5-5 5',
  paperclip: 'm21.4 11.1-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5',
  upload: 'M12 16V4m-5 5 5-5 5 5M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2',
  send: 'M22 2 11 13M22 2l-7 20-4-9-9-4 20-7z',
  link: 'M10 13a5 5 0 0 0 7.1.5l2.8-2.8a5 5 0 0 0-7.1-7.1l-1.5 1.5M14 11a5 5 0 0 0-7.1-.5l-2.8 2.8a5 5 0 0 0 7.1 7.1l1.5-1.5',
  unlink: 'm18.8 13.2 1.1-1.1a5 5 0 0 0-7.1-7.1l-1.1 1.1M5.2 10.8l-1.1 1.1a5 5 0 0 0 7.1 7.1l1.1-1.1M8 2v3M2 8h3M16 19v3M19 16h3',
  history: 'M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5M12 7v5l3 2',
  subtasks: 'M4 6h16M8 12h12M8 18h12M4 12h.01M4 18h.01',
  dependency: 'M6 8a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM18 22a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM6 8v5a3 3 0 0 0 3 3h6m-2-2 2 2-2 2',
  depBefore: 'M5 5v14M20 12H9m4-4-4 4 4 4',
  depAfter: 'M19 5v14M4 12h11m-4-4 4 4-4 4',
  file: 'M6 3h8l5 5v13H6zM14 3v5h5',
  image: 'M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Zm4.5 5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM21 15l-5-5L5 19',
  globe: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20ZM2 12h20M12 2a15 15 0 0 1 0 20M12 2a15 15 0 0 0 0 20',
  copy: 'M9 9h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1ZM5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1',
  command: 'm5 17 5-5-5-5M12 19h7',
  parent: 'M9 14 4 9l5-5M20 20v-7a4 4 0 0 0-4-4H4',
  chevronLeft: 'm15 18-6-6 6-6',
  chevronRight: 'm9 18 6-6-6-6',
} satisfies Record<Kind | string, string>;

export type IconName = keyof typeof paths;

export function Icon(props: { name: IconName }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d={paths[props.name]} />
    </svg>
  );
}

export function Brand() {
  return (
    <div class="brand">
      <svg aria-hidden="true" width="28" height="28" viewBox="0 0 28 28" fill="none">
        <path fill="currentColor" d="M14 1a13 12 0 0 0-11 18l-1 7 7-2A13 12 0 1 0 14 1" />
        <path stroke="var(--primary-foreground)" stroke-width="2.5" stroke-linecap="round"
          stroke-linejoin="round" d="m8 18 6-11 6 11m-9-3h6" />
      </svg>
      AoiTalk
    </div>
  );
}
