// CSS declarations only: #ids, explanatory comments and user-facing text aren't colours.
const fs = require('node:fs');
const path = require('node:path');
const postcss = require('postcss');
const ts = require('typescript');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname,'../src/portal'); // styles.css and workbench.css are developer screens.
const names = Object.keys(require('tinycolor2').names).filter(s=>s !== 'transparent');
const named = new RegExp('(?<![\\w-])(?:'+names.join('|')+')(?![\\w-])','i');
const literal = /#[\da-f]{3,4}(?:[\da-f]{3,4})?\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\s*\(/i;
const size = /(?:\d*\.)?\d+(?:px|r?em|pt|%|v[hwi]|cqw)\b/i;
const errors = [];
function cssIssue(prop,value) {
  if (literal.test(value) || named.test(value)) return 'colour';
  if (/^font(?:-size)?$/.test(prop) && value !== 'inherit' &&
    (!value.includes('var(--') || size.test(value))) return 'font size';
}
for (const file of fs.readdirSync(root,{recursive:true})) {
  if (!/\.(tsx?|css)$/.test(file)) continue;
  const id = file.split(path.sep).join('/');
  if (['look/tokens.css','look/tokens.ts','markup/model.ts','markup/paint.ts'].includes(id)) continue;
  const source = fs.readFileSync(path.join(root,file),'utf8');
  if (id.endsWith('.css')) {
    postcss.parse(source).walkDecls(d => {
      const issue = cssIssue(d.prop,d.value);
      if (issue) errors.push(id+':'+d.source.start.line+' literal '+issue);
    });
    continue;
  }
  const tree = ts.createSourceFile(file,source,ts.ScriptTarget.Latest,true);
  function visit(node) {
    const error = type => errors.push(id+':'+(1+tree.getLineAndCharacterOfPosition(node.getStart(tree)).line)+' literal '+type);
    if (ts.isStringLiteralLike(node) || ts.isTemplateLiteralToken(node)) {
      if (literal.test(node.text) || (names.includes(node.text.toLowerCase()) && node.parent?.parent?.name?.getText(tree) !== 'swatches')) error('colour');
      if (/font(?:-size)?\s*:[^;]*\d+(?:px|r?em|pt)\b/i.test(node.text)) error('font size');
    }
    if (ts.isPropertyAssignment(node) || ts.isJsxAttribute(node)) {
      const key = node.name.getText(tree).replace(/['"]/g,'');
      const value = node.initializer?.getText(tree) ?? '';
      if (/^font(?:Size|-size)?$/.test(key) && (size.test(value) || /^\{?\d/.test(value))) error('font size');
      if (/color|background|shadow|border|stroke|fill/i.test(key) && named.test(value)) error('colour');
    }
    ts.forEachChild(node,visit);
  }
  visit(tree);
}
for (const value of ['var(--line, #123)','red','rgb(1 2 3)','hsl(20 30% 50%)']) assert(cssIssue('background',value));
for (const value of ['1rem','bold 12px var(--body-font)','var(--size, 10px)']) assert(cssIssue('font',value));
assert.deepEqual(errors,[]);
console.log('Portal colour and font guard passed');
