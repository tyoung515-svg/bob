const aliases: Record<string,string> = {chat:'agents',bell:'needs',window:'workspace',folder:'projects',books:'library',server:'local',gear:'settings',mascot:'bot'};
const paths: Record<string, string> = {
  calendar:'M4 5h16v16H4zM4 10h16M8 2v6m8-6v6',
  explore:'M12 2a10 10 0 1 0 .01 0M16 8l-3 6-5 2 3-6z',
  home:'M2 11l10-9 10 9M5 8v13h14V8M10 21v-7h4v7',
  play:'M6 4v16l13-8z', check:'M3 12l6 6L21 5',
  bot:'M4 7h16v13H4zM12 7V3M8 12v3m8-3v3M1 12h3m16 0h3',
  tool:'M14 3a6 6 0 0 0-6 8L2 17l5 5 6-6a7 7 0 0 0 8-8l-5 4-5-5z',
  search:'M10 3a7 7 0 1 0 .01 0M15 15l6 6',
  map:'M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16M15 5v16',
  shield:'M12 2L3 6q0 11 9 16 9-5 9-16z',
  star:'M12 2l3 7h7l-5 5 1 7-6-3-6 3 1-7-5-5h7z',
  sun:'M12 7a5 5 0 1 0 .01 0M12 1v3m0 16v3M1 12h3m16 0h3M4 4l2 2m12 12 2 2M4 20l2-2M18 6l2-2',
  moon:'M20 15A9 9 0 0 1 9 3a9.5 9.5 0 1 0 11 12z',
  heart:'M12 21L3 12C-1 5 7 1 12 7c5-6 13-2 9 5z',
  bolt:'M14 2L4 14h7l-1 8 10-13h-7z',
  book:'M3 4q5-2 9 1 4-3 9-1v16q-5-2-9 1-4-3-9-1zM12 5v16',
  code:'M7 6l-5 6 5 6m10-12 5 6-5 6M14 3l-4 18',
  cart:'M2 4h3l3 12h11l3-9H6M9 20h1m7 0h1',
  camera:'M2 7h5l2-3h6l2 3h5v13H2zM12 10a3.5 3.5 0 1 0 .01 0',
  music:'M8 17V5l12-2v12M8 17a3 3 0 1 1-3-3h3M20 15a3 3 0 1 1-3-3h3',
  plane:'M2 12l20-9-7 18-4-7zM11 14L22 3',
  leaf:'M21 3Q2 3 5 18 21 22 21 3zM3 21l12-12',
  board:'M3 4h18v16H3zM9 4v16m6-16v16',
  more: 'M4 12h1M11 12h1M18 12h1',
  agents: 'M4 5h16v10H9l-5 4z',
  workspace: 'M3 5h18v14H3zM3 9h18M8 9v10',
  needs: 'M12 3l9 16H3zM12 10v4M12 16.5v.5',
  runs: 'M5 6h14M5 12h14M5 18h9M3 6h0M3 12h0M3 18h0',
  memory: 'M12 4a3 3 0 100 6 3 3 0 000-6zM5 16a3 3 0 100 6 3 3 0 000-6zM19 16a3 3 0 100 6 3 3 0 000-6zM12 10l-6 6M12 10l6 6',
  projects: 'M3 6h7l2 2h9v11H3z',
  library: 'M4 4h4v16H4zM10 4h4v16h-4zM16 5l4 1-3 14-4-1z',
  local: 'M4 4h16v6H4zM4 14h16v6H4zM7 7h.01M7 17h.01M11 7h5M11 17h5',
  settings: 'M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M5 19l2-2M17 7l2-2',
};

export function LookIcon({ name }: { name: string }) {
  return (
    <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      <path d={paths[aliases[name] ?? name]} />
    </svg>
  );
}
