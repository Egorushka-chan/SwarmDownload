const icons = {
  inDoor: '<path d="M14 4h5a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-5M3 12h13m-5-5 5 5-5 5"/>',
  createUser: '<circle cx="9" cy="8" r="3.7"/><path d="M2 20a7 6 0 0 1 14 0M19 8v7m-3.5-3.5h7"/>',
  adjust:
    '<path d="M3 7h3m5 0h10M3 17h10m5 0h3"/><circle cx="8.5" cy="7" r="2.5"/><circle cx="15.5" cy="17" r="2.5"/>',
  throttle: '<path d="M3.3 18a10 10 0 1 1 17.4 0M12 14l5-6"/><circle cx="12" cy="14" r="1.6"/>',
  relay: '<path d="M4 8h16l-4-4M20 16H4l4 4"/>',
  copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v10a1 1 0 0 0 1 1h1"/>',
  chevron: '<path d="M5 9l7 7 7-7"/>',
  arrDown: '<path d="M12 3v18m-7-7 7 7 7-7"/>',
  arrUp: '<path d="M12 21V3m-7 7 7-7 7 7"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"/>',
  moon: '<path d="M20.7 14A9 9 0 0 1 10 3.3 9 9 0 1 0 20.7 14Z"/>',
  help: '<circle cx="12" cy="12" r="9.3"/><path d="M9.3 9a2.76 2.76 0 1 1 4.56 2.12C12.8 12 12 12.3 12 13.5m0 3h.01"/>',
  play: '<path d="M6 4.7Q6 3 7.6 4l12 7q1.6 1 0 2l-12 7Q6 21 6 19.3Z" fill="currentColor" stroke="none"/>',
  pause: '<path d="M8 5v14m8-14v14" stroke-width="4"/>',
  link: '<path d="M10 13.8a5 5 0 0 0 7.1 0l3.2-3.3a5 5 0 0 0-7-7.1l-2 2M14 10.2a5 5 0 0 0-7.1 0l-3.2 3.3a5 5 0 0 0 7.1 7.1l2-2"/>',
  close: '<path d="M6 6l12 12M6 18 18 6"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zm0 0v6h6M9 2v2m0 3v1m0 3v1m-1 3h2v3H8z"/>',
  offline: '<path d="M12 2 4 5v6q0 7 8 11 8-4 8-11V5Zm-4 9 3 3 5-5"/>',
  back: '<path d="M20 12H4m7-7-7 7 7 7"/>',
  add: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  reset: '<path d="M3 11a9 9 0 1 1 2.5 7.2M3 5v6h6"/>',
  down: '<path d="M12 3v13m-5-5 5 5 5-5M4 20h16"/>',
  check: '<circle cx="12" cy="12" r="9.5"/><path d="M8 12l3 3 5-6"/>',
  cursor: '<path d="m4 3 6 17 2.6-7.2L20 10Z"/>',
  stack: '<path d="m12 2 10 5-10 5L2 7Zm-10 10 10 5 10-5M2 17l10 5 10-5"/>',
};
const icon = (k) =>
  '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  icons[k] +
  "</svg>";
Object.assign(icons, {
  laptop: '<path d="M4 16V5a1 1 0 0 1 1-1h14a1 1 0 0 1 1 1v11M2 17h20l-1 3H3z"/>',
  people:
    '<circle cx="9" cy="8" r="3.5"/><path d="M2 20v-1a6 6 0 0 1 6-5h2a6 6 0 0 1 6 5v1m0-16a3.5 3.5 0 0 1 0 7m2 3a5 5 0 0 1 4 5v1"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 7 0 0 1 16 0"/>',
  server:
    '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.2M7 17.5h.2M15 6.5h2M15 17.5h2"/>',
  skip: '<path d="M5 5v14l11-7zM20 5v14"/>',
  arrow: '<path d="M4 12h16m-6-6 6 6-6 6"/>',
});
export { icons, icon };
