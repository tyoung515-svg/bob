import { parse } from 'postcss';
import { tokenize, tokenTypes as token } from 'css-tree/tokenizer';
import { ident } from 'css-tree/utils';
import { catalog } from './resolve';

type Result = {sheet?:CSSStyleSheet; error?:string};
const limit = Number(catalog.rules.css[1]);
const problem = (line:number, reason:string) => ({error:`Line ${line} — ${reason}`});

// Validate before adoption. The browser parses each complete rule *inside*
// the scope. No text interpolation can end the scope or create a sibling.
export function compileStyles(source:string):Result {
  if (!source.trim()) return {};
  const lineAt = (offset:number) => source.slice(0,offset).split(/\r\n?|\n|\f/).length;
  const chars = [...source];
  if (chars.length>limit) return problem(lineAt(chars.slice(0,limit).join('').length),`Use up to ${limit.toLocaleString()} characters.`);
  if (source.includes('\0')) return problem(lineAt(source.indexOf('\0')),'Remove the empty character.');
  let line = 1;
  try {
    // Decode escaped function names and check custom properties too. Strings
    // and comments mentioning a URL are not resource references.
    tokenize(source,(type,start,end)=>{
      if (type===token.Url || type===token.BadUrl ||
          (type===token.Function && /^(?:url|src|(?:-webkit-)?image-set|image)$/i.test(ident.decode(source.slice(start,end-1))))) {
        throw problem(lineAt(start),'Styles cannot load pictures or files.');
      }
      if (type===token.BadString) throw problem(lineAt(start),'Check the quotation marks.');
    });
    const css = parse(source,{from:undefined});
    css.walkAtRules(rule=>{
      const name = ident.decode(rule.name).toLowerCase();
      if (['import','font-face'].includes(name)) throw problem(rule.source!.start!.line,'Styles cannot import files or load fonts.');
      if (!['media','supports','container','layer','scope','starting-style','keyframes','-webkit-keyframes'].includes(name))
        throw problem(rule.source!.start!.line,'This rule cannot be used inside the app.');
    });
    css.walkDecls(decl=>{
      if (!decl.prop.startsWith('--') && !CSS.supports(decl.prop,decl.value))
        throw problem(decl.source!.start!.line,'Check the property name and its value.');
    });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync('@scope (.portal) {}');
    const scope = sheet.cssRules[0] as CSSGroupingRule | undefined;
    if (!scope?.insertRule || !('showPopover' in HTMLElement.prototype))
      return problem(1,'Update this computer’s web viewer to use your own styles.');
    for (const rule of css.nodes) {
      if (rule.type==='comment') continue;
      line = rule.source!.start!.line;
      if (rule.type==='decl') return problem(line,'Add a selector and braces around this property.');
      scope.insertRule(rule.toString(),scope.cssRules.length);
    }
    return {sheet};
  } catch (e) {
    if (e && typeof e==='object' && 'error' in e && typeof e.error==='string') return {error:e.error};
    if (e && typeof e==='object' && 'line' in e && typeof e.line==='number') line=e.line;
    return problem(line,'Check the selector, braces and punctuation.');
  }
}

let active:CSSStyleSheet | undefined;
let last = '', failure:string|undefined;
export function applyStyles(source:string) {
  if (last===source) return failure;
  if (active) document.adoptedStyleSheets = document.adoptedStyleSheets.filter(sheet=>sheet!==active);
  active = undefined;
  last = '';
  failure = undefined;
  const result = compileStyles(source);
  if (result.sheet) {
    document.adoptedStyleSheets = [...document.adoptedStyleSheets,result.sheet];
    active = result.sheet;
    // Charge the sheet for the first synchronous layout. Drop it before
    // subsequent renders (including recovery) have to keep paying that cost.
    const start = performance.now();
    document.documentElement.getBoundingClientRect();
    if (performance.now()-start > 2000) {
      document.adoptedStyleSheets = document.adoptedStyleSheets.filter(sheet=>sheet!==active);
      active = undefined;
      result.error = 'These styles make Bob too slow.';
    }
  }
  last = source;
  failure = result.error;
  return failure;
}
