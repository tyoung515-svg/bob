// Run after npm run build with node -r ./harness/workbench-ui-register.cjs harness/w2-contrast.cjs check.html
// The optional offline page measures the computed WebKit colors with the shipped CSS.
const fs = require('node:fs'), assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
global.window = new JSDOM('').window;
global.document = window.document;
const {drawing, applyTokens} = require('../src/portal/look/apply.ts');
const {contrast} = require('../src/portal/look/resolve.ts');
const cases = [];
for (const file of fs.readdirSync('src/portal',{recursive:true}).filter(f=>f.endsWith('.tsx'))) {
  const source = fs.readFileSync('src/portal/'+file,'utf8');
  for (const match of source.matchAll(/<(pre|code)\b([^>]*)>/g)) {
    const tag = match[1], attrs = match[2];
    const cls = attrs.match(/className="([^"]+)"/)?.[1] ??
      (attrs.includes('monaco-colorized')?'monaco-colorized vs':attrs.includes('workflow-command-preview')?'workflow-command-preview':'');
    const line = source.slice(0,match.index).split('\n').length;
    const parent = file.includes('Workspace')?'workspace-panel':file.includes('Workflow')?'workflow-builder-approval':
      file.includes('BuilderApproval')?'builder-step':file.includes('PortalMarkdown')?'msg assistant md':
      file.includes('PortalApp') && attrs==='' && source.slice(0,match.index).endsWith('              ')?'tile-log':
      file.includes('LocalView')?'logs-panel':file.includes('Settings')?'settings':file.includes('Library')?'library':'set-card';
    cases.push('<div class="'+parent+'"><'+tag+' class="'+cls+'">'+file+' '+line+'</'+tag+'></div>');
  }
}
cases.push('<article class="msg user"><details open class="managed-report"><pre>user report</pre></details></article>',
  '<article class="msg assistant"><div class="md"><div class="md-code"><pre><code>assistant</code></pre></div></div></article>',
  '<div class="tile-log"><pre>tile</pre></div>', '<pre class="monaco-colorized vs-dark"><span>preview</span></pre>');
for (const diff of ['pc-diff','workspace-diff']) for (const cls of ['add','del','hunk','file'])
  cases.push('<pre class="'+diff+'"><span class="'+cls+'">'+diff+' '+cls+'</span></pre>');
const sections=[];
for (const theme of ['light','dark']) for (const own of [{},{code:theme==='light'?'#101214':'#fffdf9'},{code:'#777777',ink:'#787878'}]) {
  const view=drawing({theme,colors:{[theme]:own}},'pc');
  applyTokens(view);
  const style=document.documentElement.style;
  if (own.code) assert.equal(view.palette.code.toLowerCase(),own.code);
  for (const name of ['code-ink','code-add','code-del','code-hunk'])
    assert.ok(contrast(style.getPropertyValue('--'+name),view.palette.code)>=4.5,name);
  sections.push('<section class="portal" data-theme="'+theme+'" style="'+style.cssText.replaceAll('"','&quot;')+'">'+cases.join('')+'</section>');
}
console.log(cases.length,'samples per palette,',sections.length,'palettes, all token contrasts >= 4.5');
function measure() {
  const rgb = s => s.match(/[0-9.]+/g).map(Number);
  const lum = a => a.slice(0,3).map(v=>v/255).map(c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4)
    .reduce((sum,c,i)=>sum+c*[.2126,.7152,.0722][i],0);
  const failures=[];
  let count=0,min=Infinity;
  for(const el of document.querySelectorAll('pre,code,pre span')) {
    const a=lum(rgb(getComputedStyle(el).color));
    let parent=el,bg;
    do {bg=rgb(getComputedStyle(parent).backgroundColor);parent=parent.parentElement;} while(parent && bg[3]===0);
    const b=lum(bg), ratio=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
    if(!(ratio>=4.5)) failures.push([el.textContent,ratio]);
    min=Math.min(min,ratio);
    count++;
  }
  document.title=JSON.stringify({count,min,failures});
  document.body.innerText=document.title;
}
if (process.argv[2]) {
  const css=fs.readdirSync('dist/assets').filter(f=>f.endsWith('.css')).map(f=>fs.readFileSync('dist/assets/'+f,'utf8')).join('\n');
  fs.writeFileSync(process.argv[2],'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'"><style>'+css+'</style>'+sections.join('')+'<script>('+measure+')()</script>');
}
