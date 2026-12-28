import { type drawing, codeInk } from './apply';

export function themeEditor(monaco: typeof import('monaco-editor/esm/vs/editor/editor.api'), view: ReturnType<typeof drawing>) {
  const c = view.palette;
  monaco.editor.defineTheme('bob', {
    base:view.mode === 'dark' ? 'vs-dark' : 'vs', inherit:true, rules:[],
    colors:{ 'editor.background':c.code, 'editor.foreground':codeInk(c), 'editorCursor.foreground':c.link,
      'editor.selectionBackground':c.selected, 'editorLineNumber.foreground':c.muted,
      'editor.lineHighlightBackground':c.raisedLow, 'focusBorder':c.focus },
  });
  monaco.editor.setTheme('bob');
}
