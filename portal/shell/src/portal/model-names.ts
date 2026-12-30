const word = (text: string) => text[0].toUpperCase() + text.slice(1);

/** claude-opus-5-6 -> Opus 5.6, gpt-6.3-astra -> GPT-6.3 Astra. Any other name stays as it is. */
export function readableModel(text: string): string {
  return text
    .replace(/(^|[\s(])claude-([a-z]+)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?(?=$|[\s)])/g,
      (_, before, name, major, minor) => before + word(name) + ' ' + major + (minor ? '.' + minor : ''))
    .replace(/(^|[\s(])gpt-(\d+(?:\.\d+)*)((?:-[a-z]+)*)(?=$|[\s)])/g,
      (_, before, version, names) => before + 'GPT-' + version + names.split('-').filter(Boolean).map((name: string) => ' ' + word(name)).join(''));
}
